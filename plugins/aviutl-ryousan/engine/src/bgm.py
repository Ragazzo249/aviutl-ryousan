"""参考動画の BGM の特定と、フリー BGM の登録・差し替え（bgm スキル。決定 P28。YMM4 版 P112〜P118 から写した）。

使い方:
  python -m src.bgm identify <参考の URL か mp4>                 # 曲を特定し、フリー BGM か「曲名だけ」かに分ける
  python -m src.bgm similar <参考の URL か mp4> [--page <URL>...] # 参考に雰囲気の近いフリー BGM の候補（src/bgm_similar.py）
  python -m src.bgm register <参考の URL・記録の名前・目録の id> <落としたファイル> [--page <配布ページ>]
  python -m src.bgm register <参考> <落としたファイル> --candidate <番号>  # similar の候補から選んだ曲を登録する
  python -m src.bgm list                                         # パックに登録したフリー BGM（台本の bgm に書く名前）

特定の手段は、ショートのページの「サウンド」表示と yt-dlp のメタデータの曲名、手元で作った音声の指紋を Shazam に
照らす多数決（shazamio。送るのは指紋だけ）。参考の音声は指紋を作るためだけに一時フォルダへ落とし、終わったら消す。
フリーとするのは配布元が分かった曲だけ（src/bgm_sources.json）。ほかは市販の曲と同じく曲名だけを出す。
音源は自動では落とさない。配布元のページから人が落としたファイルを register に渡す。YouTube から抜いた音
（URL・ダウンロードの記録・ファイルの情報・yt-dlp の名前の形）は登録も BGM の差し替えも断る。
音源は各自の作業フォルダの bgm/<配布元>/ に置き、パックには目録の行（assets.json・music.json）だけを書く
（配布元の規約が音源の再配布を禁じるため。YMM4 版 P114）。
終了コード: 0 = 済み（identify は曲が分かった・similar は候補あり）、3 = identify で曲が分からない・similar の候補が 0 件、1 = エラー（何も変えない）。
"""
from __future__ import annotations

import argparse
import array
import asyncio
import datetime as dt
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

from . import audio as audio_mod, config, credits, validate
from .aup2 import Object
from .config import load_json, save_json
from .console import utf8_console
from .errors import RyousanError
from .media import file_name, file_of, media_duration, set_file

SOURCES = Path(__file__).with_name("bgm_sources.json")
MUSIC_FILE = "music.json"
BGM_DIR = "bgm"
RECORDS_DIR = "records"
BGM_MIN_SEC = 5.0  # これ以上鳴る音声を BGM とみる（短い音は効果音）

SR = 16000
WIN_SEC = 8.0
STEP_SEC = 4.0
MIN_WIN_SEC = 3.0
MAX_WINDOWS = 10
PAUSE_SEC = 1.5
TIMEOUT_SEC = 20.0
GIVE_UP_AFTER = 3  # 続けて時間切れ・失敗したら、制限に掛かったとみなして残りの窓を送らない
MAX_SKEW = 0.015   # 時間のずれがこれより大きい答えは別の曲の見込み（実験 1 章: 誤認は −3.3%、正しい答えは +0.9% まで）
SILENT_PEAK = 300

YOUTUBE_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com", "googlevideo.com", "ytimg.com", "ggpht.com")
ORIGINAL_SOUND = ("オリジナルの音声", "オリジナル音声", "original audio", "original sound")
PAGE_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
VID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
# 末尾に [動画の ID]。そのあとに変換ソフトが足す括弧書き（「 (音声)」など）が 1 つ付いた形も含む（YMM4 版 P362）
YTDLP_NAME_RE = re.compile(r"\[[A-Za-z0-9_-]{11}\](\s*\([^()]*\))?$")
TERM_LABELS = (("credit", "クレジット"), ("commercial", "商用"), ("monetize", "収益化"), ("modify", "加工"),
               ("redistribute", "再配布"), ("content_id", "コンテンツ ID"), ("auto_download", "自動の取得"))

APP_STEPS = (
    "台本に \"bgm\": \"none\" を書いて BGM を外した mp4 を作る（ryousan スキルをそのまま流す）",
    "その mp4 をスマホに送り、YouTube アプリの「＋」→「ショート」で端末の動画からその mp4 を選ぶ",
    "編集の画面の「サウンド」（音符）で曲名を探して付け、アプリから投稿する",
    "upload スキル（YouTube Data API）では投稿しない。API にはショートのサウンドを付ける欄が無く、"
    "YouTube Studio であとから足せるのはオーディオ ライブラリの曲だけ",
)
APP_CAVEATS = (
    "使用許可を取った曲は 1 本に 60 秒まで（YouTube のヘルプ）。曲によっては切り分け・ほかの音との重ねができない",
    "アプリで端末の動画を選んでサウンドを付ける手順そのものは、ヘルプの文書では確かめていない（アプリの画面で確かめる）",
)


class ShazamUnavailable(RyousanError):
    pass


def _have(tool: str) -> bool:
    return shutil.which(tool) is not None


# --- URL と経路の検査 ---

def host_of(url: str) -> str:
    try:
        return (urllib.parse.urlparse(url.strip()).hostname or "").lower()
    except ValueError:
        return ""


def host_matches(host: str, suffixes) -> bool:
    return any(host == s or host.endswith("." + s) for s in suffixes)


def is_url(s: str) -> bool:
    return bool(re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", s.strip()))


def is_youtube_url(s: str) -> bool:
    return host_matches(host_of(s), YOUTUBE_HOSTS)


def video_id(url: str) -> str | None:
    u = urllib.parse.urlparse(url.strip())
    host = (u.hostname or "").lower()
    parts = [p for p in u.path.split("/") if p]
    if host_matches(host, ("youtu.be",)):
        cand = parts[0] if parts else ""
    elif host_matches(host, ("youtube.com",)):
        if len(parts) >= 2 and parts[0] in ("shorts", "embed", "live", "v"):
            cand = parts[1]
        else:
            cand = urllib.parse.parse_qs(u.query).get("v", [""])[0]
    else:
        return None
    return cand if VID_RE.match(cand) else None


def zone_identifier(path: Path) -> dict[str, str]:
    """ブラウザで落としたファイルに Windows が付ける記録（NTFS の Zone.Identifier）。無ければ空。"""
    if os.name != "nt":
        return {}
    try:
        text = Path(f"{path}:Zone.Identifier").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    out = {}
    for line in text.splitlines():
        k, sep, v = line.partition("=")
        if sep:
            out[k.strip()] = v.strip()
    return out


def media_tags(path: Path) -> dict[str, str]:
    if not _have("ffprobe"):
        return {}
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags:stream_tags", "-of", "json", str(path)],
                           capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
        d = json.loads(r.stdout.decode("utf-8", errors="replace") or "{}")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}
    tags = dict((d.get("format") or {}).get("tags") or {})
    for s in d.get("streams") or []:
        for k, v in (s.get("tags") or {}).items():
            tags.setdefault(k, v)
    return {str(k): str(v) for k, v in tags.items()}


def _mentions_youtube(v: str) -> bool:
    low = v.lower()
    return "youtube.com" in low or "youtu.be" in low or "googlevideo.com" in low


def youtube_origin(path: Path) -> list[str]:
    """YouTube から抜いた音・動画らしい印。1 つでもあれば登録も差し替えもしない（YMM4 版 P116）。"""
    path = Path(path)
    out = []
    zi = zone_identifier(path)
    for k in ("HostUrl", "ReferrerUrl"):
        if zi.get(k) and (is_youtube_url(zi[k]) or _mentions_youtube(zi[k])):
            out.append(f"ダウンロードの記録（Zone.Identifier の {k}）が YouTube です（{host_of(zi[k]) or zi[k][:60]}）")
    for k, v in media_tags(path).items():
        if _mentions_youtube(v):
            out.append(f"ファイルの情報（{k}）に YouTube の URL があります")
    if YTDLP_NAME_RE.search(path.stem):
        out.append("ファイル名が yt-dlp の既定の形（末尾に [動画の ID]、そのあとに括弧書きが 1 つまで）です")
    return out


