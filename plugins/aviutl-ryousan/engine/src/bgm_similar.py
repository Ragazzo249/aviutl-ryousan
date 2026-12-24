"""参考の BGM に雰囲気の近いフリー BGM を探して候補を出す（bgm スキル。決定 P30。YMM4 版 P127〜P134 から写した）。

使い方:
  python -m src.bgm similar <参考の URL か mp4> [--page <曲のページか公式の動画の URL> ...]

1. 参考の BGM の特徴を出す: 数値（BPM・音量・明るさ・低音・盛り上がりの位置・声の強さ）は手元で測る。
   agy（Gemini）があれば、雰囲気（曲調・主な楽器・ジャンル）を言葉にしてもらう（任意の依存）。
2. 候補を集める: YouTube は作曲者の公式チャンネル（bgm_sources.json の youtube_channels）の動画だけを採り、
   説明欄から配布元のページにたどれないものは外す。フリー BGM のサイトは巡回しない。Claude が検索エンジンで見つけた
   曲のページを --page で 1 ページずつ渡し、配布元のサイトかを確かめて読む。
3. 聴き比べる: 配布元の試聴音源（listen が許す配布元だけ）を一時フォルダに 1 曲ずつ取り、数値を比べ、
   agy があれば参考と一緒に 5 個まで聞かせて「似ている度合い」と理由を出させる（既定 3 回の平均）。
   一時ファイルは終わると消す。音源の登録は今までどおり人が配布元から落として register する。
"""
from __future__ import annotations

import array
import concurrent.futures
import datetime as dt
import html
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import bgm, titles
from .agy import AGY_MODEL, agy_availability, run_agy
from .config import load_json, save_json
from .errors import RyousanError

SR = 16000
HOP = 160            # 10 ms
BLOCK_SEC = 1.0
BPM_MIN, BPM_MAX = 60.0, 200.0
SILENT_DB = -60.0
EPS = 1e-9

# 声の強さ（実測で決めた閾値。下の voice_level）
VOICE_STRONG = 0.6
VOICE_SOME = 0.3

MAX_AUDIO_PER_CALL = 5   # 一度に多く送ると NOT_FOUND 404 になることがある
RUNS = 3
CLIP_SEC = 30.0
MAX_LISTEN = 8
MIN_TRACK_SEC = 30
TOP_N = 3

SITE_UA = "Mozilla/5.0 (compatible; aviutl-ryousan-bgm)"
SITE_GAP_SEC = 2.0


# --- 数値の特徴 ---

BANDS = {"full": None, "low": "lowpass=f=150", "mid": "highpass=f=300,lowpass=f=3400", "high": "highpass=f=4000"}


def decode_band(path: Path, af: str | None, start: float | None = None, dur: float | None = None) -> array.array:
    cmd = ["ffmpeg", "-v", "error"]
    if start:
        cmd += ["-ss", f"{start:.2f}"]
    cmd += ["-i", str(path)]
    if dur:
        cmd += ["-t", f"{dur:.2f}"]
    cmd += ["-vn", "-ac", "1", "-ar", str(SR)] + (["-af", af] if af else []) + ["-f", "s16le", "-"]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=300, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RyousanError(f"ffmpeg で音声を読めません: {e}")
    if r.returncode != 0:
        raise RyousanError(f"ffmpeg で音声を読めません: {r.stderr.decode('utf-8', errors='replace').strip()[-200:]}")
    a = array.array("h")
    a.frombytes(r.stdout[:len(r.stdout) // 2 * 2])
    return a


def frame_db(samples, hop: int = HOP) -> list[float]:
    out = []
    for i in range(0, len(samples) - hop + 1, hop):
        f = samples[i:i + hop]
        e = sum(x * x for x in f) / hop
        out.append(10 * math.log10(e / (32768.0 ** 2) + EPS))
    return out


def _mean(xs) -> float:
    xs = list(xs)
    return sum(xs) / len(xs) if xs else 0.0


def _db_mean(dbs) -> float:
    """dB の並びの電力の平均（dB で返す）。"""
    dbs = list(dbs)
    if not dbs:
        return SILENT_DB
    return 10 * math.log10(_mean(10 ** (d / 10) for d in dbs) + EPS)


def tempo(onset: list[float], fps: float = SR / HOP) -> tuple[float | None, float]:
    """立ち上がりの強さの自己相関から BPM を出す。(BPM, 確かさ 0〜1)。速さの 2 倍・半分の取り違えは、
    120 BPM あたりを少し重んじて決める（ショートの BGM に多い速さ）。"""
    n = len(onset)
    if n < fps * 6:
        return None, 0.0
    m = _mean(onset)
    x = [v - m for v in onset]
    e0 = sum(v * v for v in x) or EPS
    lo, hi = int(fps * 60 / BPM_MAX), int(fps * 60 / BPM_MIN) + 1
    ac = {}
    for lag in range(max(1, lo - 2), min(n - 1, hi * 2 + 2)):
        ac[lag] = sum(x[i] * x[i + lag] for i in range(n - lag)) / e0
    best, score_best = None, -1e9
    for lag in range(lo, hi + 1):
        if lag not in ac:
            continue
        bpm = fps * 60 / lag
        harm = ac.get(lag * 2, 0.0) * 0.5
        prior = math.exp(-0.5 * (math.log2(bpm / 120.0) / 0.9) ** 2)
        s = (ac[lag] + harm) * (0.6 + 0.4 * prior)
        if s > score_best:
            best, score_best = lag, s
    if best is None:
        return None, 0.0
    # 前後の自己相関から放物線で補って、ラグの刻み（10 ms）より細かく測る
    a, b, c = ac.get(best - 1, ac[best]), ac[best], ac.get(best + 1, ac[best])
    den = a - 2 * b + c
    shift = 0.5 * (a - c) / den if abs(den) > EPS else 0.0
    lag = best + max(-0.5, min(0.5, shift))
    vals = [ac[k] for k in range(lo, hi + 1) if k in ac]
    spread = (max(vals) - _mean(vals)) or EPS
    conf = max(0.0, min(1.0, (ac[best] - _mean(vals)) / spread * min(1.0, ac[best] / 0.15)))
    return round(fps * 60 / lag, 1), round(conf, 2)


def onset_curve(*bands: list[float]) -> list[float]:
    n = min(len(b) for b in bands)
    out = [0.0] * n
    for b in bands:
        for i in range(1, n):
            d = b[i] - b[i - 1]
            if d > 0:
                out[i] += d
    return out


def blocks(dbs: list[float], per: int) -> list[float]:
    return [_db_mean(dbs[i:i + per]) for i in range(0, len(dbs) - per + 1, per)]


def _pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * q))] if xs else 0.0


def _pstdev(xs: list[float]) -> float:
    m = _mean(xs)
    return math.sqrt(_mean((x - m) ** 2 for x in xs)) if xs else 0.0


