"""動きの追跡（YMM4 版の動きの追跡 の写し。YMM4 版 P297）: YMM4 の補間・当てはめ・合成の正解つき動画での受け入れの線。"""
import json
import shutil
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("cv2")

import motion_synth as Y  # noqa: E402
from src import motion_fit as M  # noqa: E402

DATA = Path(__file__).parent / "data" / "ymm4_anim_ref.json"
need_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg が無い")

# テストは 540×960 で作る（速さのため）。位置の線は画素なので大きさに合わせて縮める（1080 での 3 px = 540 での 1.5 px）
SIZE = (540, 960)
K = SIZE[0] / 1080


# ---------- YMM4 の補間 ----------

def test_curve_matches_ymm4_engine():
    """YMM4 4.57 の本体（Animation.GetValue）が返した値と、ymm4_curve が同じ（Elastic 以外の 37 種と中間点の例）。"""
    ref = json.loads(DATA.read_text(encoding="utf-8"))
    assert len(ref["cases"]) == 41
    for c in ref["cases"]:
        keys = [0] + c["frames"] + [c["len"]]
        y = M.ymm4_curve(keys, c["values"], c["type"], c["sample"])
        tol = 2e-3 * max(1.0, float(np.ptp(c["values"])))
        assert np.abs(y - np.array(c["ymm4"])).max() <= tol, c["type"]
        assert c["ymm4_values"] == c["values"]   # 値は中間点の数 + 2 個のまま読まれる


def test_ease_all_matches_ease():
    t = np.linspace(0, 1, 997)
    tab = M.ease_all(t)
    for i, k in enumerate(M.TYPES):
        assert np.abs(tab[i] - M.ease(k, t)).max() < 1e-3, k


# ---------- 当てはめ ----------

@pytest.mark.parametrize("kind", ["Expo_Out", "Back_Out", "Quad_InOut", "Cubic_In", "直線移動", "Sine_InOut", "Bounce_Out"])
@pytest.mark.parametrize("dur", [30, 3, 1])
def test_fit_recovers_motion(kind, dur):
    fr = np.arange(100, 200)
    rng = np.random.default_rng(dur)
    keys = [100, 120, 120 + dur, 199]
    ser = {"x": M.ymm4_curve(keys, [0, 0, 300, 300], kind, fr) + rng.normal(0, 0.3, 100),
           "y": np.full(100, 50.0) + rng.normal(0, 0.3, 100),
           "zoom": M.ymm4_curve(keys, [100, 100, 160, 160], kind, fr) + rng.normal(0, 0.2, 100),
           "rot": np.zeros(100)}
    fit = M.fit_track(fr, ser, np.ones(100, bool))
    assert fit["moves"] == [[120, 120 + dur]]
    for p in ser:
        assert fit["err"][p] <= M.FIT_TOL[p]


def test_fit_still_and_gaps():
    fr = np.arange(50)
    ser = {"x": np.full(50, 10.0), "y": np.full(50, 5.0), "zoom": np.full(50, 100.0), "rot": np.zeros(50)}
    ok = np.ones(50, bool)
    ok[10:20] = False
    fit = M.fit_track(fr, ser, ok)
    assert fit["moves"] == [] and fit["keys"] == [0, 49]
    with pytest.raises(ValueError):
        M.fit_track(fr, ser, np.zeros(50, bool))


def test_linearize_within_tol():
    keys, vals = M.linearize([0, 30], [0.0, 200.0], "Expo_Out", 1.0)
    fr = np.arange(31)
    c = M.ymm4_curve([0, 30], [0, 200], "Expo_Out", fr)
    lin = M.ymm4_curve(keys, vals, "直線移動", fr)
    assert np.abs(lin - c).max() <= 1.0
    assert 3 <= len(keys) <= 15


def test_segment_kinds_pick_per_segment():
    fr = np.arange(100)
    x = np.concatenate([M.ymm4_curve([0, 30], [0, 100], "Expo_Out", np.arange(30)),
                        M.ymm4_curve([30, 99], [100, 0], "Back_In", np.arange(30, 100))])
    fit = {"keys": [0, 30, 99], "values": {"x": [0, 100, 0]}, "kinds": {"x": "直線移動"}}
    seg = M.segment_kinds(fit, fr, {"x": x}, np.ones(100, bool))
    assert [s["x"] for s in seg] == ["Expo_Out", "Back_In"]


