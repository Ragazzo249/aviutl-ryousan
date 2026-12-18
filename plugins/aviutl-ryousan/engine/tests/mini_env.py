"""pytest で使う小さな環境: 素材パック minipack（親の .aup2・効果音・BGM・素材の目録）と、1 本組み立てた作業フォルダ。
YMM4 版の tests/test_assets.py の Env と同じ役割。"""
from __future__ import annotations

import json
import math
import struct
import sys
import wave
from pathlib import Path

import pytest

from src import build, config

ENVS = [config.env_name(k) for k in config.KEYS | config.OPTIONAL_KEYS] + [config.CONFIG_ENV]

TTS = ("import sys, wave\n"
       "text, out = sys.argv[1], sys.argv[2]\n"
       "w = wave.open(out, 'wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)\n"
       "w.writeframes(b'\\0\\0' * (800 * len(text))); w.close()\n")  # 1 文字 0.1 秒

ASSETS = [
    {"id": "pon", "path": "${PACK}/se/pon.wav", "kind": "se", "credit": "効果音: テストの効果音",
     "source": "https://example.com/se テストの配布元", "redistribute": "yes"},
    {"id": "bgm", "path": "${PACK}/bgm", "kind": "bgm", "credit": "BGM: テストの曲",
     "source": "https://example.com/bgm", "redistribute": "yes"},
]


def sine(path: Path, seconds: float, rate: int = 8000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(i / 10))) for i in range(int(seconds * rate))))


def parent_text(pack: Path) -> str:
    def obj(i, layer, start, end, effects):
        out = [f"[{i}]", f"layer={layer}", "scene=1", f"frame={start},{end}"]
        for k, eff in enumerate(effects):
            out += [f"[{i}.{k}]"] + [f"{a}={b}" for a, b in eff]
        return out

    def audio(path):
        return [[("effect.name", "音声ファイル"), ("再生位置", "0.000,0.000,再生範囲,0"), ("再生速度", "100.00"),
                 ("ファイル", str(path)), ("ループ再生", "0")], [("effect.name", "音声再生"), ("音量", "100.00"), ("左右", "0.00")]]

    def text(t):
        return [[("effect.name", "テキスト"), ("サイズ", "80.00"), ("テキスト", t)], [("effect.name", "標準描画"), ("拡大率", "100.000")]]

    lines = ["[project]", "version=2011801", "file=C:\\old.aup2", "display.scene=1",
             "[scene.0]", "scene=0", "name=Root", "video.rate=30", "video.scale=1",
             "[scene.1]", "scene=1", "name=本編", "video.width=1080", "video.height=1920",
             "video.rate=30", "video.scale=1", "audio.rate=44100", "output.file=C:\\old\\a.mp4"]
    lines += obj(0, 1, 0, 29, audio(pack / "parent" / "v1.wav"))
    lines += obj(1, 2, 0, 39, text("いち"))
    lines += obj(2, 1, 40, 69, audio(pack / "parent" / "v2.wav"))
    lines += obj(3, 2, 40, 89, text("に"))
    lines += obj(4, 3, 45, 54, audio(pack / "se" / "pon.wav"))
    lines += obj(5, 4, 0, 89, audio(pack / "bgm" / "song.wav"))
    lines += ["[layer.0]", "layer=1", "scene=1", "name=声:れいむ", "[layer.1]", "layer=2", "scene=1", "name=字幕"]
    return "\r\n".join(lines) + "\r\n"


def write_assets(pack: Path, rows: list[dict]) -> None:
    (pack / "assets.json").write_text(json.dumps({"version": 1, "assets": rows}, ensure_ascii=False), encoding="utf-8")


class Env:
    def __init__(self, root: Path, monkeypatch):
        self.ws = root / "作業"
        self.ws.mkdir()
        self.packs = root / "packs"
        self.pack = self.packs / "minipack"
        (self.pack / "parent").mkdir(parents=True)
        (self.pack / "pack.json").write_text(json.dumps({
            "name": "minipack",
            "characters": {"れいむ": {"voice": {"engine": "fake"}, "credit": "声: テストの声"}}}, ensure_ascii=False),
            encoding="utf-8")
        for rel, sec in (("parent/v1.wav", 1.0), ("parent/v2.wav", 1.0), ("se/pon.wav", 0.3), ("bgm/song.wav", 3.0)):
            sine(self.pack / rel, sec)
        write_assets(self.pack, ASSETS)
        self.parent = self.pack / "parent" / "mini.aup2"
        self.parent.write_bytes(parent_text(self.pack).encode("utf-8"))
        tts = root / "tts.py"
        tts.write_text(TTS, encoding="utf-8")
        (self.ws / config.VOICES_FILE).write_text(json.dumps(
            {"engines": {"fake": {"type": "command", "command": [sys.executable, str(tts), "{text}", "{out}"]}}}),
            encoding="utf-8")
        monkeypatch.setenv(config.env_name("workspace_dir"), str(self.ws))
        monkeypatch.setenv(config.env_name("packs_dir"), str(self.packs))
        self.script = self.ws / "mini_01.json"
        self.script.write_text(json.dumps({"parent": str(self.parent), "name": "mini_01", "format": "mini",
                                           "lines": [{"text": "あいうえお"}, {"text": "かきくけこさしす"}]},
                                          ensure_ascii=False), encoding="utf-8")
        self.out = self.ws / "out" / "mini_01.aup2"
        self.work = self.ws / "_out" / "mini_01"

    def run(self) -> int:
        return build.main([str(self.script)])

    def set_assets(self, f) -> None:
        write_assets(self.pack, [f(dict(a)) for a in ASSETS])

    def add_format(self, name: str = "mini", **extra) -> Path:
        """minipack に親 mini.aup2 のフォーマットを登録する（台詞は「いち」「に」の 2 行）。"""
        f = self.pack / "formats" / f"{name}.format.json"
        f.parent.mkdir(exist_ok=True)
        f.write_text(json.dumps({"version": 1, "name": name, "title": "ミニ", "parent": "../parent/mini.aup2", "scene": "本編",
                                 "lines": [{"id": f"L{i + 1:02d}", "index": i, "character": "れいむ", "part": "",
                                            "parent_text": t, "parent_reading": "", "fixed": False}
                                           for i, t in enumerate(("いち", "に"))], **extra}, ensure_ascii=False),
                     encoding="utf-8")
        pk = json.loads((self.pack / "pack.json").read_text(encoding="utf-8"))
        pk["formats"] = sorted(set(pk.get("formats") or []) | {f"formats/{name}.format.json"})
        (self.pack / "pack.json").write_text(json.dumps(pk, ensure_ascii=False), encoding="utf-8")
        return f


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)
