"""素材の中身の目録（YMM4 版 P214〜P216、YMM4 版の docs/アドリブモード.md 5.5 章）。

素材パックの contents.json（schemas/contents.schema.json）に、背景の録画・画像に何が映っているか（場所・時間帯・
映っている物・動き・合う台詞の種類）と、使わない印（個人の分かる情報など）を 1 素材 1 行で書く。出典と権利は
assets.json のまま。台本を書く Claude が一覧を読んで小ネタの画像や告知の部品に合う素材を選び、組み立て（src.build）は
差し替える素材に使わない印が無いかを確かめる（写した: 決定 P26）。説明はフレームを見た Claude が書く（API は呼ばない）。

使い方:
  python -m src.contents                         # パックごとに、説明の無い素材・ファイルの無い行・使わない印を出す
  python -m src.contents list [video|image]      # 台本を書くときに読む一覧
  python -m src.contents frames <素材かフォルダ…> [--count 6]   # 説明を書くために、録画のフレーム（画像は 16 枚ずつ）を並べた絵を作る
  python -m src.contents merge <下書き>.json     # 書いた説明を、そのパックの contents.json に足す（同じ素材の行は置き換える）

終了コード: 0 = 済み（点検は注意だけ）、1 = エラー。
"""
from __future__ import annotations

import argparse
import datetime as dt
import fnmatch
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import assets, config, validate
from .config import load_json, save_json
from .console import utf8_console
from .errors import RyousanError
from .media import media_duration

FILE = "contents.json"
FRAMES_DIR = Path("contents") / "frames"
KINDS = ("video", "image")
REASONS = {"personal_info": "個人が分かる情報", "private_info": "非公開の情報", "third_party": "他の作品",
           "ui_clutter": "画面の部品で埋まる", "other": "そのほか"}
TIMES = {"day": "昼", "night": "夜", "dusk": "夕方", "indoor": "屋内", "none": "時間帯なし", "mixed": "途中で変わる"}
SHEET_COLS, VIDEO_TILE_W, IMAGE_TILE, IMAGES_PER_SHEET = 3, 640, 300, 16


@dataclass(frozen=True)
class Content:
    pack: str
    path: str
    data: dict

    @property
    def avoid(self) -> dict | None:
        return self.data.get("avoid")


@dataclass
class Catalog:
    entries: list[Content] = field(default_factory=list)
    deny: list[tuple[str, dict]] = field(default_factory=list)
    files: list[Path] = field(default_factory=list)

    def lookup(self, path: str) -> Content | None:
        n = assets.norm(path)
        return next((c for c in self.entries if assets.norm(c.path) == n), None)

    def denied(self, path: str) -> dict | None:
        name = os.path.basename(path).lower()
        return next((d for _, d in self.deny if fnmatch.fnmatchcase(name, d["match"].lower())), None)

    def blocked(self, path: str) -> str | None:
        """使わない理由（無ければ None）。目録の行の avoid か、deny のファイル名のパターン。"""
        c = self.lookup(path)
        if c is not None and c.avoid:
            return f"{REASONS[c.avoid['reason']]}: {c.avoid['note']}"
        d = self.denied(path)
        return f"{REASONS[d['reason']]}: {d['note']}（{d['match']}）" if d else None

    def range_hits(self, path: str, a: float, z: float) -> list[dict]:
        c = self.lookup(path)
        return [r for r in (c.data.get("avoid_ranges") or []) if r["from_sec"] < z and a < r["to_sec"]] if c else []


def catalog_path(pack: config.Pack) -> Path:
    return pack.dir / FILE


def _entry_path(raw: str, pack: config.Pack, where: str) -> str:
    p = assets.expand(raw, assets.context(lambda d=pack.dir: d), where)
    return p if Path(p).is_absolute() else os.path.normpath(pack.dir / p)


def load(packs: list[config.Pack] | None = None) -> Catalog:
    out = Catalog()
    for pack in config.packs() if packs is None else packs:
        p = catalog_path(pack)
        if not p.is_file():
            continue
        data = load_json(p, f"素材パック {pack.name!r} の素材の中身の目録")
        validate.check(f"素材の中身の目録 {p}", data, "contents")
        out.files.append(p)
        seen = set()
        for k, e in enumerate(data["contents"]):
            path = _entry_path(e["path"], pack, f"{p} の contents[{k}]")
            if assets.norm(path) in seen:
                raise RyousanError(f"素材の中身の目録 {p} の contents[{k}]: 同じ素材の行が 2 つあります: {e['path']}")
            seen.add(assets.norm(path))
            out.entries.append(Content(pack.name, path, e))
        out.deny += [(pack.name, d) for d in data.get("deny", [])]
    return out


