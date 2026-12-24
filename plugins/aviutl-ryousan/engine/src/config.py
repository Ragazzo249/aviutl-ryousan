"""ユーザー設定の読み込み（決定 P9）。

キーごとに上が優先:
  1. 環境変数 CLAUDE_PLUGIN_OPTION_<KEY>。スキルが `${user_config.<key>}` をこれに入れてエンジンを呼ぶ
  2. 環境変数 AVIUTL_RYOUSAN_CONFIG が指す設定ファイル（templates/config.example.json の形）。手で動かすとき用
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .errors import RyousanError

ENV_PREFIX = "CLAUDE_PLUGIN_OPTION_"
CONFIG_ENV = "AVIUTL_RYOUSAN_CONFIG"
KEYS = {"workspace_dir": "作業フォルダ", "packs_dir": "素材パックのフォルダ"}
OPTIONAL_KEYS = {"aviutl2_exe": "AviUtl ExEdit2 の本体（aviutl2.exe）",
                 "aquestalk_player_exe": "AquesTalkPlayer の本体（AquesTalkPlayer.exe）"}
PACK_FILE = "pack.json"
VOICES_FILE = "voices.json"
# スキル本文の置き換えが効かなかったとき、値がこの形のまま渡ってくる
UNSET_MARK = "${user_config."


class ConfigError(RyousanError):
    pass


def env_name(key: str) -> str:
    return ENV_PREFIX + key.upper()


def _file_values() -> dict:
    raw = os.environ.get(CONFIG_ENV, "")
    if not raw.strip():
        return {}
    p = Path(raw)
    if not p.is_file():
        raise ConfigError(f"設定ファイルが見つかりません（{CONFIG_ENV}={raw}）")
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ConfigError(f"設定ファイルの JSON が壊れています: {p}（{e}）") from e
    if not isinstance(data, dict):
        raise ConfigError(f"設定ファイルがオブジェクトではありません: {p}")
    return data


def value(key: str) -> str | None:
    """未設定（無い・空・置き換わっていない）なら None。"""
    v = os.environ.get(env_name(key))
    if v is None:
        v = _file_values().get(key)
    if v is None:
        return None
    if not isinstance(v, str):
        raise ConfigError(f"{(KEYS | OPTIONAL_KEYS)[key]}（{key}）が文字列ではありません: {v!r}")
    v = v.strip()
    if not v or v.startswith(UNSET_MARK):
        return None
    return v


def required_dir(key: str) -> Path:
    v = value(key)
    if v is None:
        raise ConfigError(f"{KEYS[key]}（{key}）が未設定です。/plugin で aviutl-ryousan の設定に入れてください")
    p = Path(v)
    if not p.is_dir():
        raise ConfigError(f"{KEYS[key]}（{key}）のフォルダがありません: {p}")
    return p


def workspace_dir() -> Path:
    return required_dir("workspace_dir")


def packs_dir() -> Path:
    return required_dir("packs_dir")


def optional_path(key: str) -> Path | None:
    v = value(key)
    return Path(v) if v else None


def load_json(path: Path, what: str) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as e:
        raise ConfigError(f"{what}が見つかりません: {path}") from e
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ConfigError(f"{what}の JSON が壊れています: {path}（{e}）") from e
    if not isinstance(data, dict):
        raise ConfigError(f"{what}がオブジェクトではありません: {path}")
    return data


def packs(root: Path | None = None) -> list[tuple[Path, dict]]:
    """packs_dir の直下で pack.json を持つフォルダをすべて有効なパックとする（YMM4 版 P10 と同じ）。"""
    root = root or packs_dir()
    found = []
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        f = d / PACK_FILE
        if f.is_file():
            found.append((d, load_json(f, "パックの pack.json ")))
    return found


def local_voices(ws: Path | None = None) -> dict:
    """作業フォルダの voices.json（この PC だけの声の設定）。無ければ空。"""
    ws = ws or workspace_dir()
    f = ws / VOICES_FILE
    if not f.is_file():
        return {}
    return load_json(f, "作業フォルダの voices.json ")
