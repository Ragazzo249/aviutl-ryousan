"""行ごとの声の wav を作り、長さを測る。同じ声・同じ文なら作り直さない。"""
from __future__ import annotations

import hashlib
import json
import wave
from pathlib import Path

from . import Voice, VoiceError
from .engines import synthesize


def cache_key(v: Voice, text: str) -> str:
    # 声のソフトの URL・exe は鍵に入れない（同じ声なら場所が変わっても同じ wav になる）
    ident = {"type": v.type, "spec": v.spec, "command": v.engine.get("command"), "text": text}
    return hashlib.sha1(json.dumps(ident, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def wav_seconds(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as w:
            return w.getnframes() / float(w.getframerate())
    except (wave.Error, EOFError, OSError) as e:
        raise VoiceError(f"wav を読めません: {path}（{e}）") from e


def line_wav(v: Voice, text: str, out_dir: Path, force: bool = False) -> tuple[Path, float, bool]:
    """(wav, 秒, 作ったか)。out_dir の下に鍵の名前で置く。"""
    out = out_dir / f"{cache_key(v, text)}.wav"
    made = False
    if force or not out.is_file():
        synthesize(v, text, out)
        made = True
    return out, wav_seconds(out), made
