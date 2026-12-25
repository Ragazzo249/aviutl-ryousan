"""解説動画の確かめと概要欄（src.explain_check。決定 P51・P52）。声のソフトと AviUtl2 は偽物。"""
import json
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image

from src import config, explain as E, explain_check as C, export
from src.export_log import sha256

SRC = {"eia": {"text": "U.S. EIA（2026年3月）", "url": "https://example.com/eia", "kind": "一次", "quote": "20.9 million", "checked": "2026-12-25"},
       "news": {"text": "白書の報道", "url": "https://example.com/n", "kind": "報道", "quote": "206日", "checked": "2026-12-25"}}


@pytest.fixture
def ws(tmp_path, monkeypatch):
    (tmp_path / "packs").mkdir()
    monkeypatch.setenv(config.env_name("workspace_dir"), str(tmp_path))
    monkeypatch.setenv(config.env_name("packs_dir"), str(tmp_path / "packs"))
    return tmp_path


def _script(ws, scenes, **k):
    p = ws / "s.json"
    p.write_text(json.dumps({"kind": "explain", "name": "海峡の話", "speaker": "れいむ", "scenes": scenes, **k}, ensure_ascii=False), encoding="utf-8")
    return p


def test_facts_finds_numbers_without_a_source(ws, capsys):
    p = _script(ws, [{"type": "question", "lines": [{"text": "1日に2090万バレル。", "src": "eia"}, {"text": "備蓄は206日分。"},
                                                    {"text": "理由は2つ。", "src": False}, {"text": "条約に入っていない。"}]}], sources=SRC)
    assert C.main(["facts", str(p)]) == 1
    out = capsys.readouterr().out
    assert "場面 1: 数字の出どころが無い: 備蓄は206日分。" in out
    assert "無い: 1日に" not in out and "理由は" not in out
    assert "- 場面 1: 条約に入っていない。" in out            # 数字の無い事実も、見落とさないように並べる


def test_facts_tells_what_is_not_primary_and_what_is_broken(ws, capsys):
    ok = _script(ws, [{"type": "bars", "source": ["eia"], "lines": [{"text": "206日分。", "src": ["news"]}]}], sources=SRC)
    assert C.main(["facts", str(ok)]) == 0
    out = capsys.readouterr().out
    assert "どれも出どころがあります（2 件）" in out and "- 白書の報道（報道。場面 1）" in out and "EIA" not in out
    r = C.facts({"scenes": [{"lines": [{"text": "a", "src": ["x", "y"]}]}], "sources": {"x": {**SRC["eia"], "quote": ""}}})
    assert r["unknown"] == ["y"] and r["broken"] == [("x", "quote")]


def test_kana_shows_what_the_voice_will_say(ws, monkeypatch, capsys):
    (ws / "voices.json").write_text('{"characters": {"れいむ": {"engine": "voicevox", "speaker": 1}}}', encoding="utf-8")
    monkeypatch.setattr(C, "reading", lambda v, text: f"ヨミ'/{text}")
    p = _script(ws, [{"type": "question", "lines": [{"text": "日本", "read": "にほん"}, {"text": "海"}]}])
    assert C.main(["kana", str(p)]) == 0
    assert capsys.readouterr().out.splitlines() == ["1 日本", "    ヨミにほん", "1 海", "    ヨミ海"]


def _built(ws, monkeypatch, scenes, **k):
    """声は 12 秒ずつとして組み立てる。"""
    (ws / "voices.json").write_text('{"characters": {"れいむ": {"engine": "aquestalk", "preset": "れいむ"}}}', encoding="utf-8")
    wav = ws / "voices" / "a.wav"
    monkeypatch.setattr(E, "line_wav", lambda v, text, d: (wav, 12.0, False))
    p = _script(ws, scenes, **k)
    out, _, _ = E.build(p)
    return p, out


CH = lambda head: {"type": "chapter", "head": head, "lines": [{"text": "a"}]}
OPEN = {"type": "question", "title": "なぜ", "lines": [{"text": "a", "src": "eia"}]}


