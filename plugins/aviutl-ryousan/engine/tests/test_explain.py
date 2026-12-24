"""横の解説動画の組み立て（src.explain・src.figure。決定 P40・P41）。声の長さは渡すので、声のソフトは要らない。"""
import re
from pathlib import Path

import pytest

from src import aup2, explain as E, figure as F

ST = F.Style()


def _script(**scene):
    base = {"type": "question", "title": "国の豊かさは", "lines": [{"text": "一"}, {"text": "二"}]}
    return {"kind": "explain", "name": "t", "speaker": "れいむ", "scenes": [{**base, **scene}]}


def _compose(script, sec=1.0):
    return E.compose(script, [[(Path("C:/v/a.wav"), sec) for _ in s["lines"]] for s in script["scenes"]])


GRAPH = {"type": "graph", "curves": [{"points": [[0, 0], [0.5, 0.4], [1, 1]], "at": 0.5, "label": "成長", "dot": True}],
         "views": [{"at": 1, "x": 200, "y": 50, "zoom": 150}]}


def test_voices_never_overlap_and_the_ground_covers_everything():
    s = _script()
    s["scenes"].append({"type": "relation", "lines": [{"text": "三"}, {"text": "四"}],
                        "nodes": [{"id": "a", "text": "農家", "x": -400, "y": 0}, {"id": "b", "text": "パン屋", "x": 400, "y": 0, "at": 1}],
                        "edges": [{"from": "a", "to": "b", "text": "100円", "at": 1.5}]})
    doc, rows = _compose(s)
    doc = aup2.loads(doc.dumps())                      # 書いて読み戻しても同じ形
    objs = doc.objects(0)
    assert [r["text"] for r in rows] == ["一", "二", "三", "四"]
    by: dict = {}
    for o in objs:
        by.setdefault(o.layer, []).append(o)
    for layer, os_ in by.items():
        os_.sort(key=lambda o: o.start)
        assert all(a.end < b.start for a, b in zip(os_, os_[1:])), layer
    [ground] = by[0]
    assert ground.start == 0 and ground.end == max(o.end for o in objs)
    assert len(by[E.VOICE_LAYER]) == 4 and doc.layer_names(0)[E.VOICE_LAYER] == "声:れいむ"
    assert max(k for k in by if k != E.VOICE_LAYER) < E.VOICE_LAYER


def test_figure_appears_with_the_word_it_belongs_to():
    doc, rows = _compose(_script(notes=[{"text": "半ば", "x": 0, "y": 0, "at": 1.5}]))
    note = next(o for o in doc.objects(0) if o.effects[0].get("テキスト") == "半ば")
    assert note.start == round((rows[1]["start"] + rows[1]["sec"] / 2) * 30)


def test_view_has_one_value_per_key_and_starts_and_ends_at_rest():
    doc, _ = _compose(_script(**GRAPH))
    v = next(o for o in doc.objects(0) if o.kind == "グループ制御")
    for key in ("X", "Y", "拡大率"):
        *values, how, _ = v.effects[0].get(key).split(",")
        assert how == "直線移動" and len(values) == len(v.frames), key
    zoom = [float(x) for x in v.effects[0].get("拡大率").split(",")[:-2]]
    assert zoom[0] == 100 and zoom[-1] == 150 and zoom == sorted(zoom)
    x = [float(x) for x in v.effects[0].get("X").split(",")[:-2]]
    assert x[-1] == -300                                # 寄っても、中心にする所が画面の真ん中に来る
    assert v.frames == sorted(set(v.frames))
    assert zoom[2] - zoom[1] < zoom[len(zoom) // 2] - zoom[len(zoom) // 2 - 1]      # 動き出しはゆっくり


def test_line_script_is_complete_and_text_tones():
    it = F.lines(ST, [[(0, 0), (10.5, 5)]], 0, 30, "赤", head=20)
    lua = it.effects[2][1]["スクリプト"]
    assert "%%" not in lua and not re.search(r"%\([a-z]+\)[a-z]", lua)        # 埋め残しが無い
    assert "{0.0,0.0,10.5,5.0}" in lua and "0xe4555a" in lua
    assert lua.count("function") == 1 and "\n" not in lua
    t = F.text(ST, "生まれた*価値*と_差_", 0, 0, 40, 0, 10).effects[0][1]["テキスト"]
    assert t == "生まれた<#e4555a>価値<#>と<#2391c2>差<#>"


def test_curve_passes_through_the_points():
    p = [(0, 0), (10, 5), (20, 30), (40, 20)]
    c = F.curve(p)
    assert all(any(abs(a - x) < 1e-6 and abs(b - y) < 1e-6 for a, b in c) for x, y in p) and len(c) > 30


@pytest.mark.parametrize("scene, words", [
    ({"type": "絵"}, "知りません"), ({"title": ""}, "title"), ({"at": 5}, "行がありません"),
    ({"type": "relation", "nodes": [{"id": "a", "text": "a", "x": 0, "y": 0}], "edges": [{"from": "a", "to": "z"}]}, "nodes がありません")])
def test_mistakes_are_told_with_the_scene(scene, words):
    with pytest.raises(E.ExplainError, match=words):
        _compose(_script(**scene))


def test_build_refuses_a_short_script(tmp_path, monkeypatch, capsys):
    p = tmp_path / "a.json"
    p.write_text('{"format": "x", "lines": []}', encoding="utf-8")
    assert E.main([str(p)]) == 1
    assert "解説動画の台本ではありません" in capsys.readouterr().err
