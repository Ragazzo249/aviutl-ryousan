"""AviUtl ExEdit2 の本体と AviUtl2 MCP の在りかを探す（決定 P8・P9）。"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from . import config


def _env_path(name: str, *parts: str) -> Path | None:
    base = os.environ.get(name)
    return Path(base, *parts) if base else None


def exe_candidates() -> list[Path]:
    c = [config.optional_path("aviutl2_exe")]
    c += [_env_path("ProgramFiles", "AviUtl2", "aviutl2.exe"),
          _env_path("LOCALAPPDATA", "Programs", "AviUtl2", "aviutl2.exe")]
    return [p for p in c if p]


def find_exe() -> Path | None:
    for p in exe_candidates():
        if p.is_file():
            return p
    return None


def exe_version(exe: Path) -> str | None:
    """本体と同じフォルダの aviutl2.txt の頭の「AviUtl ExEdit2 version 2.1.18a」から取る（exe に版の情報が無い）。"""
    txt = exe.parent / "aviutl2.txt"
    try:
        head = txt.read_text(encoding="utf-8-sig", errors="replace")[:2000]
    except OSError:
        return None
    m = re.search(r"AviUtl ExEdit2 version (\S+)", head)
    return m.group(1) if m else None


@dataclass
class McpInstall:
    server_script: Path | None
    server_version: str | None
    bridge_version: str | None
    instance_dir: Path | None


def mcp_install() -> McpInstall:
    """AviUtl2 MCP（gomi1124/Aviutl2MCP）のサーバーと、AviUtl2 側のブリッジのプラグインを探す。"""
    root = _env_path("LOCALAPPDATA", "AviUtl2MCP")
    script = server_version = instance_dir = None
    if root and (root / "Run-AviUtl2MCP.ps1").is_file():
        script = root / "Run-AviUtl2MCP.ps1"
        instance_dir = root / "v1" / "instances"
        try:
            server_version = json.loads((root / "state" / "active-server.json").read_text(encoding="utf-8-sig")).get("version")
        except (OSError, ValueError):
            pass
    bridge_version = None
    manifest = _env_path("ProgramData", "aviutl2", "Plugin", "AviUtl2MCP", "manifest.json")
    if manifest and manifest.is_file():
        try:
            bridge_version = json.loads(manifest.read_text(encoding="utf-8-sig")).get("version")
        except ValueError:
            bridge_version = "?"
    return McpInstall(script, server_version, bridge_version, instance_dir)