def voice_level(full: list[float], mid: list[float], low: list[float], high: list[float]) -> float:
    """声の強さの目安（0〜1）。声（ゆっくりの声を含む）は 300〜3400 Hz に寄るので、声が鳴り続ける音は
    中域が両端より大きい 10 ms がほとんどになり（下位 10% でも差が縮まない）、全体に占める中域の割合も揺れにくい。
    BGM だけの音は音色の変わり目で中域の割合が大きく揺れる。YMM4 版の実測（YMM4 版 P132）: 声のある 4 本は 0.83〜1.0、
    BGM だけの 3 本は 0〜0.24。声があっても BGM が大きいと 0.12 のことがあった"""
    n = min(len(full), len(mid), len(low), len(high))
    idx = [i for i in range(n) if full[i] > SILENT_DB + 5]
    if len(idx) < 50:
        return 0.0
    gap = [mid[i] - max(low[i], high[i]) for i in idx]
    share = [mid[i] - full[i] for i in idx]
    g = max(0.0, min(1.0, (_pct(gap, 0.1) + 7) / 7))
    s = max(0.0, min(1.0, (4.5 - _pstdev(share)) / 2.5))
    return round(0.5 * g + 0.5 * s, 2)


def build_up(full_blocks: list[float], low_blocks: list[float], win: int = 4) -> list[dict]:
    """盛り上がりの位置: 前の win 秒より後ろの win 秒が大きくなる所（全体 3 dB 以上・低音 6 dB 以上）。"""
    out = []
    for name, bl, th in (("全体", full_blocks, 3.0), ("低音", low_blocks, 6.0)):
        best = None
        for t in range(win, len(bl) - win + 1):
            rise = _mean(bl[t:t + win]) - _mean(bl[t - win:t])
            if rise >= th and (best is None or rise > best[1]):
                best = (t, rise)
        if best:
            out.append({"band": name, "t": float(best[0]) * BLOCK_SEC, "rise_db": round(best[1], 1)})
    return out


def measure(path: Path, start: float | None = None, dur: float | None = None) -> dict:
    """1 ファイルの数値の特徴。声の混ざった音は、声の大きい所を除いた残りで明るさ・低音を測る。"""
    if not bgm._have("ffmpeg"):
        raise RyousanError("ffmpeg が無いので数値の特徴を測れません（winget install Gyan.FFmpeg）")
    db = {k: frame_db(decode_band(path, af, start, dur)) for k, af in BANDS.items()}
    n = min(len(v) for v in db.values())
    if n < 300:
        raise RyousanError(f"音声が短すぎます（{n / 100:.1f} 秒）")
    db = {k: v[:n] for k, v in db.items()}
    sound = [i for i in range(n) if db["full"][i] > SILENT_DB]
    if len(sound) < 200:
        raise RyousanError("ほぼ無音です（BGM が入っていない見込み）")
    voice = voice_level(db["full"], db["mid"], db["low"], db["high"])
    # 声の強い所（中域が全体の大半を占め、両端が小さい 10 ms）を除いた残りで音色を測る
    calm = [i for i in sound if db["mid"][i] - max(db["low"][i], db["high"][i]) < 12] or sound
    loud = _db_mean(db["full"][i] for i in sound)
    bright = _db_mean(db["high"][i] for i in calm) - _db_mean(db["full"][i] for i in calm)
    lowr = _db_mean(db["low"][i] for i in calm) - _db_mean(db["full"][i] for i in calm)
    bpm, conf = tempo(onset_curve(db["low"], db["high"]))
    per = int(BLOCK_SEC * SR / HOP)
    fb, lb = blocks(db["full"], per), blocks(db["low"], per)
    peak = max(range(len(fb)), key=lambda i: _mean(fb[i:i + 4])) if fb else 0
    return {"duration_sec": round(n * HOP / SR, 1), "bpm": bpm, "bpm_confidence": conf,
            "loudness_db": round(loud, 1), "brightness_db": round(bright, 1), "low_db": round(lowr, 1),
            "voice": voice, "build_up": build_up(fb, lb), "peak_sec": float(peak) * BLOCK_SEC,
            "curve_db": [round(v, 1) for v in fb]}


def words(f: dict) -> dict:
    """数値を言葉にする（検索語と、候補との違いの説明に使う）。"""
    bpm = f.get("bpm")
    if bpm is None or f.get("bpm_confidence", 0) < 0.2:
        speed = "速さは不確か"
    elif bpm < 85:
        speed = "ゆったり"
    elif bpm < 110:
        speed = "中くらいの速さ"
    elif bpm < 140:
        speed = "速め"
    else:
        speed = "とても速い"
    b = f["brightness_db"]
    tone = "きらびやか・明るい音色" if b > -14 else ("ふつうの音色" if b > -22 else "こもった・柔らかい音色")
    lo = f["low_db"]
    bass = "低音が厚い" if lo > -4 else ("低音はふつう" if lo > -10 else "低音が薄い")
    v = f["voice"]
    voice = "声が強く入っている" if v >= VOICE_STRONG else ("声が少し入っている" if v >= VOICE_SOME else "声は目立たない")
    return {"speed": speed, "tone": tone, "bass": bass, "voice": voice}


def limits(f: dict, from_youtube: bool) -> list[str]:
    """特徴の取り方の正直な限界（出力にそのまま出す）。"""
    out = ["数値は BGM・声・効果音が混ざった音から測る（音源を分けていない）"]
    if f["voice"] >= VOICE_STRONG:
        out.append("声が強く入っているので、BPM・盛り上がりの位置は声の抑揚に引っ張られうる。明るさ・低音は声の大きい所を"
                   "除いて測ったが、BGM が声の下で小さいと残りが少なく不確か")
    elif f["voice"] >= VOICE_SOME:
        out.append("声が少し入っている。盛り上がりの位置は声の出入りと区別できない")
    if f["voice"] >= VOICE_SOME:
        out.append("声の強さは中域への寄りで測るので、ピアノの独奏のような曲は声が無くても声とみなすことがある")
    if f.get("bpm") is None or f.get("bpm_confidence", 0) < 0.2:
        out.append("拍がはっきりしない（打楽器が無い・弱い）ので BPM は出せないか不確か")
    else:
        out.append("BPM は 2 倍・半分を取り違えることがある")
    out.append("曲調（長調・短調）・楽器・ジャンルは数値では出せない（Gemini があればそちらで言葉にする）")
    if from_youtube:
        out.append("参考の音声は YouTube の配信の音（圧縮済み）。測ったあと一時フォルダごと消す")
    return out


