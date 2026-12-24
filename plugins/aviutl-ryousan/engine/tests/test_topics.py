"""題材ファイルと当て方（src.topics。YMM4 版 P243〜P246。写した: 決定 P26）。"""
import json

import pytest

from mini_env import ENVS
from src import build, media, topics
from trivia_env import REASONS, TriEnv

TOPIC = {"id": "goat", "subject": "Goat", "title": "叫ぶヤギは 2% の確率で生まれる", **REASONS,
         "lines": {"setup": {"text": "ヤギは 2% で\nさけぶ", "reading": "やぎわ/にぱーせんとで/さけぶ"}},
         "images": {"subject": {"file": "wiki_goat.png", "want": "ヤギの絵"}}}
FILE = {"version": 1, "name": "goat_topics", "kind": "trivia", "topics": [TOPIC]}
FILL = {"topics": [{"topic": "T1", "lines": {"L02": "setup"}, "images": {"S1": "subject"}}]}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENVS:
        monkeypatch.delenv(k, raising=False)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    e = TriEnv(tmp_path, monkeypatch)
    (e.ws / "goat.topics.json").write_text(json.dumps(FILE, ensure_ascii=False), encoding="utf-8")
    e.fill(FILL)
    return e


def _run(capsys, script) -> tuple[int, str]:
    rc = build.main([str(script)])
    c = capsys.readouterr()
    return rc, c.out + c.err


def test_topic_file_fills_the_line_trivia_and_image(env, capsys):
    s = env.tri_script(lines=[{"text": "いち"}, None], topics={"file": "goat.topics.json"})
    assert topics.main(["fill", str(s)]) == 0
    r = json.loads(capsys.readouterr().out)
    assert r["script"]["lines"][1] == {"text": "ヤギは 2% で\nさけぶ", "read": "やぎわ、にぱーせんとで、さけぶ"}
    assert r["script"]["trivia"][0]["subject"] == "Goat" and r["script"]["images"] == [{"slot": "S1", "file": "wiki_goat.png"}]
    assert r["script"]["kind"] == "trivia" and r["topics"]["use"] == {"T1": "goat"}
    rc, out = _run(capsys, s)
    assert rc == 0, out
    o = next(o for o in env.out_objects() if media.kind_of(o) == "image")
    assert media.file_name(o) == "wiki_goat.png"
    texts = [media.text_of(o) for o in env.out_objects() if media.kind_of(o) == "text"]
    assert "ヤギは 2% で\nさけぶ" in texts


def test_line_filled_by_the_topic_file_must_be_null(env, capsys):
    s = env.tri_script(lines=[{"text": "いち"}, {"text": "手で書いた"}], topics={"file": "goat.topics.json"})
    rc, out = _run(capsys, s)
    assert rc == 1 and "題材ファイルが埋める行です。null にしてください" in out


def test_topics_and_trivia_in_the_same_script_are_refused(env, capsys):
    s = env.tri_script(lines=[{"text": "いち"}, None], topics={"file": "goat.topics.json"}, trivia=[])
    rc, out = _run(capsys, s)
    assert rc == 1 and "topics（題材ファイル）と trivia の両方があります" in out


def test_missing_role_and_fill_mismatch_say_where(env, capsys):
    bad = {**FILE, "topics": [{**TOPIC, "images": {}}]}
    (env.ws / "goat.topics.json").write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    rc, out = _run(capsys, env.tri_script(lines=[{"text": "いち"}, None], topics={"file": "goat.topics.json"}))
    assert rc == 1 and "絵の役割 ['subject'] がありません" in out
    env.fill({"topics": [{"topic": "T1", "lines": {"L02": "setup"}, "images": {}}]})
    rc, out = _run(capsys, env.tri_script(lines=[{"text": "いち"}, None], topics={"file": "goat.topics.json"}))
    assert rc == 1 and "画像の枠 ['S1'] の当て先がありません" in out


def test_format_without_fill_says_where_to_write_it(env, capsys):
    (env.fmt_dir / "tri.fill.json").unlink()
    rc, out = _run(capsys, env.tri_script(lines=[{"text": "いち"}, None], topics={"file": "goat.topics.json"}))
    assert rc == 1 and "題材の当て方（tri.fill.json）がありません" in out


def test_check_says_which_topics_fit(env, capsys):
    assert topics.main(["check", str(env.ws / "goat.topics.json"), "--format", "tri"]) == 0
    r = json.loads(capsys.readouterr().out)
    assert r["ok"] and r["fits"] == {"T1": ["goat"]}


def test_reading_separators_become_pauses():
    assert topics.read_of("ぶらうざで/すぐ/ あそべるよ") == "ぶらうざで、すぐ、あそべるよ"
