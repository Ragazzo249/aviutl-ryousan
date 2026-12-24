"""量産の元になる参考ショートを探して候補を出す（reference スキル。YMM4 版の決定 P143〜P152 を写した。決定 P27・P31）。

使い方:
  python -m src.reference find [--want 5] [--max-judge 12] [--fresh]   # 探して、判定待ちの本のコマ画像を作る
  python -m src.reference pick <回の名前>                               # Claude の判定を読んで、推しを出す
  python -m src.reference verdict <ID か URL> 良い|ダメ ["<理由>"]
  python -m src.reference stats

流れ:
  1. 種を拾う: YouTube の検索（種類: 動画・4 分未満）とハッシュタグの Shorts 一覧
  2. 伸び: 種のチャンネルの最近の Shorts の再生の中央値と比べて伸びた本を残す
  3. 詳細: 日本語で取った原題・長さ（15〜60 秒）・新しさ（2 年以内）で絞る
  4. 伸びの順に落として、12 コマの一覧画像とカットの数を作る（ここまで find）
  5. Claude が画像を見て、編集の質と題材頼みかを判定し、runs/<回の名前>/judgements.json に書く（基準は reference_judge.md。
     再生数や伸びに引きずられないよう、find の出力には数字を出さない）
  6. 「使える」の本を 1 チャンネル 1 本で最大 5 本出し、見せた ID を記録する（pick）

一覧は既定の言語で取る（lang=ja だと再生数が「1.2万 回視聴」になり yt-dlp が数値にできない）。
詳細だけ ja で取る（既定だと日本語の原題が英語の自動翻訳で返る）。
置き場所は作業フォルダの references/（キャッシュ・観察用の mp4・判定の記録・見せた ID・利用者の判定）。
終了コード: 0 = 済み（find は判定待ちを出した・pick は推しを 3 本以上出した）、2 = 出したが注意あり、
3 = 候補が 0 本（検索が 0 件など）、1 = エラー（pick は判定の書き間違いも。何も記録しない）。
"""
from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import hashlib
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
import urllib.parse
from dataclasses import dataclass, fields
from pathlib import Path

from . import config, domain, titles
from .errors import RyousanError
from .console import utf8_console

HERE = Path(__file__).resolve().parent
SEARCH_FILE = HERE / "reference_search.json"
CRITERIA_FILE = HERE / "reference_judge.md"
REF_DIR = "references"
JUDGE_BY = "claude"
JUDGE_FILE = "judgements.json"
PENDING_FILE = "pending.json"

# YouTube の検索の絞り込み「種類: 動画」+「長さ: 4 分未満」。ショートはここに混ざって返る
SEARCH_SP = "EgQQARgB"
ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
URL_ID_RE = re.compile(r"(?:shorts/|watch\?v=|youtu\.be/|embed/)([A-Za-z0-9_-]{11})")
KANA_RE = re.compile(r"[぀-ヿ]")
# 合成音声は概要欄のクレジット（VOICEVOX 等は表記が規約上の条件）で拾える
SYNTH_RE = re.compile(r"VOICEVOX|ずんだもん|四国めたん|春日部つむぎ|ゆっくり|AquesTalk|COEIROINK|CeVIO|SofTalk|棒読み|"
                      r"VOICEPEAK|A\.I\.VOICE", re.I)
GENRE_RE = re.compile(r"サーバー|鯖|小ネタ|豆知識|裏技|選|ランキング|知らない|紹介|おすすめ|理由")
LANG_JA = ["--extractor-args", "youtube:lang=ja"]
# 一覧はすぐ入れ替わるので短く、チャンネルの基準と詳細は数日もつ
CACHE_HOURS = {"s": 12, "h": 12, "c": 72, "v": 72}
BOT_HINTS = ("bot ではない", "not a bot", "Sign in to confirm")
BLOCKED = ("YouTube に bot の確認を求められたので、ここで取得を止めました（短い間に動画のページを多く開くと出る。"
           "数十分〜数時間で解ける）。時間をおいてからもう一度流してください")
NO_BASE = ("どのチャンネルでも、最近の Shorts の再生数が取れませんでした（普段より伸びたかを比べられない）。YouTube の画面が"
           "変わって yt-dlp が読めなくなった可能性があります。「setup して」で yt-dlp を最新に上げ、直らなければプラグインの更新を待ってください")

EDIT_KEYS = ["cut", "caption", "visual", "motion", "structure", "overall"]
TOPIC = {"はい", "いいえ", "不明"}
USABLE_MIN = 7  # 編集の総合がこれ以上で、題材頼みでなければ「使える」
VERDICTS = {"良い": "良い", "ダメ": "ダメ", "good": "良い", "bad": "ダメ", "だめ": "ダメ", "よい": "良い"}
OLD_KIND = "以前の判定"
KINDS = {"推し": "推し（Claude がコマ画像を見て「使える」）",
         "補い": "補い（推しが足りないので、点の高い順で足した）",
         OLD_KIND: "以前の判定（Gemini の判定・伸びの順）"}


@dataclass
class Opts:
    per_query: int = 40
    per_hashtag: int = 60
    max_channels: int = 200
    per_channel: int = 60
    min_shorts: int = 8
    min_sec: int = 15
    max_sec: int = 60
    min_views: int = 10000
    min_ratio: float = 2.0
    max_age_days: int = 730
    per_channel_cap: int = 2
    detail: int = 40
    want: int = 5
    min_show: int = 3
    max_judge: int = 12
    list_workers: int = 2
    sleep: float = 1.0
    fresh: bool = False
    # 足切りの語・判定の基準の分野名・検索語（pack.json の domain。決定 P254）。無ければマイクラの分野
    dom: domain.Domain = domain.DEFAULT


def log(msg: str) -> None:
    print(msg, flush=True)