def kind_of(path: str) -> str | None:
    ext = Path(path).suffix.lower()
    return next((k for k in KINDS if ext in assets.EXT[k]), None)


def line_of(c: Content, ref: str | None = None) -> str:
    """一覧の 1 行（台本を書く Claude が読む）。"""
    d = c.data
    head = [f"{d['sec']:.1f} 秒" if d.get("sec") else None, TIMES.get(d.get("time", "")), d.get("place")]
    s = f"- {ref or d['path']}（{'・'.join(x for x in head if x)}）{d['summary']}"
    if d.get("shows"):
        s += f"。映る物: {'・'.join(d['shows'])}"
    if d.get("motion"):
        s += f"。動き: {d['motion']}"
    if d.get("fits"):
        s += f"。合う台詞: {'・'.join(d['fits'])}"
    for g in d.get("segments") or []:
        s += f"\n    {g['from_sec']:g}〜{g['to_sec']:g} 秒: {g['summary']}"
    if c.avoid:
        s += f"\n    使わない（{REASONS[c.avoid['reason']]}）: {c.avoid['note']}"
    for r in d.get("avoid_ranges") or []:
        s += f"\n    {r['from_sec']:g}〜{r['to_sec']:g} 秒は出さない（{REASONS[r['reason']]}）: {r['note']}"
    if d.get("caution"):
        s += f"\n    気をつける: {d['caution']}"
    return s


# --- 点検 ---

MEDIA_DIRS = ("assets", "materials")  # YMM4 版のパックの素材と、AviUtl2 版のフォーマットの登録で写した素材


def media_files(pack: config.Pack) -> list[Path]:
    roots = [pack.dir / d for d in MEDIA_DIRS if (pack.dir / d).is_dir()]
    return sorted(p for r in roots for p in r.rglob("*") if p.is_file() and kind_of(str(p)))


def check(cat: Catalog | None = None) -> list[str]:
    cat = load() if cat is None else cat
    out = []
    for pack in config.packs():
        files = media_files(pack)
        mine = [c for c in cat.entries if c.pack == pack.name]
        if not catalog_path(pack).is_file():
            out.append(f"パック {pack.name}: 素材の中身の目録（{FILE}）がありません。録画 "
                       f"{sum(kind_of(str(f)) == 'video' for f in files)} 本・画像 {sum(kind_of(str(f)) == 'image' for f in files)} 枚"
                       f"（python -m src.contents frames で見て説明を書き、merge で足す）")
            continue
        for k in KINDS:
            have = [f for f in files if kind_of(str(f)) == k]
            lack = [f for f in have if cat.lookup(str(f)) is None]
            out.append(f"パック {pack.name}: {'録画' if k == 'video' else '画像'} {len(have)} 件のうち説明あり "
                       f"{len(have) - len(lack)} 件" + (f"。説明の無いもの {len(lack)} 件:" if lack else ""))
            out += [f"    {f.relative_to(pack.dir).as_posix()}" for f in lack[:30]]
            if len(lack) > 30:
                out.append(f"    ほか {len(lack) - 30} 件")
        for c in mine:
            if not Path(c.path).is_file():
                out.append(f"パック {pack.name}: 目録の行のファイルがありません: {c.data['path']}")
        av = [c for c in mine if c.avoid]
        rg = [c for c in mine if c.data.get("avoid_ranges")]
        if av:
            out.append(f"パック {pack.name}: 使わない印 {len(av)} 件: " + "、".join(
                f"{Path(c.path).name}（{REASONS[c.avoid['reason']]}）" for c in av))
        if rg:
            out.append(f"パック {pack.name}: 出さない区間のある素材 {len(rg)} 件: " + "、".join(Path(c.path).name for c in rg))
        for pn, d in cat.deny:
            if pn == pack.name:
                out.append(f"パック {pack.name}: ファイル名で使わない {d['match']}（{REASONS[d['reason']]}: {d['note']}）")
    return out


# --- フレームの見本の絵 ---

def _ffmpeg_frame(video: Path, sec: float, png: Path) -> bool:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{sec:.3f}", "-i", str(video),
                        "-frames:v", "1", "-vf", f"scale={VIDEO_TILE_W}:-2", "-y", str(png)],
                       capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
    return r.returncode == 0 and png.is_file()


