from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src import config


class EnvCase(unittest.TestCase):
    """設定の環境変数を消した状態で走らせ、作業フォルダとパックのフォルダを一時フォルダに作る。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ws = self.root / "ws"
        self.packs = self.root / "packs"
        self.ws.mkdir()
        self.packs.mkdir()
        clean = {k: v for k, v in os.environ.items()
                 if not k.startswith(config.ENV_PREFIX) and k != config.CONFIG_ENV}
        self._env = mock.patch.dict(os.environ, clean, clear=True)
        self._env.start()
        self.set_env(workspace_dir=str(self.ws), packs_dir=str(self.packs))

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def set_env(self, **kv):
        for k, v in kv.items():
            if v is None:
                os.environ.pop(config.env_name(k), None)
            else:
                os.environ[config.env_name(k)] = v

    def add_pack(self, name: str, meta: dict) -> Path:
        d = self.packs / name
        d.mkdir()
        meta = {"name": name, **meta}
        (d / config.PACK_FILE).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        return d

    def write_local_voices(self, data: dict) -> None:
        (self.ws / config.VOICES_FILE).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
