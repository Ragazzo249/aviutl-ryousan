"""フォーマットの登録（src.format_register）と、フォーマットからの組み立て（決定 P21・P22）。"""
import json
import shutil

import pytest

from mini_env import ENVS, Env, sine
from src import aup2, build, config, credits, format_register as fr, formats, lines


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENVS:
        monkeypatch.delenv(k, raising=False)


class Fx(Env):
    """minipack の親を写し、効果音と 2 つ目の声をパックの外の素材にした親（作業フォルダの parents/outside.aup2）。"""

    def __init__(self, root, monkeypatch):
        super().__init__(root, monkeypatch)
        self.outside_se = root / "手元の素材" / "ぽん.wav"
        self.outside_voice = root / "手元の素材" / "v2.wav"
        sine(self.outside_se, 0.3)
        sine(self.outside_voice, 1.0)
        text = self.parent.read_text(encoding="utf-8").replace(str(self.pack / "se" / "pon.wav"), str(self.outside_se))
        text = text.replace(str(self.pack / "parent" / "v2.wav"), str(self.outside_voice))
        self.own = self.ws / "parents" / "outside.aup2"
        self.own.parent.mkdir()
        self.own.write_text(text, encoding="utf-8")

    def write_script(self, name="s1", **kw):
        p = self.ws / f"{name}.json"
        p.write_text(json.dumps({"name": name, **kw}, ensure_ascii=False), encoding="utf-8")
        return p


@pytest.fixture()
def fx(tmp_path, monkeypatch):
    return Fx(tmp_path, monkeypatch)


def answers(fx, **row):
    p = fx.ws / "answers.json"
    p.write_text(json.dumps({"answers": {str(fx.outside_se): {"credit": "効果音: 手元の音", "source": "https://example.com/pon",
                                                               "redistribute": "yes", **row}}}, ensure_ascii=False),
                 encoding="utf-8")
    return p


def test_check_reports_lines_and_stops_on_missing_voice(fx):
    p, notes = fr.check(fx.own)
    assert [ln.character for ln in p.lines] == ["れいむ", "れいむ"] and notes == []
    (fx.ws / config.VOICES_FILE).write_text("{}", encoding="utf-8")
    pk = json.loads((fx.pack / "pack.json").read_text(encoding="utf-8"))
    pk["characters"] = {}
    (fx.pack / "pack.json").write_text(json.dumps(pk), encoding="utf-8")
    with pytest.raises(fr.RegisterError, match="れいむ"):
        fr.check(fx.own)


def test_check_stops_on_missing_material(fx):
    fx.outside_se.unlink()
    with pytest.raises(fr.RegisterError, match="見つかりません"):
        fr.check(fx.own)


def test_draft_is_usable_by_name_but_not_listed_as_registered(fx):
    out, _ = fr.draft(fx.own, "outside", title="手元の親", aliases=["手元"], max_sec=60)
    assert out == formats.drafts_dir() / "outside.format.json"
    f = formats.find("手元")
    assert f.draft and f.name == "outside" and [x["parent_text"] for x in f.lines] == ["いち", "に"]
    assert "outside" not in [g.name for g in formats.all_formats()]
    with pytest.raises(fr.RegisterError, match="もうあります"):
        fr.draft(fx.own, "outside")
    r = build.build(fx.write_script(format="outside", lines=[{"text": "あいう"}, {"text": "かきく"}]))
    assert json.loads((r.out.parents[1] / "_out" / "s1" / "s1.build.json").read_text(encoding="utf-8"))["format"] == "outside"


def test_promote_asks_for_sources_then_copies_and_rewrites(fx):
    fr.draft(fx.own, "outside")
    with pytest.raises(fr.NeedAnswers, match="1 件"):
        fr.promote("outside", "minipack")
    req = json.loads((config.out_dir() / "format_register" / "outside.answers.json").read_text(encoding="utf-8"))
    assert list(req["answers"]) == [str(fx.outside_se)]
    assert fr.main(["promote", "outside", "--pack", "minipack"]) == 2

    dest, notes = fr.promote("outside", "minipack", answers(fx))
    assert dest == fx.pack / "formats" / "outside.format.json" and notes == []
    parent_text = (fx.pack / "parents" / "outside.aup2").read_text(encoding="utf-8")
    assert str(fx.pack) not in parent_text and str(fx.outside_se) not in parent_text
    assert "\nfile=\n" in parent_text and "C:\\old" not in parent_text and "output.file" not in parent_text
    assert "ファイル=${PACK}\\materials\\outside\\ぽん.wav" in parent_text
    assert "ファイル=${PACK}\\se\\pon.wav" not in parent_text and "ファイル=${PACK}\\bgm\\song.wav" in parent_text
    assert (fx.pack / "materials" / "outside" / "ぽん.wav").is_file()
    assert (fx.pack / "materials" / "outside" / "v2.wav").is_file()  # パックの外の親の声も写す（出典は尋ねない）
    pk = json.loads((fx.pack / "pack.json").read_text(encoding="utf-8"))
    assert pk["formats"] == ["formats/outside.format.json"]
    rows = {a["id"]: a for a in json.loads((fx.pack / "assets.json").read_text(encoding="utf-8"))["assets"]}
    assert rows["outside/ぽん.wav"]["credit"] == "効果音: 手元の音" and rows["outside/v2.wav"]["kind"] == "voice"
    assert not (formats.drafts_dir() / "outside.format.json").exists()
    f = formats.find("outside")
    assert not f.draft and f.pack.name == "minipack" and f.parent == fx.pack / "parents" / "outside.aup2"

    r = build.build(fx.write_script(format="outside", lines=[{"text": "あいう"}, {"text": "かきく"}]))
    files = credits.files_of(r.out)
    assert all("${" not in x for x in files) and str(fx.pack / "materials" / "outside" / "ぽん.wav") in files
    assert "効果音: 手元の音" in credits.credits(r.out)["credits"]


