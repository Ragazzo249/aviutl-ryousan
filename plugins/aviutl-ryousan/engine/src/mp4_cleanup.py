"""投稿が済んだ mp4 のうち、プラグインが量産して書き出したものだけを消す（YMM4 版 P377〜P382）。

入口は `python -m src.upload cleanup` と、`python -m src.upload post` の終わり（投稿の設定の mp4_after_upload が delete のとき）。
消すのは、次の全部を確かめられた mp4 だけ。1 つでも確かめられなければ残して、理由を出す。
  - 書き出しの記録（src.export_log）に、そのファイルと、投稿した中身の sha256 がある。今の中身も同じ
  - 書き出し元の .aup2 が、build（src.build）の作った記録のある量産の .aup2 で、今も残っている（書き出し直せる）
  - 上げたチャンネルの全部で、YouTube の取り込みが終わっている（uploadStatus が processed）。非公開に固定された疑いが無い
  - この PC から上げられるほかのチャンネルに、上げる予定が無い（cross_post が forbid か、利用者が --last で答えた）
  - 作業フォルダの .aup2 が素材に使っていない
同じ動画の中間の mp4（書き出しの記録にある、_out/<名前>/ の下の試し書き出しと、src.frames の書き出し）も一緒に消す。
消した日時・ファイル・バイト数は、投稿の記録のその行の mp4_deleted に残す。
"""
from __future__ import annotations

import datetime as dt
import re
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from . import config, export_log, upload, youtube
from .errors import RyousanError

NEXT = "次の投稿の終わりか `python -m src.upload cleanup` で、もう一度確かめます"


@dataclass
class Item:
    file: Path
    row: dict                       # この mp4 の最後の投稿
    entry: dict | None = None       # 書き出しの記録。あれば、プラグインが書き出した mp4
    why: str = ""                   # 残す理由（空なら消す・消した）
    group: str = ""                 # 理由の種類（まとめて数えるとき）
    hint: str = ""                  # 次にすること（時間がたてば消せる理由なら NEXT）
    bytes: int = 0
    done: bool = False              # 前に消してある（中間の mp4 だけを見る）
    videos: list[tuple[str, str]] = field(default_factory=list)   # 確かめる (チャンネル ID, 動画 ID)
    until: dt.datetime | None = None
    parts: list[dict] = field(default_factory=list)               # 中間の mp4 {"file", "bytes"}
    stuck: list[str] = field(default_factory=list)

    def keep(self, group: str, detail: str = "", hint: str = "") -> None:
        self.group, self.why, self.hint = group, group + detail, hint


def _mb(n: int) -> str:
    return f"{n / 1e6:.1f} MB"


def _reason(e: OSError) -> str:
    return e.strerror or type(e).__name__


