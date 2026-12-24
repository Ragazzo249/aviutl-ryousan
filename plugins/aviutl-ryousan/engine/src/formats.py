"""量産用のフォーマット（登録した親の .aup2 と、その台詞の約束。決定 P21）。

形は YMM4 版と同じ（version・name・title・parent・lines・max_sec）。parent はフォーマットのファイルからの相対。
置き場所は、パックの pack.json の formats と、作業フォルダの formats/（下書きは formats/drafts/）。
YMM4 版のパックには .ymmp の親のフォーマットもあるので、親が .aup2 のものだけを扱う。

パックに入れた親の .aup2 は、素材のパスを ${PACK}（パックのフォルダ）で書く。組み立てと書き出しの前に展開する。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from . import aup2, config

FORMATS_DIR = "formats"
DRAFTS_DIR = "drafts"
SUFFIX = ".format.json"
VAR = re.compile(r"\$\{([A-Z_]+)\}")
VARS = ("PACK", "WORKSPACE", "MC_SOUNDS", "BGM_DIRS")


class FormatError(config.ConfigError):
    """設定のエラーの一種（YMM4 版から写した分析・投稿は、フォーマットが無いときを ConfigError で受けて先へ進む）。"""


@dataclass
class Format:
    path: Path
    data: dict
    pack: config.Pack | None
    draft: bool

    @property
    def name(self) -> str:
        return self.data["name"]

    @property
    def parent(self) -> Path:
        p = Path(self.data["parent"])
        return p if p.is_absolute() else (self.path.parent / p).resolve()

    @property
    def lines(self) -> list[dict]:
        return self.data.get("lines") or []

    def where(self) -> str:
        if self.draft:
            return "下書き（作業フォルダ）"
        return f"パック {self.pack.name}" if self.pack else "作業フォルダ"


def formats_dir() -> Path:
    return config.workspace_dir() / FORMATS_DIR


def drafts_dir() -> Path:
    return formats_dir() / DRAFTS_DIR


def _load(path: Path, pack: config.Pack | None, draft: bool) -> Format | None:
    data = config.load_json(path, "フォーマット ")
    if not isinstance(data.get("name"), str) or not isinstance(data.get("parent"), str):
        raise FormatError(f"フォーマットに name か parent がありません: {path}")
    f = Format(path, data, pack, draft)
    return f if f.parent.suffix.lower() == ".aup2" else None


def all_formats(drafts: bool = False) -> list[Format]:
    out: list[Format] = []
    for pk in config.packs():
        for rel in pk.data.get("formats") or []:
            p = (pk.dir / rel).resolve()
            if not p.is_file():
                raise FormatError(f"パック {pk.name} の pack.json の formats にあるファイルがありません: {p}")
            f = _load(p, pk, False)
            if f:
                out.append(f)
    dirs = [(formats_dir(), False)] + ([(drafts_dir(), True)] if drafts else [])
    for d, is_draft in dirs:
        if d.is_dir():
            for p in sorted(d.glob("*" + SUFFIX)):
                f = _load(p, None, is_draft)
                if f:
                    out.append(f)
    return out


def find(name: str, draft: bool | None = None) -> Format:
    """名前か別名（aliases）で引く。draft が None なら、登録済みを先に、無ければ下書きを引く
    （登録し直しの途中の下書きを、黙って量産に使わない）。True なら下書きだけ、False なら登録済みだけ。"""
    fs = [f for f in all_formats(drafts=draft is not False) if draft is None or f.draft == draft]
    hit = [f for f in fs if f.name == name] or [f for f in fs if name in (f.data.get("aliases") or [])]
    if draft is None and any(not f.draft for f in hit):
        hit = [f for f in hit if not f.draft]
    if not hit:
        names = "・".join(f.name for f in fs if not f.draft) or "なし"
        raise FormatError(f"フォーマット {name!r} がありません（あるもの: {names}）")
    if len(hit) > 1:
        raise FormatError(f"フォーマット {name!r} が複数あります（{'・'.join(f.where() for f in hit)}）")
    return hit[0]


# --- YMM4 版の config の探し方と同じ形（写したモジュールが使う） ---

def find_format(name: str) -> tuple[Path, config.Pack | None]:
    f = find(name)
    return f.path, f.pack


def format_candidates() -> list[tuple[Path, config.Pack | None]]:
    return [(f.path, f.pack) for f in all_formats()]


def format_name(p: Path) -> str:
    return p.name[:-len(SUFFIX)] if p.name.endswith(SUFFIX) else p.stem


def pack_of_format(fmt: dict, pack: config.Pack | None) -> config.Pack:
    """パックのフォーマットはそのパック、作業フォルダのフォーマットは pack で名指ししたパックか、パックが 1 つならそれ。"""
    if pack is not None:
        return pack
    if fmt.get("pack"):
        return config.pack_named(fmt["pack"])
    ps = config.packs()
    if len(ps) == 1:
        return ps[0]
    raise config.ConfigError(f"フォーマット {fmt.get('name')!r} のパックが決まりません（パックが {len(ps)} 個ある）。"
                             f"フォーマットに \"pack\": \"<パック名>\" を書き足してください")


def expand(value: str, pack: config.Pack | None) -> str:
    def rep(m: re.Match) -> str:
        if m.group(1) == "PACK":
            if pack is None:
                raise FormatError(f"パックの外の親に ${{PACK}} があります: {value}")
            return str(pack.dir)
        if m.group(1) == "WORKSPACE":
            return str(config.workspace_dir())
        if m.group(1) == "MC_SOUNDS":
            return str(config.mc_sounds_dir())
        raise FormatError(f"知らないパスの変数 ${{{m.group(1)}}} です（使えるのは {'・'.join('${' + v + '}' for v in VARS)}）: {value}")
    if value.startswith("${BGM_DIRS}"):
        return str(config.local_path(value[len("${BGM_DIRS}"):]))
    return VAR.sub(rep, value).replace("/", "\\") if VAR.search(value) else value


def expand_doc(doc: aup2.Document, pack: config.Pack | None) -> int:
    """素材のパスの変数を展開する。展開した数を返す。"""
    n = 0
    for o in doc.objects():
        for e in o.effects:
            v = e.get("ファイル")
            if v and "${" in v:
                e.set("ファイル", expand(v, pack))
                n += 1
    return n


def load_parent(f: Format) -> aup2.Document:
    doc = aup2.load(f.parent)
    expand_doc(doc, f.pack)
    return doc
