"""素材パックの pack.json の promo（告知の中身）の検査と、当て方で告知の枠に入れる運び。YMM4 版 P247〜P250。写した: 決定 P25・P26。"""
import json

import pytest

from channel_env import GOOD, PROMO, channel_pack, edit
from mini_env import ENVS, Env, sine
from src import build, claims, config, media, promo
from trivia_env import TriEnv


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


# --- 告知の枠に入れる（決定 P26） ---

FILL = {"promo": {"lines": {"L01": "name_lead"},
                  "items": [{"slot": "name_board", "frame": 0, "layer": 6, "parent_text": "ミニ鯖"},
                            {"slot": "name_voice", "frame": 45, "layer": 3, "parent_file": "pon.wav"}]}}


@pytest.fixture()
def tri(tmp_path, monkeypatch):
    e = TriEnv(tmp_path, monkeypatch)
    sine(e.pack / "promo" / "name.wav", 0.2)
    edit(e.pack / "pack.json", promo={**PROMO, "slots": {"name_board": {"text": "ミニch"}, "name_voice": {"audio": "promo/name.wav"}}})
    return e


def _build(capsys, s) -> tuple[int, str]:
    rc = build.main([str(s)])
    c = capsys.readouterr()
    return rc, c.out + c.err


def test_promo_of_the_pack_fills_the_line_and_the_parts(tri, capsys):
    tri.fill(FILL)
    rc, out = _build(capsys, tri.tri_script(lines=[None, {"text": "に"}]))
    assert rc == 0, out
    objs = tri.out_objects()
    texts = [media.text_of(o) for o in objs if media.kind_of(o) == "text"]
    assert "ミニch" in texts and "ミニ鯖" not in texts and "ミニちゃんねるだよ" in texts
    assert "name.wav" in [media.file_name(o) for o in objs if media.kind_of(o) == "audio"]
    assert "告知: ミニちゃんねる（パック minipack の promo）を当て方 tri.fill.json で告知の枠に入れた: 台詞 L01" in out
    assert "告知の部品: name_board（text、frame 0・layer 6）ミニ鯖 → ミニch" in out
    rec = json.loads((config.out_dir() / "t_01" / "t_01.build.json").read_text(encoding="utf-8"))
    assert rec["promo"]["lines"] == ["L01"] and len(rec["promo"]["items"]) == 2


def test_line_filled_by_the_promo_must_be_null(tri, capsys):
    tri.fill(FILL)
    rc, out = _build(capsys, tri.tri_script())
    assert rc == 1 and "告知の中身（pack.json の promo）が埋める行です。null にしてください" in out


def test_part_of_another_kind_and_moved_parent_are_refused(tri, capsys):
    tri.fill({"promo": {"lines": {"L01": "name_lead"},
                        "items": [{"slot": "name_voice", "frame": 0, "layer": 6},
                                  {"slot": "name_board", "frame": 1, "layer": 6}]}})
    rc, out = _build(capsys, tri.tri_script(lines=[None, {"text": "に"}]))
    assert rc == 1 and "audio の中身を、親のテキストのオブジェクト" in out and "テキスト・画像・音声・動画のオブジェクトがありません" in out


def test_without_fill_the_parent_promo_stays_with_a_note(tri, capsys):
    rc, out = _build(capsys, tri.tri_script())
    assert rc == 0 and "告知の枠は親のままです" in out


def test_channel_pack_naming_the_format_pack_needs_a_fill_or_the_mark(tri, capsys):
    d = channel_pack(tri, profile=GOOD)
    rc, out = _build(capsys, tri.tri_script())
    assert rc == 1 and "親の告知（パック minipack のもの）が残ります" in out and "formats_without_promo" in out
    edit(d / "pack.json", profile={**GOOD, "formats_without_promo": ["tri"]})
    claims.path_of(tri.ws / "t_01.json").write_text(json.dumps({"version": 1, "claims": [{"lines": ["L02"], "type": "reaction"}]}),
                                                    encoding="utf-8")
    rc, out = _build(capsys, tri.tri_script(lines=[{"text": "いち"}, {"text": "すごい"}]))
    assert rc == 0 and "告知を入れずに使います" in out


def test_check_with_a_format(tri, capsys):
    tri.fill(FILL)
    rc, r = _check(capsys, "--format", "tri")
    assert rc == 0 and r["packs"][0]["format"] == "tri" and r["packs"][0]["fill"].endswith("tri.fill.json")
