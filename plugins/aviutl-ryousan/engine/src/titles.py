"""ショートのタイトル案の材料（title スキル。YMM4 版 P35〜P39）。

使い方:
  python -m src.titles fetch [--pack <名前>] [--channel <ID か URL>] [--min-views N] [--kind <型>]
      投稿先チャンネルのショートタブを公開情報だけで取り、しきい値以上を参考の TSV に保存して傾向を出す。
      --kind を付けると、作る動画と同じカテゴリ（分野の型。domain の無いパックは小ネタ付き trivia・鯖紹介単体 server）の
      動画だけを参考にする（YMM4 版 P96・P254）
  python -m src.titles past [--pack <名前>] [--channel <ID か URL>]
      そのチャンネルで過去に出した案の一覧
  python -m src.titles propose <案>.json [--pack <名前>] [--channel <ID か URL>] [--dry-run]
      案を検査し（参考の丸写し・チャンネルに上がっている動画や過去の案との被り・文字数）、通れば過去の案に記録する

チャンネルの決め方: --channel → --pack のパックの channel → channel を持つパックが 1 つならそれ
→ 作業フォルダに覚えたチャンネル（titles/channel.json）。--channel はその回だけに効き、覚えたものを書き換えない
（パックからも覚えたものからも決まらないときだけ覚える。YMM4 版 P368）。past・propose にも fetch と同じ
--channel・--pack を付ける。
置き場所: 作業フォルダの titles/<チャンネル>/ に 参考.tsv・チャンネルのタイトル.json（fetch で取った全タイトル）・過去の案.jsonl。

終了コード:
  fetch   0 = 取れた、1 = エラー（取得に失敗して保存済みの参考も無いときを含む）、2 = チャンネルが決まらない（尋ねる）、
          3 = 取得に失敗したが保存済みの参考がある（古い可能性を伝えて使う）
  past    0 = 済み、1 = エラー、2 = チャンネルが決まらない
  propose 0 = 記録した（--dry-run は検査だけ）、1 = エラー、2 = チャンネルが決まらない、3 = 被りなどがあり記録していない
ログイン・Cookie・API キーは使わない。動画はダウンロードしない。
"""
from __future__ import annotations

import argparse
import datetime as dt
import difflib
import importlib.util
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from . import config
from .errors import RyousanError
from .console import utf8_console

DEFAULT_MIN_VIEWS = 5000
FETCH_TIMEOUT_SEC = 240
RETRY_WAIT_SEC = 30
TITLE_MAX = 100
SIMILAR = 0.85
REF_NAME = "参考.tsv"
PAST_NAME = "過去の案.jsonl"
UPLOADED_NAME = "チャンネルのタイトル.json"
SAVED_CHANNEL = "channel.json"
HEADER = ["番号", "タイトル", "再生数", "投稿日", "並び順", "URL", "取得日時"]
YTDLP_GUIDE = ("yt-dlp が見つかりません。「setup して」と言うと、量産の venv に入ります（ネットにつながっている必要があります）")
YTDLP_UPDATE = "「setup して」と言うと yt-dlp を最新に上げます"

CHANNEL_ID = re.compile(r"UC[0-9A-Za-z_-]{22}")
HANDLE = re.compile(r"@[0-9A-Za-z_.\-]{3,30}")
HASHTAG = re.compile(r"[#＃]\S+")
LEAD_BRACKET = re.compile(r"^\s*【[^】]*】")
NET_HINTS = ("getaddrinfo", "Failed to resolve", "Name or service not known", "timed out", "Connection refused",
             "Unable to connect", "ProxyError", "Network is unreachable", "No route to host",
             "Remote end closed", "Connection reset", "nodename nor servname",
             "TransportError", "WinError 100", "WinError 110", "urlopen error")  # 日本語の Windows は理由の文が日本語になる
NOT_FOUND_HINTS = ("HTTP Error 404", "does not exist", "This channel does not", "not available")


class AskChannel(RyousanError):
    """チャンネルが決まらない。スキルは利用者に尋ねて --channel で渡し直す。"""


class FetchFailed(RyousanError):
    pass


@dataclass(frozen=True)
class Channel:
    key: str          # UC… の ID か @ハンドル。作業フォルダの titles/<key>/ の名前
    min_views: int
    origin: str       # どこから決まったか（利用者に見せる）
    guide: Path | None = None

    @property
    def url(self) -> str:
        base = f"https://www.youtube.com/{self.key}" if self.key.startswith("@") else f"https://www.youtube.com/channel/{self.key}"
        return base + "/shorts"

    @property
    def dir(self) -> Path:
        return config.workspace_dir() / "titles" / self.key