def latest_by_file(log: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for r in log:
        if r.get("video_id") and r.get("file"):
            out[export_log.norm(r["file"])] = r
    return out


class Exports:
    """書き出しの記録の索引（投稿も書き出しも増え続けるので、1 本ごとに全部をたどらない）。"""

    def __init__(self, posted: dict[str, dict]):
        self.by_sha: dict[str, list[dict]] = {}
        self.by_aup2: dict[str, set[str]] = {}
        self.newest: dict[str, dict] = {}
        for e in export_log.read():
            self.by_sha.setdefault(e["sha256"], []).append(e)
            if e.get("aup2_sha256"):
                self.by_aup2.setdefault(e["aup2_sha256"], set()).add(e["sha256"])
            self.newest[export_log.norm(e["file"])] = e
        # 残っている書き出しのうち、投稿したものではないもの（中間の mp4 の候補）
        self.live = {k: e for k, e in self.newest.items() if k not in posted and Path(e["file"]).is_file()}

    def find(self, file: Path, digest: str) -> dict | None:
        return export_log.find(self.by_sha.get(digest, []), file, digest)

    def same_video(self, digest: str) -> set[str]:
        """同じ中身の .aup2 から書き出した mp4 の sha256（消したあとに書き出し直して、別のチャンネルに上げた分も数えるため）。"""
        return {digest}.union(*(self.by_aup2.get(e.get("aup2_sha256"), ()) for e in self.by_sha.get(digest, [])))


def _offline(it: Item, posts: dict[str, list[dict]], ex: Exports, s: dict, chans: list[tuple[str, str]] | str) -> None:
    """ネットに出ずに分かる条件。消せない理由が見つかれば it.why に入れる。"""
    digest = it.row.get("sha256") or ""
    it.entry = ex.find(it.file, digest)
    if it.entry is None:
        return it.keep("投稿した中身が、プラグインの書き出しの記録と違う" if export_log.norm(it.file) in ex.newest else
                       "プラグインが書き出した記録が無い（利用者の mp4 か、記録を始める前の書き出し）")
    if not it.entry.get("made_by"):
        return it.keep("量産の記録が無い（エンジンが組んだものではない .aup2 からの書き出し）")
    rows = sorted((r for d in ex.same_video(digest) for r in posts.get(d, ())), key=lambda r: r["_n"])
    try:
        it.until = max(upload.parse_iso(r["at"]) for r in rows)
    except (KeyError, ValueError, TypeError, AttributeError):
        return it.keep("いつ上げたかが投稿の記録から読めない")
    if it.done:
        return
    if not Path(it.entry["aup2"]).is_file():
        return it.keep("書き出し元の .aup2 が無い（消すと書き出し直せない）")
    if any(not r.get("channel_id") for r in rows):
        return it.keep("どのチャンネルに上げたかが投稿の記録に無い")
    newest = {r["channel_id"]: r for r in rows}
    if any(r.get("locked") for r in newest.values()):
        return it.keep("YouTube が非公開に変えたか、受け付けなかった投稿がある（上げ直しに要ることがある）")
    if isinstance(chans, str):
        return it.keep("ほかに上げるチャンネルがあるかを確かめられない", f"（{chans}）", NEXT)
    if not any(r.get("no_more_channels") for r in rows):
        for cid, name in chans:
            rule = upload.for_channel(s, cid)["cross_post"]
            if cid in newest or rule == "forbid":
                continue
            return it.keep("ほかのチャンネルに上げるかもしれない",
                           f"（{name} にまだ上げていない。cross_post が {rule}）",
                           f"もう上げないなら `python -m src.upload cleanup \"{it.file}\" --last`")
    it.videos = [(cid, r["video_id"]) for cid, r in newest.items()]


def _online(items: list[Item], http, clock) -> None:
    """YouTube の取り込みが終わっているか。チャンネルごとにまとめて聞く（50 本ごとに 1 単位）。"""
    states: dict[str, dict | str] = {}
    for cid in sorted({c for it in items for c, _ in it.videos}):
        ids = sorted({v for it in items for c, v in it.videos if c == cid})
        try:
            states[cid] = youtube.Api(http, now=clock, channel_id=cid).upload_states(ids)
        except RyousanError as e:
            states[cid] = str(e)
    for it in items:
        for cid, vid in it.videos:
            got = states[cid]
            if isinstance(got, str):
                it.keep("YouTube の取り込みを確かめられない", f"（{got}）", NEXT)
                break
            st = got.get(vid)
            if st is None:
                it.keep("YouTube に動画が見つからない", f"（{vid}）")
                break
            if st["upload"] in ("failed", "rejected", "deleted") or st["processing"] == "failed":
                it.keep("YouTube の取り込みに失敗している", f"（{vid}: {st['why'] or st['upload']}）")
                break
            # terminated は「処理の情報がもう無い」。uploadStatus が processed なら取り込みは終わっている
            if st["upload"] != "processed" or st["processing"] not in (None, "succeeded", "terminated"):
                it.keep("YouTube がまだ処理中", hint=NEXT)
                break


class Projects:
    """作業フォルダの .aup2 が使っている mp4。消す mp4 があるときに、全部を 1 回だけ読む。"""

    def __init__(self):
        self.used: dict[str, list[tuple[str, Path]]] | None = None

    def using(self, mp4: Path) -> Path | None:
        """mp4 を使う .aup2。フォルダのつなぎ（ジャンクション）でパスが違っても見落とさないよう、フォルダ名とファイル名で比べる。"""
        if self.used is None:
            self.used = {}
            for p in config.workspace_dir().rglob("*.aup2"):
                for parent, name in _mp4_refs(p.read_bytes()) if p.is_file() else ():
                    self.used.setdefault(name, []).append((parent, p))
        mine = mp4.parent.name.lower()
        return next((p for parent, p in self.used.get(mp4.name.lower(), []) if parent in ("", mine)), None)


def _mp4_refs(raw: bytes) -> set[tuple[str, str]]:
    """.aup2 の「ファイル=」の値のうち .mp4 で終わるものの (フォルダ名, ファイル名)。"""
    out = set()
    for line in raw.decode("utf-8", errors="replace").splitlines():
        if line.startswith("ファイル=") and line.lower().endswith(".mp4"):
            parts = re.split(r"[\\/]", line[len("ファイル="):].lower())
            out.add((parts[-2] if len(parts) > 1 else "", parts[-1]))
    return out


def _intact(file: Path, digest: str) -> bool:
    """中身が記録のままか。確かめている間に書き換わったときも False。"""
    a = file.stat()
    same = export_log.sha256(file) == digest
    b = file.stat()
    return same and (a.st_size, a.st_mtime_ns) == (b.st_size, b.st_mtime_ns)


def _parts(it: Item, live: dict[str, dict], projects: Projects) -> list[dict]:
    """同じ動画の中間の mp4。最後の投稿より前に書き出し、中身が記録のままのものだけ。live は残っている書き出し（投稿したものは除く）。"""
    main, work = export_log.norm(it.entry["aup2"]), Path(export_log.norm(config.out_dir() / Path(it.entry["aup2"]).stem))
    out = []
    for key, e in live.items():
        src = export_log.norm(e["aup2"])
        if not (Path(key).is_relative_to(work)
                or (e.get("by") == "src.frames" and (src == main or Path(src).is_relative_to(work)))):
            continue
        f = Path(e["file"])
        try:
            if (upload.parse_iso(e["at"]) <= it.until and Path(src).is_file() and f.stat().st_size == e.get("bytes")
                    and projects.using(f) is None and _intact(f, e["sha256"])):
                out.append({"file": str(f), "bytes": e["bytes"]})
        except FileNotFoundError:
            continue
        except OSError as err:
            it.stuck.append(f"{f.name}（{_reason(err)}）")
        except (ValueError, TypeError):
            continue
    return out


def _remove(it: Item, stamp: str) -> None:
    gone: list[dict] = []
    if not it.done:
        try:
            it.file.unlink()
        except FileNotFoundError:
            return it.keep("もう無い")
        except OSError as e:
            return it.keep("消せない（ほかのソフトが開いているなど）", f": {_reason(e).rstrip('。')}", NEXT)
    for p in it.parts:
        try:
            Path(p["file"]).unlink()
            gone.append({**p, "at": stamp})
        except FileNotFoundError:
            pass
        except OSError as e:
            it.stuck.append(f"{Path(p['file']).name}（{_reason(e)}）")
    it.parts = gone
    if it.done and not gone:
        return
    key, digest = export_log.norm(it.file), it.row.get("sha256")

    def fix(r: dict) -> None:
        d = r.get("mp4_deleted") or {"at": stamp, "file": str(it.file), "bytes": it.bytes, "aup2": it.entry["aup2"]}
        if gone:
            d["intermediate"] = [*(d.get("intermediate") or []), *gone]
        r["mp4_deleted"] = d
    try:
        upload.rewrite_log(lambda r: r.get("video_id") and r.get("file") and r.get("sha256") == digest
                           and export_log.norm(r["file"]) == key, fix, "mp4 は消しました")
    except (RyousanError, OSError) as e:
        raise RyousanError(f"{it.file}（{_mb(it.bytes)}）は消しましたが、投稿の記録に残せませんでした: {e}") from e


def sweep(s: dict, *, only: Path | None = None, dry_run: bool = False, http=None, clock=time.time) -> list[Item]:
    """投稿の記録の mp4 を 1 本ずつ確かめ、消してよいものを消す。ファイルの無いものは返さない。"""
    log = upload.read_log()
    latest = latest_by_file(log)
    ex = Exports(latest)
    posts: dict[str, list[dict]] = {}
    for n, r in enumerate(log):
        if r.get("video_id"):
            posts.setdefault(r.get("sha256"), []).append({**r, "_n": n})  # _n は投稿の順
    try:
        youtube.tokens()
        chans: list[tuple[str, str]] | str = upload.known_channels(s)
    except RyousanError as e:
        chans = str(e)
    items = []
    for key, row in latest.items():
        if only is not None and key != export_log.norm(only):
            continue
        it = Item(Path(row["file"]), row, done=bool(row.get("mp4_deleted")))
        if not it.done and not it.file.is_file():
            continue
        it.bytes = row["mp4_deleted"].get("bytes") or 0 if it.done else it.file.stat().st_size
        _offline(it, posts, ex, s, chans)
        items.append(it)
    _online([it for it in items if it.videos and not it.why], http, clock)
    projects = Projects()
    stamp = dt.datetime.fromtimestamp(clock()).astimezone().isoformat(timespec="seconds")
    for it in items:
        if it.why:
            continue
        try:
            if not it.done:
                used = projects.using(it.file)
                if used is not None:
                    it.keep("ほかの .aup2 が素材に使っている", f"（{used}）")
                    continue
                if not _intact(it.file, it.row["sha256"]):
                    it.keep("投稿したあとに中身が変わっている")
                    continue
            it.parts = _parts(it, ex.live, projects)
        except OSError as e:
            it.keep("読めない（ほかのソフトが開いているなど）", f": {_reason(e)}", NEXT)
            continue
        if not dry_run:
            _remove(it, stamp)
    return [it for it in items if not it.done or it.parts or it.stuck]


def _size(it: Item) -> int:
    return (0 if it.done else it.bytes) + sum(p["bytes"] for p in it.parts)


def _gone_text(it: Item) -> str:
    parts = f"中間の mp4 {len(it.parts)} 本・{_mb(sum(p['bytes'] for p in it.parts))}" if it.parts else ""
    if it.done:
        return f"{it.file.name} の{parts}"
    return f"{it.file.name}（{_mb(it.bytes)}" + (f"、{parts} も" if parts else "") + "）"


def _stuck_text(it: Item) -> str:
    return f"中間の mp4 {len(it.stuck)} 本は消せませんでした: {'、'.join(it.stuck)}。{NEXT}"


def after_post(mp4: Path, *, http=None, clock=time.time, say=print) -> None:
    """投稿の終わりの片づけ。何が起きても投稿は成功のまま（片づけは次の機会にやり直せる）。"""
    try:
        items = sweep(upload.load_settings()[0], http=http, clock=clock)
    except Exception as e:  # noqa: BLE001
        say(f"mp4: 片づけの途中で止まりました（{type(e).__name__}: {e}）。投稿は済んでいます。{NEXT}")
        return
    key = export_log.norm(mp4)
    mine = [it for it in items if export_log.norm(it.file) == key]
    for it in mine:
        if it.why:
            say(f"mp4: 残しました: {it.why}" + (f"。{it.hint}" if it.hint else ""))
        else:
            say(f"mp4: 消しました: {_gone_text(it)}。要るときは {it.entry['aup2']} から書き出し直せます")
        if it.stuck:
            say(f"  {_stuck_text(it)}")
    rest = [it for it in items if it not in mine]
    gone = [it for it in rest if not it.why and (not it.done or it.parts)]
    if gone:
        say(f"前の投稿の mp4 を消しました（{_mb(sum(map(_size, gone)))}）: " + "、".join(map(_gone_text, gone)))
    # 記録を始める前の mp4 と利用者の mp4 は毎回残るので、ここでは数えない（cleanup には出る）
    kept = Counter(it.group for it in rest if it.why and it.entry)
    if kept:
        say("前の投稿の mp4 を残しています: " + "、".join(f"{g} {n} 本" for g, n in kept.items())
            + "（1 本ずつの理由は `python -m src.upload cleanup --dry-run`）")


def run(mp4: Path | None, *, last: bool = False, dry_run: bool = False, http=None, clock=time.time, say=print) -> int:
    s, _ = upload.load_settings()
    if last and (mp4 is None or dry_run):
        raise RyousanError("--last は、ほかのチャンネルに上げないと決めた mp4 を 1 本ずつ、--dry-run を付けずに渡してください")
    if last:
        _answer_last(mp4, say)
    on = s["mp4_after_upload"] == "delete"
    if not on:
        say("投稿の設定の mp4_after_upload が keep（残す）なので、消しません"
            + ("。消す設定にしたときの見込み:" if dry_run else "（変えるときは「setup して」の投稿の設定で）"))
        if not dry_run:
            return 0
    items = sweep(s, only=mp4, dry_run=dry_run, http=http, clock=clock)
    if mp4 is not None and not items:
        raise RyousanError(deleted_note(mp4) or (f"投稿の記録に無い mp4 です: {mp4}" if mp4.is_file() else f"mp4 がありません: {mp4}"))
    gone = [it for it in items if not it.why and (not it.done or it.parts)]
    say(f"{'消す' if dry_run else '消した'} mp4: {len(gone)} 本・{_mb(sum(map(_size, gone)))}" + ("（dry-run: 消していません）" if dry_run else ""))
    for it in gone:
        say(f"  {_gone_text(it)}")
    for it in items:
        if it.stuck:
            say(f"  注意: {it.file.name}: {_stuck_text(it)}")
    kept = [it for it in items if it.why]
    if kept:
        say(f"残した mp4: {len(kept)} 本・{_mb(sum(it.bytes for it in kept))}")
    for it in kept:
        if it.entry or mp4 is not None:
            say(f"  {it.file.name}: {it.why}" + (f"。{it.hint}" if it.hint and it.hint != NEXT else ""))
    if mp4 is None:
        for g, n in Counter(it.group for it in kept if not it.entry).items():
            say(f"  {n} 本: {g}")
    if gone:
        say(".aup2 は残っています。mp4 が要るときは `python -m src.export \"<.aup2>\"` で書き出し直せます")
    return 0


def _answer_last(mp4: Path, say) -> None:
    key = export_log.norm(mp4)
    row = latest_by_file(upload.read_log()).get(key)
    if row is None:
        raise RyousanError(f"投稿の記録に無い mp4 です: {mp4}")
    upload.rewrite_log(lambda r: r.get("video_id") == row["video_id"], lambda r: r.update(no_more_channels=True),
                       "答えは受け取りました")
    say(f"ほかのチャンネルには上げないと記録しました: {mp4.name}")


def deleted_note(mp4: Path) -> str | None:
    """投稿のあとに消した mp4 なら、いつ・なぜ消したかと戻し方。"""
    try:
        row = latest_by_file(upload.read_log()).get(export_log.norm(mp4))
    except (RyousanError, OSError):
        return None
    d = (row or {}).get("mp4_deleted")
    if not d:
        return None
    aup2 = Path(d.get("aup2") or mp4.with_suffix(".aup2"))
    back = f"要るときは `python -m src.export \"{aup2}\"` で書き出し直せます" if aup2.is_file() else f"書き出し元の .aup2 も今はありません（{aup2}）"
    return f"この mp4 は、投稿（{row.get('url')}）が済んだので {d.get('at')} に消しました（投稿の設定の mp4_after_upload）。{back}"


def waiting() -> tuple[int, int]:
    """(投稿済みで、書き出しと量産の記録があり、まだ残っている mp4 の本数, バイト数)。ネットには出ない（点検の表）。"""
    entries, n, size = export_log.read(), 0, 0
    for row in latest_by_file(upload.read_log()).values():
        f = Path(row["file"])
        e = export_log.find(entries, f, row.get("sha256") or "")
        if e and e.get("made_by") and not row.get("mp4_deleted") and f.is_file():
            n, size = n + 1, size + f.stat().st_size
    return n, size


if __name__ == "__main__":
    sys.exit("python -m src.upload cleanup で流してください")