def origin_note(path: Path, hosts) -> str | None:
    zi = zone_identifier(path)
    for k in ("HostUrl", "ReferrerUrl"):
        h = host_of(zi.get(k) or "")
        if h and host_matches(h, hosts):
            return f"ダウンロードの記録（{k}）が配布元（{h}）"
    return None


def refuse_youtube(path: Path, what: str, allow_local: bool = False) -> None:
    """allow_local: 手持ちの BGM のフォルダの音源は止めない（利用者が使うと決めた参照元。YMM4 版 P361）。
    パックや作業フォルダへの登録では使わない。"""
    if allow_local and config.local_root(path) is not None:
        return
    why = youtube_origin(path)
    if why:
        raise RyousanError(f"{what} {Path(path).name} は YouTube から抜いた音・動画の見込みなので使えません"
                           f"（投稿する動画に YouTube から抜いた音は入れません）:\n"
                           + "\n".join(f"  - {w}" for w in why)
                           + "\n  配布元のページから落としたファイルを渡してください")


# --- 配布元 ---

def load_sources(path: Path = SOURCES) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def distributor_page(url: str, d: dict) -> str | None:
    """配布元 d の配布ページとして認める URL（記録する形）。認めなければ None。"""
    if not host_matches(host_of(url), d["page_hosts"]):
        return None
    if not d.get("shared_host"):
        return url
    # 誰でもファイルを置けるホスト（Google ドライブ）は、ホストが合っても別人のフォルダのことがある
    if not any(re.search(p, url.strip()) for p in d.get("track_page_patterns") or []):
        return None
    return d.get("page_canonical") or url.strip()


def credit_required(distributor_id: str | None, sources: dict | None = None) -> bool:
    sources = sources or load_sources()
    return any(d["id"] == distributor_id and d.get("credit_required") for d in sources["distributors"])


def song_key(s: str | None) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", s or "").casefold())


def artist_parts(s: str | None) -> list[str]:
    parts = re.split(r"\s*(?:&|,|、|/|×)\s*|\s+(?:feat\.?|ft\.|x)\s+", unicodedata.normalize("NFKC", s or ""), flags=re.I)
    return [song_key(p) for p in parts if song_key(p)]


def distributors_of(song: dict, sources: dict | None = None) -> list[dict]:
    sources = sources or load_sources()
    names = set(artist_parts(song.get("artist")))
    out = []
    for d in sources["distributors"]:
        if not names & {song_key(a) for a in d["artists"]}:
            continue
        tr = next((t for t in d.get("tracks", []) if song_key(t["title"]) == song_key(song.get("title"))
                   and (not t.get("artist") or song_key(t["artist"]) in names)), None)
        out.append({"distributor": d["id"], "name": d["name"], "applies": d.get("applies"),
                    "track_title": tr["title"] if tr else None, "page_url": tr["page_url"] if tr else None,
                    "terms_url": (tr or {}).get("terms_url") or d.get("terms_url"),
                    "page_hint": d.get("page_hint"), "terms_hint": d.get("terms_hint"),
                    "page_hosts": d["page_hosts"], "terms": d["terms"], "checked": d["checked"]})
    known = [c for c in out if c["page_url"]]
    return known if len(known) == 1 else out


def classify(song: dict | None, sources: dict | None = None) -> dict:
    if not song or not song.get("title"):
        return {"status": "unidentified", "reason": "曲が分かりませんでした"}
    if not song.get("artist"):
        return {"status": "not_free", "reason": "アーティストが分からないので配布元を決められません（曲名だけを伝えます）"}
    ds = distributors_of(song, sources)
    if not ds:
        return {"status": "not_free",
                "reason": "フリー BGM の配布元が分かりません（市販の曲か、まだ登録していない配布元の曲。曲名だけを伝え、音源は落としません）"}
    return {"status": "free", "distributors": ds}


# --- ショートのページ・メタデータ ---

def is_original_sound(s: str | None) -> bool:
    return (s or "").strip().casefold() in {x.casefold() for x in ORIGINAL_SOUND}


def _page_json(text: str, name: str) -> dict | None:
    m = re.search(r"\b" + name + r"\s*=\s*\{", text)
    if not m:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(text, m.end() - 1)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def _sound_fields(o, sounds: list[str], music: list[str]) -> None:
    if isinstance(o, dict):
        title = o.get("soundAttributionTitle")
        if isinstance(title, dict) and isinstance(title.get("content"), str):
            sounds.append(title["content"])
        tf = o.get("titleFormatted")
        icon = ((o.get("iconImage") or {}).get("clientResource") or {}).get("imageName") if isinstance(o.get("iconImage"), dict) else None
        if isinstance(tf, dict) and isinstance(tf.get("content"), str) and icon == "MUSIC_NOTE_SYMBOL":
            music.append(tf["content"])
        for v in o.values():
            _sound_fields(v, sounds, music)
    elif isinstance(o, list):
        for v in o:
            _sound_fields(v, sounds, music)


def parse_page(text: str, vid: str | None = None) -> dict:
    """ショートのページの「サウンド」表示（音符の付いた「曲名 · アーティスト」と、サウンドの名前）。
    ページには次に流れるショートの表示も入っているので、ytInitialData の overlay（今のショートの画面）の下だけを読む。"""
    data = _page_json(text, "ytInitialData")
    if data is None:
        return {"sound": None, "song": None, "note": "ページの ytInitialData が読めない（サウンド表示を使っていない）"}
    player = _page_json(text, "ytInitialPlayerResponse") or {}
    shown = (player.get("videoDetails") or {}).get("videoId")
    if vid and shown and shown != vid:
        return {"sound": None, "song": None, "note": f"ページが別の動画（{shown}）を出している（サウンド表示を使っていない）"}
    sounds: list[str] = []
    music: list[str] = []
    _sound_fields(data.get("overlay") or {}, sounds, music)
    sound = next((s for s in sounds if s.strip()), None)
    song = None
    for m in music:
        parts = re.split(r"\s+[·・]\s+", m.strip(), maxsplit=1)
        title, artist = parts[0].strip(), (parts[1].strip() if len(parts) > 1 else "")
        if title and not is_original_sound(title):
            song = {"title": title, "artist": artist or None}
            break
    if song is None and sound and not is_original_sound(sound):
        song = {"title": sound.strip(), "artist": None}
    return {"sound": sound, "song": song}


