"""小ネタの題材と画像の差し替え（src.trivia。YMM4 版 P54〜P56・P107〜P110。写した: 決定 P26）。"""
import json

import pytest

from mini_env import ENVS
from src import build, config, media, trivia
from trivia_env import GOAT, REASONS, SAID, TriEnv


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENVS:
        monkeypatch.delenv(k, raising=False)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return TriEnv(tmp_path, monkeypatch)


def _run(capsys, script) -> tuple[int, str]:
    rc = build.main([str(script)])
    c = capsys.readouterr()
    return rc, c.out + c.err


def _image(env, name="t_01"):
    return next(o for o in env.out_objects(name) if media.kind_of(o) == "image")


def _log(env) -> list[dict]:
    return json.loads((env.pack / trivia.LOG_FILE).read_text(encoding="utf-8"))["topics"]


def test_slots_lists_the_parent_images_with_their_line(env, capsys):
    assert trivia.main(["slots", "--format", "tri"]) == 0
    out = capsys.readouterr().out
    assert "40\t5\tpic.png\tL02\t1.33〜2.33" in out and "画像 1 件" in out


def test_swaps_image_fits_size_and_records_topic(env, capsys):
    s = env.tri_script(trivia=[GOAT], images=[{"slot": "S1", "file": "wiki_goat.png"}])
    rc, out = _run(capsys, s)
    assert rc == 0, out
    o = _image(env)
    assert media.file_name(o) == "wiki_goat.png" and media.zoom_of(o) == "50.000,75.000,直線移動,0"  # 64 → 128 の長い辺
    assert "小ネタの画像: S1（T1）pic.png → wiki_goat.png（親の画像 64x32 の長い辺に合わせた（128x128））" in out
    assert "| T1 | Goat | 叫ぶヤギは 2% の確率で生まれる |" in out
    log = _log(env)
    assert [(t["subject"], t["name"], t["format"], t["source"]) for t in log] == [("Goat", "t_01", "tri", "ryousan")]
    assert (config.out_dir() / "t_01" / "t_01.trivia.md").is_file()
    rec = json.loads((config.out_dir() / "t_01" / "t_01.build.json").read_text(encoding="utf-8"))
    assert rec["trivia"]["images"][0]["to"] == "wiki_goat.png"
    # 同じ台本の 2 回目は記録を置き換える（重ねない）
    assert _run(capsys, s)[0] == 0 and len(_log(env)) == 1


def test_zoom_in_script_wins(env, capsys):
    s = env.tri_script(trivia=[GOAT], images=[{"slot": "S1", "file": "wiki_goat.png", "zoom": 80}])
    assert _run(capsys, s)[0] == 0
    assert media.zoom_of(_image(env)) == "80.000"


def test_used_subject_is_refused_for_another_script(env, capsys):
    assert _run(capsys, env.tri_script(trivia=[GOAT], images=[{"slot": "S1", "file": "wiki_goat.png"}]))[0] == 0
    rc, out = _run(capsys, env.tri_script("t_02", trivia=[{**GOAT, "subject": "goat"}],
                                          images=[{"slot": "S1", "file": "wiki_goat.png"}]))
    assert rc == 1 and "題材 'goat' は使用済みです" in out and "t_01" in out
    assert not (env.ws / "out" / "t_02.aup2").exists()
    assert trivia.main(["forget", "t_01"]) == 0 and _log(env) == []
    assert _run(capsys, env.tri_script("t_02", trivia=[GOAT], images=[{"slot": "S1", "file": "wiki_goat.png"}]))[0] == 0


def test_missing_image_and_unchanged_line_stop_before_writing(env, capsys):
    rc, out = _run(capsys, env.tri_script(trivia=[GOAT], images=[{"slot": "S1", "file": "wiki_none.png"}]))
    assert rc == 1 and "差し替える画像がまだありません" in out and "python -m src.wiki_image get" in out
    rc, out = _run(capsys, env.tri_script(lines=[{"text": "いち"}, {"text": "に"}], trivia=[GOAT],
                                          images=[{"slot": "S1", "file": "wiki_goat.png"}]))
    assert rc == 1 and "画像の出る行 ['L02'] の台詞が親のままです" in out
    rc, out = _run(capsys, env.tri_script(trivia=[GOAT]))
    assert rc == 1 and "その画像の枠 ['S1'] もすべて images に書いてください" in out
    assert not (env.ws / "out" / "t_01.aup2").exists() and not (env.pack / trivia.LOG_FILE).exists()


def test_image_with_a_do_not_use_mark_is_refused(env, capsys):
    (env.pack / "contents.json").write_text(json.dumps({"version": 1, "contents": [], "deny": [
        {"match": "wiki_goat*", "reason": "third_party", "note": "よその作品の絵"}]}, ensure_ascii=False), encoding="utf-8")
    rc, out = _run(capsys, env.tri_script(trivia=[GOAT], images=[{"slot": "S1", "file": "wiki_goat.png"}]))
    assert rc == 1 and "使わない印があります" in out and "よその作品の絵" in out