def compare(ref: dict, cand: dict) -> dict:
    """数値の比べ（差と、0〜1 の近さ）。BPM は 2 倍・半分も同じ拍とみなす。"""
    out = {}
    if ref.get("bpm") and cand.get("bpm"):
        r = cand["bpm"] / ref["bpm"]
        oct_ = min((abs(math.log2(r * k)), k) for k in (1, 2, 0.5))
        out["bpm"] = {"ref": ref["bpm"], "cand": cand["bpm"], "ratio_off": round(2 ** oct_[0] - 1, 3),
                      "octave": {1: "同じ", 2: "候補が半分", 0.5: "候補が 2 倍"}[oct_[1]]}
    out["brightness"] = {"ref": ref["brightness_db"], "cand": cand["brightness_db"],
                         "diff": round(cand["brightness_db"] - ref["brightness_db"], 1)}
    out["low"] = {"ref": ref["low_db"], "cand": cand["low_db"], "diff": round(cand["low_db"] - ref["low_db"], 1)}
    out["loudness"] = {"ref": ref["loudness_db"], "cand": cand["loudness_db"],
                       "diff": round(cand["loudness_db"] - ref["loudness_db"], 1)}
    parts = []
    if "bpm" in out:
        parts.append(max(0.0, 1 - out["bpm"]["ratio_off"] / 0.25) * (0.8 if out["bpm"]["octave"] != "同じ" else 1.0))
    parts.append(max(0.0, 1 - abs(out["brightness"]["diff"]) / 12))
    parts.append(max(0.0, 1 - abs(out["low"]["diff"]) / 12))
    out["closeness"] = round(_mean(parts), 2)
    return out


def compare_words(c: dict) -> list[str]:
    out = []
    if "bpm" in c:
        b = c["bpm"]
        off = b["ratio_off"]
        if b["octave"] != "同じ":
            k = {"候補が半分": 2, "候補が 2 倍": 0.5}[b["octave"]]
            eff = b["cand"] * k
            how = "で拍が合う" if off <= 0.05 else f"とみても{'速い' if eff > b['ref'] else 'ゆっくり'}（{off * 100:.0f}% 違う）"
            out.append(f"{b['octave']}の速さ{how}（参考 {b['ref']:g}・候補 {b['cand']:g} BPM。数値の BPM の取り違えのこともある）")
        elif off <= 0.05:
            out.append(f"速さはほぼ同じ（参考 {b['ref']:g}・候補 {b['cand']:g} BPM）")
        else:
            out.append(f"候補のほうが{'速い' if b['cand'] > b['ref'] else 'ゆっくり'}（参考 {b['ref']:g}・候補 {b['cand']:g} BPM）")
    d = c["brightness"]["diff"]
    if abs(d) >= 4:
        out.append(f"候補のほうが音色が{'明るい・きらびやか' if d > 0 else 'こもっている・柔らかい'}（高域 {d:+.1f} dB）")
    d = c["low"]["diff"]
    if abs(d) >= 4:
        out.append(f"候補のほうが低音が{'厚い' if d > 0 else '薄い'}（{d:+.1f} dB）")
    if not out:
        out.append("音色・低音の量は近い")
    return out


# --- agy（Gemini）に聞かせる文と答えの読み方 ---

_LISTEN_RULES = (
    "- 必ずモデルとして音を直接聞いて判断すること。Python・ffmpeg・librosa などで波形やスペクトルを解析するコードは"
    "書かない・実行しない。コマンド・ターミナルは使わない（ファイルの一覧も不要。名前は上に書いたとおり）。"
    "ファイル名・サイズ・時刻から推測しない。このフォルダの外は見ない。ファイルを作成・変更しない。\n"
    "- 進め方: 文字だけの応答を返さずに、続けて read_file でファイルを読み込む（文字だけの応答を返すとそこで終わる）。"
    "全部の行を書き終えるまで止まらない。同じファイルを聞き直すのは 1 回まで。\n")

DESCRIBE_ITEMS = (("bpm", "BPM"), ("mood", "明るさ・曲調"), ("instruments", "主な楽器"), ("genre", "ジャンル"),
                  ("build", "盛り上がりの位置"), ("keywords", "検索語"))


def describe_prompt() -> str:
    return (
        "ref.wav は YouTube ショートの音声（BGM に声・効果音が重なっていることがある）。声と効果音は無視して、"
        "BGM だけの雰囲気を言葉にしてください。\n" + _LISTEN_RULES +
        "- 答えは標準出力にだけ書く。次の 6 行を必ず出す（区切りは半角の |）:\n"
        "FEATURE|BPM|<数字だけ。分からなければ ?>\n"
        "FEATURE|明るさ・曲調|<明るい・切ない・不穏 など。長調か短調かも>\n"
        "FEATURE|主な楽器|<聞こえる楽器を 2〜4 個>\n"
        "FEATURE|ジャンル|<ポップ・ロック・Lo-fi・チップチューン・オーケストラ など>\n"
        "FEATURE|盛り上がりの位置|<何秒ごろに何が入るか。無ければ 一定>\n"
        "FEATURE|検索語|<フリー BGM のサイトで探すときの日本語の言葉を空白区切りで 2〜4 個>\n"
        "- 最後に 1 行: RECEIVED|はい/いいえ/一部|音声として受け取れたかの根拠")


def parse_describe(text: str | None) -> dict:
    out = {}
    labels = {label: key for key, label in DESCRIBE_ITEMS}
    for ln in (text or "").splitlines():
        p = [x.strip() for x in ln.strip().split("|")]
        if len(p) >= 3 and p[0] == "FEATURE" and p[1] in labels and p[2]:
            out[labels[p[1]]] = p[2]
        if len(p) >= 2 and p[0] == "RECEIVED":
            out["received"] = p[1]
    return out


def compare_prompt(names: list[str]) -> str:
    clips = " ".join(names)
    return (
        "ref.wav は YouTube ショートの音声（BGM に声・効果音が重なっていることがある）。声と効果音は無視して、ref.wav の BGM と、"
        f"候補の {clips}（フリー BGM の試聴音源。声は入っていない）を 1 つずつ聞き比べ、雰囲気がどれだけ似ているかを"
        "採点してください。曲が同じかではなく、ショートの BGM として差し替えたときに雰囲気が近いか"
        "（速さ・明るさ・楽器・ジャンル・ノリ）で決める。\n" + _LISTEN_RULES +
        "- 答えは標準出力にだけ書く。候補 1 つにつき 1 行、次の形式（区切りは半角の |）:\n"
        "SIM|ファイル名|似ている度合い 0〜10 の整数|似ている点を 1 文|違う点を 1 文\n"
        "- 最後に 1 行: RECEIVED|はい/いいえ/一部|音声として受け取れたかの根拠")


def _plain(t: str) -> str:
    """答えの中のファイル名（ref.wav・c1.wav）を言葉に直す（利用者にはファイル名が見えないため）。"""
    t = re.sub(r"ref\.wav\s*(の|は|が|と|より)?", lambda m: "参考" + (m.group(1) or ""), t)
    return re.sub(r"c\d+\.wav\s*", "この候補", t).strip()


def parse_compare(text: str | None, names: list[str]) -> dict[str, dict]:
    out = {}
    for ln in (text or "").splitlines():
        p = [x.strip() for x in ln.strip().split("|")]
        if len(p) >= 5 and p[0] == "SIM" and p[1] in names:
            m = re.match(r"^\d+(?:\.\d+)?", p[2])
            if not m:
                continue
            out[p[1]] = {"score": max(0.0, min(10.0, float(m.group()))), "like": _plain(p[3]), "unlike": _plain(p[4])}
    return out


# --- 配布元 ---