def fetch_page(vid: str) -> str:
    req = urllib.request.Request(f"https://www.youtube.com/shorts/{vid}",
                                 headers={"User-Agent": PAGE_UA, "Accept-Language": "ja"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", errors="replace")


HINT_WORDS = ("BGM", "音源", "音楽", "楽曲", "Music", "music", "DOVA", "OpenTracks", "しゃろう", "曲")


def description_hints(desc: str | None) -> list[str]:
    lines = [ln.strip() for ln in (desc or "").splitlines() if ln.strip()]
    return [ln[:120] for ln in lines if any(w in ln for w in HINT_WORDS)][:6]


def ytdlp_fetch(url: str, tmp: Path) -> tuple[dict, Path | None]:
    """参考のメタデータと、指紋を作るための音声（一時フォルダ。終わったら消す。成果物には入れない）。"""
    from . import titles  # titles は yt-dlp の探し方を持つ
    cmd = titles.ytdlp_command() + ["--no-playlist", "--no-warnings", "-J", "--no-simulate", "-f", "ba/b",
                                    "--no-part", "-o", str(tmp / "ref.%(ext)s"), url]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=300, stdin=subprocess.DEVNULL,
                           env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    except subprocess.TimeoutExpired:
        raise RyousanError("yt-dlp が 300 秒で終わりませんでした（ネットが遅い・つながらない可能性）")
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", errors="replace").strip()
        raise RyousanError(f"{titles._explain(err)}。yt-dlp: {(err.splitlines() or [''])[-1][-300:]}")
    try:
        info = json.loads(p.stdout.decode("utf-8", errors="replace"))
    except ValueError:
        raise RyousanError("yt-dlp の出力が読めませんでした（yt-dlp が古い可能性。「setup して」で最新に上がります）")
    return info, next((f for f in tmp.glob("ref.*") if f.is_file()), None)


# --- 指紋照合 ---

def decode_pcm(path: Path) -> bytes:
    try:
        r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
                           capture_output=True, timeout=300, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RyousanError(f"ffmpeg で音声を読めません: {e}")
    if r.returncode != 0:
        raise RyousanError(f"ffmpeg で音声を読めません: {r.stderr.decode('utf-8', errors='replace').strip()[-200:]}")
    return r.stdout


def wav_bytes(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm)
    return buf.getvalue()


def windows(pcm: bytes, win: float = WIN_SEC, step: float = STEP_SEC, cap: int = MAX_WINDOWS) -> list[tuple[float, bytes]]:
    """win 秒ずつ step 秒ずらした窓（WAV のバイト列）。多ければ全体から等間隔に cap 個。ほぼ無音の窓は送らない。"""
    pcm = pcm[:len(pcm) // 2 * 2]
    n, hop = int(win * SR) * 2, int(step * SR) * 2
    starts = list(range(0, len(pcm) - n + 1, hop)) or [0]
    if len(starts) > cap:
        starts = [starts[round(i * (len(starts) - 1) / (cap - 1))] for i in range(cap)]
    out = []
    for a in starts:
        chunk = pcm[a:a + n]
        if len(chunk) < int(MIN_WIN_SEC * SR) * 2:
            continue
        arr = array.array("h")
        arr.frombytes(chunk)
        if max(abs(min(arr)), abs(max(arr))) < SILENT_PEAK:
            continue
        out.append((round(a / 2 / SR, 2), wav_bytes(chunk)))
    return out


Recognize = Callable[[bytes], Awaitable[dict]]


def shazam_recognizer() -> Recognize:
    """shazamio は手元で指紋を作り、送るのは指紋（と長さ・時刻・固定のタイムゾーン）だけ。バイト列で渡すのでファイル名も送らない。"""
    try:
        from shazamio import Shazam
    except ImportError:
        raise ShazamUnavailable("指紋照合の部品（shazamio）が入っていません。「setup して」と言うと量産の venv に入ります")
    sh = Shazam()

    async def rec(data: bytes) -> dict:
        return await sh.recognize(data)
    rec.aclose = sh.close
    return rec


def summarize(out: dict) -> dict | None:
    t = (out or {}).get("track")
    if not t:
        return None
    meta = {m.get("title"): m.get("text") for s in t.get("sections", []) or [] for m in s.get("metadata", []) or []}
    m0 = (out.get("matches") or [{}])[0]
    return {"title": t.get("title"), "artist": t.get("subtitle"), "isrc": t.get("isrc"), "label": meta.get("Label"),
            "skew": m0.get("timeskew"), "offset": m0.get("offset")}


def fingerprint(wins: list[tuple[float, bytes]], recognize: Recognize, pause: float = PAUSE_SEC,
                timeout: float = TIMEOUT_SEC) -> list[dict]:
    async def go() -> list[dict]:
        try:
            return await each()
        finally:
            close = getattr(recognize, "aclose", None)
            if close is not None:
                await close()

    async def each() -> list[dict]:
        rows, fails = [], 0
        for i, (t, data) in enumerate(wins):
            if fails >= GIVE_UP_AFTER:
                rows.append({"t": t, "hit": None, "error": "送っていない（前の窓で失敗が続いたので打ち切った）"})
                continue
            try:
                hit, err = summarize(await asyncio.wait_for(recognize(data), timeout)), None
                fails = 0
            except asyncio.TimeoutError:
                hit, err = None, f"時間切れ（{timeout:.0f} 秒）"
                fails += 1
            except Exception as e:  # noqa: BLE001  通信の失敗はその窓だけ記録して続ける
                hit, err = None, f"{type(e).__name__}: {e}"[:200]
                fails += 1
            rows.append({"t": t, "hit": hit, "error": err})
            if i < len(wins) - 1 and fails < GIVE_UP_AFTER:
                await asyncio.sleep(pause)
        return rows
    return asyncio.run(go())


def vote(rows: list[dict]) -> list[dict]:
    groups: dict[str, dict] = {}
    for r in rows:
        h = r.get("hit")
        if not h or not h.get("title"):
            continue
        if h.get("skew") is not None and abs(h["skew"]) > MAX_SKEW:
            r["skewed"] = True
            continue
        g = groups.setdefault(song_key(h["title"]) + "/" + song_key(h["artist"]),
                              {"title": h["title"], "artist": h["artist"], "isrc": h.get("isrc"), "label": h.get("label"),
                               "votes": 0, "times": []})
        g["votes"] += 1
        g["times"].append(r["t"])
    return sorted(groups.values(), key=lambda g: (-g["votes"], g["times"][0]))


def decide(page_song: dict | None, meta_song: dict | None, ranked: list[dict]) -> dict | None:
    top = ranked[0] if ranked else None
    for how, s in (("page", page_song), ("metadata", meta_song)):
        if s and s.get("title"):
            agree = next((g for g in ranked if song_key(g["title"]) == song_key(s["title"])), None)
            artist = s.get("artist") or (agree or {}).get("artist")
            return {"title": s["title"], "artist": artist, "how": how, "confidence": "page",
                    "agree_votes": agree["votes"] if agree else 0}
    if top is None:
        return None
    second = ranked[1]["votes"] if len(ranked) > 1 else 0
    sure = top["votes"] >= 2 and top["votes"] > second
    return {"title": top["title"], "artist": top["artist"], "how": "shazam", "confidence": "shazam" if sure else "weak",
            "agree_votes": top["votes"], "isrc": top.get("isrc"), "label": top.get("label")}


# --- 記録 ---

def bgm_root() -> Path:
    return config.workspace_dir() / BGM_DIR


def record_path(key: str) -> Path:
    return bgm_root() / RECORDS_DIR / f"{key}.json"


def key_of(target: str) -> str:
    if is_url(target):
        vid = video_id(target)
        if not vid:
            raise RyousanError(f"YouTube の動画の URL ではありません: {target}")
        return vid
    return re.sub(r"[^\w.-]+", "_", Path(target).stem)


def identify(target: str, use_shazam: bool = True, recognize: Recognize | None = None,
             page_fetcher=fetch_page, ytdlp=ytdlp_fetch, today: str | None = None) -> dict:
    today = today or dt.date.today().isoformat()
    key = key_of(target)
    rec: dict = {"version": 1, "key": key, "date": today, "page": None, "metadata": None, "notes": []}
    page_song = meta_song = None
    with tempfile.TemporaryDirectory(prefix="aviutl-bgmref-", ignore_cleanup_errors=True) as tmp:
        if is_url(target):
            rec["input"] = {"kind": "url", "url": target, "video_id": key}
            try:
                rec["page"] = parse_page(page_fetcher(key), key)
                page_song = rec["page"]["song"]
                if rec["page"].get("note"):
                    rec["notes"].append(rec["page"]["note"])
            except (urllib.error.URLError, OSError, TimeoutError, ValueError) as e:
                rec["notes"].append(f"ショートのページを読めませんでした（{type(e).__name__}: {str(e)[:120]}）。サウンド表示は使っていません")
            audio = None
            try:
                info, audio = ytdlp(target, Path(tmp))
                rec["metadata"] = {"title": info.get("title"), "channel": info.get("channel"), "track": info.get("track"),
                                   "artist": info.get("artist") or info.get("creator"),
                                   "description_hints": description_hints(info.get("description"))}
                if rec["metadata"]["track"]:
                    meta_song = {"title": rec["metadata"]["track"], "artist": rec["metadata"]["artist"]}
            except RyousanError as e:
                rec["notes"].append(f"yt-dlp でメタデータと音声を取れませんでした（{e}）")
        else:
            p = Path(target)
            if not p.is_file():
                raise RyousanError(f"参考の動画のファイルがありません: {p}")
            rec["input"] = {"kind": "file", "path": str(p.resolve())}
            audio = p
        rec["local"] = local_match(audio)
        fp: dict = {"used": False, "rows": [], "candidates": []}
        if not use_shazam:
            fp["reason"] = "指紋照合を使わない指定（--no-shazam）"
        elif audio is None:
            fp["reason"] = "参考の音声が無いので指紋照合をしていません"
        elif not _have("ffmpeg"):
            fp["reason"] = "ffmpeg が無いので指紋照合をしていません（winget install Gyan.FFmpeg）"
        else:
            try:
                recognize = recognize or shazam_recognizer()
                wins = windows(decode_pcm(audio))
                fp.update(used=True, windows=len(wins))
                fp["rows"] = fingerprint(wins, recognize)
            except RyousanError as e:
                fp["reason"] = str(e)
        rows = fp["rows"]
        fp["candidates"] = vote(rows)
        fp["failures"] = sum(1 for r in rows if r.get("error"))
        fp["no_match"] = sum(1 for r in rows if not r.get("hit") and not r.get("error"))
        fp["skewed"] = sum(1 for r in rows if r.get("skewed"))
        fp["rows"] = [{"t": r["t"], "title": (r.get("hit") or {}).get("title"), "artist": (r.get("hit") or {}).get("artist"),
                       "skew": (r.get("hit") or {}).get("skew"), "error": r.get("error"), "skewed": bool(r.get("skewed"))}
                      for r in rows]
        rec["fingerprint"] = fp
    rec["song"] = decide(page_song, meta_song, fp["candidates"])
    hit = rec["local"].get("match")
    if rec["song"] is None and hit:
        rec["song"] = {"title": hit["title"], "artist": None, "how": "local", "confidence": "local", "agree_votes": hit["hits"]}
    rec["classification"] = classify(rec["song"])
    canon = next((d["track_title"] for d in rec["classification"].get("distributors", []) if d.get("track_title")), None)
    if canon and canon != rec["song"]["title"]:
        rec["song"].update(heard_title=rec["song"]["title"], title=canon)
    if rec["classification"]["status"] == "not_free":
        rec["options"] = options_for_not_free()
        if hit:
            rec["options"].insert(0, {"id": "local", "label": "手持ちの音源をそのまま BGM にする（この PC だけ）",
                                      "steps": [f"台本に \"bgm\": \"{hit['use']}\" を書く（音源は {hit['path']}）",
                                                f"説明欄のクレジットは「BGM: {hit['title']}」になる"]})
    save_json(record_path(key), rec)
    rec["record"] = str(record_path(key))
    return rec


def _bgm_local():
    try:
        from . import bgm_local
    except ImportError as e:
        raise RyousanError(f"手持ちの曲を扱う部品（{e.name}）が入っていません。「setup して」と言うと量産の venv に入ります") from e
    return bgm_local


def local_match(audio: Path | None) -> dict:
    """手持ちの BGM のフォルダの曲と照らす（src.bgm_local）。照らせなくても止めない。"""
    if audio is None:
        return {"used": False, "reason": "参考の音声が無い", "match": None, "others": []}
    if not _have("ffmpeg"):
        return {"used": False, "reason": "ffmpeg が無い", "match": None, "others": []}
    try:
        return _bgm_local().match(audio)
    except (RyousanError, OSError, ValueError) as e:
        return {"used": False, "reason": f"{type(e).__name__}: {str(e)[:120]}", "match": None, "others": []}


def local_tracks(songs_only: bool = True) -> list[dict]:
    """手持ちの BGM のフォルダの曲（台本の bgm に use の名前で書ける）。短い音（効果音）は songs_only なら除く。"""
    files = config.local_audio()
    if not files:
        return []
    m = _bgm_local()
    return [{"use": m.use_name(d, f), "title": m.title_of(f), "path": str(f)} for d, f in files if not songs_only or m.is_song(f)]


def local_credit(path: str | Path) -> str | None:
    """手持ちの BGM のフォルダの曲のクレジット（ファイル名の曲名）。フォルダの外と、曲でない短い音は None。"""
    if config.local_root(path) is None or not _bgm_local().is_song(path):
        return None
    return f"BGM: {_bgm_local().title_of(path)}"


def _local_entry(use: str) -> dict | None:
    if use.startswith("${BGM_DIRS}"):
        use = str(config.local_path(use[len("${BGM_DIRS}"):]))
    hit = next((t for t in local_tracks(songs_only=False)
                if use == t["use"] or (Path(use).is_absolute() and credits.norm(use) == credits.norm(t["path"]))), None)
    if hit and not _bgm_local().is_song(hit["path"]):
        raise RyousanError(f"{hit['use']} は {_bgm_local().SONG_MIN_SEC:g} 秒以下の短い音なので BGM にしません")
    return hit


def options_for_not_free() -> list[dict]:
    free = [t for t in free_catalog() if t["present"]]
    return [
        {"id": "app", "label": "YouTube アプリのサウンドで付ける", "steps": list(APP_STEPS), "caveats": list(APP_CAVEATS)},
        {"id": "free", "label": "似た雰囲気のフリー BGM に替える",
         "steps": ["python -m src.bgm similar <参考> で参考の BGM の特徴を出し、雰囲気の近いフリー BGM の候補を 2〜3 曲並べる"
                   "（YouTube の作曲者の公式チャンネルとフリー BGM のサイト。決定 P30）",
                   "選んだ曲は配布元のサイトから人が落とし、register <参考> <ファイル> --candidate <番号> で登録する",
                   "パックに登録済みの曲（下の一覧）から選んでもよい。台本に \"bgm\": \"<id>\" を書いて量産する"],
         "choices": [{"id": t["use"], "title": t["title"], "artist": t["artist"]} for t in free]},
        {"id": "keep", "label": "そのまま（親の BGM）", "steps": ["台本に bgm を書かない"]},
    ]


# --- パックのフリー BGM の目録 ---

def music_path(pack: config.Pack) -> Path:
    return pack.dir / MUSIC_FILE


def load_music(pack: config.Pack) -> dict:
    p = music_path(pack)
    if not p.is_file():
        return {"version": 1, "tracks": []}
    doc = load_json(p, "フリー BGM の目録")
    validate.check(f"フリー BGM の目録 {p}", doc, "music")
    return doc


def local_file(t: dict) -> Path:
    return bgm_root() / t["distributor"] / t["file_name"]


def free_catalog(packs: list[config.Pack] | None = None) -> list[dict]:
    out = []
    for p in config.packs() if packs is None else packs:
        for t in load_music(p)["tracks"]:
            f = local_file(t)
            out.append({**t, "pack": p.name, "use": f"{p.name}:{t['id']}", "path": str(f), "present": f.is_file()})
    return out


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with Path(p).open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def slug(s: str) -> str:
    return re.sub(r"[\W_]+", "-", unicodedata.normalize("NFKC", s).casefold()).strip("-")


def credit_line(title: str, artist: str, credit_name: str | None) -> str:
    return f"BGM: {title} / {artist}" + (f"（{credit_name}）" if credit_name else "")


def _pick_pack(name: str | None) -> config.Pack:
    if name:
        return config.pack_named(name)
    ps = config.packs()
    if len(ps) == 1:
        return ps[0]
    raise RyousanError(f"登録するパックが決まりません（{len(ps)} 個ある: {'・'.join(p.name for p in ps)}）。--pack <名前> で選んでください")


def _from_catalog(ref: str) -> tuple[dict, config.Pack] | None:
    for p in config.packs():
        for t in load_music(p)["tracks"]:
            if ref in (t["id"], f"{p.name}:{t['id']}"):
                return t, p
    return None


def _choose_distributor(cands: list[dict], page: str | None, sources: dict[str, dict]) -> tuple[dict, str]:
    if page:
        if is_youtube_url(page):
            raise RyousanError("配布ページに YouTube の URL は使えません（YouTube は配布元ではありません）。"
                               "配布元のサイトの曲のページを --page で渡してください")
        if not page.startswith("https://"):
            raise RyousanError(f"配布ページは https:// の URL で渡してください: {page}")
        h = host_of(page)
        hit = [c for c in cands if host_matches(h, c["page_hosts"])]
        if not hit:
            raise RyousanError(f"配布ページ {h} はこの曲の配布元のサイトではありません（"
                               + "・".join(f"{c['name']}: {', '.join(c['page_hosts'])}" for c in cands) + "）")
        for c in hit:
            got = distributor_page(page, sources[c["distributor"]])
            if got:
                return c, got
        raise RyousanError(f"配布ページ {page} は {hit[0]['name']} の配布ページではありません。{h} は誰でもファイルを置けるので、"
                           f"配布元が載せている URL だけを認めます: {hit[0]['page_hint']}")
    known = [c for c in cands if c["page_url"]]
    if len(known) == 1 and len(cands) == 1:
        return known[0], known[0]["page_url"]
    raise RyousanError("この曲の配布ページが決まりません。配布元のページで規約を読み、その曲のページの URL を --page で渡してください:\n"
                       + "\n".join(f"  - {c['name']}（{c.get('applies') or ''}）: {c['page_hint']}" for c in cands))


def check_audio_file(src: Path, formats: list[str]) -> float | None:
    if not src.is_file():
        raise RyousanError(f"落としたファイルがありません: {src}")
    refuse_youtube(src, "ファイル")
    if src.suffix.lower() not in formats:
        raise RyousanError(f"配布元は {'・'.join(formats)} で配っています。{src.suffix or '拡張子なし'} のファイル（{src.name}）は登録しません"
                           "（YouTube から抜いた音は webm・opus・m4a のことが多い）。配布ページから落としたファイルを渡してください")
    dur = media_duration(str(src))
    if dur is None and _have("ffprobe"):
        raise RyousanError(f"音声として読めません: {src}")
    codec = audio_codec(src)
    want = CODECS.get(src.suffix.lower())
    if codec and want and not codec.startswith(want):
        raise RyousanError(f"{src.name} の中身は {codec} で、{src.suffix} のファイルではありません（拡張子を書き換えた別の形式。"
                           f"YouTube の音は opus・aac のことが多い）。配布ページから落としたままのファイルを渡してください")
    return dur


CODECS = {".mp3": "mp3", ".wav": "pcm_"}


def audio_codec(path: Path) -> str | None:
    if not _have("ffprobe"):
        return None
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_name",
                            "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() or None


def verify_song(src: Path, title: str, recognize: Recognize | None) -> str | None:
    """落としたファイルの真ん中を 1 回だけ照らし、特定した曲と違えば注意を返す（照合できなければ何も言わない）。"""
    if not _have("ffmpeg"):
        return None
    try:
        recognize = recognize or shazam_recognizer()
        wins = windows(decode_pcm(src), cap=3)
    except RyousanError:
        return None
    if not wins:
        return None
    rows = fingerprint([wins[len(wins) // 2]], recognize, pause=0)
    h = rows[0].get("hit")
    if h and song_key(h["title"]) != song_key(title):
        return (f"落としたファイルは指紋照合では「{h['title']} / {h['artist']}」でした（特定した曲は「{title}」）。"
                f"違う曲を落としていないか、耳で確かめてください")
    return None


def _from_similar(ref: str, no: int, sources: dict[str, dict]) -> tuple[dict, dict, str, str]:
    """similar の候補（番号）の曲・配布元・配布ページ・参考の名前。"""
    from . import bgm_similar
    key = key_of(ref) if is_url(ref) else ref
    rp = bgm_similar.record_path(key)
    if not rp.is_file():
        raise RyousanError(f"似た曲の候補の記録がありません: {rp}。先に python -m src.bgm similar <参考の URL か mp4> を流してください")
    rec = load_json(rp, "似た曲の候補の記録")
    c = next((x for x in rec.get("candidates", []) if x.get("no") == no), None)
    if c is None:
        raise RyousanError(f"候補 {no} は記録にありません（{', '.join(str(x.get('no')) for x in rec.get('candidates', []))} がある）")
    dist = sources.get(c.get("distributor"))
    if dist is None:
        raise RyousanError(f"配布元 {c.get('distributor')!r} をこの版のプラグインが知りません（プラグインを更新してください）")
    page = c.get("page_url") or ""
    got = None if is_youtube_url(page) or not page.startswith("https://") else distributor_page(page, dist)
    if not got:
        raise RyousanError(f"候補 {no} の配布ページ {page} が配布元 {dist['name']} のサイトではありません")
    page = got
    if not c.get("artist"):
        raise RyousanError(f"候補 {no} の作曲者が分かりません（配布元のページで確かめてください）")
    cand = {"distributor": dist["id"], "name": dist["name"], "terms_url": c.get("terms_url") or dist.get("terms_url"),
            "terms": dist["terms"], "checked": dist["checked"], "track_title": None}
    return {"title": c["title"], "artist": c["artist"]}, cand, page, key


def register(ref: str, file: str, page: str | None = None, pack_name: str | None = None, replace: bool = False,
             confirm_song: bool = False, verify: bool = True, recognize: Recognize | None = None,
             today: str | None = None, candidate: int | None = None) -> dict:
    today = today or dt.date.today().isoformat()
    if is_url(file):
        if is_youtube_url(file):
            raise RyousanError("YouTube の URL は音源として登録できません（投稿する動画に YouTube から抜いた音は入れません）。"
                               "配布元のページから落としたファイルのパスを渡してください")
        raise RyousanError("URL からは落としません（配布元の規約が自動の取得を禁じる・触れていないため）。"
                           "配布ページで落としたファイルのパスを渡してください")
    src = Path(file).resolve()
    sources = {d["id"]: d for d in load_sources()["distributors"]}
    found = _from_catalog(ref)
    notes: list[str] = []
    if found is not None:  # ほかのメンバーが登録した曲を、自分の作業フォルダに入れる
        t, pack = found
        dist = sources.get(t["distributor"])
        if dist is None:
            raise RyousanError(f"配布元 {t['distributor']!r} をこの版のプラグインが知りません（プラグインを更新してください）")
        check_audio_file(src, dist["formats"])
        if _sha(src) != t["sha256"] and not replace:
            raise RyousanError(f"落としたファイルが登録した音源と違います（配布元が差し替えたか、別の曲・版の可能性）。"
                               f"配布ページ {t['page_url']} を確かめ、同じ曲なら --replace で登録し直してください")
        song = {"title": t["title"], "artist": t["artist"]}
        cand = {"distributor": t["distributor"], "name": dist["name"], "terms_url": t.get("terms_url"),
                "terms": dist["terms"], "checked": t["checked"]}
        page_url, how, ref_key = t["page_url"], None, None
    elif candidate is not None:  # 似た曲の候補から選んだ曲（参考の曲そのものではない）
        song, cand, page_url, ref_key = _from_similar(ref, candidate, sources)
        dist = sources[cand["distributor"]]
        check_audio_file(src, dist["formats"])
        how = "similar"
        pack = _pick_pack(pack_name)
        t = None
    else:
        key = key_of(ref) if is_url(ref) else ref
        rp = record_path(key)
        if not rp.is_file():
            raise RyousanError(f"特定の記録がありません: {rp}。先に python -m src.bgm identify <参考の URL か mp4> を流してください")
        rec = load_json(rp, "BGM の特定の記録")
        song = rec.get("song")
        cl = classify(song)  # 記録のあとで配布元の目録が変わっていても、今の目録で分ける
        if cl.get("status") != "free":
            raise RyousanError(f"この曲はフリー BGM として登録できません（{cl.get('reason') or '曲が分かっていない'}）。"
                               "曲名を伝え、YouTube アプリのサウンドで付けるか、パックのフリー BGM に替えるかを利用者に決めてもらいます")
        if song.get("confidence") == "weak" and not confirm_song:
            raise RyousanError(f"曲の特定が不確かです（指紋照合の当たり {song.get('agree_votes')} 窓）。参考と配布ページの曲を耳で比べ、"
                               f"同じなら --confirm-song を付けて登録してください")
        cand, page_url = _choose_distributor(cl["distributors"], page, sources)
        dist = sources[cand["distributor"]]
        check_audio_file(src, dist["formats"])
        how, ref_key = song["how"], key
        pack = _pick_pack(pack_name)
        t = None
    title, artist = cand.get("track_title") or song["title"], song["artist"]  # 配布元の目録の表記を優先（Shazam は大文字小文字が崩れる）
    sha = _sha(src)
    if verify and found is None:
        warn = verify_song(src, title, recognize)
        if warn:
            notes.append(warn)
    checks = [c for c in [origin_note(src, dist["page_hosts"])] if c]
    tid = t["id"] if t else f"bgm_{dist['id']}_{slug(title) or sha[:8]}"
    music = load_music(pack)
    row = next((x for x in music["tracks"] if x["id"] == tid), None)
    file_name = row["file_name"] if row else src.name
    dest = bgm_root() / dist["id"] / file_name
    if row and row["sha256"] != sha and not replace:
        raise RyousanError(f"同じ曲（{tid}）が別の音源で登録済みです（{dest}）。同じ曲の差し替えなら --replace を付けてください")
    if dest.exists() and _sha(dest) != sha and not replace:
        raise RyousanError(f"作業フォルダに同じ名前の別のファイルがあります（上書きしません）: {dest}")
    if row and row["sha256"] == sha and dest.is_file() and _sha(dest) == sha:
        if ref_key and not any(f["ref"] == ref_key for f in row.get("found_in", [])):
            row.setdefault("found_in", []).append({"ref": ref_key, "how": how, "date": today})
            save_json(music_path(pack), music)
            return {"status": "known", "id": f"{pack.name}:{tid}", "path": str(dest), "notes": notes + [
                    f"登録済みの曲です。特定した参考 {ref_key} を music.json に書き足しました"], "pack_changed": True,
                    "credit": row.get("credit"), "checks": checks}
        return {"status": "known", "id": f"{pack.name}:{tid}", "path": str(dest), "notes": notes,
                "pack_changed": False, "credit": row.get("credit"), "checks": checks}
    credit = credit_line(title, artist, dist.get("credit_name"))
    terms_url = cand.get("terms_url") or dist.get("terms_url")
    entry = {"id": tid, "title": title, "artist": artist, "distributor": dist["id"], "distributor_name": dist["name"],
             "page_url": page_url, "terms_url": terms_url, "terms": dist["terms"], "credit": credit,
             "file_name": file_name, "sha256": sha, "duration_sec": media_duration(str(src)), "checked": dist["checked"],
             "found_in": (row or {}).get("found_in", []) + ([{"ref": ref_key, "how": how, "date": today}]
                                                             if ref_key and not any(f["ref"] == ref_key for f in (row or {}).get("found_in", [])) else [])}
    music["tracks"] = [x for x in music["tracks"] if x["id"] != tid] + [entry]
    validate.check("フリー BGM の目録", music, "music")
    mp = pack.dir / (pack.data.get("assets_manifest") or "assets.json")
    adoc = load_json(mp, "素材の目録") if mp.is_file() else {"version": 1, "assets": []}
    if not isinstance(adoc.get("assets"), list):
        raise RyousanError(f"素材の目録 {mp} に assets の配列がありません")
    arow = {"id": tid, "path": f"${{WORKSPACE}}/{BGM_DIR}/{dist['id']}/{file_name}", "kind": "bgm",
            "source": f"{title} / {artist}" + (f"（{dist['credit_name']}）" if dist.get("credit_name") else "") + f" {page_url}",
            "license": f"{dist['name']} の規約 {terms_url or dist.get('terms_hint') or ''}".strip()
                       + ("（クレジットの表記が要る）" if dist.get("credit_required") else ""),
            "redistribute": "no", "credit": credit, "checked": dist["checked"],
            "note": f"{today} に src.bgm register で登録。音源は各自の作業フォルダに置く（規約が再配布を禁じる）。"
                    f"無ければ配布ページから落として python -m src.bgm register {pack.name}:{tid} <ファイル>"}
    adoc["assets"] = [a for a in adoc["assets"] if a.get("id") != tid] + [arow]
    if not (dest.is_file() and _sha(dest) == sha):
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
    changed = found is None or replace
    if changed:
        save_json(music_path(pack), music)
        save_json(mp, adoc)
    return {"status": "registered" if changed else "copied", "id": f"{pack.name}:{tid}", "path": str(dest), "credit": credit,
            "page_url": page_url, "terms_url": terms_url, "pack": pack.name, "pack_changed": changed,
            "files": [str(music_path(pack)), str(mp)] if changed else [], "notes": notes, "checks": checks}


# --- 台本の BGM の差し替え ---

def resolve_entry(use: str, packs: list[config.Pack] | None = None) -> credits.Entry:
    entries = credits.manifest(config.packs() if packs is None else packs)
    hits = [e for e in entries if e.id == use or e.id.split(":", 1)[1] == use]
    if not hits:
        raise RyousanError(f"BGM {use!r} は素材パックの目録にも手持ちの BGM のフォルダにもありません"
                           f"（python -m src.bgm list で名前を見る。手持ちのフォルダは python -m src.config show）")
    if len(hits) > 1:
        raise RyousanError(f"BGM {use!r} が複数のパックにあります。<パック名>:<id> で書いてください: {', '.join(e.id for e in hits)}")
    return hits[0]


@dataclass
class Swap:
    """差し替えの決定。声を作る前に決め、時刻を写したあとに当てる（曲の位置は新しい時刻で決まる）。"""
    old: str
    targets: list[Object]
    path: Path | None  # None は BGM を外す
    use: str
    credit: str | None = None
    start_sec: float = 0.0
    volume: float | str | None = None  # %、"auto"（声に合わせる）、None（親の音量のまま）
    notes: list[str] = field(default_factory=list)


def _choice(choice) -> dict:
    c = {"use": choice} if isinstance(choice, str) else choice
    if not isinstance(c, dict) or not isinstance(c.get("use"), str) or not c["use"].strip():
        raise RyousanError('台本の bgm は "<目録の id>"・"none" か {"use": …, "replace": …, "start_sec": …, "volume": …} で書いてください')
    unknown = sorted(set(c) - {"use", "replace", "start_sec", "volume"})
    if unknown:
        raise RyousanError(f"台本の bgm に知らない項目があります: {'・'.join(unknown)}（使えるのは use・replace・start_sec・volume）")
    for k in ("start_sec", "volume"):
        v = c.get(k)
        if v is not None and not (k == "volume" and v in ("parent", "auto")) and (
                isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0):
            words = '・"auto"・"parent"' if k == "volume" else ""
            raise RyousanError(f"台本の bgm の {k} は 0 以上の数{words}で書いてください: {v!r}")
    return c


def bgm_objects(objects: list[Object], voice_ids: set[int], fps: float) -> dict[str, list[Object]]:
    """BGM（5 秒以上鳴る音声ファイル）の素材ごとの片。台詞の声も音声ファイルなので、voice_ids で除く。"""
    songs = [o for o in objects if o.kind == audio_mod.AUDIO_FILE and o.id not in voice_ids and file_of(o)]
    long_files = {credits.norm(file_of(o)) for o in songs if o.end - o.start + 1 >= BGM_MIN_SEC * fps}
    out: dict[str, list[Object]] = {}
    for o in sorted(songs, key=lambda o: (o.start, o.layer)):
        if credits.norm(file_of(o)) in long_files:
            out.setdefault(credits.norm(file_of(o)), []).append(o)
    return out


def plan(objects: list[Object], voice_ids: set[int], fps: float, choice, packs: list[config.Pack] | None = None) -> Swap:
    c = _choice(choice)
    groups = bgm_objects(objects, voice_ids, fps)
    if not groups:
        raise RyousanError("親に BGM（5 秒以上鳴る音声）がありません。台本の bgm は使えません")
    names = [file_name(g[0]) for g in groups.values()]
    if c.get("replace"):
        pick = [g for g in groups.values() if file_name(g[0]) == c["replace"]]
        if not pick:
            raise RyousanError(f"bgm の replace {c['replace']!r} は親の BGM にありません（親の BGM: {'、'.join(names)}）")
        if len(pick) > 1:
            raise RyousanError(f"親に同じ名前の BGM {c['replace']!r} が {len(pick)} 曲あります。親の素材の名前を分けてください")
    elif len(groups) > 1:
        raise RyousanError(f"親の BGM が {len(groups)} 曲あります（{'、'.join(names)}）。"
                           f"台本の bgm を {{\"use\": \"…\", \"replace\": \"<替える曲のファイル名>\"}} の形にしてください")
    else:
        pick = list(groups.values())
    targets = pick[0]
    old = file_name(targets[0])
    if c["use"].strip().lower() == "none":
        return Swap(old, targets, None, "none")
    local = _local_entry(c["use"])
    vol = c.get("volume", "auto" if local else "parent")
    vol = None if vol in (None, "parent") else vol
    if vol is not None and any(_play(o) is None for o in targets):
        raise RyousanError(f"親の BGM {old} に「{audio_mod.AUDIO_PLAY}」が無いので、音量を変えられません（台本の bgm に \"volume\": \"parent\" を書く）")
    if local:
        from .bgm_level import lead_silence
        path, start, notes = Path(local["path"]), c.get("start_sec"), []
        if start is None:
            start = lead_silence(local["path"])
            if start >= 0.05:
                notes.append(f"曲の頭の {start:g} 秒は無音なので、その後から鳴らす（台本の bgm の start_sec で変えられる）")
            else:
                start = 0.0
        refuse_youtube(path, "BGM の音源", allow_local=True)
        return Swap(old, targets, path, local["use"], local_credit(path), float(start), vol, notes)
    e = resolve_entry(c["use"], packs)
    if e.data.get("kind") not in (None, "bgm"):
        raise RyousanError(f"{e.id} は BGM ではありません（kind: {e.data.get('kind')}）")
    path = Path(e.path)
    if not path.is_file():
        if path.is_dir():
            raise RyousanError(f"{e.id} は曲のファイルではなくフォルダの行です: {path}")
        hint = f"。配布ページから落として python -m src.bgm register {e.id} <ファイル> で入れてください" if \
            credits.is_under(str(path), str(bgm_root())) else ""
        raise RyousanError(f"BGM {e.id} の音源が手元にありません: {path}{hint}")
    refuse_youtube(path, "BGM の音源")
    return Swap(old, targets, path, e.id, e.data.get("credit"), float(c.get("start_sec") or 0.0), vol)


def _play(o: Object):
    return next((e for e in o.effects[1:] if e.get("effect.name") == audio_mod.AUDIO_PLAY), None)


def apply(swap: Swap, fps: float) -> tuple[dict, list[str]]:
    """時刻を写したあとの親の BGM を替える（オブジェクトをその場で書き換える）。返すのは (何をしたか, 注意)。
    外すとき（path が None）は、呼ぶ側が targets を .aup2 から消す。"""
    targets, n = swap.targets, len(swap.targets)
    if swap.path is None:
        return {"use": "none", "from": swap.old, "pieces": n}, [
            "BGM を外したので、曲は YouTube アプリのサウンドで付け、アプリから投稿する（upload スキルでは投稿しない）"]
    notes = list(swap.notes)
    f0 = targets[0].start
    for o in targets:
        set_file(o, str(swap.path))
        o.effects[0].set("再生位置", f"{swap.start_sec + (o.start - f0) / fps:.3f}")
        if swap.volume not in (None, "auto"):
            _play(o).set("音量", f"{swap.volume:.2f}")
    dur = media_duration(str(swap.path))
    need = swap.start_sec + (targets[-1].end + 1 - f0) / fps
    if dur is not None and need > dur + 0.05:
        notes.append(f"新しい BGM（{dur:.1f} 秒）が親の BGM の区間（{need:.1f} 秒ぶん）より短く、終わりの {need - dur:.1f} 秒は鳴らない")
    if n > 1:
        notes.append(f"親は BGM を {n} 片に分けていた（曲の切り替え・演出の位置）。新しい曲は続けて鳴らすので、演出と曲の山の位置は合わない見込み")
    if swap.volume not in (None, "auto"):
        notes.append(f"BGM の音量を台本の volume の {swap.volume:g}% にした")
    elif swap.volume is None:
        notes.append("BGM の音量は親のまま。曲が替わると聞こえ方も変わるので、書き出した mp4 を耳で確かめる"
                     "（台本の bgm に \"volume\": \"auto\" を書くと声に合わせる）")
    return {"use": swap.use, "from": swap.old, "to": str(swap.path), "pieces": n, "start_sec": swap.start_sec,
            "credit": swap.credit}, notes


def describe_record(rec: dict | None) -> list[str]:
    if not rec:
        return []
    if rec["use"] == "none":
        return [f"BGM: {rec['from']} を外した（{rec['pieces']} 片）"]
    out = [f"BGM: {rec['from']} → {rec['use']}（{rec['pieces']} 片、曲の {rec['start_sec']:g} 秒から）"]
    lv = rec.get("level") or {}
    if lv.get("changed"):
        out.append(f"BGM の音量: {'・'.join(f'{v:g}%' for v in lv['volumes'])}（声との差は一番小さい所で {lv['min_diff_db']:g} dB）")
    return out


# --- 出力 ---

def print_identify(rec: dict, say=print) -> None:
    fp, song, cl = rec["fingerprint"], rec["song"], rec["classification"]
    if rec.get("page"):
        say(f"ページのサウンド表示: {rec['page'].get('sound') or '（無し）'}")
    md = rec.get("metadata") or {}
    if md:
        say(f"メタデータの曲名: {md.get('track') or '（空）'} / {md.get('artist') or '（空）'}")
        for h in md.get("description_hints") or []:
            say(f"  説明文の手がかり（曲の特定には使わない）: {h}")
    if fp["used"]:
        say(f"指紋照合: {fp['windows']} 窓を照らし、当たり {sum(g['votes'] for g in fp['candidates'])}・当たらない {fp['no_match']}・"
            f"失敗 {fp['failures']}・ずれが大きく外した {fp['skewed']}")
        for g in fp["candidates"]:
            say(f"  - {g['title']} / {g['artist']}: {g['votes']} 窓（{', '.join(f'{t:g}' for t in g['times'])} 秒）")
        errs = [r for r in fp["rows"] if r["error"]]
        if errs:
            say(f"  失敗した窓: " + "、".join(f"{r['t']:g} 秒（{r['error']}）" for r in errs[:5]))
    else:
        say(f"指紋照合: していません（{fp.get('reason')}）")
    loc = rec.get("local") or {}
    if loc.get("used"):
        m = loc.get("match")
        short = f"（短い音 {loc['short']} 個は効果音とみて除いた）" if loc.get("short") else ""
        at = ", ".join(f"{w['at']:g}" for w in m["windows"]) if m else ""
        say(f"手持ちの曲との照合: {loc['songs']} 曲{short}に {loc['windows']} 窓を照らし、" + (
            f"{m['title']} に {m['hits']}/{m['of']} 窓が当たった（曲の {at} 秒）"
            if m else "当たる曲は無い"))
        for o in loc.get("others") or []:
            say(f"  ほかに 1 窓だけ当たった曲: {o['title']}")
        if m:
            say(f"  ファイル: {m['path']}")
            say(f"  台本に \"bgm\": \"{m['use']}\" と書くとこの音源を BGM にできる（手持ちの参照元なので YouTube 由来の検査で"
                f"止めない。説明欄のクレジットは「BGM: {m['title']}」）")
    elif loc.get("reason") and loc.get("songs"):
        say(f"手持ちの曲との照合: していません（{loc['reason']}）")
    for n in rec["notes"]:
        say(f"注意: {n}")
    if not song:
        say("曲: 分かりませんでした（効果音だけ・原曲が照合の対象に無い・照合が失敗した、のどれか）。BGM は親のままにします")
        inp = rec.get("input") or {}
        say(f"似た雰囲気のフリー BGM に替えるなら: python -m src.bgm similar \"{inp.get('url') or inp.get('path') or rec['key']}\"")
        return
    how = {"page": "ページのサウンド表示", "metadata": "yt-dlp のメタデータ", "shazam": "指紋照合の多数決",
           "local": "手持ちの曲との照合"}[song["how"]]
    sure = {"page": "", "shazam": "", "local": "", "weak": "（不確か: 当たりが少ないか、別の曲と同数。耳で確かめる）"}[song["confidence"]]
    say(f"曲: {song['title']} / {song.get('artist') or '（アーティスト不明）'}（{how}{sure}）")
    if cl["status"] == "free":
        say("分類: フリー BGM")
        for c in cl["distributors"]:
            say(f"  配布元: {c['name']}" + (f"（{c['applies']}）" if c.get("applies") else ""))
            say(f"  配布ページ: {c['page_url'] or c['page_hint']}")
            say(f"  規約: {c['terms_url'] or c['terms_hint']}（{c['checked']} に確かめた）")
            for k, label in TERM_LABELS:
                say(f"    {label}: {c['terms'][k]}")
        say(f"次: 配布ページで規約を読んで音源を落とし（自動では落としません）、"
            f"python -m src.bgm register {rec['key']} <落としたファイル>" + ("" if len(cl["distributors"]) == 1 and cl["distributors"][0]["page_url"]
                                                                             else " --page <曲の配布ページ>") + " で登録する")
        return
    say(f"分類: 曲名だけ（{cl['reason']}）")
    say("選んでもらうこと:")
    for i, o in enumerate(rec.get("options") or [], 1):
        say(f"  {i}. {o['label']}")
        for s in o["steps"]:
            say(f"     - {s}")
        for s in o.get("caveats", []):
            say(f"     注意: {s}")
        if o["id"] == "free":
            if o["choices"]:
                for ch in o["choices"]:
                    say(f"     ・{ch['id']}: {ch['title']} / {ch['artist']}")
            else:
                say("     ・手元にあるフリー BGM がまだありません（python -m src.bgm list）")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="参考動画の BGM の特定と、フリー BGM の登録")
    sub = ap.add_subparsers(dest="cmd", required=True)
    idp = sub.add_parser("identify", help="参考の URL か mp4 の BGM を特定する")
    idp.add_argument("target")
    idp.add_argument("--no-shazam", action="store_true", help="指紋照合をしない（ページとメタデータだけ）")
    rg = sub.add_parser("register", help="配布元から落としたフリー BGM をパックに登録する")
    rg.add_argument("ref", help="identify した参考の URL・記録の名前、または目録の id（ほかのメンバーが登録した曲）")
    rg.add_argument("file", help="配布ページから落としたファイル")
    rg.add_argument("--page", help="曲の配布ページの URL（決まらないときだけ）")
    rg.add_argument("--pack", help="登録するパック（パックが複数のときだけ）")
    rg.add_argument("--replace", action="store_true", help="同じ曲を別の音源で登録し直す")
    rg.add_argument("--confirm-song", action="store_true", help="不確かな特定を耳で確かめた")
    rg.add_argument("--no-shazam", action="store_true", help="落としたファイルを指紋照合で確かめない")
    rg.add_argument("--candidate", type=int, help="similar の候補の番号（参考に似た曲として選んだ曲を登録する）")
    sp = sub.add_parser("similar", help="参考の BGM の特徴を出し、雰囲気の近いフリー BGM の候補を並べる")
    sp.add_argument("target")
    sp.add_argument("--page", action="append", default=[],
                    help="検索で見つけた曲のページか、作曲者の公式チャンネルの動画の URL（何度でも）")
    sp.add_argument("--query", action="append", default=[], help="検索語（既定は特徴から作る。何度でも）")
    sp.add_argument("--no-youtube", action="store_true", help="YouTube を検索しない（--page だけを調べる）")
    sp.add_argument("--no-gemini", action="store_true", help="Gemini（agy）を使わない（数値だけで並べる）")
    sp.add_argument("--runs", type=int, default=3, help="Gemini に聴き比べさせる回数（平均を取る）")
    sub.add_parser("list", help="パックに登録したフリー BGM")
    a = ap.parse_args(argv)
    utf8_console()
    try:
        if a.cmd == "similar":
            from . import bgm_similar
            rec = bgm_similar.similar(a.target, a.page, a.query, use_youtube=not a.no_youtube,
                                      use_gemini=not a.no_gemini, runs=max(1, a.runs))
            bgm_similar.print_similar(rec)
            print(f"記録: {rec['record']}")
            return 0 if rec["candidates"] else 3
        if a.cmd == "identify":
            rec = identify(a.target, use_shazam=not a.no_shazam)
            print_identify(rec)
            print(f"記録: {rec['record']}")
            return 0 if rec["song"] else 3
        if a.cmd == "register":
            r = register(a.ref, a.file, a.page, a.pack, a.replace, a.confirm_song, verify=not a.no_shazam,
                         candidate=a.candidate)
            head = {"registered": "登録しました", "copied": "作業フォルダに入れました（パックは変えていません）",
                    "known": "登録済みです（パックも作業フォルダも変えていません）" if not r["pack_changed"] else "登録済みです"}[r["status"]]
            print(f"{head}: {r['id']}（音源: {r['path']}）")
            if r.get("credit"):
                print(f"  クレジット（説明欄に入る）: {r['credit']}")
            for n in r["checks"]:
                print(f"  確認: {n}")
            for n in r["notes"]:
                print(f"  注意: {n}")
            if r["pack_changed"]:
                print("  パックの assets.json・music.json が変わりました。パックの git にコミットしてパックの共有に戻してください"
                      "（音源のファイルはパックに入れていません）")
            print(f"  台本に \"bgm\": \"{r['id']}\" と書くと、このショートの BGM がこの曲になります")
            return 0
        rows, mine = free_catalog(), local_tracks()
        if not rows:
            print("登録したフリー BGM はありません（python -m src.bgm identify → register で登録する）")
        for t in rows:
            state = "手元にある" if t["present"] else f"手元に無い（{t['page_url']} から落として python -m src.bgm register {t['use']} <ファイル>）"
            print(f"- {t['use']}: {t['title']} / {t['artist']}（{t.get('distributor_name') or t['distributor']}）{state}")
        if mine:
            print(f"手持ちの BGM のフォルダの曲（{len(mine)} 曲。この PC だけで使える）:")
            for t in mine:
                print(f"- {t['use']}: {t['title']}")
        return 0
    except RyousanError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
