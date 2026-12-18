"""`.aup2` のオブジェクトの素材（ファイル・文字・拡大率）と、素材のファイルの大きさ・長さ。小ネタの画像と告知の部品の差し替えが使う。

オブジェクトの種類は先頭のエフェクトの名前で決まる。大きさは、その後ろの「標準描画」か「映像再生」の拡大率で持つ。
拡大率は動く値（`300.000,330.000,直線移動,0` = 始め・終わり・動き方・設定）のこともある。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path, PurePosixPath

from .aup2 import Object, decode_text, encode_text

KINDS = {"テキスト": "text", "画像ファイル": "image", "音声ファイル": "audio", "動画ファイル": "video"}
KINDS_JA = {"text": "テキスト", "image": "画像", "audio": "音声", "video": "動画"}
DRAW_EFFECTS = ("標準描画", "映像再生")
ZOOM = "拡大率"
NUMBER = re.compile(r"^-?\d+(?:\.\d+)?$")


def kind_of(o: Object) -> str | None:
    return KINDS.get(o.kind)


def file_of(o: Object) -> str:
    return (o.effects[0].get("ファイル") or "") if o.effects else ""


def file_name(o: Object) -> str:
    return PurePosixPath(file_of(o).replace("\\", "/")).name


def text_of(o: Object) -> str:
    return decode_text(o.effects[0].get("テキスト") or "") if o.effects else ""


def set_file(o: Object, path: str) -> None:
    o.effects[0].set("ファイル", path.replace("/", "\\"))


def set_text(o: Object, text: str) -> None:
    o.effects[0].set("テキスト", encode_text(text))


def _zoom_effect(o: Object):
    return next((e for e in o.effects[1:] if e.get("effect.name") in DRAW_EFFECTS and e.get(ZOOM) is not None), None)


def zoom_of(o: Object) -> str | None:
    e = _zoom_effect(o)
    return e.get(ZOOM) if e else None


def scale_zoom(o: Object, k: float) -> bool:
    """拡大率を k 倍する（動く値は始めと終わりの両方）。拡大率の無いオブジェクト・読めない値なら False。"""
    e = _zoom_effect(o)
    if e is None:
        return False
    parts = e.get(ZOOM).split(",")
    n = 2 if len(parts) >= 4 else 1
    if not all(NUMBER.match(p) for p in parts[:n]):
        return False
    parts[:n] = [f"{float(p) * k:.3f}" for p in parts[:n]]
    e.set(ZOOM, ",".join(parts))
    return True


def set_zoom(o: Object, z: float) -> bool:
    """拡大率を z（%）に止める（動く値なら動きを外す）。"""
    e = _zoom_effect(o)
    if e is None:
        return False
    e.set(ZOOM, f"{float(z):.3f}")
    return True


def _probe(path: str) -> dict | None:
    exe = shutil.which("ffprobe")
    if not exe or not Path(path).is_file():
        return None
    r = subprocess.run([exe, "-v", "error", "-show_entries", "format=duration:stream=width,height,codec_type",
                        "-of", "json", path], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError:
        return None


def media_size(path: str) -> tuple[int, int] | None:
    """画像・動画の大きさ（読めなければ None）。画像は Pillow、動画は ffprobe で読む。"""
    try:
        from PIL import Image
        with Image.open(path) as im:
            return im.size
    except (OSError, ValueError):
        pass
    d = _probe(path)
    for s in (d or {}).get("streams", []):
        if s.get("codec_type") == "video" and s.get("width") and s.get("height"):
            return int(s["width"]), int(s["height"])
    return None


def media_duration(path: str) -> float | None:
    d = _probe(path)
    try:
        return float(d["format"]["duration"]) if d else None
    except (KeyError, TypeError, ValueError):
        return None