def channel_owner(channel_id: str | None, sources: dict) -> dict | None:
    for d in sources["distributors"]:
        if any(c["id"] == channel_id for c in d.get("youtube_channels", [])):
            return d
    return None


def distributor_of_url(url: str, sources: dict) -> dict | None:
    h = bgm.host_of(url)
    for d in sources["distributors"]:
        if h and bgm.host_matches(h, d["page_hosts"] + [x["host"] for x in d.get("legacy_pages", [])]):
            return d
    return None


def canonical_page(url: str, d: dict) -> str:
    """古いドメインの曲のページ（魔王魂の jokersounds.com など）を今のページに読み替える。"""
    for lp in d.get("legacy_pages", []):
        if bgm.host_matches(bgm.host_of(url), [lp["host"]]):
            m = re.search(lp["pattern"], url)
            if m:
                return m.expand(lp["to"])
    return url


def is_track_page(url: str, d: dict) -> bool:
    pats = d.get("track_page_patterns")
    return bool(pats) and any(re.search(p, url) for p in pats)


def _unwrap(url: str) -> str:
    """YouTube の説明欄のリンク（youtube.com/redirect?q=…）は中の URL を取る。"""
    u = urllib.parse.urlparse(url)
    if (u.hostname or "").endswith("youtube.com") and u.path == "/redirect":
        q = urllib.parse.parse_qs(u.query).get("q", [""])[0]
        return q or url
    return url


URL_RE = re.compile(r"https?://[^\s<>\"'）」』]+")


def description_links(desc: str | None) -> list[str]:
    return [_unwrap(m.group().rstrip(".,、。)")) for m in URL_RE.finditer(desc or "")]


def clean_title(t: str) -> str:
    t = re.sub(r"【[^】]*】|\[[^\]]*\]", " ", t or "")
    parts = [p.strip() for p in re.split(r"\s+/\s+|｜|\s+\|\s+|／", t) if p.strip()]
    s = parts[0] if parts else t.strip()
    s = re.sub(r"^(?:フリー\s*BGM\s*素材|フリーBGM|Free\s*BGM)\s*", "", s, flags=re.I)
    return s.strip(" -:：") or (t or "").strip()


# --- YouTube（作曲者の公式チャンネルの動画だけ） ---

def _ytdlp(args: list[str], timeout: int = 120) -> dict:
    cmd = titles.ytdlp_command() + ["--no-warnings", "-J"] + args
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL,
                           env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    except subprocess.TimeoutExpired:
        raise RyousanError(f"yt-dlp が {timeout} 秒で終わりませんでした")
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", errors="replace").strip()
        raise RyousanError(f"{titles._explain(err)}。yt-dlp: {(err.splitlines() or [''])[-1][-200:]}")
    try:
        return json.loads(p.stdout.decode("utf-8", errors="replace"))
    except ValueError:
        raise RyousanError("yt-dlp の出力が読めませんでした（yt-dlp が古い可能性。「setup して」で最新に上がります）")


def yt_search(query: str, channel: str | None = None, n: int = 8) -> list[dict]:
    url = (f"https://www.youtube.com/channel/{channel}/search?query={urllib.parse.quote(query)}" if channel
           else f"ytsearch{n}:{query}")
    d = _ytdlp(["--flat-playlist", "--playlist-items", f"1:{n}", url] if channel else ["--flat-playlist", url])
    out = []
    for e in d.get("entries") or []:
        vid = e.get("id") or ""
        if not re.match(r"^[A-Za-z0-9_-]{11}$", vid):
            continue  # 再生リスト
        if e.get("duration") is not None and e["duration"] < MIN_TRACK_SEC:
            continue  # 効果音・ジングル
        out.append({"id": vid, "title": e.get("title"), "channel": e.get("channel"),
                    "channel_id": e.get("channel_id") or channel, "duration": e.get("duration")})
    return out


def yt_info(vid: str) -> dict:
    d = _ytdlp(["--skip-download", f"https://www.youtube.com/watch?v={vid}"])
    return {"id": d.get("id") or vid, "title": d.get("title"), "channel": d.get("channel"),
            "channel_id": d.get("channel_id"), "duration": d.get("duration"), "description": d.get("description")}


def check_video(info: dict, sources: dict) -> tuple[dict | None, str]:
    """公式チャンネルで、説明欄から配布元のページにたどれる動画だけを候補にする。(候補, 外した理由)。"""
    owner = channel_owner(info.get("channel_id"), sources)
    if owner is None:
        return None, f"作曲者の公式チャンネルではない（{info.get('channel') or info.get('channel_id') or '不明'}。上げ直し・まとめの見込み）"
    links = description_links(info.get("description"))
    page = terms = dist = None
    for u in links:
        d = distributor_of_url(u, sources)
        if d is None:
            continue
        u2 = canonical_page(u, d)
        if page is None and is_track_page(u2, d):
            page, dist = u2, d
        if terms is None and any(u2.split("#")[0].rstrip("/") == t.rstrip("/") for t in d.get("terms_urls", [])):
            terms = u2
    if page is None:
        own = [u for u in links if bgm.host_matches(bgm.host_of(u), owner["page_hosts"])]
        site = next((u for u in own if not any(u.rstrip("/") == t.rstrip("/") for t in owner.get("terms_urls", []))),
                    None)
        if site and owner.get("track_page_from_site"):
            page, dist = site, owner
        else:
            return None, "説明欄に配布元の曲のページが無い（配布元と規約にたどれない）"
    if terms is None and owner.get("require_terms_link"):
        return None, "説明欄に配布元の規約のページが無い"
    m = re.search(dist["title_pattern"], info.get("title") or "") if dist.get("title_pattern") else None
    title = m.group(1).strip() if m else clean_title(info.get("title") or "")
    return {"source": "youtube", "video_id": info["id"], "listen_url": f"https://www.youtube.com/watch?v={info['id']}",
            "channel": info.get("channel"), "channel_id": info.get("channel_id"), "title": title,
            "video_title": info.get("title"), "artist": dist.get("artist_name") or owner.get("artist_name"),
            "distributor": dist["id"], "page_url": page, "terms_url": terms or terms_for(page, dist),
            "duration": info.get("duration"), "about": desc_summary(info.get("description"))}, ""


_NOT_ABOUT = re.compile(r"https?://|^#|チャンネル登録|Twitter|Spotify|Apple Music|LINE Music|配信|ダウンロード|Download|"
                        r"License|ライセンス|禁止|ご利用|著作権|作曲|music -|イラスト|再生リスト", re.I)


def desc_summary(desc: str | None) -> str | None:
    """説明欄の曲の説明（リンク・宣伝・規約の行を除いた最初の 1 行）。聴き比べられない候補の手がかりに出す。"""
    for ln in (desc or "").splitlines():
        ln = ln.strip()
        if 8 <= len(ln) <= 120 and not _NOT_ABOUT.search(ln) and not re.fullmatch(r"[\W_-]+", ln):
            return ln
    return None


