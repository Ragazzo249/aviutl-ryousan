"""素材パックの pack.json の promo（告知の中身）の検査。YMM4 版 P247〜P250。当て方で枠に入れる運びは段 C6c-2。"""
import json

import pytest

from channel_env import PROMO, channel_pack
from mini_env import ENVS, Env
from src import promo


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENVS:
        monkeypatch.delenv(k, raising=False)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def _check(capsys, *argv) -> tuple[int, dict]:
    rc = promo.main(["check", *argv])
    return rc, json.loads(capsys.readouterr().out)


def test_pack_without_promo_is_fine(env, capsys):
    rc, r = _check(capsys, "--pack", "minipack")
    assert rc == 0 and r["packs"][0]["promo"] is None and "告知の枠は親のまま" in r["packs"][0]["note"]


def test_promo_with_files_passes(env, capsys):
    channel_pack(env)
    rc, r = _check(capsys)
    assert rc == 0 and [p["pack"] for p in r["packs"]] == ["mych"]
    assert r["packs"][0]["slots"] == {"logo": "image", "name_voice": "audio", "name_board": "text", "footage": "video"}


def test_missing_file_and_absolute_path_fail(env, capsys):
    d = channel_pack(env)
    (d / "promo" / "logo.png").unlink()
    bad = json.loads(json.dumps(PROMO))
    bad["slots"]["name_voice"] = {"audio": "C:/Users/x/name.wav"}
    data = json.loads((d / "pack.json").read_text(encoding="utf-8"))
    data["promo"] = bad
    (d / "pack.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    rc, r = _check(capsys, "--pack", "mych")
    errs = "\n".join(r["packs"][0]["errors"])
    assert rc == 1 and "promo.slots.logo: ファイルがありません" in errs and "絶対パスは書けません" in errs


def test_broken_promo_is_a_schema_error(env, capsys):
    channel_pack(env, promo={"version": 1, "name": "x"})
    rc, r = _check(capsys, "--pack", "mych")
    assert rc == 1 and "promo.schema.json" in r["error"]
