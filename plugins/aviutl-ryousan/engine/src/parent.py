"""親の `.aup2` から台詞を取り出す（決定 P13）。

親の約束:
  - 声のレイヤーの名前を「声:<キャラ>」にする（キャラは pack.json・voices.json の characters の名前）
  - 字幕のレイヤーの名前を「字幕」か「字幕:<何でも>」にする（字幕の種類ごとに分けてよい）
  - 声（音声ファイル）1 つが台詞 1 行。同じフレームで始まる字幕のテキストを、その行の字幕とする
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .aup2 import Aup2Error, Document, Object, decode_text

VOICE_PREFIXES = ("声:", "声：")
CAPTION_NAME = "字幕"
VOICE_KIND = "音声ファイル"
CAPTION_KIND = "テキスト"


@dataclass
class Line:
    index: int
    character: str
    voice: Object
    captions: list[Object] = field(default_factory=list)

    @property
    def start(self) -> int:
        return self.voice.start

    @property
    def end(self) -> int:
        return self.voice.end

    def caption_texts(self) -> list[str]:
        return [decode_text(c.effects[0].get("テキスト", "")) for c in self.captions]


@dataclass
class Parent:
    doc: Document
    scene: int
    scene_name: str
    fps: float
    lines: list[Line]
    voice_layers: dict[int, str]
    caption_layers: set[int]
    loose_captions: list[Object]


def voice_character(layer_name: str) -> str | None:
    for p in VOICE_PREFIXES:
        if layer_name.startswith(p):
            return layer_name[len(p):].strip() or None
    return None


def is_caption_layer(layer_name: str) -> bool:
    return layer_name == CAPTION_NAME or layer_name.startswith((CAPTION_NAME + ":", CAPTION_NAME + "："))


def _pick_scene(doc: Document, scene_name: str | None) -> int:
    scenes = doc.scenes()
    if scene_name is not None:
        hits = [sid for sid, s in scenes.items() if s.get("name") == scene_name]
        if not hits:
            names = "・".join(s.get("name") or "" for s in scenes.values())
            raise Aup2Error(f"シーン {scene_name!r} がありません（あるシーン: {names}）")
        return hits[0]
    with_voice = [sid for sid in scenes
                  if any(voice_character(n) for n in doc.layer_names(sid).values())]
    if len(with_voice) == 1:
        return with_voice[0]
    if not with_voice:
        raise Aup2Error("声のレイヤーがありません。親の声のレイヤーの名前を「声:<キャラ>」にして保存してください")
    names = "・".join(scenes[sid].get("name") or "" for sid in with_voice)
    raise Aup2Error(f"声のレイヤーのあるシーンが複数あります（{names}）。どのシーンかを指定してください")


def read(doc: Document, scene_name: str | None = None, where: str = "親") -> Parent:
    sid = _pick_scene(doc, scene_name)
    sec = doc.scenes()[sid]
    rate = float(sec.require("video.rate", where))
    scale = float(sec.get("video.scale") or "1")
    names = doc.layer_names(sid)
    voice_layers = {layer: ch for layer, n in names.items() if (ch := voice_character(n))}
    caption_layers = {layer for layer, n in names.items() if is_caption_layer(n)}
    if not voice_layers:
        raise Aup2Error(f"{where} のシーン {sec.get('name')!r} に声のレイヤー（名前が「声:<キャラ>」）がありません")

    voices, captions = [], []
    for o in doc.objects(sid):
        if o.layer in voice_layers:
            if o.kind != VOICE_KIND:
                raise Aup2Error(f"{where} の声のレイヤー {o.layer + 1}（{names[o.layer]}）に、音声ファイルでない"
                                f"オブジェクト（{o.kind}、{o.start + 1} フレーム目）があります")
            if len(o.frames) > 2:
                raise Aup2Error(f"{where} の声（レイヤー {o.layer + 1}、{o.start + 1} フレーム目）に中間点があります。外してください")
            voices.append(o)
        elif o.layer in caption_layers:
            if o.kind != CAPTION_KIND:
                raise Aup2Error(f"{where} の字幕のレイヤー {o.layer + 1}（{names[o.layer]}）に、テキストでない"
                                f"オブジェクト（{o.kind}、{o.start + 1} フレーム目）があります")
            captions.append(o)
    if not voices:
        raise Aup2Error(f"{where} の声のレイヤーに声（音声ファイル）がありません")

    voices.sort(key=lambda o: (o.start, o.layer))
    for a, b in zip(voices, voices[1:]):
        if b.start <= a.end:
            raise Aup2Error(f"{where} の声が重なっています（{a.start + 1}〜{a.end + 1} と {b.start + 1}〜{b.end + 1} フレーム目）。"
                            "重なる声には、まだ対応していません")

    by_start: dict[int, list[Object]] = {}
    for c in captions:
        by_start.setdefault(c.start, []).append(c)
    lines = []
    for i, v in enumerate(voices):
        caps = sorted(by_start.pop(v.start, []), key=lambda o: o.layer)
        lines.append(Line(i, voice_layers[v.layer], v, caps))
    loose = sorted((c for cs in by_start.values() for c in cs), key=lambda o: (o.start, o.layer))
    return Parent(doc, sid, sec.get("name") or "", rate / scale, lines, voice_layers, caption_layers, loose)