def terms_for(page: str, d: dict) -> str | None:
    """配布元の規約の URL。曲ごとに規約のページがある配布元（TRACKS）は配布ページから作る。"""
    tp = d.get("terms_from_page")
    if tp:
        m = re.search(tp["pattern"], page or "")
        if m:
            return m.expand(tp["to"])
    return d.get("terms_url")


def _keywords(desc: dict, f: dict, extra: list[str]) -> list[str]:
    if extra:
        return list(extra)
    if desc.get("keywords"):
        return [desc["keywords"]]
    w = words(f)
    k = " ".join(x for x in (SEARCH_WORDS.get(w["speed"]), SEARCH_WORDS.get(w["tone"]), SEARCH_WORDS.get(w["bass"])) if x)
    return [k or "BGM"]


# Gemini が無いとき、数値の言葉をフリー BGM のサイトのタグに近い検索語に直す
SEARCH_WORDS = {"ゆったり": "ゆったり", "中くらいの速さ": "ほのぼの", "速め": "アップテンポ", "とても速い": "疾走感",
                "きらびやか・明るい音色": "キラキラ", "こもった・柔らかい音色": "落ち着いた", "低音が厚い": "ダンス"}


def youtube_queries(desc: dict, f: dict, sources: dict, extra: list[str]) -> list[dict]:
    """公式チャンネルの中の検索（検索語の言葉を 1 つずつ、3 語まで）と、YouTube 全体の検索 1 回。
    全体の検索は上げ直し・まとめが大半で、外した例として記録に残る。"""
    kw = _keywords(desc, f, extra)
    terms = [w for w in kw[0].split() if w][:3] if kw and kw[0] else []
    out = [{"channel": c["id"], "label": f"{c['search_name']}の公式チャンネルの中で「{w}」", "query": w}
           for d in sources["distributors"] for c in d.get("youtube_channels", []) for w in terms]
    out += [{"channel": None, "label": f"YouTube 全体で「{k} フリーBGM」", "query": f"{k} フリーBGM"} for k in kw[:1] if k]
    return out


def site_queries(desc: dict, f: dict, sources: dict, extra: list[str]) -> list[str]:
    return [f"site:{d['search_site']} {k}" for k in _keywords(desc, f, extra)
            for d in sources["distributors"] if d.get("search_site")]


# --- 曲のページ（1 ページずつ読む。巡回しない） ---

_last_fetch: dict[str, float] = {}


