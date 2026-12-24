"""演出の検出器（src.effect_detect。YMM4 版 P310 の写し）。

合成の動画は模様の土台（手元の録画に頼らない）で、短く作る（tests/effect_synth.py）。
"""
import shutil

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("cv2")
pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg が無い")

from effect_synth import Fx, Scene, build, score  # noqa: E402
from src import effect_detect as ed  # noqa: E402


def _run(tmp_path, scene):
    v, truth = build(scene, tmp_path)
    f = ed.extract(v)
    return ed.detect_all(f), truth, f


def test_whole_screen_effects_hit_on_time(tmp_path):
    sc = Scene("全体", 7.5, fx=[
        Fx("フラッシュ", "白", 1.0, 0.25),
        Fx("揺れ", "-", 2.2, 0.6, p={"amp": 10, "hz": 15}),
        Fx("ぼかし", "-", 3.8, 0.5, p={"sigma": 4}),
        Fx("色の変化", "白黒", 5.2, 0.8),
        Fx("グリッチ", "RGB の色ずれ", 6.6, 0.1, p={"px": 8}),
    ])
    evs, truth, f = _run(tmp_path, sc)
    r = score(evs, truth, f.fps)
    assert not r["misses"], r["misses"]
    assert not r["false"], [(e["t0"], e["kind"], e["sub"]) for e in r["false"]]
    assert max(abs(h["err_f"]) for h in r["hits"]) <= 3
    fl = next(h["event"] for h in r["hits"] if h["truth"]["kind"] == "フラッシュ")
    assert fl["origin"] == "編集"


def test_overlay_bounce_and_cut(tmp_path):
    sc = Scene("文字と切り替え", 6.0, fx=[Fx("重ね物の動き", "はね（縦）", 1.2, 0.3, "text", {"amp": 30}),
                                       Fx("重ね物の動き", "揺れ", 2.6, 0.5, "text", {"amp": 10, "hz": 10})],
               transitions=[("cut", 4.5, 0.0)])
    evs, truth, f = _run(tmp_path, sc)
    r = score(evs, truth, f.fps)
    assert not r["misses"], r["misses"]
    assert not r["false"], [(e["t0"], e["kind"], e["sub"]) for e in r["false"]]
    subs = {h["truth"]["t0"]: h["event"]["sub"] for h in r["hits"]}
    assert subs[1.2].startswith("はね") and subs[2.6] == "揺れ" and subs[4.5] == "カット"


def test_no_effect_no_detection(tmp_path):
    evs, truth, _ = _run(tmp_path, Scene("無し", 5.0))
    assert truth == []
    assert [e for e in evs if e["origin"] != "録画の中"] == []


def test_spread_holds_removes_duplicate_frame_zigzag():
    """30 fps の録画を 60 fps に入れた重複コマ（動き 0 と 2v の交互）は、等分して揺れに見せない。"""
    n = 40
    f = ed.Feat(fps=60, n=n, gray=np.zeros((n, 4, 4), np.uint8), sm=np.zeros((n, 2, 2), np.uint8),
                lab=np.zeros((n, 4), np.float32), luma=np.zeros(n), cell_y=np.zeros((n, 12, 7)),
                sharp=np.zeros((n, 16, 9)), cell_var=np.zeros((n, 16, 9)), rgb_shift=np.zeros((n, 3), np.float32),
                mats=np.zeros((n, 2, 3), np.float32), motion=np.zeros((n, 6), np.float32), valid=np.ones(n, bool),
                cut=np.zeros(n, np.float32), band=np.zeros((n, ed.BANDS), np.float32))
    for t in range(1, n):
        f.motion[t] = (0, 0, 0, 0, 1.0, 1.0) if t % 2 else (4.0, 0, 0, 0, 0.9, 0.0)
    ed._spread_holds(f)
    assert np.allclose(f.motion[3:n - 1, 0], 2.0)