def test_describe_writes_contents_and_sources(ws, monkeypatch):
    p, out = _built(ws, monkeypatch, [OPEN, CH("海の *道*"), {**CH("二つ目"), "source": "出典: 国土交通省"}], sources=SRC, description="頭の文。")
    text, notes = C.describe(out)
    assert text.startswith("頭の文。\n\n【目次】\n0:00 海峡の話\n0:13 海の 道\n") and notes == []
    assert "・U.S. EIA（2026年3月）\n  https://example.com/eia" in text and "・国土交通省" in text and "白書" not in text
    p.write_text(p.read_text(encoding="utf-8").replace("二つ目", "二つ目の章"), encoding="utf-8")
    assert any("組み直して" in n for n in C.describe(out)[1])


def test_describe_leaves_out_contents_youtube_would_ignore(ws, monkeypatch):
    _, out = _built(ws, monkeypatch, [OPEN, CH("一つだけ")], description="x")
    text, notes = C.describe(out)
    assert "目次" not in text and any("3 つに足りない" in n for n in notes)


def test_clock_and_chapter_marks():
    assert [C.clock(v) for v in (0, 59.9, 125, 3723)] == ["0:00", "0:59", "2:05", "1:02:03"]
    t = {"fps": 30, "scenes": [{"type": "chapter", "start": s * 30, "end": s * 30 + 30, "title": str(s)} for s in (2, 40, 45)]}
    toc, warn = C.chapters(t, "名")
    assert toc[0] == "0:00 2" and "40・45" in warn           # 頭の近くの章は 0:00 にまとめる


def test_stills_draws_the_end_of_each_scene_and_closes(ws, monkeypatch):
    _, out = _built(ws, monkeypatch, [OPEN] + [CH(str(n)) for n in range(10)])
    times = C.timing(out)
    asked, closed = [], []

    def frame(client, inst, t, f):
        asked.append(f)
        b = BytesIO()
        Image.new("RGB", (192, 108), (255, 0, 0)).save(b, "PNG")
        return b.getvalue()
    monkeypatch.setattr(export, "render_frame", frame)
    monkeypatch.setattr(export, "wait_instance", lambda c, pid, path: ("i", 0))

    class Client:
        def __enter__(self): return self
        def __exit__(self, *e): closed.append("client")
    proc = lambda: SimpleNamespace(pid=1, close=lambda: closed.append("aviutl2"))
    made = C.stills(out, None, proc, Client)
    assert asked == [s["end"] - C.BEFORE_END for s in times["scenes"]] and closed == ["client", "aviutl2"]
    assert [Image.open(p).size for p in made] == [(2880, 1620), (1920, 540)]       # 9 枚と 2 枚
    asked.clear()
    C.stills(out, "3", proc, Client)
    assert asked == [times["scenes"][2]["end"] - C.BEFORE_END]
    assert all(p.is_file() for p in made)                    # 選んだ場面の絵で、全部の絵を消さない
    with pytest.raises(E.ExplainError, match="場面 99"):
        C.stills(out, "99", proc, Client)


def test_scene_times_cover_the_whole_video(ws, monkeypatch):
    p, out = _built(ws, monkeypatch, [OPEN, CH("a")])
    s = C.timing(out)["scenes"]
    assert s[0]["start"] == 0 and s[1]["start"] == s[0]["end"] + 1 and s[1]["end"] + 1 == export.target(out).frames
    assert C.timing(out)["script_sha256"] == sha256(p)


def test_the_example_and_types_in_the_skill_are_real():
    """スキルの書式の説明が、エンジンとずれない。"""
    from pathlib import Path
    doc = (Path(__file__).parents[2] / "skills/explain/references/scenes.md").read_text(encoding="utf-8")
    script = json.loads(doc.split("```json\n")[1].split("```")[0])
    E.compose(script, [[(Path("C:/v/a.wav"), 1.0) for _ in s["lines"]] for s in script["scenes"]])
    r = C.facts(script)
    assert not (r["missing"] or r["unknown"] or r["broken"] or r["silent"])
    assert not [t for t in E.TYPES if f"| `{t}` |" not in doc]
