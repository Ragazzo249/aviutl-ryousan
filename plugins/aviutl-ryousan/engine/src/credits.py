"""`.aup2` が使う素材のクレジットと出典（投稿の説明欄・投稿先の決め方。決定 P19）。

素材の目録はパックの assets.json（YMM4 版と同じ形。assets[].path・credit・source・redistribute）。
path の変数は ${PACK}・${WORKSPACE}・${MC_SOUNDS} だけを展開する（ほかの変数の行は照らし合わせに使わない）。
キャラの声は、声のレイヤー（声:<キャラ>）のキャラの credit を足す。声のクレジットは表記が必須として扱う。
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from . import aup2, config
from .errors import RyousanError

UNCONFIRMED = "出典未確認"
URL = re.compile(r"https?://[^\s（）()「」、。]+")
VAR = re.compile(r"\$\{([A-Z_]+)\}")


@dataclass(frozen=True)
class Entry:
    id: str
    pack: str
    path: str
    data: dict


def unconfirmed(source: str | None) -> bool:
    return (source or "").lstrip().startswith(UNCONFIRMED)


def norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(p)))


def is_under(p: str, root: str) -> bool:
    a, r = norm(p), norm(root).rstrip("\\/")
    return a == r or a.startswith(r + os.sep)


def files_of(path: Path) -> list[str]:
    """.aup2 のすべてのシーンのオブジェクトが参照するファイル（出てきた順・重なり無し）。"""
    return files_of_doc(aup2.load(path))


def files_of_doc(doc: aup2.Document) -> list[str]:
    out: list[str] = []
    for o in doc.objects():
        for e in o.effects:
            f = e.get("ファイル")
            if f and f not in out:
                out.append(f)
    return out


def packs_used(path: Path, ps: list[config.Pack]) -> list[config.Pack]:
    files = files_of(path)
    return [p for p in ps if any(is_under(f, str(p.dir)) for f in files)]


def _expand(s: str, pack: config.Pack) -> str | None:
    def rep(m: re.Match) -> str:
        if m.group(1) == "PACK":
            return str(pack.dir)
        if m.group(1) == "WORKSPACE":
            return str(config.workspace_dir())
        if m.group(1) == "MC_SOUNDS":
            return str(config.mc_sounds_dir())
        raise KeyError(m.group(1))
    try:
        s = VAR.sub(rep, s)
    except KeyError:
        return None
    return s if Path(s).is_absolute() else os.path.normpath(pack.dir / s)


def manifest(ps: list[config.Pack]) -> list[Entry]:
    out = []
    for pk in ps:
        p = pk.dir / (pk.data.get("assets_manifest") or "assets.json")
        if not p.is_file():
            continue
        data = config.load_json(p, f"素材パック {pk.name} の素材の目録 ")
        rows = data.get("assets")
        if not isinstance(rows, list):
            raise RyousanError(f"素材の目録 {p} に assets の配列がありません")
        for k, a in enumerate(rows):
            if not isinstance(a, dict) or not isinstance(a.get("path"), str):
                raise RyousanError(f"素材の目録 {p} の assets[{k}] に path がありません")
            path = _expand(a["path"], pk)
            if path is not None:
                out.append(Entry(f"{pk.name}:{a.get('id') or a['path']}", pk.name, path, a))
    return out


def entry_for(path: str, entries: list[Entry]) -> Entry | None:
    """ファイルそのものの行、無ければそのファイルを含むフォルダの行のうち一番深いもの。"""
    hits = [e for e in entries if is_under(path, e.path)]
    return max(hits, key=lambda e: len(e.path)) if hits else None


def voice_credits(path: Path, ps: list[config.Pack]) -> list[str]:
    from . import parent
    from .voice import voices
    doc = aup2.load(path)
    chars = []
    for sid in doc.scenes():
        for name in doc.layer_names(sid).values():
            ch = parent.voice_character(name)
            if ch and ch not in chars:
                chars.append(ch)
    if not chars:
        return []
    vs = voices(ps, config.local_voices())
    return list(dict.fromkeys(vs[c].credit for c in chars if c in vs and vs[c].credit))


def _credit_required(e: Entry, music: dict[str, str]) -> bool:
    """目録の credit_required か、フリー BGM の配布元の規約が表記を求める曲（目録 music.json の配布元で決まる。決定 P28）。"""
    from . import bgm
    return bool(e.data.get("credit_required")) or bgm.credit_required(music.get(e.id))


def credits(path: Path) -> dict:
    """credits: 説明欄に出す表記、credit_links: 表記ごとの出典の URL、sources: (ファイル名, 出典, 再配布)、
    not_in_manifest: 目録に無い素材、required: 説明欄から外してはいけない表記。"""
    ps = config.packs()
    entries = manifest(ps)
    from . import bgm, stock
    music = {t["use"]: t["distributor"] for t in bgm.free_catalog(ps)}
    lines, sources, unknown, stock_required = [], [], [], []
    links: dict[str, list[str]] = {}
    for f in files_of(path):
        e = entry_for(f, entries)
        if e is None and config.local_root(f) is not None:
            c = bgm.local_credit(f)
            if c and c not in lines:
                lines.append(c)
            continue
        got_from = stock.record_for(f) if e is None else None
        if got_from is not None:
            c = got_from["credit"]
            if c not in lines:
                lines.append(c)
            if got_from["credit_required"]:
                stock_required.append(c)
            links.setdefault(c, []).extend(u for u in got_from["credit_links"] if u not in links.get(c, []))
            continue
        if e is None:
            # 作業フォルダの声（src.build が作ったもの）は素材ではない
            if not is_under(f, str(config.workspace_dir())):
                unknown.append(f)
            continue
        c = e.data.get("credit")
        if c:
            if c not in lines:
                lines.append(c)
            got = links.setdefault(c, [])
            got += [u for u in URL.findall(e.data.get("source") or "") if u not in got]
        row = (Path(f).name, e.data.get("source") or "", e.data.get("redistribute") or "")
        if row not in sources:
            sources.append(row)
    required = [c for c in voice_credits(path, ps) if c not in lines]
    lines += required
    required += [e.data["credit"] for e in entries if e.data.get("credit") in lines and _credit_required(e, music)
                 and e.data["credit"] not in required]
    required += [c for c in dict.fromkeys(stock_required) if c not in required]
    return {"credits": lines, "credit_links": links, "sources": sources, "not_in_manifest": unknown,
            "required": required}
