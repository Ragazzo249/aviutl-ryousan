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


def _map(**k):
    s = _script(type="map", bbox=[-10, -10, 10, 10], **k)
    s["scenes"][0]["_map"] = {"base": Path("C:/m/a.jpg"), "lines": Path("C:/m/b.png"), "fills": [Path("C:/m/c.png") for _ in k.get("fills", [])],
                              "box": (-20, -10, 20, 10), "size": (1920, 1080), "zoom": 50}
    return s


def _objs(doc, kind):
    return [o for o in doc.objects(0) if o.kind == kind]


def test_map_puts_places_by_longitude_and_latitude():
    doc, rows = _compose(_map(fills=[{"id": "AAA", "at": 1}], points=[{"lon": 10, "lat": 5, "text": "港", "by": [0, 0]}],
                              routes=[{"points": [[-20, 10], [20, -10]], "straight": True}]))
    port = next(o for o in _objs(doc, "テキスト") if o.effects[0].get("テキスト") == "港")
    assert (float(port.effects[1].get("X")), float(port.effects[1].get("Y"))) == (480, -270)
    assert port.effects[0].get("文字装飾") == "縁取り文字" and port.effects[0].get("文字色") == "ffffff"
    base, fill, lines = sorted(_objs(doc, "画像ファイル"), key=lambda o: o.layer)      # 国の色は衛星写真の上、国境線の下
    assert [Path(o.effects[0].get("ファイル")).name for o in (base, fill, lines)] == ["a.jpg", "c.png", "b.png"]
    assert base.start == 0 and fill.start == round(rows[1]["start"] * 30) and base.effects[1].get("拡大率") == "50.000"
    assert any("{-960.0,-540.0,960.0,540.0}" in o.effects[2].get("スクリプト") for o in _objs(doc, "図形") if len(o.effects) > 2 and o.effects[2].get("スクリプト"))


def test_map_view_stops_at_the_edge_and_keeps_the_source_still():
    doc, _ = _compose(_map(views=[{"at": 0, "lon": 20, "lat": 10, "zoom": 200}], source="出典: x", title="見出し",
                           notes=[{"text": "年表", "x": 0, "y": 0, "fixed": True}]))
    [v] = _objs(doc, "グループ制御")
    assert float(v.effects[0].get("X").split(",")[-3]) == -960 and float(v.effects[0].get("Y").split(",")[-3]) == 540
    top = v.layer + int(v.effects[0].get("対象レイヤー数"))
    still = {o.effects[0].get("テキスト"): o.layer for o in _objs(doc, "テキスト")}
    assert set(still) == {"出典: x", "見出し", "年表"} and min(still.values()) > top and len(set(still.values())) == 3


def test_bars_are_in_proportion_and_do_not_stick_out():
    doc, _ = _compose(_script(type="bars", title="", items=[{"text": "a", "value": 100}, {"text": "b", "value": 25, "at": 1}], width=800, left=-400))
    lua = [o.effects[2].get("スクリプト") for o in _objs(doc, "図形") if len(o.effects) > 2 and o.effects[2].get("スクリプト")]
    ends = sorted(float(re.search(r"local S=\{\{([-\d.,]+)\}\}", x)[1].split(",")[2]) for x in lua)
    assert ends == [-200, 400] and all("local CAP=0\\n" in x or "local CAP=0\n" in x for x in lua)


def test_table_rows_must_match_the_columns():
    row = {"type": "table", "title": "", "columns": ["国", "割合"]}
    doc, rows = _compose(_script(**row, rows=[{"cells": ["A", "1%"], "at": 1}]))
    cell = next(o for o in _objs(doc, "テキスト") if o.effects[0].get("テキスト") == "1%")
    assert cell.start == round(rows[1]["start"] * 30)
    with pytest.raises(E.ExplainError, match="columns の 2 と違います"):
        _compose(_script(**row, rows=[{"cells": ["A"]}]))


def test_photo_covers_the_screen(tmp_path):
    from PIL import Image
    p = tmp_path / "p.png"
    Image.new("RGB", (1000, 1000)).save(p)
    doc, _ = _compose(_script(type="photo", title="", file=str(p)))
    [o] = _objs(doc, "画像ファイル")
    assert o.effects[1].get("拡大率") == "192.000"
    with pytest.raises(E.ExplainError, match="写真が見つかりません"):
        _compose(_script(type="photo", title="", file=str(tmp_path / "none.jpg")))


@pytest.mark.parametrize("focus, at", [([0.5, 0], (0, 420)), ([0.5, 1], (0, -420)), ([0.5, 0.5], (0, 0)), ([0, 0.6], (0, -192))])
def test_photo_keeps_the_chosen_part_and_never_shows_the_ground(tmp_path, focus, at):
    from PIL import Image
    p = tmp_path / "p.png"
    Image.new("RGB", (1000, 1000)).save(p)                # 画面の幅に合わせると 1920×1920。上下に 420 ずつ余る
    doc, _ = _compose(_script(type="photo", title="", file=str(p), focus=focus))
    [o] = _objs(doc, "画像ファイル")
    assert (float(o.effects[1].get("X")), float(o.effects[1].get("Y"))) == at
    with pytest.raises(E.ExplainError, match="focus"):
        _compose(_script(type="photo", title="", file=str(p), focus=[0.5, 1.2]))


def test_source_ids_become_the_words_on_the_screen():
    s = _script(source=["a", "b"])
    s["sources"] = {"a": {"text": "白書"}, "b": {"text": "統計"}}
    doc, _ = _compose(s)
    assert "出典: 白書、統計" in [o.effects[0].get("テキスト") for o in _objs(doc, "テキスト")]
    s["scenes"][0]["source"] = ["c"]
    with pytest.raises(E.ExplainError, match="c が、台本の sources にありません"):
        _compose(s)


def test_bar_names_are_shown_from_the_start():
    # 棒が後の文で出る場面でも、画面が空のまま声だけにならない
    doc, rows = _compose(_script(type="bars", title="", items=[{"text": "名", "value": 1, "at": 1}]))
    name = next(o for o in _objs(doc, "テキスト") if o.effects[0].get("テキスト") == "名")
    assert name.start == round(rows[0]["start"] * 30) and rows[1]["start"] > rows[0]["start"]