def test_promote_refuses_to_overwrite(fx):
    fr.draft(fx.own, "outside")
    fr.promote("outside", "minipack", answers(fx))
    with pytest.raises(fr.RegisterError, match="--replace"):
        fr.draft(fx.own, "outside")
    fr.draft(fx.own, "outside", replace=True)
    assert not formats.find("outside").draft  # 登録し直しの途中でも、量産は登録済みを使う
    with pytest.raises(fr.RegisterError, match="もうあります"):
        fr.promote("outside", "minipack", answers(fx))
    fr.promote("outside", "minipack", answers(fx), replace=True)
    pk = json.loads((fx.pack / "pack.json").read_text(encoding="utf-8"))
    assert pk["formats"] == ["formats/outside.format.json"]


def test_bad_answer_is_asked_again(fx):
    fr.draft(fx.own, "outside")
    with pytest.raises(fr.NeedAnswers):
        fr.promote("outside", "minipack", answers(fx, redistribute="たぶん"))


def test_fixed_lines_and_max_sec(fx):
    fr.draft(fx.own, "outside", max_sec=1.0)
    p = formats.drafts_dir() / "outside.format.json"
    d = json.loads(p.read_text(encoding="utf-8"))
    d["lines"][0].update(fixed=True, parent_reading="いちばん", note="名乗り")
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    r = build.build(fx.write_script(format="outside", lines=[None, {"text": "かきくけこ"}]))
    assert r.rows[0]["text"] == "いち" and r.rows[0]["seconds"] == 0.4  # 読み「いちばん」の 4 文字
    assert any("上限 1 秒を超えています" in n for n in r.notes)
    with pytest.raises(build.BuildError, match="固定の行"):
        build.build(fx.write_script(format="outside", lines=[{"text": "ちがう"}, {"text": "か"}]))


def test_materialize_expands_for_editing(fx):
    fr.draft(fx.own, "outside")
    fr.promote("outside", "minipack", answers(fx))
    out = fx.ws / "edit" / "outside.aup2"
    fr.materialize("outside", out)
    text = out.read_text(encoding="utf-8")
    assert "${PACK}" not in text and str(fx.pack / "materials" / "outside" / "ぽん.wav") in text
    with pytest.raises(fr.RegisterError):
        fr.materialize("outside", fx.pack / "parents" / "outside.aup2")


def test_ymm4_formats_in_a_shared_pack_are_skipped(fx):
    (fx.pack / "formats").mkdir()
    (fx.pack / "formats" / "y.format.json").write_text(json.dumps({"name": "y", "parent": "../parent/y.ymmp"}),
                                                      encoding="utf-8")
    pk = json.loads((fx.pack / "pack.json").read_text(encoding="utf-8"))
    pk["formats"] = ["formats/y.format.json"]
    (fx.pack / "pack.json").write_text(json.dumps(pk), encoding="utf-8")
    assert formats.all_formats() == []
    with pytest.raises(formats.FormatError, match="ありません"):
        formats.find("y")


def test_unknown_variable_stops(fx):
    doc = aup2.loads(fx.parent.read_text(encoding="utf-8").replace(str(fx.pack), "${NOPE}"))
    with pytest.raises(formats.FormatError, match="NOPE"):
        formats.expand_doc(doc, None)


def test_lines_cli_with_format(fx, capsys):
    fr.draft(fx.own, "outside")
    assert lines.main(["--format", "outside"]) == 0
    assert "| 1 | れいむ | 0 | 1 | いち |  |" in capsys.readouterr().out
    shutil.rmtree(formats.drafts_dir())
    assert lines.main(["--format", "outside"]) == 1
