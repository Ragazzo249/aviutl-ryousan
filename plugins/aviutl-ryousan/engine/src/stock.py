"""写真・映像・衛星写真・国境線・統計を、使ってよい条件と出典つきで取る（決定 P43〜P46）。

使い方:
  python -m src.stock list                                    # サービスの一覧と、鍵が入っているか
  python -m src.stock keys [--open]                           # 鍵を書くファイルを用意する（--open でメモ帳を開く。値は表示しない）
  python -m src.stock search "<語>" [--en "<英語>"] [--kind image|video] [--from pexels,commons] [-n 6] [--tall] [--allow sa,nc,nd,unknown]
                                                              # 候補を番号つきで出し、一覧画像と検索の記録（.json）を作る
  python -m src.stock get <検索の記録.json> <番号> [<番号> …] [--short-side 1080]
                                                              # 選んだものだけ落とす
  python -m src.stock map --bbox 西,南,東,北 [--layer day|night|<GIBS の名前>] [--date 2024-05-01] [--size 1920x1080]
  python -m src.stock borders --bbox 西,南,東,北 [--size 1920x1080] [--line ffffff] [--width 2] [--fill JPN=e4555a@60] [--view jpn|defacto]
                                                              # map と同じ bbox・size なら、ぴったり重なる透過 PNG と点の並び（.json）
  python -m src.stock data <指標> --countries JPN,USA [--years 2000-2024]   # 世界銀行の統計。指標は gdp などの名前か、世界銀行のコード
  python -m src.stock credits <.aup2>                         # その動画に要る表記

置き場所: 落としたものは作業フォルダの stock/（記録は stock/素材の記録.json）。投稿の説明欄の表記は、この記録から自動で入る。
検索の記録と一覧画像は _out/stock/。鍵は ${CLAUDE_PLUGIN_DATA}/stock/api_keys.json。
終了コード: 0 = 済み、1 = エラー（どのサービスからも候補が無いときも）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from . import config, stock_api as api
from .console import utf8_console
from .errors import RyousanError

GET_MAX = 10          # 選んだものだけを取るための上限（一括で落とすのはどのサービスも禁じている）
IMAGE_LIMIT = 100 << 20
VIDEO_LIMIT = 1 << 30
LONG_SIDE = 3840
TILE = (384, 216)
WORD = {"image": "画像", "video": "映像"}


def stock_dir() -> Path:
    return config.workspace_dir() / "stock"


def record_path() -> Path:
    return stock_dir() / "素材の記録.json"


def records() -> list[dict]:
    p = record_path()
    if not p.is_file():
        return []
    rows = config.load_json(p, "素材の記録 ").get("assets")
    if not isinstance(rows, list):
        raise RyousanError(f"素材の記録 {p} に assets の配列がありません")
    return rows


def record(row: dict) -> dict:
    """ほかのセッションが同時に書いても、どちらの行も残るようにする。"""
    lock = record_path().with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    end = time.monotonic() + 10
    while True:
        try:
            lock.touch(exist_ok=False)
            break
        except (FileExistsError, PermissionError):
            if time.monotonic() > end:
                raise RyousanError(f"素材の記録に書けません。ほかに流しているものが無ければ {lock} を消してください") from None
            time.sleep(0.05)
    try:
        config.save_json(record_path(), {"assets": [r for r in records() if r.get("path") != row["path"]] + [row]})
    finally:
        lock.unlink(missing_ok=True)
    return row


def record_for(path: str | Path) -> dict | None:
    from .credits import norm
    ws = config.workspace_dir()
    return next((r for r in records() if norm(str(ws / r["path"])) == norm(str(path))), None)


def rel(p: Path) -> str:
    return p.relative_to(config.workspace_dir()).as_posix()


def slug(s: str, n: int = 40) -> str:
    return re.sub(r"[^\w-]+", "_", s, flags=re.UNICODE).strip("_")[:n].strip("_") or "x"


# ---- 探す -----------------------------------------------------------------

def choose(names: str | None, kind: str, have: dict) -> tuple[list[api.Service], list[str]]:
    if names:
        out = []
        for n in names.split(","):
            s = api.SERVICES.get(n.strip().lower())
            if s is None:
                raise RyousanError(f"{n!r} というサービスはありません（{', '.join(api.SERVICES)}）")
            if kind not in s.kinds:
                raise RyousanError(f"{s.label} では{WORD[kind]}を探せません")
            if s.key and s.name not in have:
                raise RyousanError(f"{s.label} の鍵がまだ入っていません。`keys --open` で入れてください（作る所: {s.signup}）")
            out.append(s)
        return out, []
    fit = [s for s in api.SERVICES.values() if kind in s.kinds]
    return [s for s in fit if not s.key or s.name in have], [s.label for s in fit if s.key and s.name not in have]


def search(text: str, kind: str, n: int, en: str | None = None, names: str | None = None, tall: bool = False, allow=frozenset(),
           http: api.Http | None = None) -> dict:
    have, http = api.keys(), http or api.Http()
    use, skipped = choose(names, kind, have)
    notes = [f"鍵が無いので探していない: {'・'.join(skipped)}"] if skipped else []
    ja = api.Query(text, kind, n).ja
    if ja and not en and any(s.lang == "en" for s in use):
        notes.append("英語で探すサービスに日本語のまま渡した（候補が少ないときは --en で英語の語を足す）")

    def run(s: api.Service):
        q = api.Query(en if en and s.lang == "en" else text, kind, n, tall, frozenset(allow))
        try:
            return s.search(http, q, have.get(s.name, ""))
        except RyousanError as e:
            return e
        except (KeyError, TypeError, IndexError, ValueError, AttributeError) as e:
            return RyousanError(f"応答の形が思っていたものと違います（{type(e).__name__}）")
    with ThreadPoolExecutor(max(1, len(use))) as ex:
        got = list(ex.map(run, use))
    hits, fails = [], 0
    for s, r in zip(use, got):
        if isinstance(r, Exception):
            fails += 1
            notes.append(f"{s.label}: {r}")
            continue
        rows, dropped = r
        hits += [asdict(x) for x in rows]
        if dropped:
            notes.append(f"{s.label}: 使う条件がきついか分からない {dropped} 件を外した（--allow で出せる）")
        if not rows:
            notes.append(f"{s.label}: 候補なし")
    if use and fails == len(use):
        raise RyousanError("どのサービスからも取れませんでした\n" + "\n".join(f"- {x}" for x in notes))
    for i, x in enumerate(hits, 1):
        x["no"] = i
    return {"query": text, "query_en": en, "kind": kind, "at": dt.datetime.now().isoformat(timespec="seconds"), "notes": notes, "hits": hits}


def _font(size: int):
    for f in ("meiryo.ttc", "YuGothM.ttc", "msgothic.ttc"):
        try:
            return ImageFont.truetype(f, size)
        except OSError:
            continue
    return ImageFont.load_default()


def sheet(res: dict, out: Path, http: api.Http) -> Path | None:
    hits = res["hits"]
    if not hits:
        return None
    tmp = out.with_suffix("")
    tmp.mkdir(parents=True, exist_ok=True)

    def one(x: dict) -> Image.Image | None:
        if not x["preview"]:
            return None
        p = tmp / f"{x['no']}.img"
        try:
            http.download(x["preview"], p, 20 << 20)
            with Image.open(p) as im:
                return ImageOps.contain(ImageOps.exif_transpose(im).convert("RGB"), TILE)
        except (RyousanError, OSError, Image.DecompressionBombError):
            return None
    try:
        with ThreadPoolExecutor(3) as ex:
            ims = list(ex.map(one, hits))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    cols, w, h = min(4, len(hits)), TILE[0] + 12, TILE[1] + 60
    im = Image.new("RGB", (cols * w, -(-len(hits) // cols) * h), "#1c1c1c")
    d, big, small = ImageDraw.Draw(im), _font(20), _font(14)
    for k, (x, t) in enumerate(zip(hits, ims)):
        cx, cy = k % cols * w + 6, k // cols * h + 6
        if t is None:
            d.rectangle((cx, cy, cx + TILE[0], cy + TILE[1]), outline="#666666")
            d.text((cx + 12, cy + 12), "（見本を取れない）", font=small, fill="#aaaaaa")
        else:
            im.paste(t, (cx + (TILE[0] - t.width) // 2, cy + (TILE[1] - t.height) // 2))
        d.text((cx, cy + TILE[1] + 2), f"{x['no']}", font=big, fill="#ffd34d")
        d.text((cx + 34, cy + TILE[1] + 4), f"{api.SERVICES[x['service']].label}  {size_of(x)}", font=small, fill="#ffffff")
        d.text((cx + 34, cy + TILE[1] + 24), x["title"][:34], font=small, fill="#bbbbbb")
    im.save(out, quality=88)
    return out


def size_of(x: dict) -> str:
    s = f"{x['width']}×{x['height']}" if x["width"] and x["height"] else ""
    return " ".join(p for p in (s, f"{x['seconds']:.0f}秒" if x["seconds"] else "") if p)


# ---- 落とす ---------------------------------------------------------------

def pick(files: list[dict], kind: str, short_side: int) -> dict:
    """映像は短い辺が short_side 以上の中で一番小さいもの（無ければ一番大きいもの）、画像は一番大きいもの。大きさの分からないものは後回し。"""
    side = lambda f: min(f["width"], f["height"])
    if kind == "image":
        return max(files, key=lambda f: f["width"] * f["height"])
    enough = [f for f in files if side(f) >= short_side]
    return min(enough, key=side) if enough else max(files, key=side)


def finish_image(src: Path, dest: Path) -> tuple[Path, list[str], tuple[int, int]]:
    """AviUtl2 で開ける jpg か png にそろえる。"""
    try:
        with Image.open(src) as im:
            fmt, changed = im.format, []
            im.load()
            turned = im.getexif().get(0x0112, 1) != 1
            if turned:
                im = ImageOps.exif_transpose(im)
                changed.append("向き")
            if max(im.size) > LONG_SIDE:
                im = ImageOps.contain(im, (LONG_SIDE, LONG_SIDE), Image.LANCZOS)
                changed.append("縮小")
            if fmt not in ("JPEG", "PNG"):
                changed.append("形式")
            elif im.mode not in ("RGB", "RGBA", "L", "LA", "P"):
                changed.append("色の持ち方")
            if not changed:
                size, dest = im.size, dest.with_suffix(".jpg" if fmt == "JPEG" else ".png")
            else:
                alpha = im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info
                dest = dest.with_suffix(".png" if alpha or fmt == "PNG" else ".jpg")
                im = im.convert("RGBA" if alpha else "RGB")
                im.save(dest, **({} if dest.suffix == ".png" else {"quality": 95, "subsampling": 0}))
                size = im.size
    except (OSError, SyntaxError, Image.DecompressionBombError) as e:
        raise RyousanError(f"落としたファイルを画像として開けません（{type(e).__name__}）") from e
    if not changed:
        src.replace(dest)
    return dest, changed, size


def probe(p: Path) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name,pix_fmt,width,height:format=duration",
                        "-of", "json", str(p)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        d = json.loads(r.stdout or "{}")
        s = d["streams"][0]
        return {"codec": s["codec_name"], "pix": s.get("pix_fmt"), "width": s["width"], "height": s["height"],
                "seconds": float(d.get("format", {}).get("duration") or 0)}
    except (ValueError, KeyError, IndexError) as e:
        raise RyousanError("落としたファイルを映像として開けません") from e


def finish_video(src: Path, dest: Path) -> tuple[Path, list[str], dict]:
    """AviUtl2 で開ける H.264 の mp4 にそろえる。"""
    dest = dest.with_suffix(".mp4")
    m = probe(src)
    if m["codec"] == "h264" and m["pix"] in ("yuv420p", "yuvj420p") and src.suffix.lower() == ".mp4":
        src.replace(dest)
        return dest, [], m
    tmp = dest.with_name(dest.stem + ".tmp.mp4")
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?", "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                        "-c:v", "libx264", "-crf", "17", "-preset", "medium", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(tmp)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
    if r.returncode:
        tmp.unlink(missing_ok=True)
        raise RyousanError(f"mp4 に直せません: {(r.stderr or '').strip()[-200:]}")
    tmp.replace(dest)
    return dest, ["形式"], probe(dest)


def credit_line(x: dict, changed: list[str]) -> str:
    kind, title, s = WORD[x["kind"]], x["title"].strip()[:80], x["service"]
    if s == "coverr":
        return "Videos by Coverr (coverr.co)"
    if s in ("pexels", "pixabay"):
        return f"{kind}: {x['author']}（{api.SERVICES[s].label}）"
    if s == "nasa":
        return f"{kind}:「{title}」{x['author']}"
    # CC BY は、題・作者・条件・変えたことの表記を求める
    return f"{kind}:「{title}」{x['author'][:80]}、{x['license']}（{api.SERVICES[s].label}{'。' + '・'.join(changed) + 'を変更' if changed else ''}）"


def fetch(x: dict, http: api.Http, short_side: int) -> tuple[dict, bool]:
    base = stock_dir() / x["service"] / f"{slug(x['id'], 60)}_{slug(x['title'])}"
    for r in records():
        if (r.get("service"), r.get("id"), r.get("kind"), r.get("short_side")) == (x["service"], x["id"], x["kind"], short_side) \
                and (config.workspace_dir() / r["path"]).is_file():
            return r, False
    files = [f for f in x["files"] or api.resolve(http, x) if f.get("url")]
    if not files:
        raise RyousanError("落とせる形のファイルがありません")
    f = pick(files, x["kind"], short_side)
    ext = Path(f["url"].split("?")[0]).suffix.lower()
    raw = base.with_name(base.name + ".raw" + (ext if re.fullmatch(r"\.\w{2,5}", ext) else ".mp4" if x["kind"] == "video" else ""))
    try:
        http.download(f["url"], raw, VIDEO_LIMIT if x["kind"] == "video" else IMAGE_LIMIT)
        if x["kind"] == "image":
            path, changed, (w, h) = finish_image(raw, base)
            seconds = 0
        else:
            path, changed, m = finish_video(raw, base)
            w, h, seconds = m["width"], m["height"], round(m["seconds"], 2)
    finally:
        raw.unlink(missing_ok=True)
    return record({"path": rel(path), "service": x["service"], "id": x["id"], "kind": x["kind"], "title": x["title"], "author": x["author"],
                   "license": x["license"], "license_url": x["license_url"], "page": x["page"], "width": w, "height": h, "seconds": seconds,
                   "short_side": short_side, "changed": changed, "notes": x["notes"], "credit": credit_line(x, changed),
                   "credit_required": x["credit_required"], "credit_links": credit_links(x), "got": dt.date.today().isoformat()}), True


def credit_links(x: dict) -> list[str]:
    if x["service"] == "coverr":
        return []
    return [u for u in (x["page"], x["license_url"] if "creativecommons.org" in x["license_url"] else "") if u.startswith("http")]


# ---- 表示 -----------------------------------------------------------------

def show_search(res: dict, p: Path, pic: Path | None) -> None:
    print("| 番号 | サービス | 題 | 作者 | 大きさ | 条件 | 注意 | ページ |\n|---|---|---|---|---|---|---|---|")
    for x in res["hits"]:
        c = [x["no"], api.SERVICES[x["service"]].label, x["title"][:50], x["author"][:40], size_of(x), x["license"], "。".join(x["notes"]), x["page"]]
        print("| " + " | ".join(str(v).replace("|", "/") for v in c) + " |")
    for n in res["notes"]:
        print(f"- {n}")
    print(f"記録: {p}")
    if pic:
        print(f"一覧画像: {pic}")


def cmd_search(a) -> int:
    allow = {s.strip() for s in (a.allow or "").split(",") if s.strip()}
    if bad := allow - set(api.CLASSES):
        raise RyousanError(f"--allow の {', '.join(sorted(bad))} は分かりません（{'、'.join(f'{k}: {v}' for k, v in api.CLASSES.items())}）")
    if not 1 <= a.n <= 15:
        raise RyousanError("-n は 1〜15 にしてください")
    http = api.Http()
    res = search(a.text, a.kind, a.n, a.en, a.services, a.tall, allow, http)
    tag = hashlib.sha1(json.dumps([a.text, a.en, a.kind, a.n, a.services, a.tall, sorted(allow)]).encode()).hexdigest()[:6]
    p = config.out_dir() / "stock" / f"{a.kind}_{slug(a.text, 30)}_{tag}.json"
    config.save_json(p, res)
    show_search(res, p, sheet(res, p.with_suffix(".jpg"), http))
    return 0 if res["hits"] else 1


def cmd_get(a) -> int:
    res = config.load_json(Path(a.search), "検索の記録 ")
    hits = {x["no"]: x for x in res.get("hits") or []}
    if gone := [n for n in a.no if n not in hits]:
        raise RyousanError(f"番号 {', '.join(map(str, gone))} は、この検索の記録にありません")
    if len(set(a.no)) > GET_MAX:
        raise RyousanError(f"1 度に落とせるのは {GET_MAX} 件までです（使うものだけを選んでください）")
    http, rc = api.Http(), 0
    for n in dict.fromkeys(a.no):
        try:
            r, new = fetch(hits[n], http, a.short_side)
        except RyousanError as e:
            rc = 1
            print(f"{n}: エラー: {e}")
            continue
        print(f"{n}: {config.workspace_dir() / r['path']}（{size_of(r)}{'' if new else '。前に落としたもの'}）")
        print(f"   表記（{'必須' if r['credit_required'] else '任意'}）: {r['credit']}")
        for x in r["notes"]:
            print(f"   注意: {x}")
    return rc


def cmd_list(a) -> int:
    have = api.keys()
    print("| 名前 | サービス | 探せるもの | 鍵 | 条件など |\n|---|---|---|---|---|")
    for s in api.SERVICES.values():
        k = "要らない" if not s.key else "入っている" if s.name in have else f"まだ（作る所: {s.signup}）"
        print(f"| {s.name} | {s.label} | {'・'.join(WORD[x] for x in s.kinds)} | {k} | {s.about} |")
    print("\nほかに、map（NASA の衛星写真・夜景）・borders（国境線）・data（世界銀行の統計）。どれも鍵は要らない。")
    return 0


def cmd_keys(a) -> int:
    p = api.keys_path()
    if not p.is_file():
        config.save_json(p, {k: "" for k in api.KEY_NAMES})
    if a.open:
        subprocess.Popen(["notepad.exe", str(p)])
    try:
        have = api.keys()
    except config.ConfigError as e:
        raise RyousanError(f"{e}。\"\" の中に鍵だけを貼り、ほかの記号は消さないでください") from None
    print(f"鍵のファイル: {p}")
    for k in api.KEY_NAMES:
        print(f"- {api.SERVICES[k].label}: {'入っている' if k in have else f'まだ（作る所: {api.SERVICES[k].signup}）'}")
    return 0


def cmd_credits(a) -> int:
    from . import credits
    r = credits.credits(Path(a.aup2))
    for c in r["credits"]:
        print(c + ("（必須）" if c in r["required"] else ""))
        for u in r["credit_links"].get(c, []):
            print(f"  {u}")
    if not r["credits"]:
        print("表記の要る素材はありません")
    for f in r["not_in_manifest"]:
        print(f"- 出典の記録が無い素材: {f}")
    return 0


def main(argv=None) -> int:
    from . import geo
    utf8_console()
    ap = argparse.ArgumentParser(description="写真・映像・衛星写真・国境線・統計を、出典つきで取る")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list").set_defaults(run=cmd_list)
    k = sub.add_parser("keys")
    k.add_argument("--open", action="store_true")
    k.set_defaults(run=cmd_keys)
    s = sub.add_parser("search")
    s.add_argument("text")
    s.add_argument("--en")
    s.add_argument("--kind", choices=("image", "video"), default="image")
    s.add_argument("--from", dest="services")
    s.add_argument("-n", type=int, default=6)
    s.add_argument("--tall", action="store_true", help="縦長を探す（ショート用）")
    s.add_argument("--allow")
    s.set_defaults(run=cmd_search)
    g = sub.add_parser("get")
    g.add_argument("search")
    g.add_argument("no", type=int, nargs="+")
    g.add_argument("--short-side", type=int, default=1080)
    g.set_defaults(run=cmd_get)
    geo.add_commands(sub)
    c = sub.add_parser("credits")
    c.add_argument("aup2")
    c.set_defaults(run=cmd_credits)
    # 「--bbox -10,35,30,60」の頭の - を、argparse が別の指定と間違えないようにする
    argv = list(sys.argv[1:] if argv is None else argv)
    for i, v in enumerate(argv[:-1]):
        if v == "--bbox":
            argv[i:i + 2] = [f"--bbox={argv[i + 1]}"]
            break
    a = ap.parse_args(argv)
    try:
        return a.run(a)
    except (RyousanError, OSError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
