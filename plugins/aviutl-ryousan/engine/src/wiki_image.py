"""小ネタの画像を Minecraft Wiki から取る（手作業の量産と同じ取り方。YMM4 版 P53。写した: 決定 P26）。

使い方:
  python -m src.wiki_image find <ページ名>               # /w/<ページ名> を 1 回読み、載っている画像のファイル名と本文を出す
  python -m src.wiki_image get <ファイル名> --page <ページ名> [--scale N] [--pack <名前>]
                                                         # /images/<ファイル名> を取り、パックの assets/image/wiki に置いて assets.json に出典を書く

取り方（手作業で作っていたころの台本 4 本の記録とメモの取得の決まり）:
  - User-Agent は Claude-User。ブラウザを装わない。1 件ずつ、前の取得から 3 秒以上空ける（記録は作業フォルダの _out/wiki）。
  - 組み立てる URL は https://minecraft.wiki/w/<ページ名> と https://minecraft.wiki/images/<ファイル名> の 2 つだけ。
    robots.txt が全員に禁止している File:・Special:・User: などの名前空間と ? 付きの URL は組み立てない。
  - 403・429 は回避せず止める（終了コード 3）。取り直しもしない。
  - GIF は最初のコマ（名前に _f0）、小さいアイコンは最近傍で整数倍に拡大（名前に _x<N>。長い辺が 320px 前後になる倍率）。
    保存名は wiki_<元の名前>.png（括弧を除き、空白は _）。
終了コード: 0 = 済み、1 = エラー（404 を含む）、3 = 403・429 で止めた。
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import io
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PIL import Image

from . import config
from .config import load_json, save_json
from .console import utf8_console
from .errors import RyousanError

BASE = "https://minecraft.wiki"
USER_AGENT = "Claude-User"
MIN_INTERVAL_SEC = 3.0
TIMEOUT_SEC = 30
TARGET_SIDE = 320
IMAGE_DIR = "assets/image/wiki"
IMAGE_EXT = (".png", ".gif", ".jpg", ".jpeg", ".webp")
LICENSE = ("Minecraft Wiki の画像（ゲームの画面・アイコン）。サイトの本文は CC BY-NC-SA 3.0。画像ごとの条件は File: ページが "
           "robots.txt で禁止のため読んでいない。Mojang の権利は未確認")
DENIED_NAMESPACES = ("file", "special", "user", "bucket", "bucket_talk", "user_talk", "file_talk")


class WikiStopped(RyousanError):
    """403・429。回避せずに止める（YMM4 版 P53）。"""


class WikiNotFound(RyousanError):
    pass


@dataclass
class Response:
    status: int
    url: str
    body: bytes
    location: str | None = None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # 転送先が禁止の場所でも黙って付いて行かない
        return None


def urllib_get(url: str) -> Response:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=TIMEOUT_SEC) as r:
            return Response(r.status, url, r.read())
    except urllib.error.HTTPError as e:
        return Response(e.code, url, b"", e.headers.get("Location"))
    except urllib.error.URLError as e:
        raise RyousanError(f"Minecraft Wiki につながりません: {e.reason}（{url}）") from e


def _state_dir() -> Path:
    return config.out_dir() / "wiki"


def allowed_page(page: str) -> bool:
    ns = page.split(":", 1)[0].strip().lower().replace(" ", "_") if ":" in page else ""
    return bool(page.strip()) and ns not in DENIED_NAMESPACES and "?" not in page and "#" not in page and "/" not in page


def page_url(page: str) -> str:
    if not allowed_page(page):
        raise RyousanError(f"ページ名 {page!r} は取れません（File:・Special: などの名前空間と ? / # は robots.txt で禁止か、"
                             f"ページの名前ではない）。モブやブロックのページ名（例: Goat）を指定してください")
    return f"{BASE}/w/{urllib.parse.quote(page.strip().replace(' ', '_'))}"


def image_url(file_name: str) -> str:
    name = file_name.strip().replace(" ", "_")
    if not name or "/" in name or "?" in name or "#" in name or Path(name).suffix.lower() not in IMAGE_EXT:
        raise RyousanError(f"画像のファイル名 {file_name!r} が使えません（例: Goat_JE1_BE1.png）")
    return f"{BASE}/images/{urllib.parse.quote(name)}"


class Client:
    """1 件ずつ、前の取得から MIN_INTERVAL_SEC 以上空けて取る。前の取得の時刻は作業フォルダに残すので、別の実行の間でも空く。"""

    def __init__(self, http: Callable[[str], Response] = urllib_get, state_dir: Path | None = None,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep):
        self.http, self.clock, self.sleep = http, clock, sleep
        self.state_dir = Path(state_dir) if state_dir is not None else _state_dir()

    def _wait(self) -> None:
        p = self.state_dir / "last_request.txt"
        try:
            last = float(p.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return
        rest = MIN_INTERVAL_SEC - (self.clock() - last)
        if rest > 0:
            self.sleep(rest)

    def get(self, url: str) -> Response:
        self._wait()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        try:
            r = self.http(url)
        finally:
            (self.state_dir / "last_request.txt").write_text(f"{self.clock():.3f}", encoding="utf-8")
        with (self.state_dir / "requests.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"at": dt.datetime.now().isoformat(timespec="seconds"), "url": url, "status": r.status},
                               ensure_ascii=False) + "\n")
        if r.status in (403, 429):
            raise WikiStopped(f"Minecraft Wiki が {r.status} を返したので止めました（回避・取り直しはしません）: {url}")
        return r


# --- ページ ---

_IMG_RE = re.compile(r"/images/(?:thumb/)?([^/\"'?#\s<>]+?\.(?:png|gif|jpe?g|webp))", re.I)
_DROP_RE = re.compile(r"<(script|style|noscript)\b.*?</\1>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")


def _article(page_html: str) -> str:
    m = re.search(r'<div[^>]+class="[^"]*mw-parser-output[^"]*"', page_html)
    return _DROP_RE.sub(" ", page_html[m.start():] if m else page_html)


def image_names(page_html: str) -> list[str]:
    """記事の本文に載っている画像の名前（出てくる順）。頭のスクリプト・メニューの絵は除く。"""
    out: list[str] = []
    for m in _IMG_RE.finditer(_article(page_html)):
        n = urllib.parse.unquote(html.unescape(m.group(1)))
        if re.match(r"^\d+px-", n):  # サムネイルの名前（150px-Goat.png）は元の名前の後に出る
            continue
        if n not in out:
            out.append(n)
    return out


def page_text(page_html: str) -> str:
    body = re.sub(r"<(br|/p|/li|/tr|/h\d|/div)\b[^>]*>", "\n", _article(page_html), flags=re.I)
    text = html.unescape(_TAG_RE.sub(" ", body))
    lines = [re.sub(r"[ \t ]+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def find(page: str, client: Client | None = None) -> dict:
    client = client or Client()
    url = page_url(page)
    r = client.get(url)
    if r.status == 404:
        raise WikiNotFound(f"ページがありません（404）: {url}。英語版のページ名（例: Dried_Kelp）で指定してください")
    if r.status != 200:
        raise RyousanError(f"ページを取れませんでした（{r.status}）: {url}")
    doc = r.body.decode("utf-8", errors="replace")
    names = image_names(doc)
    pages_dir = client.state_dir / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^\w\-]+", "_", page.strip())
    text_path = pages_dir / f"{safe}.txt"
    text_path.write_text(f"{url}\n\n{page_text(doc)}\n", encoding="utf-8")
    return {"page": page, "url": url, "images": names, "text": str(text_path)}


# --- 画像 ---

def scale_for(w: int, h: int) -> int:
    return max(1, TARGET_SIDE // max(w, h, 1))


def saved_name(file_name: str, first_frame: bool, scale: int) -> str:
    stem = Path(file_name).stem.replace(" ", "_")
    stem = re.sub(r"[()]", "", stem)
    stem = re.sub(r"[^A-Za-z0-9_\-]+", "_", stem)
    stem = re.sub(r"_+", "_", stem).strip("_")
    return f"wiki_{stem}{'_f0' if first_frame else ''}{f'_x{scale}' if scale > 1 else ''}.png"


def process(data: bytes, file_name: str, scale: int | None = None) -> tuple[bytes, dict]:
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
    except Exception as e:  # Pillow は壊れた画像で様々な例外を出す
        raise RyousanError(f"画像として読めません: {file_name}（{e}）") from e
    first_frame = bool(getattr(im, "is_animated", False)) or (im.format or "").upper() == "GIF"
    if first_frame:
        im.seek(0)
    im = im.convert("RGBA")
    w, h = im.size
    n = scale if scale is not None else scale_for(w, h)
    if n < 1:
        raise RyousanError(f"--scale は 1 以上にしてください: {n}")
    if n > 1:
        im = im.resize((w * n, h * n), Image.NEAREST)
    alpha = im.getchannel("A")
    clear = sum(alpha.histogram()[:255])
    buf = io.BytesIO()
    im.save(buf, "PNG")
    how = []
    if first_frame:
        how.append("GIF の最初のコマ")
    if n > 1:
        how.append(f"最近傍で {n} 倍")
    info = {"name": saved_name(file_name, first_frame, n), "source_size": [w, h], "size": list(im.size),
            "scale": n, "first_frame": first_frame, "transparent_pct": round(100 * clear / (im.size[0] * im.size[1])),
            "processing": "・".join(how) or "なし"}
    return buf.getvalue(), info


def _target_pack(name: str | None) -> config.Pack:
    if name:
        return config.pack_named(name)
    ps = config.packs()
    if len(ps) == 1:
        return ps[0]
    raise config.ConfigError(f"素材パックが複数あります（{[p.name for p in ps]}）。--pack <名前> で置き先のパックを指定してください")


def row_for(info: dict, src_url: str, page: str | None, pack: config.Pack, today: str) -> dict:
    where = f"掲載ページ {page_url(page)}" if page else "掲載ページは指定なし"
    w, h = info["source_size"]
    return {"id": f"image/{info['name']}", "path": f"${{PACK}}/{IMAGE_DIR}/{info['name']}", "kind": "image",
            "source": f"Minecraft Wiki {src_url}（{where}。{today} に src.wiki_image が User-Agent Claude-User で取得）",
            "license": LICENSE,
            "redistribute": "internal" if pack.data.get("visibility") == "internal" else None,
            "credit": None, "checked": today,
            "note": f"元 {w}x{h}・透過 {info['transparent_pct']}%。加工: {info['processing']}（{info['size'][0]}x{info['size'][1]}）"}


def get(file_name: str, page: str | None = None, scale: int | None = None, pack_name: str | None = None,
        client: Client | None = None, today: str | None = None) -> dict:
    """取って置き、目録に書く。同じ名前の別の中身が既にあれば上書きせずに止める。"""
    client = client or Client()
    today = today or dt.date.today().isoformat()
    pack = _target_pack(pack_name)
    from . import domain
    # 組み立てと同じく、そのパックのフォーマットで作る動画のチャンネルのパックの分野で決める
    ch = config.channel_pack(pack)
    if not domain.of_pack(ch).uses("wiki_image"):
        raise RyousanError(f"素材パック {ch.name} の pack.json の domain.minecraft に wiki_image が無いので、minecraft.wiki の画像は取りません"
                             "（マイクラの題材なら wiki_image を書き足してください。ほかの分野の絵は、パックの assets/image/trivia に置いて"
                             " assets.json に出典を書きます）")
    url = image_url(file_name)
    if page is not None:
        page_url(page)  # 取る前に名前を確かめる
    r = client.get(url)
    if r.status == 404:
        hint = (f"`python -m src.wiki_image find {page}` で載っている名前を確かめてください" if page
                else "--page <ページ名> を付けて find で載っている名前を確かめてください")
        raise WikiNotFound(f"画像がありません（404）: {url}。{hint}（Special:FilePath は robots.txt で禁止なので使いません）")
    if r.status != 200:
        raise RyousanError(f"画像を取れませんでした（{r.status}）: {url}")
    data, info = process(r.body, file_name, scale)
    dest = pack.dir / IMAGE_DIR / info["name"]
    reused = False
    if dest.exists():
        if dest.read_bytes() != data:
            raise RyousanError(f"同じ名前の別の画像がパックにあります（上書きしません）: {dest}。--scale を変えるか、既にある画像を使ってください")
        reused = True
    mp = pack.dir / (pack.data.get("assets_manifest") or "assets.json")
    doc = load_json(mp, "素材の目録") if mp.is_file() else {"version": 1, "assets": []}
    doc.setdefault("assets", [])
    row = row_for(info, url, page, pack, today)
    old = next((a for a in doc["assets"] if a["path"] == row["path"]), None)
    if old is None:
        doc["assets"].append(row)
    else:
        old.update(row)
    if not reused:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    save_json(mp, doc)
    return {**info, "url": url, "page": page_url(page) if page else None, "path": str(dest), "pack": pack.name,
            "row": row["path"], "reused": reused, "manifest": str(mp)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="小ネタの画像を Minecraft Wiki から取る（User-Agent Claude-User、1 件ずつ 3 秒以上空ける）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("find", help="ページを 1 回読み、載っている画像の名前と本文の写しを出す")
    f.add_argument("page")
    g = sub.add_parser("get", help="画像を取ってパックに置き、assets.json に出典を書く")
    g.add_argument("file")
    g.add_argument("--page", help="画像が載っていたページ名（出典に書く）")
    g.add_argument("--scale", type=int, help="最近傍で拡大する倍率（既定: 長い辺が 320px 前後になる整数倍。大きい画像は 1）")
    g.add_argument("--pack", help="置き先の素材パックの名前（パックが 1 つなら要らない）")
    a = ap.parse_args(argv)
    utf8_console()
    try:
        if a.cmd == "find":
            r = find(a.page)
            print(f"ページ: {r['url']}\n本文の写し: {r['text']}\n載っている画像（{len(r['images'])} 件。上ほど記事の頭に近い）:")
            for i, n in enumerate(r["images"], 1):
                print(f"  {i:2d}. {n}{'  ← 子ども（Baby）の絵' if n.lower().startswith('baby_') else ''}")
            return 0
        r = get(a.file, a.page, a.scale, a.pack)
        print(f"{'既にある同じ画像を使う' if r['reused'] else '置いた'}: {r['path']}（パック {r['pack']}）\n"
              f"  元: {r['url']}" + (f"（{r['page']}）" if r["page"] else "") +
              f"\n  大きさ: {r['source_size'][0]}x{r['source_size'][1]} → {r['size'][0]}x{r['size'][1]}、加工: {r['processing']}、"
              f"透過 {r['transparent_pct']}%\n  目録: {r['manifest']} の {r['row']}\n  台本の images の file: {r['name']}")
        return 0
    except WikiStopped as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 3
    except RyousanError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