# ---------- 合成の正解つき動画（受け入れの線: motion_synth.LINE） ----------

@pytest.fixture(scope="module")
def work(tmp_path_factory):
    return tmp_path_factory.mktemp("motion")


def _within(r):
    L = Y.LINE
    assert r["measured"]
    assert r["pos_max"] <= L["pos"] * K, r
    assert r["zoom_max"] <= L["zoom"], r
    assert r["rot_max"] <= L["rot"], r
    assert r["time_max"] is not None and r["time_max"] <= L["time"], r


@need_ffmpeg
@pytest.mark.parametrize("case", Y.ELEMENT_CASES, ids=lambda c: c["name"])
def test_synth_element(case, work):
    _within(Y.run_element_case(case, work, SIZE))


@need_ffmpeg
@pytest.mark.parametrize("case", Y.CAMERA_CASES, ids=lambda c: c["name"])
def test_synth_camera(case, work):
    _within(Y.run_camera_case(case, work, SIZE))


@need_ffmpeg
def test_camera_motion_inside_recording_is_not_written(work):
    """奥行きで場所ごとに動きが違う（録画の中のカメラの動き）なら、編集の動きとして当てはめず理由を返す。"""
    from src import motion as T
    r = Y.run_camera_case(Y.DEPTH_CASE, work, SIZE)
    assert not r["measured"] and r["verdict"].startswith("測れない（録画内の動き") and r["rigid"] < T.CAM_RIGID, r


@need_ffmpeg
@pytest.mark.parametrize("case", Y.EDGE_CASES, ids=lambda c: c["name"])
def test_edge_cases_say_why(case, work):
    """画面の外へ出る・隠れる・ぼける・静止・1 f だけ、で落ちずに、測れないフレームに正しい理由を付ける。"""
    r = Y.run_edge_case(case, work, SIZE)
    want = case["expect"]
    if want in ("動き無し", "測れない"):
        assert r["verdict"].startswith(want), r
    else:
        top = max(r["reasons"], key=r["reasons"].get)
        assert top == want, r
    if "occlude" in case or "blur" in case:
        f0, f1 = (case.get("occlude") or case.get("blur"))[:2]
        assert r["reasons"].get(want, 0) == f1 - f0 + 1   # その区間だけ測れず、前後は測れる


@need_ffmpeg
def test_cli_writes_json(work, capsys):
    from src import motion as T
    case = Y.ELEMENT_CASES[0]
    Y.run_element_case(case, work, SIZE)   # 動画を作る
    mp4 = next(Path(work).glob(f"el_{Y._tag(case)}_{SIZE[0]}.mp4"))
    out = Path(work) / "pop.json"
    k = K
    box = f"{540 * k - 150 * k},{960 * k - 220 * k},{300 * k},{440 * k}"
    assert T.main([str(mp4), "--at", "1.0", "--box", box, "--from", "0", "--to", str(79 / 60), "--out", str(out)]) == 0
    res = json.loads(out.read_text(encoding="utf-8"))
    assert res["verdict"] == "測れた" and res["fit"]["moves"] == [[20, 32]]
    assert "中間点" in capsys.readouterr().out


def test_ecc_near_the_element_equals_the_whole_frame():
    """要素のまわりだけで計算しても、画面全体で計算したときと同じ値になる。"""
    from src import motion as T
    frames = np.stack([np.zeros((960, 540), np.uint8)] * 2)
    rng = np.random.default_rng(1)
    tex = rng.integers(0, 255, (12, 20), np.uint8).repeat(10, 0).repeat(10, 1)
    frames[0][400:520, 170:370] = tex
    frames[1][407:527, 181:381] = tex
    w0 = T.sim_to_affine(270, 460, 1.0, 0.0, 200, 120)
    mask = np.full(tex.shape, 255, np.uint8)
    near, whole = T._ecc(tex, mask, frames[1], w0, 1), T._ecc_in(tex, mask, frames[1], w0, 1)
    assert np.abs(near - whole).max() < 0.05
    assert T.affine_to_sim(near, 200, 120)[:2] == pytest.approx((281, 467), abs=0.1)