@pytest.mark.parametrize("kw, words", [({"known": None}, "known"), ({"novelty": "短い"}, "短すぎます"),
                                       ({"novelty_type": "edition"}, "novelty_type")])
def test_incomplete_or_hollow_reasons_are_refused(env, capsys, kw, words):
    t = {k: v for k, v in {**GOAT, **kw}.items() if v is not None}
    rc, out = _run(capsys, env.tri_script(trivia=[t], images=[{"slot": "S1", "file": "wiki_goat.png"}]))
    assert rc == 1 and words in out


def test_spoken_lines_without_number_or_condition_are_refused(env, capsys):
    t = {**GOAT, "title": "叫ぶヤギがいる"}
    rc, out = _run(capsys, env.tri_script(lines=[{"text": "いち"}, {"text": "ヤギはさけぶ"}], trivia=[t],
                                          images=[{"slot": "S1", "file": "wiki_goat.png"}]))
    assert rc == 1 and "数字・具体的な条件・版の違いが出てきません" in out


def test_rejected_fact_is_refused_but_another_fact_of_the_page_passes(env, capsys):
    assert trivia.main(["reject", "Goat", "叫ぶヤギは 2%", "--keys", "ヤギ", "--keys", "2%", "--reason", "攻略記事に載っている"]) == 0
    capsys.readouterr()
    rc, out = _run(capsys, env.tri_script(trivia=[GOAT], images=[{"slot": "S1", "file": "wiki_goat.png"}]))
    assert rc == 1 and "定番として外した事実「叫ぶヤギは 2%」" in out
    other = {**GOAT, "title": "ヤギは 3 ブロックまで跳ぶ", "novelty": "ヤギのジャンプは 3 ブロック（behavior の数値）"}
    rc, out = _run(capsys, env.tri_script(lines=[{"text": "いち"}, {"text": "ヤギは 3 ブロック跳ぶ"}], trivia=[other],
                                          images=[{"slot": "S1", "file": "wiki_goat.png"}]))
    assert rc == 0, out


def test_list_shows_used_and_rejected(env, capsys):
    assert trivia.main(["list", "--format", "tri"]) == 0
    assert "初回なので、どの題材も使えます" in capsys.readouterr().out
    assert _run(capsys, env.tri_script(trivia=[GOAT], images=[{"slot": "S1", "file": "wiki_goat.png"}]))[0] == 0
    assert trivia.main(["list"]) == 0
    assert "Goat\t叫ぶヤギは 2% の確率で生まれる\tt_01\ttri" in capsys.readouterr().out


def test_format_slot_must_match_parent_and_lines(env, capsys):
    f = env.fmt_dir / "tri.format.json"
    data = json.loads(f.read_text(encoding="utf-8"))
    data["trivia"]["images"][0]["layer"] = 4
    f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    rc, out = _run(capsys, env.tri_script(trivia=[GOAT], images=[{"slot": "S1", "file": "wiki_goat.png"}]))
    assert rc == 1 and "trivia.images が指す画像が親にありません" in out
    data["trivia"]["topics"][0]["lines"] = ["L09"]
    f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    rc, out = _run(capsys, env.tri_script())
    assert rc == 1 and "小ネタ T1 の行 L09 がフォーマットの lines にありません" in out


def test_trivia_is_refused_for_a_format_without_it_and_for_a_parent_script(env, capsys):
    s = env.ws / "m.json"
    s.write_text(json.dumps({"format": "mini", "lines": [{"text": "いち"}, {"text": SAID}], "trivia": [GOAT]},
                            ensure_ascii=False), encoding="utf-8")
    env.add_format()
    rc, out = _run(capsys, s)
    assert rc == 1 and "小ネタの区間（trivia）が無いので" in out
    s.write_text(json.dumps({"parent": str(env.parent), "lines": [{"text": "いち"}, {"text": SAID}], "trivia": [GOAT]},
                            ensure_ascii=False), encoding="utf-8")
    rc, out = _run(capsys, s)
    assert rc == 1 and "format でフォーマットを指す台本だけに書けます" in out


def test_reason_helpers():
    assert trivia.subject_key("Dried Kelp") == trivia.subject_key("dried_kelp")
    assert trivia.fold("ヤギ　の") == trivia.fold("やぎの")
    assert trivia.has_kind("しゃがんでいる間だけ", "condition") and trivia.has_kind("統合版では", "edition")
    assert trivia.reason_problems("t", GOAT, f"{GOAT['title']}\n{SAID}", []) == []
    assert any("使い回し" in p for p in trivia.reason_problems("t2", {**GOAT, **REASONS}, GOAT["title"], [("t1", GOAT)]))