def polite_get(url: str, timeout: int = 30) -> bytes:
    import time
    h = bgm.host_of(url)
    wait = SITE_GAP_SEC - (time.monotonic() - _last_fetch.get(h, -1e9))
    if wait > 0:
        time.sleep(wait)
    req = urllib.request.Request(url, headers={"User-Agent": SITE_UA, "Accept-Language": "ja"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    finally:
        _last_fetch[h] = time.monotonic()


def _text(raw: str) -> list[str]:
    t = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", "", raw)
    t = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</h\d>|</div>|</dt>|</dd>|</a>|</span>", "\n", t)
    t = html.unescape(re.sub(r"<[^>]+>", "", t))
    return [ln.strip() for ln in t.splitlines() if ln.strip()]


def parse_track_page(raw: str, url: str, d: dict) -> dict:
    title_tag = re.search(r"(?is)<title>(.*?)</title>", raw)
    head = html.unescape(title_tag.group(1)).strip() if title_tag else ""
    title = re.split(r"\s*[｜|]\s*|\s+-\s+", head)[0].strip()
    lines = _text(raw)
    info = {"title": title or None, "tags": [], "instruments": None, "about": None, "audio_url": None,
            "video_id": None, "duration": None}
    kind = d.get("page_kind")
    if kind == "amacha":
        for ln in lines:
            m = re.match(r"^\d{4}\.\d{2}\s*\|\s*(.+?)\s*\|\s*(.+?)\s*\|\s*(\d+)分(\d+)秒", ln)
            if m and not info["tags"]:
                info["tags"] = [m.group(1), m.group(2)]
                info["duration"] = int(m.group(3)) * 60 + int(m.group(4))
            if ln.startswith("使用楽器：") and not info["instruments"]:
                info["instruments"] = ln.split("：", 1)[1].strip()
        a = re.search(r'href="(mp3/[^"]+\.mp3)"', raw)
        if a:
            info["audio_url"] = urllib.parse.urljoin(url, a.group(1))
    elif kind == "maou":
        v = re.search(r"youtube(?:-nocookie)?\.com/embed/([A-Za-z0-9_-]{11})", raw)
        info["video_id"] = v.group(1) if v else None
        if "ABOUT" in lines:
            i = lines.index("ABOUT")
            info["about"] = lines[i + 1] if i + 1 < len(lines) else None
        hits = [i for i, ln in enumerate(lines) if ln == title]
        if len(hits) >= 2:
            tags = []
            for ln in lines[hits[1] + 1:hits[1] + 12]:
                if re.match(r"^\d+:\d\d$", ln) or ln.startswith("作曲"):
                    if re.match(r"^(\d+):(\d\d)$", ln):
                        mm, ss = ln.split(":")
                        info["duration"] = int(mm) * 60 + int(ss)
                    break
                tags.append(ln)
            info["tags"] = tags
    return info


def check_page(url: str, sources: dict, fetch=polite_get) -> tuple[dict | None, str]:
    if not re.match(r"^https?://", url):
        return None, "URL ではない"
    d = distributor_of_url(url, sources)
    if d is None:
        return None, f"フリー BGM と認める配布元のサイトではない（{bgm.host_of(url) or url}。bgm_sources.json に無い）"
    url = canonical_page(url, d)
    if not d.get("page_fetch"):
        return None, f"{d['name']}: {d.get('page_fetch_note') or 'エンジンは曲のページを読まない'}"
    if not is_track_page(url, d):
        return None, f"{d['name']} の曲ごとのページではない（一覧・検索のページは巡回になるので読まない）"
    try:
        raw = fetch(url).decode("utf-8", errors="replace")
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as e:
        return None, f"曲のページを読めなかった（{type(e).__name__}: {str(e)[:80]}）"
    info = parse_track_page(raw, url, d)
    if not info["title"]:
        return None, "曲のページから曲名を読めなかった"
    vid = info.get("video_id")
    return {"source": "site", "title": info["title"], "artist": d.get("artist_name"), "distributor": d["id"],
            "page_url": url, "terms_url": terms_for(url, d),
            "listen_url": f"https://www.youtube.com/watch?v={vid}" if vid else url,
            "tags": info["tags"], "instruments": info.get("instruments"), "about": info.get("about"),
            "duration": info.get("duration"), "audio_url": info.get("audio_url"), "video_id": vid}, ""


# --- 聴き比べ（配布元の試聴音源を一時フォルダに 1 曲ずつ。終わったら消す） ---

def ytdlp_audio(url: str, tmp: Path, name: str) -> Path:
    cmd = titles.ytdlp_command() + ["--no-playlist", "-q", "--no-warnings", "-f", "ba/b", "--no-part",
                                    "-o", str(tmp / f"{name}.%(ext)s"), url]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=300, stdin=subprocess.DEVNULL,
                           env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    except subprocess.TimeoutExpired:
        raise RyousanError("yt-dlp が 300 秒で終わりませんでした")
    if p.returncode != 0:
        raise RyousanError(f"yt-dlp で試聴の音を取れません: {p.stderr.decode('utf-8', 'replace').strip()[-160:]}")
    got = next((f for f in tmp.glob(f"{name}.*") if f.is_file()), None)
    if got is None:
        raise RyousanError("yt-dlp が試聴の音を書き出しませんでした")
    return got


def listen_audio(c: dict, d: dict, tmp: Path, name: str, fetch=polite_get, yt_audio=ytdlp_audio) -> tuple[Path | None, str]:
    """配布元が許す形でだけ試聴音源を取る。(一時ファイル, 取らなかった理由)。"""
    how = (d.get("listen") or {}).get("how", "none")
    if how == "page_audio":
        u = c.get("audio_url")
        if not u:
            return None, "曲のページに試聴音源が無い（サイトの曲のページを渡すと取れる）"
        if not bgm.host_matches(bgm.host_of(u), d["page_hosts"]):
            return None, f"試聴音源が配布元の外にある（{bgm.host_of(u)}）"
        try:
            data = fetch(u, timeout=120)
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as e:
            return None, f"試聴音源を取れなかった（{type(e).__name__}）"
        p = tmp / f"{name}{Path(urllib.parse.urlparse(u).path).suffix or '.mp3'}"
        p.write_bytes(data)
        return p, ""
    if how == "official_video":
        if not c.get("video_id"):
            return None, "配布元の曲のページに試聴の動画が無い（曲のページを渡すと取れる）"
        try:
            return yt_audio(f"https://www.youtube.com/watch?v={c['video_id']}", tmp, name), ""
        except RyousanError as e:
            return None, str(e)
    return None, (d.get("listen") or {}).get("note") or "配布元の規約上、試聴音源を自動では取らない"


def make_clip(src: Path, out: Path, start: float, dur: float = CLIP_SEC) -> Path:
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{max(0.0, start):.2f}", "-t", f"{dur:.2f}", "-i", str(src),
                        "-vn", "-ac", "1", "-ar", "22050", str(out)], capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
    if r.returncode != 0 or not out.is_file():
        raise RyousanError(f"聴き比べ用の切り出しを作れません: {r.stderr.decode('utf-8', 'replace').strip()[-160:]}")
    return out


def batches(items: list, size: int = MAX_AUDIO_PER_CALL - 1) -> list[list]:
    return [items[i:i + size] for i in range(0, len(items), size)]


def gemini_compare(agy: str, ref_clip: Path, clips: list[tuple[str, Path]], tmp: Path, runs: int = RUNS,
                   runner=run_agy, workers: int = 3) -> dict[str, list[dict]]:
    """候補を 4 つずつ参考と一緒に（1 回に 5 個まで）聞かせ、runs 回くり返す。{候補の id: [回ごとの答え]}。"""
    jobs = []
    for r in range(1, runs + 1):
        for b, group in enumerate(batches(clips)):
            folder = tmp / f"gemini_{r}_{b}"
            folder.mkdir()
            shutil.copy(ref_clip, folder / "ref.wav")
            names = {}
            for i, (cid, p) in enumerate(group, 1):
                shutil.copy(p, folder / f"c{i}.wav")
                names[f"c{i}.wav"] = cid
            jobs.append((r, folder, names))

    def one(job):
        r, folder, names = job
        text, why = runner(agy, folder, compare_prompt(list(names)))
        got = parse_compare(text, list(names)) if text else {}
        rows = []
        for n, cid in names.items():
            if n in got:
                rows.append((cid, {"run": r, **got[n]}))
            else:
                rows.append((cid, {"run": r, "error": why or "答えが読めなかった"}))
        return rows

    out: dict[str, list[dict]] = {cid: [] for cid, _ in clips}
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        for rows in ex.map(one, jobs):
            for cid, row in rows:
                out[cid].append(row)
    for v in out.values():
        v.sort(key=lambda x: x["run"])
    return out


def gemini_summary(rows: list[dict]) -> dict:
    ok = [x["score"] for x in rows if "score" in x]
    return {"runs": rows, "mean": round(_mean(ok), 1) if ok else None, "n": len(ok),
            "spread": [min(ok), max(ok)] if ok else None}


# --- 候補の並べ方 ---

def rank(cands: list[dict], gemini_used: bool) -> list[dict]:
    def key(c):
        g = (c.get("gemini") or {}).get("mean")
        num = (c.get("numeric") or {}).get("closeness")
        if gemini_used and g is not None:
            return (0, -g, -(num or 0))
        if num is not None:
            return (1, -num, 0)
        return (2, 0, 0)
    return sorted(cands, key=key)


def pick_top(ranked: list[dict], n: int = TOP_N) -> list[dict]:
    """上位 n 曲。YouTube とサイトの両方に候補があれば、両方が入るようにする。"""
    top = ranked[:n]
    for src in ("youtube", "site"):
        if not any(c["source"] == src for c in top):
            best = next((c for c in ranked if c["source"] == src), None)
            if best is not None and top:
                top = top[:-1] + [best] if len(top) >= n else top + [best]
    return top


def interleave(a: list, b: list) -> list:
    out = []
    for i in range(max(len(a), len(b))):
        out += ([a[i]] if i < len(a) else []) + ([b[i]] if i < len(b) else [])
    return out


# --- 本体 ---

def record_path(key: str) -> Path:
    return bgm.bgm_root() / bgm.RECORDS_DIR / f"{key}.similar.json"


def similar(target: str, pages: list[str] | None = None, queries: list[str] | None = None, use_youtube: bool = True,
            use_gemini: bool = True, runs: int = RUNS, *, ref_fetch=None, searcher=yt_search, info_getter=yt_info,
            page_fetch=polite_get, yt_audio=ytdlp_audio, agy_check=agy_availability, agy_runner=run_agy,
            today: str | None = None) -> dict:
    today = today or dt.date.today().isoformat()
    sources = bgm.load_sources()
    dists = {d["id"]: d for d in sources["distributors"]}
    key = bgm.key_of(target)
    is_url = bgm.is_url(target)
    rec: dict = {"version": 1, "key": key, "date": today, "target": target, "notes": [], "excluded": [],
                 "queries": {}, "candidates": []}
    idp = bgm.record_path(key)
    if idp.is_file():
        idr = load_json(idp, "BGM の特定の記録")
        rec["identified"] = {"song": idr.get("song"), "status": (idr.get("classification") or {}).get("status")}
    ref_fetch = ref_fetch or bgm.ytdlp_fetch
    tmpdir = tempfile.mkdtemp(prefix="aviutl-bgmlike-")
    tmp = Path(tmpdir)
    try:
        if is_url:
            _, audio = ref_fetch(target, tmp)
            if audio is None:
                raise RyousanError("参考の音声を取れませんでした")
        else:
            audio = Path(target)
            if not audio.is_file():
                raise RyousanError(f"参考の動画のファイルがありません: {audio}")
        f = measure(audio)
        rec["features"] = {k: v for k, v in f.items()}
        rec["words"] = words(f)
        rec["limits"] = limits(f, is_url)

        agy, why = (None, "使わない指定（--no-gemini）")
        if use_gemini:
            agy, why = agy_check()
            if agy and not is_url:
                agy, why = None, "手元の mp4 は Gemini に送らない（公開前の動画の見込み）。YouTube の URL なら送る"
        rec["gemini"] = {"used": bool(agy), "reason": why if not agy else None, "model": AGY_MODEL if agy else None,
                         "runs": runs if agy else 0}
        desc: dict = {}
        ref_clip = make_clip(audio, tmp / "ref_clip.wav", 0.0, min(CLIP_SEC, f["duration_sec"]))
        if agy:
            folder = tmp / "describe"
            folder.mkdir()
            shutil.copy(ref_clip, folder / "ref.wav")
            text, err = agy_runner(agy, folder, describe_prompt())
            desc = parse_describe(text)
            if err or not desc:
                rec["notes"].append(f"Gemini の言葉の特徴は取れませんでした（{err or '答えが読めない'}）。数値の特徴だけで探します")
        rec["description"] = desc

        yq = youtube_queries(desc, f, sources, queries or [])
        sq = site_queries(desc, f, sources, queries or [])
        rec["queries"] = {"youtube": [q["label"] for q in yq] if use_youtube else [], "site": sq}

        yt_c, site_c = [], []
        seen = set()
        vids = []
        for p in pages or []:
            if bgm.is_youtube_url(p):
                v = bgm.video_id(p)
                if v:
                    vids.append({"id": v, "channel_id": None, "title": None, "given": True})
                else:
                    rec["excluded"].append({"url": p, "reason": "YouTube の動画の URL ではない"})
        if use_youtube:
            for q in yq:
                try:
                    vids += searcher(q["query"], channel=q["channel"])
                except RyousanError as e:
                    rec["notes"].append(f"{q['label']}の検索が失敗しました（{e}）")
        info_budget = 16
        for v in vids:
            if v["id"] in seen:
                continue
            seen.add(v["id"])
            if v.get("channel_id") and channel_owner(v["channel_id"], sources) is None:
                rec["excluded"].append({"url": f"https://www.youtube.com/watch?v={v['id']}", "title": v.get("title"),
                                        "channel": v.get("channel"),
                                        "reason": f"作曲者の公式チャンネルではない（{v.get('channel') or v['channel_id']}。上げ直し・まとめの見込み）"})
                continue
            if info_budget <= 0:
                continue
            info_budget -= 1
            try:
                info = info_getter(v["id"])
            except RyousanError as e:
                rec["notes"].append(f"動画 {v['id']} の説明欄を読めませんでした（{e}）")
                continue
            c, reason = check_video(info, sources)
            if c is None:
                rec["excluded"].append({"url": f"https://www.youtube.com/watch?v={v['id']}", "title": info.get("title"),
                                        "channel": info.get("channel"), "reason": reason})
            else:
                yt_c.append(c)
        for p in pages or []:
            if bgm.is_youtube_url(p):
                continue
            c, reason = check_page(p, sources, fetch=page_fetch)
            if c is None:
                rec["excluded"].append({"url": p, "reason": reason})
            else:
                site_c.append(c)

        merged: dict[tuple, dict] = {}
        for c in site_c + yt_c:
            k = (c["distributor"], bgm.song_key(c["title"]))
            # 曲のページと公式の動画で題が違うことがあるので、試聴の動画が同じなら同じ曲とみる
            old = merged.get(k) or next((m for m in merged.values()
                                         if c.get("video_id") and m.get("video_id") == c["video_id"]), None)
            if old is not None:
                if c["listen_url"] != old["listen_url"]:
                    old.setdefault("also", []).append(c["listen_url"])
                if c["source"] == "youtube" and not old.get("video_id"):
                    old["video_id"] = c["video_id"]
                continue
            merged[k] = c
        cands = list(merged.values())
        def can_listen(c):
            return (dists[c["distributor"]].get("listen") or {}).get("how", "none") != "none"
        # 試聴を取れる候補を先に（聴き比べの枠を取れない候補で使わない）。それぞれの中はサイトと YouTube を交互に
        site_first = (interleave([c for c in cands if c["source"] == "site" and can_listen(c)],
                                 [c for c in cands if c["source"] == "youtube" and can_listen(c)])
                      + interleave([c for c in cands if c["source"] == "site" and not can_listen(c)],
                                   [c for c in cands if c["source"] == "youtube" and not can_listen(c)]))

        clips = []
        tried = 0
        for i, c in enumerate(site_first):
            d = dists[c["distributor"]]
            c["cid"] = f"k{i + 1}"
            c["terms"] = d["terms"]
            c["checked"] = d["checked"]
            c["distributor_name"] = d["name"]
            c["artist"] = c.get("artist") or d.get("artist_name")
            if can_listen(c) and tried >= MAX_LISTEN:
                c["listen"] = {"done": False, "reason": f"聴き比べは {MAX_LISTEN} 曲まで（多すぎるので後ろは聴いていない）"}
                continue
            tried += can_listen(c)
            src, reason = listen_audio(c, d, tmp, f"cand{i + 1}", fetch=page_fetch, yt_audio=yt_audio)
            if src is None:
                c["listen"] = {"done": False, "reason": reason}
                continue
            try:
                cf = measure(src, dur=150)
            except RyousanError as e:
                c["listen"] = {"done": False, "reason": f"試聴音源を測れなかった（{e}）"}
                continue
            c["features"] = {k: v for k, v in cf.items() if k != "curve_db"}
            c["numeric"] = compare(f, cf)
            c["listen"] = {"done": True, "how": d["listen"]["how"]}
            if agy and d.get("ai_listen"):
                start = min(max(0.0, cf["duration_sec"] * 0.2), max(0.0, cf["duration_sec"] - CLIP_SEC))
                clips.append((c["cid"], make_clip(src, tmp / f"clip{i + 1}.wav", start)))
            elif agy:
                c["gemini_skip"] = d.get("ai_note") or "配布元の規約で AI への読み込みを避ける"
        if agy and clips:
            got = gemini_compare(agy, ref_clip, clips, tmp, runs=runs, runner=agy_runner)
            for c in site_first:
                if c.get("cid") in got:
                    c["gemini"] = gemini_summary(got[c["cid"]])
        ranked = rank(site_first, bool(agy and clips))
        for i, c in enumerate(ranked, 1):
            c["no"] = i
        rec["candidates"] = ranked
        rec["top"] = [c["no"] for c in pick_top(ranked)]
        rec["ranking"] = ("Gemini の聴き比べ（%d 回の平均）。Gemini に聞かせていない候補は後ろに数値の近さで並べる" % runs
                          if agy and clips else
                          "数値の近さだけ（" + ("Gemini に聞かせられる候補が無い" if agy else f"Gemini は使っていない: {why}") + "）")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    rec["temp_removed"] = not Path(tmpdir).exists()
    save_json(record_path(key), rec)
    rec["record"] = str(record_path(key))
    return rec


# --- 出力 ---

def _fmt_features(f: dict, w: dict) -> list[str]:
    out = []
    bpm = f"{f['bpm']:g}（確かさ {f['bpm_confidence']:.2f}）" if f.get("bpm") else "出せない"
    out.append(f"BPM: {bpm}・{w['speed']}")
    out.append(f"音量: {f['loudness_db']:+.1f} dBFS / 明るさ（4 kHz 以上の割合）: {f['brightness_db']:+.1f} dB・{w['tone']} / "
               f"低音（150 Hz 未満の割合）: {f['low_db']:+.1f} dB・{w['bass']}")
    bu = "、".join(f"{b['t']:g} 秒で{b['band']}が +{b['rise_db']:g} dB" for b in f.get("build_up") or []) or "大きな変化は無い"
    out.append(f"盛り上がり: {bu} / 一番大きい 4 秒: {f['peak_sec']:g} 秒から（長さ {f['duration_sec']:g} 秒）")
    out.append(f"声の強さ: {f['voice']:.2f}（{w['voice']}）")
    return out


def print_similar(rec: dict, say=print) -> None:
    ident = rec.get("identified") or {}
    s = ident.get("song")
    head = f"参考: {rec['key']}"
    if s:
        head += f"（曲: {s.get('title')} / {s.get('artist') or '不明'}、分類: {'フリー BGM' if ident.get('status') == 'free' else '曲名だけ'}）"
    say(head)
    say("参考の BGM の特徴（数値。手元で測った）:")
    for ln in _fmt_features(rec["features"], rec["words"]):
        say(f"  {ln}")
    g = rec["gemini"]
    if g["used"] and rec.get("description"):
        dsc = rec["description"]
        say(f"参考の BGM の特徴（Gemini {g['model']} の言葉。粗い目安）:")
        for k, label in DESCRIBE_ITEMS:
            if dsc.get(k):
                say(f"  {label}: {dsc[k]}")
    elif not g["used"]:
        say(f"参考の BGM の特徴（Gemini の言葉）: 使っていません（{g['reason']}）。数値だけで探して並べます")
    say("特徴の取り方の限界:")
    for ln in rec["limits"]:
        say(f"  - {ln}")
    for n in rec["notes"]:
        say(f"注意: {n}")
    q = rec["queries"]
    if q.get("youtube"):
        say("YouTube の検索（エンジンが流した）: " + " / ".join(q["youtube"]))
    say("サイトの検索語（Claude が検索エンジンで探し、曲のページを --page で渡す）: " + " / ".join(f"「{x}」" for x in q["site"]))
    if rec["excluded"]:
        say(f"外した候補 {len(rec['excluded'])} 件:")
        for x in rec["excluded"]:
            t = f"{x.get('title')}（{x.get('channel')}）" if x.get("title") else ""
            say(f"  - {x['url']} {t}: {x['reason']}")
    cands = rec["candidates"]
    if not cands:
        say("候補: 見つかりませんでした（公式チャンネルの動画にも、渡したページにも、配布元にたどれる曲が無い）。"
            "検索語を変えて Claude がもう一度探し、曲のページを --page で渡して流し直す")
        return
    say(f"順位の決め方: {rec['ranking']}")
    top = set(rec["top"])
    say(f"候補（{len(top)} 曲。全 {len(cands)} 曲のうち）:")
    for c in cands:
        if c["no"] not in top:
            continue
        _print_cand(c, say)
    rest = [c for c in cands if c["no"] not in top]
    if rest:
        say("ほかの候補: " + " / ".join(f"{c['no']}. {c['title']}（{c['distributor_name']}）" for c in rest))
    say(f"一時ファイル（参考の音声・試聴音源・切り出し）: {'消しました' if rec.get('temp_removed') else '消せませんでした'}")
    say(f"次: 利用者に試聴してもらい、選んだ曲を配布ページから落としてもらって "
        f"python -m src.bgm register {rec['key']} <落としたファイル> --candidate <番号>")


def _print_cand(c: dict, say) -> None:
    src = "YouTube（作曲者の公式チャンネル）" if c["source"] == "youtube" else "サイト（検索で見つけた曲のページ）"
    say(f"  {c['no']}. {c['title']} / {c.get('artist') or '不明'}（{c['distributor_name']}。見つけた所: {src}）")
    say(f"     試聴: {c['listen_url']}" + (f"（ほかに {', '.join(c['also'])}）" if c.get("also") else ""))
    say(f"     配布ページ: {c['page_url']}")
    say(f"     規約: {c.get('terms_url') or '配布元のページで確かめる'}（{c['checked']} に確かめた）")
    for k, label in bgm.TERM_LABELS:
        if k in c["terms"]:
            say(f"       {label}: {c['terms'][k]}")
    if c.get("tags") or c.get("instruments") or c.get("about"):
        say("     配布元の説明: " + " / ".join(x for x in [", ".join(c.get("tags") or []), c.get("instruments") or "",
                                                       c.get("about") or ""] if x))
    gm = c.get("gemini")
    if gm:
        sp = gm["spread"]
        say(f"     Gemini の似ている度合い: 平均 {gm['mean']:g} / 10（{gm['n']} 回の答え。幅 {sp[0]:g}〜{sp[1]:g}）"
            if gm["mean"] is not None else "     Gemini の似ている度合い: 答えが取れなかった")
        for r in gm["runs"]:
            if "score" in r:
                say(f"       {r['run']} 回目: {r['score']:g} — 似: {r['like']} / 違: {r['unlike']}")
            else:
                say(f"       {r['run']} 回目: 失敗（{r['error']}）")
    elif c.get("gemini_skip"):
        say(f"     Gemini: 聞かせていない（{c['gemini_skip']}）")
    num = c.get("numeric")
    if num:
        parts = []
        if "bpm" in num:
            parts.append(f"BPM 参考 {num['bpm']['ref']:g}・候補 {num['bpm']['cand']:g}")
        parts.append(f"明るさ {num['brightness']['ref']:+.1f}→{num['brightness']['cand']:+.1f} dB")
        parts.append(f"低音 {num['low']['ref']:+.1f}→{num['low']['cand']:+.1f} dB")
        parts.append(f"音量 {num['loudness']['ref']:+.1f}→{num['loudness']['cand']:+.1f} dBFS")
        say(f"     数値の比較: {' / '.join(parts)}（近さ {num['closeness']:.2f}）")
        diffs = compare_words(num)
        if gm and gm.get("runs"):
            unl = [r["unlike"] for r in gm["runs"] if r.get("unlike")]
            if unl:
                diffs.append(f"Gemini: {unl[0]}")
        say(f"     参考との違い: {'。'.join(diffs)}")
    else:
        say(f"     聴き比べ: していない（{c['listen']['reason']}）。数値の比較も無し。試聴は人が上の URL で")
        say("     参考との違い: 聴き比べていないので出せない（上の配布元の説明と試聴で人が確かめる）")