# --- チャンネルの決め方 ---

def parse_channel(raw: str) -> str:
    """UC… の ID、@ハンドル、それらを含む YouTube の URL を受ける。"""
    s = (raw or "").strip()
    m = CHANNEL_ID.search(s)
    if m and (s == m.group(0) or "youtube.com/channel/" in s):
        return m.group(0)
    m = HANDLE.search(s)
    if m and (s == m.group(0) or "youtube.com/" in s):
        return m.group(0)
    raise RyousanError(f"チャンネルの ID か URL として読めません: {raw!r}（UC で始まる 24 文字の ID、@ハンドル、"
                         "https://www.youtube.com/@… か https://www.youtube.com/channel/UC… を渡してください）")


def _min_views(v, where: str) -> int:
    if v is None:
        return DEFAULT_MIN_VIEWS
    if not isinstance(v, int) or isinstance(v, bool) or v < 0:
        raise RyousanError(f"{where} の min_views が 0 以上の整数ではありません: {v!r}")
    return v


def _guide(p: config.Pack) -> Path | None:
    ch = p.data.get("channel")
    if not isinstance(ch, dict) or not str(ch.get("title_guide") or "").strip():
        return None
    guide = (p.dir / ch["title_guide"]).resolve()
    if not guide.is_file():
        raise RyousanError(f"素材パック {p.name} の pack.json の channel の title_guide のファイルがありません: {guide}")
    return guide


def _pack_channel(p: config.Pack) -> Channel | None:
    ch = p.data.get("channel")
    if not isinstance(ch, dict) or not str(ch.get("youtube_channel_id") or "").strip():
        return None
    where = f"素材パック {p.name} の pack.json の channel"
    try:
        key = parse_channel(str(ch["youtube_channel_id"]))
    except RyousanError as e:
        raise RyousanError(f"{where}: {e}") from e
    return Channel(key, _min_views(ch.get("min_views"), where), f"素材パック {p.name} の設定", _guide(p))


def _fallback_guide(pack_name: str | None) -> Path | None:
    """チャンネル ID を空のまま決まりの文書だけ書いたパック（ひな形から作ったばかり）でも、文書は使う。"""
    ps = [config.pack_named(pack_name)] if pack_name else config.channel_packs()
    guides = [g for g in (_guide(p) for p in ps) if g]
    return guides[0] if len(guides) == 1 else None


def _saved_path() -> Path:
    return config.workspace_dir() / "titles" / SAVED_CHANNEL


def _save_channel_once(key: str, min_views: int) -> bool:
    """まだ何も覚えていないときだけ書く。並行する作業が同じフォルダを読むので、覚えたものは書き換えない（YMM4 版 P368）。"""
    p = _saved_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        with p.open("x", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps({"youtube_channel_id": key, "min_views": min_views}, ensure_ascii=False, indent=2) + "\n")
    except FileExistsError:
        return False
    return True


def _pack_candidates(pack_name: str | None) -> list[Channel]:
    if pack_name:
        found = _pack_channel(config.pack_named(pack_name))
        return [found] if found else []
    return [c for c in (_pack_channel(p) for p in config.channel_packs()) if c]


def _packs_decide(pack_name: str | None) -> bool:
    try:
        return bool(_pack_candidates(pack_name))
    except RyousanError:
        return True


