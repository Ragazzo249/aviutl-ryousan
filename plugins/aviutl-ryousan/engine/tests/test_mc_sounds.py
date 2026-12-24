"""Minecraft の効果音の取り出しと、${MC_SOUNDS} の扱い（決定 P26）。ゲームのファイルの形は小さく作る。"""
import hashlib
import json
import shutil
import subprocess

import pytest

from mini_env import ENVS, Env
from src import config, doctor, format_register as fr, formats, mc_sounds


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENVS:
        monkeypatch.delenv(k, raising=False)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def _put(mc, objects, key, data: bytes):
    h = hashlib.sha1(data).hexdigest()
    p = mc / "assets" / "objects" / h[:2] / h
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    objects[key] = {"hash": h, "size": len(data)}


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg が無い")
def test_extract_skips_music_and_finds_by_subtitle(env, tmp_path, capsys):
    ogg = tmp_path / "s.ogg"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=440:d=0.5",
                    "-c:a", "libvorbis", "-y", str(ogg)], check=True)
    mc = tmp_path / ".minecraft"
    objects = {}
    _put(mc, objects, "minecraft/sounds/mob/zombie/say1.ogg", ogg.read_bytes())
    _put(mc, objects, "minecraft/sounds/music/game/calm1.ogg", ogg.read_bytes() + b"x")
    _put(mc, objects, "minecraft/sounds.json", json.dumps(
        {"entity.zombie.ambient": {"sounds": ["mob/zombie/say1"], "subtitle": "subtitles.entity.zombie.ambient"}}).encode())
    _put(mc, objects, "minecraft/lang/ja_jp.json", json.dumps(
        {"subtitles.entity.zombie.ambient": "ゾンビがうめく"}, ensure_ascii=False).encode("utf-8"))
    (mc / "assets" / "indexes").mkdir(parents=True)
    (mc / "assets" / "indexes" / "27.json").write_text(json.dumps({"objects": objects}), encoding="utf-8")
    assert mc_sounds.main(["--minecraft", str(mc)]) == 0
    out = capsys.readouterr().out
    assert "効果音 1 件（music・records を除く）" in out
    assert (config.mc_sounds_dir() / "mob" / "zombie" / "say1.ogg").is_file()
    assert not (config.mc_sounds_dir() / "music").exists()
    assert mc_sounds.main(["find", "ゾンビ"]) == 0
    out = capsys.readouterr().out
    assert "ゾンビがうめく" in out and str(config.mc_sounds_dir() / "mob" / "zombie" / "say1.ogg") in out


def test_parent_using_mc_sounds_is_not_copied_into_the_pack(env, capsys):
    se = config.mc_sounds_dir() / "random" / "orb.ogg"
    se.parent.mkdir(parents=True)
    se.write_bytes(b"x")
    text = env.parent.read_text(encoding="utf-8").replace(str(env.pack / "se" / "pon.wav"), str(se))
    own = env.ws / "parents" / "mc.aup2"
    own.parent.mkdir()
    own.write_text(text, encoding="utf-8")
    fr.draft(own, "mc", "試し")
    dest, notes = fr.promote("mc", "minipack")
    parent = (env.pack / "parents" / "mc.aup2").read_text(encoding="utf-8")
    assert "ファイル=${MC_SOUNDS}\\random\\orb.ogg" in parent
    assert not any(p.name == "orb.ogg" for p in env.pack.rglob("*"))
    doc = formats.load_parent(formats.find("mc"))
    assert any(e.get("ファイル") == str(se) for o in doc.objects() for e in o.effects)
    rows = {r.item: r for r in doctor.check_packs(env.packs)}
    assert rows["Minecraft の効果音"].result == doctor.WARN and "python -m src.mc_sounds" in rows["Minecraft の効果音"].fix
