"""量産の元になる参考ショートを探して候補を出す（reference スキル。YMM4 版の決定 P143〜P152 を写した。決定 P27）。

使い方:
  python -m src.reference find [--want 5] [--max-judge 32] [--fresh]
  python -m src.reference verdict <ID か URL> 良い|ダメ ["<理由>"]
  python -m src.reference stats

find の流れ:
  1. 種を拾う: YouTube の検索（種類: 動画・4 分未満）とハッシュタグの Shorts 一覧
  2. 伸び: 種のチャンネルの最近の Shorts の再生の中央値と比べて伸びた本を残す
  3. 詳細: 日本語で取った原題・長さ（15〜60 秒）・新しさ（2 年以内）で絞る
  4. 判定: 伸びの順に落として、Gemini（agy）に編集の質と題材頼みかを判定させる（判定プロンプトは
     reference_judge_prompt.txt。2 回とも「使える」の本が推し。1 回目が「使えない」なら 2 回目は流さない）
  5. 推しを 1 チャンネル 1 本で最大 5 本、コンタクトシートつきで出し、見せた ID を記録する
agy が無い・使えないときは判定を飛ばし、伸びの順で出す（終了コード 2 とその旨）。

一覧は既定の言語で取る（lang=ja だと再生数が「1.2万 回視聴」になり yt-dlp が数値にできない）。
詳細だけ ja で取る（既定だと日本語の原題が英語の自動翻訳で返る）。
置き場所は作業フォルダの references/（キャッシュ・観察用の mp4・判定の記録・見せた ID・利用者の判定）。
終了コード: 0 = 推しを 3 本以上出した、2 = 出したが注意あり（判定を飛ばした・推しが足りず補った・判定の失敗）、
3 = 候補が 0 本（検索が 0 件など）、1 = エラー。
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
import tempfile
import time
import urllib.parse
from dataclasses import dataclass, fields
from pathlib import Path

from . import agy as agy_mod, config, domain, titles
from .errors import RyousanError
from .console import utf8_console

HERE = Path(__file__).resolve().parent
SEARCH_FILE = HERE / "reference_search.json"
PROMPT_FILE = HERE / "reference_judge_prompt.txt"
REF_DIR = "references"
JUDGE_MODEL = agy_mod.AGY_MODEL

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

EDIT_KEYS = ["cut", "caption", "visual", "sound", "motion", "structure", "overall"]
RECEIVED = {"映像+音声", "映像のみ", "音声のみ", "受け取れない"}
TOPIC = {"はい", "いいえ", "不明"}
USABLE = {"使える", "使えない"}
VERDICTS = {"良い": "良い", "ダメ": "ダメ", "good": "良い", "bad": "ダメ", "だめ": "ダメ", "よい": "良い"}
KINDS = {"推し": "推し（Gemini が 2 回とも「使える」）",
         "補い": "補い（推しが足りないので、Gemini の点の高い順で足した）",
         "伸びの順": "伸びの順（Gemini の判定を飛ばした）"}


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
    max_judge: int = 32
    parallel: int = 4
    rounds: int = 2
    retries: int = 1
    list_workers: int = 2
    sleep: float = 1.0
    fresh: bool = False
    # 足切りの語・判定プロンプトの分野名・検索語（pack.json の domain。決定 P254）。無ければマイクラの分野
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


def save_judged(base: Path, sha: str, model: str, videos: dict) -> None:
    p = base / "judge.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    except ValueError:
        d = {}
    d.setdefault("version", 1)
    d.setdefault("prompts", {})[sha] = {"model": model, "prompt": PROMPT_FILE.name, "videos": videos}
    _write_json(p, d)


# --- yt-dlp ---

def _ytdlp_run(args: list[str], timeout: int) -> tuple[int, bytes, str]:
    try:
        p = subprocess.run(titles.ytdlp_command() + args, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL,
                           env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    except subprocess.TimeoutExpired:
        return -1, b"", f"{timeout} 秒で終わらない"
    return p.returncode, p.stdout, p.stderr.decode("utf-8", "replace")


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
                return json.loads(f.read_text(encoding="utf-8"))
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


# --- Gemini の判定 ---

def load_prompt(genre: str = domain.DEFAULT.name) -> tuple[str, str]:
    """判定プロンプトと、その sha256（判定の記録の鍵）。{genre} に分野の名前を入れてから数えるので、
    domain の無いパックの sha は今までと同じ（前に判定した本を判定し直さない）。"""
    g = genre.replace("{", "{{").replace("}", "}}")
    text = PROMPT_FILE.read_text(encoding="utf-8").replace("\r\n", "\n").replace("{genre}", g)
    return text, hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_judge(text: str | None, top: int = 10) -> tuple[dict | None, str]:
    """(判定, 読めない理由)。JSON_BEGIN〜JSON_END の間、無ければ最初の { から最後の } を読む。"""
    text = text or ""
    m = re.search(r"JSON_BEGIN\s*(.*?)\s*JSON_END", text, re.S)
    body = m.group(1) if m else text[text.find("{"):text.rfind("}") + 1] if "{" in text else ""
    body = re.sub(r"^```(?:json)?\s*|\s*```$", "", body.strip())
    if not body:
        return None, "JSON が無い"
    try:
        d = json.loads(body)
    except ValueError as e:
        return None, f"JSON が壊れている（{getattr(e, 'msg', e)}）"
    try:
        ed, tp, us = d["edit"], d["topic_reliant"], d["usable"]
        out = {"received": d["received"],
               "edit": {k: int(ed[k]) for k in EDIT_KEYS} | {"evidence": str(ed.get("evidence", ""))},
               "topic_reliant": {"answer": tp["answer"], "share": int(tp["share"]), "evidence": str(tp.get("evidence", ""))},
               "usable": {"answer": us["answer"], "score": int(us["score"]), "reason": str(us.get("reason", ""))}}
    except (KeyError, TypeError, ValueError) as e:
        return None, f"JSON の項目が足りない・型が違う（{e.__class__.__name__}: {e}）"
    bad = [k for k in EDIT_KEYS if not 0 <= out["edit"][k] <= top]
    if not 0 <= out["usable"]["score"] <= top:
        bad.append("usable.score")
    if not 0 <= out["topic_reliant"]["share"] <= 10:
        bad.append("topic_reliant.share")
    if out["received"] not in RECEIVED:
        bad.append("received")
    if out["topic_reliant"]["answer"] not in TOPIC:
        bad.append("topic_reliant.answer")
    if out["usable"]["answer"] not in USABLE:
        bad.append("usable.answer")
    if bad:
        return None, "値が決まりの外: " + ", ".join(bad)
    return out, ""


def judge_once(agy: str, mp4: Path, rec: dict, prompt: str, model: str, retries: int, runner) -> dict:
    """1 回分の判定。agy に見せるのは一時フォルダの v.mp4 と、題名・長さだけ。"""
    folder = Path(tempfile.mkdtemp(prefix="aviutl-ref-"))
    tries = []
    try:
        dst = folder / "v.mp4"
        try:
            os.link(mp4, dst)
        except OSError:
            shutil.copy2(mp4, dst)
        text = prompt.format(title=rec.get("title") or "不明", duration=round(rec.get("duration") or 0))
        j = None
        for _ in range(1 + retries):
            t0 = time.time()
            resp, err = runner(agy, folder, text, model)
            j = None
            if resp is not None:
                j, err = parse_judge(resp)
            tries.append({"status": "ok" if j else ("parse_error" if resp is not None else "agy_error"),
                          "error": err, "secs": round(time.time() - t0, 1),
                          "response": None if j else (resp or "")[:2000]})
            if j:
                break
    except OSError as e:
        return {"status": "agy_error", "error": f"一時フォルダが作れない（{e.__class__.__name__}）", "judge": None,
                "tries": len(tries)}
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    last = tries[-1]
    return {"status": last["status"], "error": last["error"], "judge": j, "secs": last["secs"], "tries": len(tries),
            "responses": [t["response"] for t in tries if t["response"] is not None]}


def combine(rounds: list[dict], need: int) -> str:
    """推しの決まり: need 回が読めて全回「使える」なら使える。「使えない」の回があれば使えない。それ以外は未定。"""
    ans = [r["judge"]["usable"]["answer"] if r.get("status") == "ok" else None for r in rounds]
    if "使えない" in ans:
        return "使えない"
    if len(ans) >= need and all(a == "使える" for a in ans):
        return "使える"
    return "未定"


def rank_key(rounds: list[dict]) -> list[float]:
    """見せる順: 価値の点の平均 → 編集の寄与（share）の平均 → 編集の総合の平均。読めた回が無ければ最下位。"""
    ok = [r["judge"] for r in rounds if r.get("status") == "ok"]
    if not ok:
        return [-1, -1, -1]
    mean = lambda xs: round(sum(xs) / len(xs), 2)  # noqa: E731
    return [mean([j["usable"]["score"] for j in ok]), mean([j["topic_reliant"]["share"] for j in ok]),
            mean([j["edit"]["overall"] for j in ok])]


def judge_many(agy: str, items: list[tuple[str, Path, dict]], prompt: str, o: Opts, model: str, runner) -> dict[str, list[dict]]:
    """1 回目を並列で流し、「使える」と答えた本だけ 2 回目以降を流す（「使えない」なら推しにならないので省く）。"""
    rounds = {vid: [] for vid, _, _ in items}
    live = list(items)
    for k in range(1, o.rounds + 1):
        def one(it, k=k):
            vid, mp4, rec = it
            r = judge_once(agy, mp4, rec, prompt, model, o.retries, runner) | {"round": k}
            u = r["judge"]["usable"]["answer"] if r["judge"] else "-"
            log(f"  判定 {vid} {k} 回目: {u}" + (f"（{r['error']}）" if r["error"] else ""))
            return vid, r
        for vid, r in _pmap(one, live, o.parallel):
            rounds[vid].append(r)
        live = [it for it in live if rounds[it[0]][-1]["status"] == "ok"
                and rounds[it[0]][-1]["judge"]["usable"]["answer"] == "使える"]
        if not live:
            break
    return rounds


# --- 探索の本体 ---

@dataclass
class Deps:
    """外とのやりとり（テストで差し替える）。"""
    yt: YT
    agy: str | None
    agy_why: str
    runner: object = agy_mod.run_agy
    today: dt.date | None = None
    sheet: object = contact_sheet
    probe: object = probe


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
    log(f"チャンネル {len(chans)} 個の Shorts 一覧を取得（基準の取れたもの {sum(1 for s in stats.values() if s['median'])}）")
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


def find(o: Opts, deps: Deps, base: Path) -> tuple[int, dict]:
    today = deps.today or dt.date.today()
    terms = search_terms(base, o.dom)
    exclude, seen = terms["exclude"], seen_ids(base)
    prompt, sha = load_prompt(o.dom.name)
    judged = load_judged(base, sha)
    notes = []

    detailed, funnel, dropped = collect(o, deps.yt, terms, seen, today, set(judged) if deps.agy else frozenset())

    def blocked() -> bool:
        return getattr(deps.yt, "blocked", False)
    run_at = dt.datetime.now()
    out = {"run_at": run_at.isoformat(timespec="seconds"), "funnel": funnel, "notes": notes, "picks": [],
           "dropped": dropped, "judge": None}
    if not funnel.get("種の母数"):
        notes.append(BLOCKED if blocked() else "検索結果が 0 件でした（ネット・yt-dlp・検索語を確かめてください）")
        return 3, out

    picks: list[dict] = []
    if deps.agy:
        # 前の回で推しになったが、1 チャンネル 1 本・最大本数で見せきれなかった本を先に出す
        carried = [v["rec"] | {"_rank": v["rank_key"]} for vid, v in judged.items()
                   if v.get("final") == "使える" and vid not in seen and vid not in exclude and v.get("rec")]
        queue = list(detailed)
        skipped = sum(1 for d in dropped if d["why"] == "判定済み")
        if skipped:
            log(f"判定済みの本 {skipped} 本は判定し直さない（同じ判定プロンプトの結果を使う）")
        n_judged, failures, n_ok = 0, 0, 0
        log(f"Gemini（{JUDGE_MODEL}）で伸びの順に判定（推し {o.want} 本で止める・最大 {o.max_judge} 本）")

        def enough() -> bool:
            return len(_pick(sorted(carried, key=lambda r: [-x for x in r["_rank"]]), o.want)) >= o.want

        while queue and not blocked() and n_judged < o.max_judge and not enough():
            chunk, items = [], []
            while queue and not blocked() and len(chunk) < o.parallel and n_judged + len(chunk) < o.max_judge:
                rec = queue.pop(0)
                mp4, why = _fetch(rec, base, deps)
                if not mp4:
                    dropped.append({"id": rec["id"], "stage": "取得", "why": why})
                    continue
                chunk.append(rec)
                items.append((rec["id"], mp4, rec))
            if not items:
                continue
            n_judged += len(items)
            rounds = judge_many(deps.agy, items, prompt, o, JUDGE_MODEL, deps.runner)
            for rec in chunk:
                rs = rounds[rec["id"]]
                final = combine(rs, o.rounds)
                failures += sum(1 for r in rs if r["status"] != "ok")
                entry = {"final": final, "rank_key": rank_key(rs), "rounds": rs,
                         "at": dt.datetime.now().isoformat(timespec="seconds"), "rec": _plain(rec)}
                if final != "未定":
                    judged[rec["id"]] = entry
                n_ok += any(r["status"] == "ok" for r in rs)
                if final == "使える":
                    carried.append(rec | {"_rank": entry["rank_key"]})
                elif final == "使えない":
                    shutil.rmtree(base / "videos" / rec["id"], ignore_errors=True)
            save_judged(base, sha, JUDGE_MODEL, judged)
        carried.sort(key=lambda r: [-x for x in r["_rank"]])
        picks = [r | {"_kind": "推し"} for r in _pick(carried, o.want)]
        out["judge"] = {"model": JUDGE_MODEL, "prompt_sha256": sha, "judged_now": n_judged, "failed_calls": failures}
        if failures:
            notes.append(f"Gemini の判定で読めなかった・失敗した回が {failures} 回あります（その本は「未定」で、次の回に判定し直します）")
        if len(picks) < o.min_show:
            have = {p["id"] for p in picks} | {p.get("channel_id") for p in picks}
            rest = sorted([v for vid, v in judged.items() if v.get("final") == "使えない" and v.get("rec")
                           and vid not in seen and vid not in exclude and v["rank_key"][0] >= 0],
                          key=lambda v: [-x for x in v["rank_key"]])
            fill = _pick([v["rec"] | {"_rank": v["rank_key"]} for v in rest
                          if v["rec"]["id"] not in have and v["rec"].get("channel_id") not in have], o.min_show - len(picks))
            if fill:
                notes.append(f"推しが {len(picks)} 本しか無かったので、Gemini の点の高い順に {len(fill)} 本を補いとして足しました"
                             "（Gemini は「使えない」と判定。取りこぼしを測るのに使います）")
            picks += [r | {"_kind": "補い"} for r in fill]
        if not picks and n_judged and not n_ok:
            notes.append("Gemini の判定がすべて失敗したので、伸びの順で出しました")
            picks = by_growth(detailed, o, base, deps, dropped)
    else:
        notes.append(f"Gemini（agy）が使えないため判定を飛ばし、伸びの順で出しました（{deps.agy_why}）")
        picks = by_growth(detailed, o, base, deps, dropped)

    for p in picks:
        d = base / "videos" / p["id"]
        mp4 = d / f"{p['id']}.mp4"
        if not mp4.is_file():
            got, why = _fetch(p, base, deps)
            if not got:
                p["_sheet_why"] = why
                continue
        pr = p.get("probe") or deps.probe(mp4)
        sheet = deps.sheet(mp4, pr.get("duration") or p.get("duration") or 0, d)
        p["sheet"] = str(sheet) if sheet else None
        if not sheet:
            p["_sheet_why"] = "ffmpeg が無い・切り出せない"
    picks = [p for p in picks if not p.get("_sheet_why") or (base / "videos" / p["id"] / f"{p['id']}.mp4").is_file()]
    if blocked():
        notes.insert(0, BLOCKED)
    if not picks:
        notes.append("見せられる候補が 0 本でした（条件に合う本が無い・取得に失敗した）")
    funnel["見せる本"] = len(picks)
    out["picks"] = picks
    run_name = run_at.strftime("%Y%m%d-%H%M%S")
    shown = [{"at": out["run_at"], "run": run_name, "id": p["id"], "url": p["url"], "title": p.get("title"),
              "channel": p.get("channel"), "kind": p["_kind"],
              "gemini": (judged.get(p["id"]) or {}).get("final") if deps.agy else None,
              "prompt_sha256": sha if deps.agy else None, "views": p.get("views"),
              "ratio_median": p.get("ratio_median"), "ratio_subs": p.get("ratio_subs")} for p in picks]
    _append_jsonl(base / "shown.jsonl", shown)
    run_dir = base / "runs" / run_name
    _write_json(run_dir / "result.json", out | {"picks": [_public(p, judged) for p in picks]})
    (run_dir / "候補.md").write_text(render(out, judged, base), encoding="utf-8")
    out["run_dir"] = str(run_dir)
    if not picks:
        return 3, out
    if not deps.agy or blocked() or any(p["_kind"] != "推し" for p in picks) or len(picks) < o.min_show             or out["judge"]["failed_calls"]:
        return 2, out
    return 0, out


def _plain(rec: dict) -> dict:
    return {k: v for k, v in rec.items() if not k.startswith("_")}


def by_growth(detailed: list[dict], o: Opts, base: Path, deps: Deps, dropped: list[dict]) -> list[dict]:
    picks = []
    for rec in detailed:
        if len(picks) >= o.want:
            break
        if any(p.get("channel_id") == rec.get("channel_id") for p in picks):
            continue
        mp4, why = _fetch(rec, base, deps)
        if not mp4:
            dropped.append({"id": rec["id"], "stage": "取得", "why": why})
            continue
        picks.append(rec | {"_kind": "伸びの順"})
    return picks


def _public(p: dict, judged: dict) -> dict:
    j = judged.get(p["id"]) or {}
    return _plain(p) | {"kind": p["_kind"], "gemini": j.get("final"), "rounds": j.get("rounds")}


# --- 表示 ---

def _n(x) -> str:
    return "—" if x is None else f"{round(x):,}" if isinstance(x, (int, float)) else str(x)


def _date(s: str | None) -> str:
    return f"{s[:4]}-{s[4:6]}-{s[6:]}" if s and len(s) == 8 else "—"


def describe(p: dict, i: int, judged: dict) -> list[str]:
    j = judged.get(p["id"]) or {}
    lines = [f"### {i}. {p.get('title')}", "",
             f"- URL: {p['url']}",
             f"- 出し方: {KINDS[p['_kind']]}",
             f"- チャンネル: {p.get('channel')}（登録者 {_n(p.get('subs'))}）",
             f"- 長さ・投稿日: {p.get('duration')} 秒・{_date(p.get('upload_date'))}",
             f"- 伸び: 再生 {_n(p.get('views'))} ／ チャンネルの最近の Shorts の中央値 {_n(p.get('channel_median_views'))} の "
             f"{p.get('ratio_median') or '—'} 倍 ／ 登録者の {p.get('ratio_subs') or '—'} 倍"
             + ("（小さいチャンネルの急伸の印: 広告か偶発のバズかは見分けられない）" if p.get("small_channel_spike") else "")]
    # 伸びの順は判定を飛ばした回なので、前の回の判定が記録にあっても出さない
    ok = [] if p["_kind"] == "伸びの順" else [r["judge"] for r in j.get("rounds") or [] if r.get("status") == "ok"]
    if ok:
        lines.append(f"- Gemini（{len(ok)} 回）: {'・'.join(x['usable']['answer'] for x in ok)}。"
                     f"価値 {'・'.join(str(x['usable']['score']) for x in ok)}、"
                     f"編集の総合 {'・'.join(str(x['edit']['overall']) for x in ok)}、"
                     f"編集の寄与 {'・'.join(str(x['topic_reliant']['share']) for x in ok)}/10、"
                     f"題材頼み {'・'.join(x['topic_reliant']['answer'] for x in ok)}")
        for k, x in enumerate(ok, 1):
            lines += [f"  - {k} 回目 編集: {x['edit']['evidence']}", f"  - {k} 回目 題材: {x['topic_reliant']['evidence']}",
                      f"  - {k} 回目 理由: {x['usable']['reason']}"]
    elif p["_kind"] != "伸びの順":
        lines.append("- Gemini: 判定なし")
    lines.append(f"- 代表フレーム（12 コマ）: {p.get('sheet') or '作れなかった（' + p.get('_sheet_why', '') + '）'}")
    return lines + [""]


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


def tally(base: Path) -> dict:
    shown = {}
    for r in _read_jsonl(base / "shown.jsonl"):
        shown[r["id"]] = r
    verdict = {}
    for r in _read_jsonl(base / "verdicts.jsonl"):
        verdict[r["id"]] = r
    kinds = {k: {"良い": 0, "ダメ": 0, "未判定": 0} for k in KINDS}
    for vid, s in shown.items():
        kinds.setdefault(s.get("kind") or "伸びの順", {"良い": 0, "ダメ": 0, "未判定": 0})
        kinds[s.get("kind") or "伸びの順"][verdict[vid]["verdict"] if vid in verdict else "未判定"] += 1
    outside = [r for vid, r in verdict.items() if vid not in shown]
    return {"kinds": kinds, "shown": len(shown), "runs": len({s.get("run") for s in shown.values()}),
            "verdicts": len(verdict), "outside": outside,
            "reasons": [r | {"kind": (shown.get(vid) or {}).get("kind")} for vid, r in verdict.items() if r.get("reason")]}


def stats_text(t: dict) -> str:
    k = t["kinds"]
    o = k["推し"]
    rate = f"{o['良い']}/{o['良い'] + o['ダメ']}（{o['良い'] / (o['良い'] + o['ダメ']):.0%}）" if o["良い"] + o["ダメ"] else "まだ判定が無い"
    lines = ["## 参考の候補の記録", "",
             f"- これまでに見せた本: {t['shown']} 本（{t['runs']} 回）、利用者の判定: {t['verdicts']} 本", "",
             "| 出し方 | 良い | ダメ | 未判定 |", "|---|---|---|---|"]
    for name, c in k.items():
        lines.append(f"| {name} | {c['良い']} | {c['ダメ']} | {c['未判定']} |")
    lines += ["", f"**Gemini の推しの当たり: {rate}**（推しのうち利用者が「良い」とした割合。未判定は数えない）"]
    f = k["補い"]
    if f["良い"] + f["ダメ"]:
        lines.append(f"- 補い（Gemini は「使えない」）のうち良い: {f['良い']}/{f['良い'] + f['ダメ']}（Gemini の取りこぼしの手がかり）")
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
    agy, why = agy_mod.agy_availability(JUDGE_MODEL)
    return Deps(yt=YT(base / "cache", fresh=o.fresh, sleep=o.sleep), agy=agy, agy_why=why)


def main(argv: list[str] | None = None) -> int:
    utf8_console()
    ap = argparse.ArgumentParser(prog="python -m src.reference", description="量産の元になる参考ショートを探す")
    sub = ap.add_subparsers(dest="cmd")
    fd = sub.add_parser("find", help="探して候補を出す（既定）")
    fd.add_argument("--want", type=int, default=Opts.want, help="出す推しの最大本数")
    fd.add_argument("--max-judge", type=int, default=Opts.max_judge, help="1 回で Gemini に判定させる最大本数")
    fd.add_argument("--fresh", action="store_true", help="キャッシュを使わず取り直す")
    fd.add_argument("--pack", help="分野（pack.json の domain）を読む素材パック（domain を持つパックが複数あるとき）")
    vd = sub.add_parser("verdict", help="利用者の判定を記録する")
    vd.add_argument("target", help="動画の ID か URL")
    vd.add_argument("verdict", help="良い か ダメ")
    vd.add_argument("reason", nargs="?", default="", help="一言の理由")
    sub.add_parser("stats", help="見せた本と判定の集計（Gemini の推しの当たり）")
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
        o = Opts(**{f.name: getattr(a, f.name) for f in fields(Opts) if hasattr(a, f.name)},
                 dom=domain.for_name(getattr(a, "pack", None)))
        if o.dom.defined:
            log(f"分野: {o.dom.name}（素材パック {o.dom.pack} の domain）")
        deps = make_deps(o, base)
        if not deps.agy:
            log(f"注意: Gemini（agy）が使えないので判定を飛ばします（{deps.agy_why}）")
        rc, out = find(o, deps, base)
    except RyousanError as e:
        log(f"エラー: {e}")
        return 1
    judged = load_judged(base, load_prompt(o.dom.name)[1])
    log("")
    log(render(out, judged, base))
    if out.get("run_dir"):
        log(f"この回の記録: {out['run_dir']}（result.json・候補.md）")
    log(f"rc={rc}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