def resolve_channel(pack_name: str | None = None, channel: str | None = None, min_views: int | None = None) -> Channel:
    if channel:
        key = parse_channel(channel)
        mv = _min_views(min_views, "--min-views")
        origin = "--channel で指定"
        if not _packs_decide(pack_name) and _save_channel_once(key, mv):
            origin += "。作業フォルダに覚えた"
        return Channel(key, mv, origin, _fallback_guide(pack_name))
    candidates = _pack_candidates(pack_name)
    if len(candidates) > 1:
        names = [c.origin for c in candidates]
        raise AskChannel(f"channel を持つ素材パックが複数あります（{names}）。--pack <パック名> でどれか選んでください")
    if candidates:
        c = candidates[0]
        return Channel(c.key, _min_views(min_views, "--min-views") if min_views is not None else c.min_views, c.origin, c.guide)
    saved = _saved_path()
    if saved.is_file():
        try:
            d = json.loads(saved.read_text(encoding="utf-8-sig"))
            key = parse_channel(str(d.get("youtube_channel_id") or ""))
        except (ValueError, RyousanError) as e:
            raise RyousanError(f"作業フォルダに覚えたチャンネルが壊れています: {saved}（{e}）") from e
        mv = _min_views(min_views, "--min-views") if min_views is not None else _min_views(d.get("min_views"), str(saved))
        return Channel(key, mv, "作業フォルダに覚えたチャンネル", _fallback_guide(pack_name))
    where = f"素材パック {pack_name}" if pack_name else "素材パック"
    raise AskChannel(f"{where}の pack.json に channel.youtube_channel_id が無く、作業フォルダに覚えたチャンネルもありません。"
                     "投稿先のチャンネル（ID か URL）を尋ねて --channel で渡してください")


# --- 取得 ---

# Shorts の一覧の再生数と登録者数を補うプラグイン（決定 P32）
YTDLP_PLUGINS = ["--plugin-dirs", str(Path(__file__).resolve().parent.parent / "ytdlp_plugins")]


def ytdlp_command() -> list[str]:
    """venv（setup が毎回最新に上げる。YMM4 版 P42）のものを先に、無ければ PATH のもの。"""
    if importlib.util.find_spec("yt_dlp") is not None:
        return [sys.executable, "-m", "yt_dlp", *YTDLP_PLUGINS]
    found = shutil.which("yt-dlp")
    if found:
        return [found, *YTDLP_PLUGINS]
    raise RyousanError(YTDLP_GUIDE)


def ytdlp_where(cmd: list[str]) -> str:
    return f"venv: {cmd[0]} -m yt_dlp" if cmd[1:2] == ["-m"] else f"PATH: {cmd[0]}"