def _label(img, text: str):
    from PIL import ImageDraw
    d = ImageDraw.Draw(img)
    w = 8 + 7 * len(text)
    d.rectangle([0, 0, w, 18], fill=(0, 0, 0))
    d.text((4, 3), text, fill=(255, 255, 0))


def _sheet(tiles: list, cols: int, w: int, h: int):
    from PIL import Image
    rows = (len(tiles) + cols - 1) // cols
    out = Image.new("RGB", (cols * w, rows * h), (40, 40, 40))
    for k, t in enumerate(tiles):
        out.paste(t, ((k % cols) * w, (k // cols) * h))
    return out


def times_of(sec: float, count: int) -> list[float]:
    return [round(sec * (i + 0.5) / count, 2) for i in range(count)]


def _out_name(p: Path) -> str:
    return f"{hashlib.sha1(str(p).encode('utf-8')).hexdigest()[:8]}_{p.stem}.png"


def video_sheet(video: Path, out_dir: Path, count: int) -> tuple[Path, list[float]]:
    from PIL import Image
    sec = media_duration(str(video))
    if not sec:
        raise RyousanError(f"録画の長さを測れません（ffprobe）: {video}")
    times = times_of(sec, count)
    tmp = Path(tempfile.mkdtemp(prefix="contents_"))
    try:
        tiles = []
        for k, t in enumerate(times):
            png = tmp / f"{k}.png"
            if not _ffmpeg_frame(video, t, png):
                raise RyousanError(f"ffmpeg で {t} 秒のフレームを切り出せませんでした: {video}")
            with Image.open(png) as im:
                tile = im.convert("RGB")
            _label(tile, f"#{k + 1} {t:.1f}s / {sec:.1f}s")
            tiles.append(tile)
        h = max(t.size[1] for t in tiles)
        out = out_dir / _out_name(video)
        _sheet(tiles, SHEET_COLS, VIDEO_TILE_W, h).save(out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return out, times


def image_sheets(images: list[Path], out_dir: Path) -> list[tuple[Path, list[Path]]]:
    from PIL import Image
    out = []
    for n in range(0, len(images), IMAGES_PER_SHEET):
        group = images[n:n + IMAGES_PER_SHEET]
        tiles = []
        for k, p in enumerate(group):
            tile = Image.new("RGB", (IMAGE_TILE, IMAGE_TILE), (128, 128, 128))
            with Image.open(p) as im:
                im = im.convert("RGBA")
                im.thumbnail((IMAGE_TILE - 8, IMAGE_TILE - 24))
                tile.paste(im, ((IMAGE_TILE - im.size[0]) // 2, 20 + (IMAGE_TILE - 20 - im.size[1]) // 2), im)
            _label(tile, f"#{n + k + 1}")
            tiles.append(tile)
        sheet = out_dir / f"images_{hashlib.sha1('|'.join(map(str, group)).encode('utf-8')).hexdigest()[:8]}.png"
        _sheet(tiles, 4, IMAGE_TILE, IMAGE_TILE).save(sheet)
        out.append((sheet, group))
    return out


def gather(targets: list[str]) -> list[Path]:
    out: list[Path] = []
    for t in targets:
        p = Path(t)
        if p.is_dir():
            out += sorted(q for q in p.rglob("*") if q.is_file() and kind_of(str(q)))
        elif p.is_file() and kind_of(str(p)):
            out.append(p)
        else:
            raise RyousanError(f"録画・画像のファイルかフォルダではありません: {t}")
    return out


def frames(targets: list[str], count: int, say=print) -> int:
    files = gather(targets)
    out_dir = config.workspace_dir() / FRAMES_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    videos = [f for f in files if kind_of(str(f)) == "video"]
    images = [f for f in files if kind_of(str(f)) == "image"]
    for v in videos:
        sheet, times = video_sheet(v, out_dir, count)
        say(f"録画 {v}: {sheet}（{'・'.join(f'{t:g}' for t in times)} 秒）")
    for sheet, group in image_sheets(images, out_dir):
        say(f"画像の見本の絵 {sheet}:")
        for k, p in enumerate(group):
            say(f"    #{images.index(p) + 1} {p}")
    return len(files)


# --- 下書きを目録に足す ---

def merge(draft_path: Path, today: str | None = None) -> tuple[Path, int, int]:
    """下書きの行を、そのパックの contents.json に足す（同じ素材・同じ match は置き換える）。足した数・置き換えた数。"""
    draft = load_json(draft_path, "素材の中身の下書き")
    validate.check("素材の中身の下書き", draft, "contents")
    if draft.get("pack"):
        pack = config.pack_named(draft["pack"])
    else:
        ps = config.packs()
        if len(ps) != 1:
            raise RyousanError(f"素材パックが {len(ps)} 個あるので、下書きに \"pack\": \"<パック名>\" を書いてください")
        pack = ps[0]
    today = today or dt.date.today().isoformat()
    problems = []
    rows = []
    for k, e in enumerate(draft["contents"]):
        path = _entry_path(e["path"], pack, f"下書きの contents[{k}]")
        if not Path(path).is_file():
            problems.append(f"contents[{k}]: ファイルがありません: {e['path']}")
            continue
        if kind_of(path) != e["kind"]:
            problems.append(f"contents[{k}]: {Path(path).name} は kind {e['kind']} ではありません")
            continue
        row = dict(e)
        if e["kind"] == "video" and row.get("sec") is None:
            d = media_duration(path)
            row["sec"] = None if d is None else round(d, 3)
        for r in (row.get("avoid_ranges") or []) + (row.get("segments") or []):
            if r["to_sec"] <= r["from_sec"]:
                problems.append(f"contents[{k}]: 区間の終わりが頭より前です（{r['from_sec']}〜{r['to_sec']} 秒）")
        row.setdefault("checked", today)
        rows.append((assets.norm(path), row))
    if problems:
        raise RyousanError("下書きを足せません（目録は変えていません）:\n" + "\n".join(f"  - {p}" for p in problems))
    target = catalog_path(pack)
    cur = load_json(target, "素材の中身の目録") if target.is_file() else {"version": 1, "contents": []}
    by_path = {assets.norm(_entry_path(e["path"], pack, str(target))): e for e in cur["contents"]}
    added = sum(1 for n, _ in rows if n not in by_path)
    by_path.update(dict(rows))
    deny = {d["match"]: d for d in cur.get("deny", [])}
    deny.update({d["match"]: d for d in draft.get("deny", [])})
    doc = {"version": 1, "contents": sorted(by_path.values(), key=lambda e: e["path"])}
    if deny:
        doc["deny"] = sorted(deny.values(), key=lambda d: d["match"])
    validate.check(f"素材の中身の目録 {target}", doc, "contents")
    save_json(target, doc)
    return target, added, len(rows) - added


# --- 入口 ---

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="素材の中身の目録（contents.json）を点検・一覧・作る")
    ap.add_argument("what", nargs="?", default="check", choices=["check", "list", "frames", "merge"])
    ap.add_argument("args", nargs="*", help="list: video か image／frames: 素材かフォルダ／merge: 下書きの JSON")
    ap.add_argument("--count", type=int, default=6, help="frames: 録画 1 本から切り出すフレームの数（既定 6）")
    a = ap.parse_args(argv)
    utf8_console()
    try:
        if a.what == "check":
            for line in check():
                print(line)
        elif a.what == "list":
            kinds = a.args or list(KINDS)
            bad = [k for k in kinds if k not in KINDS]
            if bad:
                raise RyousanError(f"list に渡せるのは video・image です: {bad}")
            cat = load()
            if not cat.files:
                raise RyousanError("素材の中身の目録（contents.json）がどのパックにもありません（python -m src.contents で点検）")
            for k in kinds:
                rows = [c for c in cat.entries if c.data["kind"] == k]
                print(f"{'録画' if k == 'video' else '画像'} {len(rows)} 件（使わない印 {sum(1 for c in rows if c.avoid)} 件）:")
                for c in rows:
                    print(line_of(c))
            for _, d in cat.deny:
                print(f"ファイル名で使わない: {d['match']}（{REASONS[d['reason']]}: {d['note']}）")
        elif a.what == "frames":
            if not a.args:
                raise RyousanError("frames には録画・画像のファイルかフォルダを渡してください")
            if a.count < 1:
                raise RyousanError("--count は 1 以上です")
            n = frames(a.args, a.count)
            print(f"{n} 件の見本の絵を作りました。Read で見て、何が映っているかを下書きに書き、merge で足してください")
        else:
            if len(a.args) != 1:
                raise RyousanError("merge には下書きの JSON を 1 つ渡してください")
            target, added, replaced = merge(Path(a.args[0]))
            print(f"素材の中身の目録に足しました: {target}（新しい行 {added}・置き換えた行 {replaced}）")
    except RyousanError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
