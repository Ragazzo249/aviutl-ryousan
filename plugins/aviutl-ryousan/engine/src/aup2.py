"""`.aup2`（AviUtl ExEdit2 のプロジェクト）の読み書き（決定 P7。書式は docs/調査_C0.md の 1 章）。

節と項目の並びをそのまま保ち、触った値だけを変えて書き戻す。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .errors import RyousanError

SECTION_RE = re.compile(r"\[(.+)\]")
OBJECT_RE = re.compile(r"\d+")
EFFECT_RE = re.compile(r"(\d+)\.(\d+)")
LAYER_RE = re.compile(r"layer\.\d+")


class Aup2Error(RyousanError):
    pass


@dataclass
class Section:
    name: str
    # 値の無い行（'=' を含まない行）は key を None にして、そのまま書き戻す
    items: list[list] = field(default_factory=list)

    def get(self, key: str, default: str | None = None) -> str | None:
        for k, v in self.items:
            if k == key:
                return v
        return default

    def set(self, key: str, value: str) -> None:
        for it in self.items:
            if it[0] == key:
                it[1] = value
                return
        self.items.append([key, value])

    def require(self, key: str, where: str) -> str:
        v = self.get(key)
        if v is None:
            raise Aup2Error(f"{where} の [{self.name}] に {key} がありません")
        return v


@dataclass
class Object:
    section: Section
    effects: list[Section]

    @property
    def id(self) -> int:
        return int(self.section.name)

    @property
    def layer(self) -> int:
        return int(self.section.require("layer", "オブジェクト"))

    @property
    def scene(self) -> int:
        return int(self.section.require("scene", "オブジェクト"))

    @property
    def frames(self) -> list[int]:
        """開始・（中間点…）・終了（0 始まり、終了を含む）。"""
        return [int(x) for x in self.section.require("frame", "オブジェクト").split(",")]

    @frames.setter
    def frames(self, values: list[int]) -> None:
        self.section.set("frame", ",".join(str(v) for v in values))

    @property
    def start(self) -> int:
        return self.frames[0]

    @property
    def end(self) -> int:
        return self.frames[-1]

    @property
    def kind(self) -> str:
        """オブジェクトの種類（先頭のエフェクトの名前。テキスト・音声ファイルなど）。"""
        return self.effects[0].get("effect.name", "") if self.effects else ""

    @property
    def name(self) -> str:
        return self.section.get("name") or ""


@dataclass
class Document:
    sections: list[Section]
    newline: str = "\r\n"
    trailing_newline: bool = True

    def section(self, name: str) -> Section | None:
        for s in self.sections:
            if s.name == name:
                return s
        return None

    def objects(self, scene: int | None = None) -> list[Object]:
        effects: dict[str, list[Section]] = {}
        for s in self.sections:
            m = EFFECT_RE.fullmatch(s.name)
            if m:
                effects.setdefault(m.group(1), []).append(s)
        out = []
        for s in self.sections:
            if OBJECT_RE.fullmatch(s.name):
                eff = sorted(effects.get(s.name, []), key=lambda e: int(EFFECT_RE.fullmatch(e.name).group(2)))
                o = Object(s, eff)
                if scene is None or o.scene == scene:
                    out.append(o)
        return out

    def scenes(self) -> dict[int, Section]:
        out = {}
        for s in self.sections:
            if s.name.startswith("scene."):
                out[int(s.require("scene", "シーン"))] = s
        return out

    def layer_names(self, scene: int) -> dict[int, str]:
        """シーンのレイヤーの名前（0 始まりのレイヤー → 名前）。名前の無いレイヤーは入らない。"""
        out = {}
        for s in self.sections:
            if LAYER_RE.fullmatch(s.name) and s.get("scene") == str(scene):
                out[int(s.require("layer", "レイヤー"))] = s.get("name") or ""
        return out

    def duplicate(self, o: Object) -> Object:
        """オブジェクトを効果の節ごと写し、元のすぐ後ろに足す（番号は空いている次の番号）。"""
        new = str(max(x.id for x in self.objects()) + 1)
        copies = [Section(new + s.name[len(o.section.name):], [list(it) for it in s.items]) for s in [o.section, *o.effects]]
        at = max(i for i, s in enumerate(self.sections) if s is o.section or any(s is e for e in o.effects)) + 1
        self.sections[at:at] = copies
        return Object(copies[0], copies[1:])

    def remove(self, objects: list[Object]) -> None:
        """オブジェクトを効果の節ごと消す（番号は save が詰め直す）。"""
        ids = {str(o.id) for o in objects}
        self.sections = [s for s in self.sections if s.name.split(".", 1)[0] not in ids]

    def renumber(self) -> None:
        """オブジェクトの番号を 0 から詰め直す（効果の節も合わせる）。AviUtl2 は番号が飛んだファイルも開くが、
        描画できなくなる（調べた結果。決定 P23）。"""
        ids = [s.name for s in self.sections if OBJECT_RE.fullmatch(s.name)]
        new = {old: str(i) for i, old in enumerate(ids)}
        if all(k == v for k, v in new.items()):
            return
        for s in self.sections:
            if OBJECT_RE.fullmatch(s.name):
                s.name = new[s.name]
            else:
                m = EFFECT_RE.fullmatch(s.name)
                if m and m.group(1) in new:
                    s.name = f"{new[m.group(1)]}.{m.group(2)}"

    def dumps(self) -> str:
        lines = []
        for s in self.sections:
            lines.append(f"[{s.name}]")
            lines += [v if k is None else f"{k}={v}" for k, v in s.items]
        text = self.newline.join(lines)
        return text + self.newline if self.trailing_newline else text


def loads(text: str) -> Document:
    if text.startswith("\ufeff"):
        text = text[1:]
    newline = "\r\n" if "\r\n" in text else "\n"
    trailing = text.endswith("\n")
    sections: list[Section] = []
    for i, line in enumerate(text.splitlines(), 1):
        m = SECTION_RE.fullmatch(line)
        if m:
            sections.append(Section(m.group(1)))
            continue
        if not sections:
            if line.strip():
                raise Aup2Error(f"{i} 行目: 最初の節より前に行があります（.aup2 ではない？）")
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            sections[-1].items.append([k, v])
        else:
            sections[-1].items.append([None, line])
    if not sections or sections[0].name != "project":
        raise Aup2Error("[project] で始まっていません（.aup2 ではない？）")
    return Document(sections, newline, trailing)


def load(path: Path) -> Document:
    try:
        raw = path.read_bytes()
    except FileNotFoundError as e:
        raise Aup2Error(f".aup2 が見つかりません: {path}") from e
    try:
        return loads(raw.decode("utf-8"))
    except UnicodeDecodeError as e:
        raise Aup2Error(f".aup2 が UTF-8 ではありません: {path}") from e


def save(doc: Document, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.section("project").set("file", str(path.resolve()))
    doc.renumber()
    path.write_bytes(doc.dumps().encode("utf-8"))


def encode_text(s: str) -> str:
    """テキストの値に書く形。改行は `\\n` の 2 文字にする。"""
    if "\\" in s:
        raise Aup2Error(f"字幕に \\ は使えません（AviUtl2 の改行の書き方と区別できない）: {s!r}")
    if any(c in s for c in "\r\t\0"):
        raise Aup2Error(f"字幕に使えない文字があります: {s!r}")
    return s.replace("\n", "\\n")


def decode_text(s: str) -> str:
    return s.replace("\\n", "\n")
