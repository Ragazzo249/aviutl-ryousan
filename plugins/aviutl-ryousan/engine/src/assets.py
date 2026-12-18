"""素材のパスの変数（${PACK}・${CHANNEL}・${WORKSPACE}・${MC_SOUNDS}）を展開する（YMM4 版の assets.py のうち、写したモジュールが使う分）。

${PACK} はフォーマットのパック、${CHANNEL} はそのパックのチャンネルのパック（config.channel_pack。formats_of で
名指しした利用者のパック）、${WORKSPACE} は作業フォルダ、${MC_SOUNDS} は取り出した Minecraft の効果音。
目録（assets.json）の読み書きは credits と format_register が持つ。
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Callable

from . import config
from .formats import pack_of_format  # noqa: F401  写したモジュールは assets.pack_of_format で引く

MANIFEST = "assets.json"
EXT = {"audio": {".mp3", ".wav", ".ogg", ".m4a", ".aac", ".flac", ".opus", ".wma"},
       "image": {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".ico"},
       "video": {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm", ".wmv"}}
VAR_RE = re.compile(r"\$\{([A-Z_]+)\}")

Context = dict[str, Callable[[], Path]]


def channel_dir_of(pack_dir: Path) -> Path:
    for p in config.packs():
        if p.dir == Path(pack_dir).resolve():
            return config.channel_pack(p).dir
    return Path(pack_dir)


def context(pack_dir: Callable[[], Path]) -> Context:
    return {"PACK": pack_dir, "WORKSPACE": config.workspace_dir, "CHANNEL": lambda: channel_dir_of(pack_dir()),
            "MC_SOUNDS": config.mc_sounds_dir}


def has_var(s: str) -> bool:
    return "${" in s


def expand(s: str, ctx: Context, where: str) -> str:
    """変数を展開した絶対パス。変数の無い値はそのまま返す（親が絶対パスで書いたものを変えない）。"""
    if not has_var(s):
        return s

    def rep(m: re.Match) -> str:
        f = ctx.get(m.group(1))
        if f is None:
            raise config.ConfigError(f"{where}: 知らないパスの変数 ${{{m.group(1)}}} です"
                                     f"（使えるのは {'・'.join('${' + k + '}' for k in ctx)}）: {s}")
        return str(f())
    return os.path.normpath(VAR_RE.sub(rep, s))


def norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(p))