def ytdlp_version() -> str | None:
    try:
        cmd = ytdlp_command()
    except RyousanError:
        return None
    try:
        r = subprocess.run(cmd + ["--version"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def _explain(err: str) -> str:
    if any(h in err for h in NOT_FOUND_HINTS):
        return "チャンネルのショートが見つかりません（ID・URL が正しいか、ショートを公開しているかを確かめてください）"
    if "HTTP Error 403" in err or "HTTP Error 429" in err:
        return "YouTube に断られました（一時的な制限の可能性があります。時間をおいてください）"
    if any(h in err for h in NET_HINTS):
        return "YouTube につながりません（ネットにつながっているかを確かめてください）"
    if "Unsupported URL" in err:
        return f"yt-dlp がこの URL を読めません（yt-dlp が古い可能性があります。{YTDLP_UPDATE}）"
    return "yt-dlp が失敗しました"


def run_ytdlp(url: str) -> list[dict]:
    cmd = ytdlp_command() + ["--flat-playlist", "--dump-json", "--no-warnings", url]
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=FETCH_TIMEOUT_SEC, env=env, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise FetchFailed(f"取得が {FETCH_TIMEOUT_SEC} 秒で終わりませんでした（ネットが遅い・つながらない可能性があります）")
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        last = err.splitlines()[-1] if err else f"終了コード {proc.returncode}"
        raise FetchFailed(f"{_explain(err)}。yt-dlp: {last[-300:]}")
    entries = [json.loads(line) for line in proc.stdout.decode("utf-8", errors="replace").splitlines() if line.strip()]
    if not entries:
        raise FetchFailed("動画が 1 件も取れませんでした（ショートを公開していないチャンネルの可能性があります）")
    return entries


def fetch_entries(url: str) -> tuple[list[dict], str | None]:
    """403 などは一過性で起きるので、待って 1 回だけ取り直す。見つからないときは取り直さない。制限の回避（Cookie など）はしない。"""
    try:
        return run_ytdlp(url), None
    except FetchFailed as e:
        if str(e).startswith("チャンネルのショートが見つかりません"):
            raise
        first = str(e)
        print(f"取得に失敗しました。{RETRY_WAIT_SEC} 秒待って 1 回だけ取り直します。原因: {first}", flush=True)
        time.sleep(RETRY_WAIT_SEC)
    return run_ytdlp(url), first


def _clean(text) -> str:
    return " ".join(str(text).split())


def _date(e: dict) -> str:
    d = e.get("upload_date")
    if isinstance(d, str) and len(d) == 8 and d.isdigit():
        return f"{d[:4]}-{d[4:6]}-{d[6:]}"
    ts = e.get("timestamp")
    if isinstance(ts, (int, float)):
        return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d")
    return ""


def _url(e: dict) -> str:
    return e.get("webpage_url") or e.get("url") or f"https://www.youtube.com/shorts/{e.get('id', '')}"


def select_rows(entries: list[dict], min_views: int, fetched_at: str) -> tuple[list[list], int]:
    """しきい値ちょうどを含める。並び順はショートタブの順（1 が最新）で、投稿日が取れないときの新しさの目安。"""
    rows, unknown = [], 0
    for order, e in enumerate(entries, 1):
        views = e.get("view_count")
        if not isinstance(views, int) or isinstance(views, bool):
            unknown += 1
            continue
        if views < min_views:
            continue
        rows.append([_clean(e.get("title") or ""), views, _date(e), order, _url(e), fetched_at])
    rows.sort(key=lambda r: (-r[1], r[3]))
    return [[i, *r] for i, r in enumerate(rows, 1)], unknown


def write_tsv(path: Path, rows: list[list]) -> None:
    """同じフォルダの一時ファイルに書いてから置き換える。失敗しても前の参考を壊さない。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".参考.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            for r in [HEADER, *rows]:
                f.write("\t".join(str(c) for c in r) + "\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def read_refs(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    if not lines or lines[0].split("\t") != HEADER:
        raise RyousanError(f"参考の TSV の形が違います: {path}（fetch で取り直してください）")
    out = []
    for line in lines[1:]:
        c = line.split("\t")
        if len(c) == len(HEADER):
            out.append(dict(zip(HEADER, c)))
    return out


def write_uploaded(path: Path, entries: list[dict], fetched_at: str) -> int:
    """チャンネルに上がっているショートの全タイトル（再生数としきい値・カテゴリによらない。YMM4 版 P285）。"""
    videos = [{"title": t, "url": _url(e)} for e in entries if (t := _clean(e.get("title") or ""))]
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".uploaded.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps({"version": 1, "fetched_at": fetched_at, "videos": videos}, ensure_ascii=False, indent=1) + "\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return len(videos)


def read_uploaded(path: Path) -> tuple[list[dict], str | None]:
    """(全タイトル, 取得日時)。一覧が無い（この版より前の fetch しか流していない）ときは ([], None)。"""
    if not path.is_file():
        return [], None
    try:
        d = json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, UnicodeDecodeError) as e:
        raise RyousanError(f"チャンネルのタイトルの一覧が壊れています: {path}（fetch で取り直してください。{e}）") from e
    vids = d.get("videos") if isinstance(d, dict) else None
    if not isinstance(vids, list):
        raise RyousanError(f"チャンネルのタイトルの一覧の形が違います: {path}（fetch で取り直してください）")
    return [v for v in vids if isinstance(v, dict) and isinstance(v.get("title"), str)], str(d.get("fetched_at") or "?")


# --- 本文と傾向 ---

def body(title: str) -> str:
    """ハッシュタグを除いた本文。"""
    return " ".join(HASHTAG.sub(" ", title).split())


def hashtags(title: str) -> list[str]:
    return HASHTAG.findall(title)


def norm(text: str, drop_lead: bool = False) -> str:
    """比べるための形: ハッシュタグ・記号・空白を落とし、全角半角と大文字小文字を揃える。"""
    t = body(text)
    if drop_lead:
        t = LEAD_BRACKET.sub("", t)
    t = unicodedata.normalize("NFKC", t).lower()
    return "".join(ch for ch in t if unicodedata.category(ch)[0] in "LN")


def _pct(n: int, total: int) -> str:
    return f"{n}/{total}（{round(100 * n / total)}%）" if total else "0/0"


def trends(refs: list[dict]) -> list[str]:
    if not refs:
        return ["参考が 0 本なので傾向は出せません"]
    titles = [r["タイトル"] for r in refs]
    n = len(titles)
    lens = sorted(len(body(t)) for t in titles)
    q = statistics.quantiles(lens, n=4) if n >= 4 else [lens[0], statistics.median(lens), lens[-1]]
    tags = [len(hashtags(t)) for t in titles]
    tag_count = Counter(h for t in titles for h in dict.fromkeys(hashtags(t)))
    leads = Counter(m.group(0).strip() for t in titles if (m := LEAD_BRACKET.match(body(t))))
    nsen = sum(1 for t in titles if re.search(r"[0-9０-９一二三四五六七八九十]+選", t))
    out = [
        f"本文（ハッシュタグを除く）の文字数: 中央値 {statistics.median(lens):g}・真ん中の半分が {round(q[0])}〜{round(q[-1])} 字・範囲 {lens[0]}〜{lens[-1]} 字",
        f"ハッシュタグの数: 中央値 {statistics.median(tags):g}、2 個以上 {_pct(sum(1 for x in tags if x >= 2), n)}",
        "よく使うハッシュタグ: " + ("、".join(f"{h} {c}" for h, c in tag_count.most_common(8)) or "なし"),
        "書き出しの【】: " + ("、".join(f"{b} {c}" for b, c in leads.most_common(5)) or "なし")
        + f"（【】で始まる {_pct(sum(leads.values()), n)}）",
        f"「！」を含む {_pct(sum(1 for t in titles if '！' in t or '!' in t), n)}・「？」を含む "
        f"{_pct(sum(1 for t in titles if '？' in t or '?' in t), n)}・「N選」を含む {_pct(nsen, n)}",
    ]
    return out


# --- 過去の案 ---

def read_past(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    out = []
    for i, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except ValueError as e:
            raise RyousanError(f"過去の案の {i} 行目が壊れています: {path}（{e}）") from e
        if isinstance(d, dict) and isinstance(d.get("title"), str):
            out.append(d)
    return out


def _similar(a: str, b: str) -> float:
    x, y = norm(a, True), norm(b, True)
    if not x or not y:
        return 0.0
    return difflib.SequenceMatcher(None, x, y).ratio()


def check(cands: list[dict], refs: list[dict], past: list[dict],
          uploaded: list[dict] = ()) -> tuple[list[dict], list[str]]:
    """案ごとの文字数と、記録を止める問題（problems）。uploaded はチャンネルに上がっている全タイトル（参考と同じ動画は除いて見る）。"""
    rows, problems = [], []
    ref_ids = {r["番号"] for r in refs}
    ref_urls = {r["URL"] for r in refs}
    uploaded = [u for u in uploaded if u.get("url") not in ref_urls]
    seen: dict[str, int] = {}
    for i, c in enumerate(cands, 1):
        t = c["title"]
        b = body(t)
        rows.append({"no": i, "title": t, "body_chars": len(b), "total_chars": len(t), "hashtags": len(hashtags(t))})
        nt = norm(t)
        if not nt:
            problems.append(f"案 {i}: 本文がありません")
            continue
        if len(t) > TITLE_MAX:
            problems.append(f"案 {i}: ハッシュタグ込みで {len(t)} 字（YouTube の上限 {TITLE_MAX} 字を超える）")
        if nt in seen:
            problems.append(f"案 {i}: 案 {seen[nt]} と同じです")
        seen.setdefault(nt, i)
        for r in refs:
            if nt == norm(r["タイトル"]):
                problems.append(f"案 {i}: 参考 {r['番号']} の丸写しです（{r['タイトル']}）")
            elif (s := _similar(t, r["タイトル"])) >= SIMILAR:
                problems.append(f"案 {i}: 参考 {r['番号']} とほぼ同じです（似ている度 {s:.2f}: {r['タイトル']}）")
        for u in uploaded:
            if nt == norm(u["title"]):
                problems.append(f"案 {i}: チャンネルに上がっている動画と同じです（{u['title']}・{u.get('url', '')}）")
            elif (s := _similar(t, u["title"])) >= SIMILAR:
                problems.append(f"案 {i}: チャンネルに上がっている動画とほぼ同じです（似ている度 {s:.2f}: {u['title']}・"
                                f"{u.get('url', '')}）")
        for p in past:
            if nt == norm(p["title"]):
                problems.append(f"案 {i}: {p.get('date', '?')} に出した案と同じです（{p['title']}）")
            elif (s := _similar(t, p["title"])) >= SIMILAR:
                problems.append(f"案 {i}: {p.get('date', '?')} に出した案とほぼ同じです（似ている度 {s:.2f}: {p['title']}）")
        for ref in c.get("refs") or []:
            if str(ref) not in ref_ids:
                problems.append(f"案 {i}: 参考の番号 {ref} は参考.tsv にありません")
    return rows, problems


def load_proposal(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise RyousanError(f"案のファイルがありません: {path}")
    except (ValueError, IsADirectoryError, PermissionError) as e:
        raise RyousanError(f"案のファイルが JSON として読めません: {path}（{e}）") from e
    cands = d.get("candidates") if isinstance(d, dict) else None
    if not isinstance(cands, list) or not cands or not all(isinstance(c, dict) and isinstance(c.get("title"), str)
                                                          for c in cands):
        raise RyousanError(f"案のファイルに candidates（title を持つオブジェクトの配列）がありません: {path}")
    rec = d.get("recommended")
    if rec is not None and (not isinstance(rec, int) or isinstance(rec, bool) or not 1 <= rec <= len(cands)):
        raise RyousanError(f"recommended は案の番号（1〜{len(cands)}）で書いてください: {rec!r}")
    return d


def append_past(path: Path, d: dict, now: dt.datetime) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    date = now.strftime("%Y-%m-%d")
    batch = now.strftime("%Y%m%d-%H%M%S")
    with path.open("a", encoding="utf-8", newline="\n") as f:
        for i, c in enumerate(d["candidates"], 1):
            f.write(json.dumps({"date": date, "batch": batch, "topic": d.get("topic") or "", "title": c["title"],
                                "recommended": d.get("recommended") == i}, ensure_ascii=False) + "\n")
    return len(d["candidates"])


# --- 入口 ---

def same_kind(entries: list[dict], key: str, kind: str) -> tuple[list[dict], str]:
    """再生数の分析の仕分け（analytics/<チャンネル>/分類.json）で、同じカテゴリの動画だけを残す。仕分けに無い動画はタイトルで決める。"""
    try:
        from . import analytics, domain
    except ImportError:
        # 再生数の分析とチャンネルの分野（段 C6b・C6c）を写すまでは、カテゴリで絞らない
        return entries, f"カテゴリで絞っていない（{len(entries)} 本。再生数の分析がまだ AviUtl2 版に無い）"
    dom = domain.for_channel(key)
    dom.require_kind(kind, "--kind")
    try:
        cls = analytics.read_json(analytics.ch_dir(key) / analytics.CLASS, {}).get("videos") or {}
    except RyousanError:
        cls = {}
    keep = []
    for e in entries:
        c = cls.get(e.get("id")) or {}
        k = c.get("kind") if c else analytics.title_kind(_clean(e.get("title") or ""), None, (), dom)
        if k == kind:
            keep.append(e)
    how = "再生数の分析の仕分け" if cls else "タイトルから推定（再生数の分析の仕分けがまだ無い）"
    return keep, f"{dom.label(kind)}だけ {len(keep)} / {len(entries)} 本（{how}）"


def _cmd_fetch(ch: Channel, kind: str | None = None) -> int:
    ref = ch.dir / REF_NAME
    try:
        entries, retried = fetch_entries(ch.url)
    except FetchFailed as e:
        refs = read_refs(ref) if ref.is_file() else []
        if refs:
            print(f"取得に失敗しました: {e}\n参考は更新していません。保存済みの参考（取得日時 {refs[0]['取得日時']}・"
                  f"{len(refs)} 本）を使えます。古い可能性があります: {ref}")
            return 3
        print(f"エラー: 取得に失敗しました: {e}\n保存済みの参考もありません（{ref}）", file=sys.stderr)
        return 1
    fetched_at = dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S%z")
    total = len(entries)
    n_uploaded = write_uploaded(ch.dir / UPLOADED_NAME, entries, fetched_at)
    kind_note = None
    if kind:
        entries, kind_note = same_kind(entries, ch.key, kind)
    rows, unknown = select_rows(entries, ch.min_views, fetched_at)
    write_tsv(ref, rows)
    refs = read_refs(ref)
    past = read_past(ch.dir / PAST_NAME)
    print(f"チャンネル: {ch.key}（{ch.origin}）")
    print(f"取り直し: {'あり（1 回目の原因: ' + retried + '）' if retried else 'なし'}")
    print(f"取得総数: {total}")
    if kind_note:
        print(f"カテゴリ: {kind_note}")
    print(f"{ch.min_views} 再生以上: {len(rows)}")
    print(f"再生数不明（除外）: {unknown}")
    print(f"参考: {ref}")
    print(f"取得日時: {fetched_at}")
    print(f"タイトルの決まり（パックの文書）: {ch.guide if ch.guide else 'なし'}")
    print(f"過去に出した案: {len(past)} 件（{ch.dir / PAST_NAME}）")
    print(f"チャンネルのタイトル（案の被りの検査に使う。再生数・カテゴリによらず全部）: {n_uploaded} 本（{ch.dir / UPLOADED_NAME}）")
    print(f"傾向（{ch.min_views} 再生以上 {len(rows)} 本）:")
    for line in trends(refs):
        print(f"  {line}")
    print("注: 再生数は YouTube が丸めた概数（上位 2 桁）。並び順はショートタブの順（1 が最新）。傾向は相関で、因果ではない")
    return 0


def _cmd_past(ch: Channel) -> int:
    past = read_past(ch.dir / PAST_NAME)
    print(f"チャンネル: {ch.key}（{ch.origin}）  過去に出した案: {len(past)} 件（{ch.dir / PAST_NAME}）")
    for p in past:
        mark = "★" if p.get("recommended") else "  "
        print(f"{mark} {p.get('date', '?')}  [{p.get('topic', '')}]  {p['title']}")
    return 0


def _cmd_propose(ch: Channel, path: Path, dry_run: bool) -> int:
    d = load_proposal(path)
    refs = read_refs(ch.dir / REF_NAME)
    if not refs:
        raise RyousanError(f"参考がありません（{ch.dir / REF_NAME}）。先に fetch を流してください")
    past = read_past(ch.dir / PAST_NAME)
    uploaded, at = read_uploaded(ch.dir / UPLOADED_NAME)
    rows, problems = check(d["candidates"], refs, past, uploaded)
    print(f"チャンネル: {ch.key}（{ch.origin}）")
    if at is None:
        print(f"被りの検査: 参考 {len(refs)} 本・過去の案 {len(past)} 件。チャンネルのタイトルの一覧が無いので、チャンネルに"
              f"上がっている動画とは比べていません（fetch を流すと取ります: {ch.dir / UPLOADED_NAME}）")
    else:
        print(f"被りの検査: 参考 {len(refs)} 本・チャンネルのタイトル {len(uploaded)} 本（取得日時 {at}）・過去の案 {len(past)} 件")
    print("| 案 | 本文の字数 | 全体の字数 | ハッシュタグ | タイトル |")
    print("|---|---|---|---|---|")
    for r in rows:
        star = "（推奨）" if d.get("recommended") == r["no"] else ""
        print(f"| {r['no']}{star} | {r['body_chars']} | {r['total_chars']} | {r['hashtags']} | {r['title'].replace('|', '／')} |")
    if problems:
        print(f"\n記録していません。直す点 {len(problems)} 件:")
        for p in problems:
            print(f"- {p}")
        return 3
    if dry_run:
        print("\n検査は通りました（--dry-run なので記録していません）")
        return 0
    n = append_past(ch.dir / PAST_NAME, d, dt.datetime.now().astimezone())
    print(f"\n検査は通りました。過去の案に {n} 件を記録しました: {ch.dir / PAST_NAME}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="ショートのタイトル案の材料（参考の取得・案の検査と記録）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("fetch", "past", "propose"):
        s = sub.add_parser(name)
        s.add_argument("--pack", help="channel を読む素材パックの名前（channel を持つパックが複数あるとき）")
        s.add_argument("--channel", help="投稿先チャンネルの ID か URL（その回だけ。パックからも作業フォルダからも決まらないときだけ覚える）")
        if name == "fetch":
            s.add_argument("--min-views", type=int, help=f"参考にする再生数の下限（既定はパックの min_views か {DEFAULT_MIN_VIEWS}）")
            s.add_argument("--kind", help="作る動画のカテゴリ（同じカテゴリの動画だけを参考にする）。分野の型"
                                          "（pack.json の domain.kinds。domain の無いパックは trivia・server）")
        if name == "propose":
            s.add_argument("file", help="案の JSON")
            s.add_argument("--dry-run", action="store_true", help="検査だけして記録しない")
    a = ap.parse_args(argv)
    utf8_console()
    try:
        ch = resolve_channel(a.pack, a.channel, getattr(a, "min_views", None))
        if a.cmd == "fetch":
            ytdlp_command()
            return _cmd_fetch(ch, a.kind)
        if a.cmd == "past":
            return _cmd_past(ch)
        return _cmd_propose(ch, Path(a.file), a.dry_run)
    except AskChannel as e:
        print(f"チャンネルが決まりません: {e}", file=sys.stderr)
        return 2
    except RyousanError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