def to_count(v) -> int | None:
    """再生数・登録者数を数にする。yt-dlp の数のほか、「1.2万 回視聴」「12,345 views」「3.4M」の形も読む。"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v) if v >= 0 else None
    s = str(v).strip().replace(",", "").replace("，", "")
    s = re.sub(r"\s*(回視聴|回再生|回|views?|人|subscribers?)\s*$", "", s, flags=re.I).strip()
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([千万億KMB]?)", s, flags=re.I)
    if not m:
        return None
    mul = {"": 1, "千": 1e3, "万": 1e4, "億": 1e8, "K": 1e3, "M": 1e6, "B": 1e9}[m.group(2).upper()]
    return int(round(float(m.group(1)) * mul))


def video_id(s: str) -> str | None:
    s = (s or "").strip()
    if ID_RE.match(s):
        return s
    m = URL_ID_RE.search(s)
    return m.group(1) if m else None


def short_url(vid: str) -> str:
    return f"https://www.youtube.com/shorts/{vid}"


# --- 置き場所と記録 ---

def root() -> Path:
    return config.workspace_dir() / REF_DIR


def _read_jsonl(p: Path) -> list[dict]:
    if not p.is_file():
        return []
    out = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        try:
            x = json.loads(ln)
        except ValueError:
            continue
        if isinstance(x, dict):
            out.append(x)
    return out


def _append_jsonl(p: Path, rows: list[dict]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _write_json(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def search_terms(base: Path, dom: domain.Domain = domain.DEFAULT) -> dict:
    """検索語: 作業フォルダの references/search.json → 分野の domain.search → 既定（reference_search.json。マイクラ）。
    分野を書いたパックで、どちらにも検索語が無ければ止める（マイクラの語で探さない）。"""
    d = json.loads(SEARCH_FILE.read_text(encoding="utf-8"))
    out = {"queries": list(d["queries"]), "hashtags": list(d["hashtags"]), "exclude": set(d["exclude"])}
    if dom.defined:
        out["queries"], out["hashtags"] = list(dom.queries or ()), list(dom.hashtags or ())
    own = base / "search.json"
    if own.is_file():
        try:
            o = json.loads(own.read_text(encoding="utf-8-sig"))
        except ValueError as e:
            raise RyousanError(f"{own} の JSON が壊れています（{e}）")
        for k in ("queries", "hashtags"):
            if isinstance(o.get(k), list) and o[k]:
                out[k] = [str(x) for x in o[k]]
        out["exclude"] |= {video_id(str(x)) for x in o.get("exclude") or [] if video_id(str(x))}
    if not out["queries"]:
        raise RyousanError(f"分野（{dom.name}、素材パック {dom.pack}）の検索語がありません。pack.json の domain.search.queries か、"
                             f"{own} の queries に検索語を書いてください")
    return out


def seen_ids(base: Path) -> set[str]:
    return {r["id"] for r in _read_jsonl(base / "shown.jsonl") + _read_jsonl(base / "verdicts.jsonl") if r.get("id")}


def load_judged(base: Path, sha: str) -> dict:
    p = base / "judge.json"
    if not p.is_file():
        return {}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return {}
    return ((d.get("prompts") or {}).get(sha) or {}).get("videos") or {}


def save_judged(base: Path, sha: str, videos: dict) -> None:
    p = base / "judge.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    except ValueError:
        d = {}
    d.setdefault("version", 1)
    d.setdefault("prompts", {})[sha] = {"by": JUDGE_BY, "prompt": CRITERIA_FILE.name, "videos": videos}
    _write_json(p, d)


# --- yt-dlp ---

def _ytdlp_run(args: list[str], timeout: int) -> tuple[int, bytes, str]:
    try:
        p = subprocess.run(titles.ytdlp_command() + args, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL,
                           env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    except subprocess.TimeoutExpired:
        return -1, b"", f"{timeout} 秒で終わらない"
    return p.returncode, p.stdout, p.stderr.decode("utf-8", "replace")


def no_views(res: dict) -> bool:
    """一覧があるのに、再生数が 1 本も付いていない（YouTube が数字の置き場所を変えると起きる。決定 P32）。"""
    es = [e for e in res.get("entries") or [] if e]
    return bool(es) and all(e.get("view_count") is None for e in es)


class YT:
    """yt-dlp の JSON を作業フォルダにキャッシュして返す。失敗は {"_error": 理由} で返し、キャッシュしない。

    YouTube に bot の確認を求められたら、それ以降は問い合わせずに止める（叩き続けると制限が長引く）。
    """

    def __init__(self, cache: Path, fresh: bool = False, sleep: float = 1.0, runner=_ytdlp_run):
        self.cache = cache
        self.fresh = fresh
        self.sleep = sleep
        self.runner = runner
        self.blocked = False

    def _call(self, args: list[str], timeout: int) -> tuple[int, bytes, str]:
        if self.blocked:
            return -1, b"", BLOCKED
        rc, out, err = self.runner(args, timeout)
        if self.sleep:
            time.sleep(self.sleep)
        if rc != 0 and any(h in err for h in BOT_HINTS):
            self.blocked = True
            return rc, out, BLOCKED
        return rc, out, err

    def _json(self, kind: str, key: str, args: list[str]) -> dict:
        f = self.cache / f"{kind}-{hashlib.sha1(key.encode('utf-8')).hexdigest()[:16]}.json"
        if not self.fresh and f.is_file() and time.time() - f.stat().st_mtime < CACHE_HOURS[kind] * 3600:
            try:
                res = json.loads(f.read_text(encoding="utf-8"))
                if not no_views(res):
                    return res
            except ValueError:
                pass
        rc, out, err = self._call(["--encoding", "utf-8", "--no-warnings"] + args, 180)
        if rc != 0:
            if err == BLOCKED:
                return {"_error": BLOCKED}
            last = (err.strip().splitlines() or [f"終了コード {rc}"])[-1]
            return {"_error": f"{titles._explain(err)}。yt-dlp: {last[-200:]}"}
        try:
            res = json.loads(out.decode("utf-8", "replace"))
        except ValueError:
            return {"_error": "yt-dlp の出力が読めない（yt-dlp が古い可能性。「setup して」で最新に上がる）"}
        if no_views(res):
            return res  # 再生数の欠けた一覧は、直ったあとも使い回さないようキャッシュしない
        self.cache.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
        return res

    def search(self, q: str, n: int) -> dict:
        url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(q) + "&sp=" + SEARCH_SP
        return self._json("s", f"{q}|{n}", ["--flat-playlist", "-J", "--playlist-end", str(n), url])

    def hashtag_shorts(self, tag: str, n: int) -> dict:
        url = "https://www.youtube.com/hashtag/" + urllib.parse.quote(tag) + "/shorts"
        return self._json("h", f"{tag}|{n}", ["--flat-playlist", "-J", "--playlist-end", str(n), url])

    def channel_shorts(self, cid: str, n: int) -> dict:
        return self._json("c", f"{cid}|{n}", ["--flat-playlist", "-J", "--playlist-end", str(n),
                                               f"https://www.youtube.com/channel/{cid}/shorts"])

    def video(self, vid: str) -> dict:
        return self._json("v", vid, LANG_JA + ["-J", "--skip-download", f"https://www.youtube.com/watch?v={vid}"])

    def download(self, vid: str, out_dir: Path) -> Path | None:
        mp4 = out_dir / f"{vid}.mp4"
        if mp4.is_file():
            return mp4
        out_dir.mkdir(parents=True, exist_ok=True)
        fmt = "bv*[height<=1280][ext=mp4]+ba[ext=m4a]/b[ext=mp4]/b" if shutil.which("ffmpeg") else "b[ext=mp4]/b"
        rc, _, _ = self._call(["--no-warnings", "-f", fmt, "--merge-output-format", "mp4", "-o",
                               str(out_dir / "%(id)s.%(ext)s"), f"https://www.youtube.com/watch?v={vid}"], 600)
        return mp4 if rc == 0 and mp4.is_file() else None


def _entries(r: dict) -> list[dict]:
    return [] if "_error" in r else [e for e in (r.get("entries") or []) if isinstance(e, dict) and e.get("id")]


def _pmap(fn, items: list, workers: int) -> list:
    if workers <= 1 or len(items) <= 1:
        return [fn(x) for x in items]
    with concurrent.futures.ThreadPoolExecutor(workers) as ex:
        return list(ex.map(fn, items))


# --- 絞り込み（純粋な関数） ---

def early_reason(e: dict, exclude: set[str], seen: set[str], o: Opts, need_duration: bool,
                 check_lang: bool = False) -> str | None:
    # 一覧のタイトルは自動翻訳のことがあるので、言語は詳細（日本語で取った原題）でだけ見る
    title = e.get("title") or ""
    d = e.get("duration")
    if e["id"] in exclude:
        return "既存の参考"
    if e["id"] in seen:
        return "見せた本"
    if check_lang and not KANA_RE.search(title):
        return "日本語でない"
    if title and o.dom.words_re and not o.dom.words_re.search(title + (e.get("description") or "")):
        return "マイクラ以外" if not o.dom.defined else "分野の外"
    if d is not None and not (o.min_sec <= d <= o.max_sec):
        return f"長さ {d} 秒"
    if d is None and need_duration:
        return "長さ不明"
    return None


def channel_stat(r: dict, name: str | None) -> tuple[dict, list[dict]]:
    es = [x for x in _entries(r) if to_count(x.get("view_count")) is not None]
    views = [to_count(x["view_count"]) for x in es]
    return ({"channel": name, "subs": to_count(r.get("channel_follower_count")) if "_error" not in r else None,
             "n_shorts": len(views), "median": statistics.median(views) if views else None}, es)


def growth(views: int, stat: dict | None, min_shorts: int) -> tuple[float | None, float | None]:
    s = stat or {}
    med, subs = s.get("median"), s.get("subs")
    rm = views / med if med and s.get("n_shorts", 0) >= min_shorts else None
    rs = views / subs if subs else None
    return rm, rs


def growth_reason(views: int, rm: float | None, rs: float | None, o: Opts) -> str | None:
    if views < o.min_views:
        return f"再生 {views}"
    if rm is not None and rm < o.min_ratio:
        return f"中央値比 {rm:.1f}"
    if rm is None and (rs is None or rs < 1.0):
        return "基準なし・登録者比 < 1"
    return None


def detail_reason(m: dict, exclude: set[str], seen: set[str], o: Opts, today: dt.date) -> str | None:
    why = early_reason({"id": m["id"], "title": m.get("title"), "description": m.get("description"),
                        "duration": m.get("duration") or 0}, exclude, seen, o, need_duration=True, check_lang=True)
    if why:
        return why
    if m.get("upload_date"):
        age = (today - dt.datetime.strptime(m["upload_date"], "%Y%m%d").date()).days
        if age > o.max_age_days:
            return f"古い（{age} 日前）"
    if m.get("live_status") not in (None, "not_live"):
        return "ライブ"
    if m.get("availability") not in (None, "public", "unlisted"):
        return f"公開でない（{m.get('availability')}）"
    return None


def make_record(m: dict, cid: str | None, stat: dict, src: str | None) -> dict:
    views = to_count(m.get("view_count")) or 0
    subs = to_count(m.get("channel_follower_count")) or stat.get("subs")
    text = (m.get("title") or "") + "\n" + (m.get("description") or "") + " ".join(m.get("tags") or [])
    rec = {"id": m["id"], "url": short_url(m["id"]), "title": m.get("title"), "channel": m.get("channel"),
           "channel_id": cid or m.get("channel_id"), "channel_url": m.get("channel_url"), "subs": subs,
           "views": views, "duration": m.get("duration"), "upload_date": m.get("upload_date"),
           "channel_median_views": stat.get("median"), "channel_n_shorts": stat.get("n_shorts"),
           "ratio_median": round(views / stat["median"], 2) if stat.get("median") else None,
           "ratio_subs": round(views / subs, 2) if subs else None,
           "synth_voice_hint": sorted({x.group(0) for x in SYNTH_RE.finditer(text)}),
           "genre_hint": sorted({x.group(0) for x in GENRE_RE.finditer(m.get("title") or "")}), "found_by": src}
    # 小さいチャンネルで登録者の数十倍の再生。広告で回したか偶発のバズかは見分けられないので落とさず印だけ
    rec["small_channel_spike"] = bool(subs and subs < 3000 and (rec["ratio_subs"] or 0) >= 50)
    g = math.log10(max(rec["ratio_median"] or rec["ratio_subs"] or 1, 1))
    rec["auto_score"] = round(g + (0.3 if rec["synth_voice_hint"] else 0) + (0.2 if rec["genre_hint"] else 0), 3)
    return rec


# --- 動画の検査とコンタクトシート ---

def probe(mp4: Path) -> dict:
    if not shutil.which("ffprobe"):
        return {"duration": None, "width": None, "height": None, "has_audio": None}
    p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height",
                        "-of", "json", str(mp4)], capture_output=True, stdin=subprocess.DEVNULL)
    try:
        d = json.loads(p.stdout.decode("utf-8") or "{}")
    except ValueError:
        d = {}
    st = d.get("streams", [])
    v = next((s for s in st if s.get("codec_type") == "video"), {})
    return {"duration": float(d.get("format", {}).get("duration", 0) or 0), "width": v.get("width"),
            "height": v.get("height"), "has_audio": any(s.get("codec_type") == "audio" for s in st)}


def contact_sheet(mp4: Path, dur: float, out_dir: Path, n: int = 12, cols: int = 6) -> Path | None:
    if not shutil.which("ffmpeg") or not dur:
        return None
    fd = out_dir / "frames"
    fd.mkdir(parents=True, exist_ok=True)
    paths = []
    for i in range(n):
        t = dur * (i + 0.5) / n
        f = fd / f"f{i:02d}_{t:05.1f}s.jpg"
        if not f.exists():
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", str(mp4), "-frames:v", "1",
                            "-vf", "scale=360:-2", str(f)], capture_output=True, stdin=subprocess.DEVNULL)
        if f.exists():
            paths.append(f)
    sheet = out_dir / "sheet.jpg"
    if len(paths) > 1:
        args = ["ffmpeg", "-v", "error", "-y"]
        for f in paths:
            args += ["-i", str(f)]
        layout = "|".join(f"{'+'.join(['w0'] * (i % cols)) or '0'}_{'+'.join(['h0'] * (i // cols)) or '0'}"
                          for i in range(len(paths)))
        args += ["-filter_complex", f"xstack=inputs={len(paths)}:layout={layout}:fill=black", "-frames:v", "1", str(sheet)]
        subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL)
    elif paths:
        shutil.copy(paths[0], sheet)
    return sheet if sheet.is_file() else None


def count_cuts(mp4: Path) -> int | None:
    """画面が大きく切り替わった回数。12 コマの画像だけではテンポが分からないので、判定の材料に添える。"""
    if not shutil.which("ffmpeg"):
        return None
    try:
        p = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(mp4), "-an", "-vf",
                            "scale=180:-2,select='gt(scene,0.3)',showinfo", "-f", "null", "-"],
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stderr.count(b"pts_time:") if p.returncode == 0 else None


# --- 判定 ---

def load_criteria(genre: str = domain.DEFAULT.name) -> tuple[str, str]:
    """判定の基準と、その sha256（判定の記録の鍵。基準を変えたら判定し直す）。"""
    text = CRITERIA_FILE.read_text(encoding="utf-8").replace("\r\n", "\n").replace("{genre}", genre)
    return text, hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_judge(d) -> tuple[dict | None, str]:
    """1 本分の判定を検査する。(判定, 直すこと)。「使える」はここで決める。"""
    if not isinstance(d, dict):
        return None, "判定が { } の形ではない"
    ed, tp = d.get("edit"), d.get("topic")
    if not isinstance(ed, dict) or not isinstance(tp, dict):
        return None, "edit か topic が無い"

    def ok(v, lo):
        return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= 10
    bad = [f"edit.{k}" for k in EDIT_KEYS if not ok(ed.get(k), 1 if k == "overall" else 0)]
    bad += [] if ok(tp.get("share"), 0) else ["topic.share"]
    bad += [] if tp.get("reliant") in TOPIC else ["topic.reliant"]
    bad += [] if ok(d.get("score"), 1) else ["score"]
    bad += [k for k in ("edit_evidence", "topic_evidence", "reason") if not str(d.get(k) or "").strip()]
    if bad:
        return None, "無い・値が決まりの外: " + ", ".join(bad)
    return {"edit": {k: ed[k] for k in EDIT_KEYS}, "edit_evidence": str(d["edit_evidence"]).strip(),
            "topic": {"share": tp["share"], "reliant": tp["reliant"]}, "topic_evidence": str(d["topic_evidence"]).strip(),
            "score": d["score"], "reason": str(d["reason"]).strip(),
            "usable": ed["overall"] >= USABLE_MIN and tp["reliant"] != "はい"}, ""


def rank_key(j: dict) -> list[int]:
    """見せる順: 参考としての価値 → 編集の寄与 → 編集の総合（大きいほど先）。"""
    return [-j["score"], -j["topic"]["share"], -j["edit"]["overall"]]


# --- 探索の本体 ---

@dataclass
class Deps:
    """外とのやりとり（テストで差し替える）。"""
    yt: YT
    today: dt.date | None = None
    sheet: object = contact_sheet
    probe: object = probe
    cuts: object = count_cuts


def collect(o: Opts, yt: YT, terms: dict, seen: set[str], today: dt.date,
            judged: set[str] = frozenset()) -> tuple[list[dict], dict, list[dict]]:
    """検索 → 伸び → 詳細。（伸びの順の候補, 漏斗, 落とした本）。判定済みの本は詳細の枠に数えない。"""
    funnel, dropped = {}, []
    exclude = terms["exclude"]
    pool = {}
    for q in terms["queries"]:
        r = yt.search(q, o.per_query)
        es = _entries(r)
        log(f"検索「{q}」: {len(es)} 件" + (f"（失敗: {r['_error']}）" if "_error" in r else ""))
        for e in es:
            e["_src"] = "検索: " + q
            pool.setdefault(e["id"], e)
    funnel["検索で拾った"] = len(pool)

    # ハッシュタグの Shorts はチャンネルと長さが付かないので、再生の多い本だけ詳しく取る
    tag_new, tag_ids = [], set()
    for tag in terms["hashtags"]:
        r = yt.hashtag_shorts(tag, o.per_hashtag)
        es = _entries(r)
        log(f"ハッシュタグ #{tag}: {len(es)} 件" + (f"（失敗: {r['_error']}）" if "_error" in r else ""))
        for e in es:
            vid = e["id"]
            if vid in pool or vid in tag_ids or vid in exclude or vid in seen \
                    or (to_count(e.get("view_count")) or 0) < o.min_views:
                continue
            tag_ids.add(vid)
            tag_new.append((vid, tag))
    # 動画のページを開く取得は直列で 1 秒ずつあける（並列にすると YouTube に bot の確認を求められた）
    for vid, tag in tag_new:
        if getattr(yt, "blocked", False):
            break
        m = yt.video(vid)
        if "_error" in m:
            dropped.append({"id": vid, "stage": "ハッシュタグ", "why": m["_error"]})
            continue
        pool[vid] = {k: m.get(k) for k in ["id", "title", "duration", "view_count", "channel", "channel_id", "description"]}
        pool[vid]["_src"] = "ハッシュタグ: #" + tag
    funnel["種の母数"] = len(pool)
    if not pool:
        return [], funnel, dropped

    seeds = {}
    for vid, e in pool.items():
        why = early_reason(e, exclude, seen, o, need_duration=True)
        if why:
            dropped.append({"id": vid, "stage": "種", "why": why})
        else:
            seeds[vid] = e
    funnel["種（長さ・題材・除外）"] = len(seeds)

    # 枠が足りないときは、題が日本語の種（日本のチャンネルの見込みが高い）、次に再生の多い種のチャンネルを先にする
    chans = {}
    for e in sorted(seeds.values(), key=lambda e: (not KANA_RE.search(e.get("title") or ""),
                                                   -(to_count(e.get("view_count")) or 0))):
        if e.get("channel_id"):
            chans.setdefault(e["channel_id"], e.get("channel"))
    chans = list(chans.items())[:o.max_channels]
    stats, expanded = {}, {}
    for (cid, name), r in zip(chans, _pmap(lambda c: yt.channel_shorts(c[0], o.per_channel), chans, o.list_workers)):
        stats[cid], es = channel_stat(r, name)
        for x in es:
            x["channel_id"], x["channel"], x["_src"] = cid, name, "チャンネルの一覧"
            expanded.setdefault(x["id"], x)
    n_base = sum(1 for s in stats.values() if s["median"])
    log(f"チャンネル {len(chans)} 個の Shorts 一覧を取得（基準の取れたもの {n_base}）")
    funnel["再生の基準が取れたチャンネル"] = f"{n_base}/{len(chans)}"
    for vid, e in seeds.items():
        expanded.setdefault(vid, e)
        if e.get("_src", "").startswith(("検索", "ハッシュタグ")):
            expanded[vid]["_src"] = e["_src"]

    scored = []
    for vid, e in expanded.items():
        why = early_reason(e, exclude, seen, o, need_duration=False)
        if not why:
            v = to_count(e.get("view_count")) or 0
            rm, rs = growth(v, stats.get(e.get("channel_id")), o.min_shorts)
            why = growth_reason(v, rm, rs, o)
            e["_ratio"] = rm or rs or 0
        if why:
            dropped.append({"id": vid, "stage": "伸び", "why": why})
            continue
        scored.append(e)
    scored.sort(key=lambda e: -e["_ratio"])
    funnel["拾った総数（種＋チャンネル内）"] = len(expanded)
    funnel["伸びで残った"] = len(scored)

    # 言語はここで初めて確かめるので、外れが続いても問い合わせが膨らまないよう、試す数にも上限を置く
    detailed, per_chan, tried = [], {}, 0
    for e in scored:
        if len(detailed) >= o.detail or tried >= o.detail * 3 or getattr(yt, "blocked", False):
            break
        cid = e.get("channel_id")
        if e["id"] in judged:
            dropped.append({"id": e["id"], "stage": "詳細", "why": "判定済み"})
            continue
        if per_chan.get(cid, 0) >= o.per_channel_cap:
            continue
        m = yt.video(e["id"])
        tried += 1
        if "_error" in m:
            dropped.append({"id": e["id"], "stage": "詳細", "why": m["_error"]})
            continue
        m.setdefault("id", e["id"])
        why = detail_reason(m, exclude, seen, o, today)
        if why:
            dropped.append({"id": e["id"], "stage": "詳細", "why": why})
            continue
        detailed.append(make_record(m, cid, stats.get(cid, {}), e.get("_src")))
        per_chan[cid] = per_chan.get(cid, 0) + 1
    detailed.sort(key=lambda r: -r["auto_score"])
    funnel["詳細で残った"] = len(detailed)
    return detailed, funnel, dropped


def _fetch(rec: dict, base: Path, deps: Deps) -> tuple[Path | None, str]:
    d = base / "videos" / rec["id"]
    mp4 = deps.yt.download(rec["id"], d)
    if not mp4:
        return None, BLOCKED if getattr(deps.yt, "blocked", False) else "取得できない（削除・非公開・地域制限・通信）"
    pr = deps.probe(mp4)
    if pr["duration"] is not None and pr["duration"] <= 0:
        return None, "再生できない"
    if pr["has_audio"] is False:
        return None, "音声が無い"
    rec["probe"] = pr
    return mp4, ""


def _pick(pool: list[dict], want: int) -> list[dict]:
    out, chans = [], set()
    for r in pool:
        if len(out) >= want:
            break
        cid = r.get("channel_id") or r["id"]
        if cid in chans:
            continue
        chans.add(cid)
        out.append(r)
    return out


def _prepare(rec: dict, base: Path, deps: Deps) -> tuple[dict | None, str]:
    """mp4 を落として、判定に使うコマ画像とカットの数を付ける。"""
    mp4, why = _fetch(rec, base, deps)
    if not mp4:
        return None, why
    d = base / "videos" / rec["id"]
    sheet = deps.sheet(mp4, rec["probe"].get("duration") or rec.get("duration") or 0, d)
    if not sheet:
        return None, "コマ画像を作れない"
    return _plain(rec) | {"sheet": str(sheet), "cuts": deps.cuts(mp4)}, ""


def find(o: Opts, deps: Deps, base: Path) -> tuple[int, dict]:
    """探して、判定待ちの本を用意する。見せた記録はまだ付けない（pick で付ける）。"""
    today = deps.today or dt.date.today()
    terms = search_terms(base, o.dom)
    exclude, seen = terms["exclude"], seen_ids(base)
    judged = load_judged(base, load_criteria(o.dom.name)[1])
    notes: list[str] = []
    detailed, funnel, dropped = collect(o, deps.yt, terms, seen, today, set(judged))

    def blocked() -> bool:
        return getattr(deps.yt, "blocked", False)
    run_at = dt.datetime.now()
    out = {"version": 1, "run": run_at.strftime("%Y%m%d-%H%M%S"), "run_at": run_at.isoformat(timespec="seconds"),
           "genre": o.dom.name, "want": o.want, "min_show": o.min_show, "funnel": funnel, "notes": notes,
           "pending": [], "carried": [], "dropped": dropped}
    if not funnel.get("種の母数"):
        notes.append(BLOCKED if blocked() else "検索結果が 0 件でした（ネット・yt-dlp・検索語を確かめてください）")
        return 3, out
    base_of = funnel.get("再生の基準が取れたチャンネル", "0/0")
    if base_of.startswith("0/") and base_of != "0/0" and not blocked():
        notes.append(NO_BASE)

    # 前の回で「使える」になったが、1 チャンネル 1 本・最大本数で見せきれなかった本
    left = sorted((v for vid, v in judged.items() if v["judge"]["usable"] and vid not in seen and vid not in exclude),
                  key=lambda v: rank_key(v["judge"]))
    out["carried"] = [v["rec"]["id"] for v in left]
    skipped = sum(1 for d in dropped if d["why"] == "判定済み")
    if skipped:
        log(f"判定済みの本 {skipped} 本は判定し直さない")
    if len(_pick([v["rec"] for v in left], o.want)) < o.want:
        for rec in detailed:
            if len(out["pending"]) >= o.max_judge or blocked():
                break
            got, why = _prepare(rec, base, deps)
            if not got:
                dropped.append({"id": rec["id"], "stage": "取得", "why": why})
                continue
            out["pending"].append(got)
    if blocked():
        notes.insert(0, BLOCKED)
    funnel["判定待ち"] = len(out["pending"])
    if not out["pending"] and not out["carried"]:
        notes.append("判定できる候補が 0 本でした（条件に合う本が無い・取得に失敗した）")
        return 3, out
    run_dir = base / "runs" / out["run"]
    _write_json(run_dir / PENDING_FILE, out)
    out["run_dir"] = str(run_dir)
    return (2 if notes else 0), out


def _run_dir(base: Path, run: str) -> Path:
    d = base / "runs" / run
    if not re.fullmatch(r"\d{8}-\d{6}", run) or not (d / PENDING_FILE).is_file():
        raise RyousanError(f"判定待ちの回がありません: {run}（find の出力の「回の名前」を渡してください）")
    return d


def read_judgements(run_dir: Path, pending: list[dict]) -> dict[str, dict]:
    """Claude が書いた判定。足りない本・形の違う本が 1 本でもあれば、全部を挙げて止める。"""
    if not pending:
        return {}
    p = run_dir / JUDGE_FILE
    if not p.is_file():
        raise RyousanError(f"判定がありません: {p}（コマ画像を見て、基準の形で書いてください）")
    try:
        doc = json.loads(p.read_text(encoding="utf-8-sig"))
    except ValueError as e:
        raise RyousanError(f"判定の JSON が壊れています: {p}（{e}）")
    if not isinstance(doc, dict):
        raise RyousanError(f"判定は {{\"<ID>\": {{…}}}} の形で書いてください: {p}")
    ids = {r["id"] for r in pending}
    out, bad = {}, [f"{vid}: 判定待ちに無い ID" for vid in doc if vid not in ids]
    for r in pending:
        j, why = parse_judge(doc[r["id"]]) if r["id"] in doc else (None, "判定が無い")
        if j:
            out[r["id"]] = j
        else:
            bad.append(f"{r['id']}: {why}")
    if bad:
        raise RyousanError("判定を直してください（何も記録していません）:\n" + "\n".join(f"  - {b}" for b in bad))
    return out


def pick(run: str, base: Path) -> tuple[int, dict, dict]:
    """判定を読み、推し（足りなければ補い）を選んで、見せた記録を付ける。(終了コード, 結果, 判定の記録)。"""
    run_dir = _run_dir(base, run)
    pend = json.loads((run_dir / PENDING_FILE).read_text(encoding="utf-8"))
    sha = load_criteria(pend["genre"])[1]
    judged = load_judged(base, sha)
    done = run_dir / "result.json"
    if done.is_file():  # 同じ回をもう一度流しても、見せた記録を二重に付けない
        out = json.loads(done.read_text(encoding="utf-8"))
        return out["rc"], out, judged
    now = dt.datetime.now().isoformat(timespec="seconds")
    for vid, j in read_judgements(run_dir, pend["pending"]).items():
        judged[vid] = {"judge": j, "at": now, "rec": next(r for r in pend["pending"] if r["id"] == vid)}
    seen = seen_ids(base)
    mine = {r["id"] for r in pend["pending"]} | set(pend["carried"])
    pool = sorted((v for vid, v in judged.items() if vid in mine and vid not in seen), key=lambda v: rank_key(v["judge"]))
    picks = [r | {"kind": "推し"} for r in _pick([v["rec"] for v in pool if v["judge"]["usable"]], pend["want"])]
    notes = list(pend["notes"])
    if len(picks) < pend["min_show"]:
        n_good, have = len(picks), {p.get("channel_id") for p in picks}
        fill = _pick([v["rec"] for v in pool if not v["judge"]["usable"] and v["rec"].get("channel_id") not in have],
                     pend["min_show"] - n_good)
        if fill:
            notes.append(f"推しが {n_good} 本しか無かったので、点の高い順に {len(fill)} 本を補いとして足しました"
                         "（判定は「使えない」。取りこぼしを測るのに使います）")
        picks += [r | {"kind": "補い"} for r in fill]
    funnel = pend["funnel"] | {"見せる本": len(picks)}
    if not picks:
        notes.append("見せられる候補が 0 本でした")
    rc = 3 if not picks else 2 if notes or len(picks) < pend["min_show"] else 0
    out = {"rc": rc, "run": run, "run_at": pend["run_at"], "funnel": funnel, "notes": notes, "picks": picks,
           "dropped": pend["dropped"], "criteria_sha256": sha}
    save_judged(base, sha, judged)
    _append_jsonl(base / "shown.jsonl", [
        {"at": now, "run": run, "id": p["id"], "url": p["url"], "title": p.get("title"), "channel": p.get("channel"),
         "kind": p["kind"], "by": JUDGE_BY, "criteria_sha256": sha, "views": p.get("views"),
         "ratio_median": p.get("ratio_median"), "ratio_subs": p.get("ratio_subs")} for p in picks])
    (run_dir / "候補.md").write_text(render(out, judged, base), encoding="utf-8")
    _write_json(done, out)
    shown = {p["id"] for p in picks}
    for r in pend["pending"]:
        if not judged[r["id"]]["judge"]["usable"] and r["id"] not in shown:
            shutil.rmtree(base / "videos" / r["id"], ignore_errors=True)
    return rc, out, judged


def _plain(rec: dict) -> dict:
    return {k: v for k, v in rec.items() if not k.startswith("_")}


# --- 表示 ---

def _n(x) -> str:
    return "—" if x is None else f"{round(x):,}" if isinstance(x, (int, float)) else str(x)


def _date(s: str | None) -> str:
    return f"{s[:4]}-{s[4:6]}-{s[6:]}" if s and len(s) == 8 else "—"


def render_pending(out: dict) -> str:
    """判定待ちの一覧。再生数・伸び・チャンネルは、判定が引きずられるので出さない。"""
    lines = [f"# 判定待ち（回の名前: {out['run']}）", ""] + [f"- {n}" for n in out["notes"]]
    if out["carried"]:
        lines.append(f"- 前の回で「使える」とした、まだ見せていない本が {len(out['carried'])} 本ある（判定は済んでいる）")
    for i, r in enumerate(out["pending"], 1):
        cuts = "測れない" if r.get("cuts") is None else f"{r['cuts']} 回"
        lines += ["", f"## {i}. {r['id']}", f"- 題名: {r.get('title')}", f"- 長さ: {r.get('duration')} 秒 ／ カットの数: {cuts}",
                  f"- コマ画像: {r['sheet']}"]
    lines += [""]
    if out["pending"]:
        lines.append(f"判定の基準: {CRITERIA_FILE}")
        lines.append(f"判定を書く場所: {Path(out['run_dir']) / JUDGE_FILE}")
    lines.append(f"次: python -m src.reference pick {out['run']}")
    return "\n".join(lines) + "\n"


def describe(p: dict, i: int, judged: dict) -> list[str]:
    j = (judged.get(p["id"]) or {}).get("judge")
    cuts = "測れない" if p.get("cuts") is None else f"{p['cuts']} 回"
    lines = [f"### {i}. {p.get('title')}", "",
             f"- URL: {p['url']}",
             f"- 出し方: {KINDS[p['kind']]}",
             f"- チャンネル: {p.get('channel')}（登録者 {_n(p.get('subs'))}）",
             f"- 長さ・投稿日: {p.get('duration')} 秒・{_date(p.get('upload_date'))} ／ カットの数: {cuts}",
             f"- 伸び: 再生 {_n(p.get('views'))} ／ チャンネルの最近の Shorts の中央値 {_n(p.get('channel_median_views'))} の "
             f"{p.get('ratio_median') or '—'} 倍 ／ 登録者の {p.get('ratio_subs') or '—'} 倍"
             + ("（小さいチャンネルの急伸の印: 広告か偶発のバズかは見分けられない）" if p.get("small_channel_spike") else "")]
    if j:
        lines += [f"- 判定（コマ画像だけ。音は見ていない）: 価値 {j['score']}、編集の総合 {j['edit']['overall']}、"
                  f"編集の寄与 {j['topic']['share']}/10、題材頼み {j['topic']['reliant']}",
                  f"  - 編集: {j['edit_evidence']}", f"  - 題材: {j['topic_evidence']}", f"  - 理由: {j['reason']}"]
    return lines + [f"- 代表フレーム（12 コマ）: {p['sheet']}", ""]


def render(out: dict, judged: dict, base: Path) -> str:
    lines = [f"# 参考ショートの候補（{out['run_at']}）", ""]
    lines += [f"- {n}" for n in out["notes"]]
    lines += ["", "漏斗: " + " → ".join(f"{k} {v}" for k, v in out["funnel"].items()), ""]
    for i, p in enumerate(out["picks"], 1):
        lines += describe(p, i, judged)
    lines += [f"判定の記録: python -m src.reference verdict <ID> 良い|ダメ \"<理由>\"（記録は {base}）", ""]
    return "\n".join(lines)


# --- 利用者の判定と集計 ---

def record_verdict(base: Path, target: str, verdict: str, reason: str) -> dict:
    vid = video_id(target)
    if not vid:
        raise RyousanError(f"動画の ID か URL ではありません: {target}")
    v = VERDICTS.get(verdict.strip().lower()) or VERDICTS.get(verdict.strip())
    if not v:
        raise RyousanError(f"判定は「良い」か「ダメ」で書いてください: {verdict}")
    row = {"at": dt.datetime.now().isoformat(timespec="seconds"), "id": vid, "verdict": v, "reason": reason.strip()}
    _append_jsonl(base / "verdicts.jsonl", [row])
    return row


def _kind_of(row: dict) -> str:
    """出し方。Gemini に判定させていた頃の記録は、Claude の推しの当たりに混ぜない。"""
    return row["kind"] if row.get("by") == JUDGE_BY and row.get("kind") in KINDS else OLD_KIND


def tally(base: Path) -> dict:
    shown = {}
    for r in _read_jsonl(base / "shown.jsonl"):
        shown[r["id"]] = r
    verdict = {}
    for r in _read_jsonl(base / "verdicts.jsonl"):
        verdict[r["id"]] = r
    kinds = {k: {"良い": 0, "ダメ": 0, "未判定": 0} for k in KINDS}
    for vid, s in shown.items():
        kinds[_kind_of(s)][verdict[vid]["verdict"] if vid in verdict else "未判定"] += 1
    outside = [r for vid, r in verdict.items() if vid not in shown]
    return {"kinds": kinds, "shown": len(shown), "runs": len({s.get("run") for s in shown.values()}),
            "verdicts": len(verdict), "outside": outside,
            "reasons": [r | {"kind": _kind_of(shown[vid]) if vid in shown else None} for vid, r in verdict.items() if r.get("reason")]}


def stats_text(t: dict) -> str:
    k = t["kinds"]
    o = k["推し"]
    rate = f"{o['良い']}/{o['良い'] + o['ダメ']}（{o['良い'] / (o['良い'] + o['ダメ']):.0%}）" if o["良い"] + o["ダメ"] else "まだ判定が無い"
    lines = ["## 参考の候補の記録", "",
             f"- これまでに見せた本: {t['shown']} 本（{t['runs']} 回）、利用者の判定: {t['verdicts']} 本", "",
             "| 出し方 | 良い | ダメ | 未判定 |", "|---|---|---|---|"]
    for name, c in k.items():
        lines.append(f"| {name} | {c['良い']} | {c['ダメ']} | {c['未判定']} |")
    lines += ["", f"**推しの当たり: {rate}**（推しのうち利用者が「良い」とした割合。未判定は数えない）"]
    f = k["補い"]
    if f["良い"] + f["ダメ"]:
        lines.append(f"- 補い（判定は「使えない」）のうち良い: {f['良い']}/{f['良い'] + f['ダメ']}（判定の取りこぼしの手がかり）")
    if t["outside"]:
        lines.append(f"- 候補として見せていない本の判定: {len(t['outside'])} 本（集計の外。次から候補に出さない）")
    if t["reasons"]:
        lines += ["", "最近の理由:"]
        for r in t["reasons"][-10:]:
            lines.append(f"- {r['id']}（{r.get('kind') or '見せていない'}）{r['verdict']}: {r['reason']}")
    return "\n".join(lines) + "\n"


# --- 入口 ---

def make_deps(o: Opts, base: Path) -> Deps:
    titles.ytdlp_command()  # 無ければ直し方つきで止める
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise RyousanError(f"{tool} が無いので、判定に使うコマ画像を作れません（winget install Gyan.FFmpeg）")
    return Deps(yt=YT(base / "cache", fresh=o.fresh, sleep=o.sleep))


def main(argv: list[str] | None = None) -> int:
    utf8_console()
    ap = argparse.ArgumentParser(prog="python -m src.reference", description="量産の元になる参考ショートを探す")
    sub = ap.add_subparsers(dest="cmd")
    fd = sub.add_parser("find", help="探して、判定待ちの本のコマ画像を作る")
    fd.add_argument("--want", type=int, default=Opts.want, help="出す推しの最大本数")
    fd.add_argument("--max-judge", type=int, default=Opts.max_judge, help="1 回で判定する最大本数")
    fd.add_argument("--fresh", action="store_true", help="キャッシュを使わず取り直す")
    fd.add_argument("--pack", help="分野（pack.json の domain）を読む素材パック（domain を持つパックが複数あるとき）")
    pk = sub.add_parser("pick", help="Claude の判定を読んで、推しを出す")
    pk.add_argument("run", help="find の出力の「回の名前」")
    vd = sub.add_parser("verdict", help="利用者の判定を記録する")
    vd.add_argument("target", help="動画の ID か URL")
    vd.add_argument("verdict", help="良い か ダメ")
    vd.add_argument("reason", nargs="?", default="", help="一言の理由")
    sub.add_parser("stats", help="見せた本と判定の集計（推しの当たり）")
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        base = root()
        if a.cmd == "verdict":
            row = record_verdict(base, a.target, a.verdict, a.reason)
            log(f"記録しました: {row['id']} {row['verdict']}" + (f"（{row['reason']}）" if row["reason"] else "（理由なし）"))
            log(stats_text(tally(base)))
            return 0
        if a.cmd == "stats":
            log(stats_text(tally(base)))
            return 0
        if a.cmd == "pick":
            rc, out, judged = pick(a.run, base)
            log(render(out, judged, base))
            log(f"この回の記録: {base / 'runs' / a.run}（result.json・候補.md）")
            log(f"rc={rc}")
            return rc
        o = Opts(**{f.name: getattr(a, f.name) for f in fields(Opts) if hasattr(a, f.name)},
                 dom=domain.for_name(getattr(a, "pack", None)))
        if o.dom.defined:
            log(f"分野: {o.dom.name}（素材パック {o.dom.pack} の domain）")
        rc, out = find(o, make_deps(o, base), base)
    except RyousanError as e:
        log(f"エラー: {e}")
        return 1
    log("")
    log(render_pending(out) if out.get("run_dir") else "\n".join(f"- {n}" for n in out["notes"]))
    log(f"rc={rc}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
