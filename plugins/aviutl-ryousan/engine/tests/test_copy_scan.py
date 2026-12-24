"""場面の走査（src.copy_scan）。動く録画の上の、縮みながら落ち着く字幕の切り替わりを拾う（決定 P39）。"""
import shutil
import subprocess

import pytest

np = pytest.importorskip("numpy")
cv2 = pytest.importorskip("cv2")

from src import copy_scan as S  # noqa: E402

FPS = 60
SWITCH = [60, 105, 150]


def _caption(img, text, scale, alpha):
    size, _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, 9)
    at = ((img.shape[1] - size[0]) // 2, 300)
    top = img.copy()
    cv2.putText(top, text, at, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), 9)
    cv2.putText(top, text, at, cv2.FONT_HERSHEY_SIMPLEX, scale, (255, 255, 255), 3)
    return cv2.addWeighted(top, alpha, img, 1 - alpha, 0)


def _frames(n=195):
    """横に流れる模様の上に、大きく薄く出て 0.3 秒で縮む字幕。前の字幕は切り替わりの瞬間に消える。"""
    rng = np.random.default_rng(3)
    wall = cv2.resize(rng.integers(90, 170, (64, 220, 3), np.uint8), (2200, 640), interpolation=cv2.INTER_CUBIC)
    for i in range(n):
        img = wall[:, i * 6:i * 6 + 360].copy()
        k = max([s for s in [0] + SWITCH if s <= i])
        p = min((i - k) / 18, 1.0) if k else 1.0
        yield _caption(img, ["AAAAA", "BBWBB", "CXCXC", "DDHDD"][([0] + SWITCH).index(k)], 2.6 - 1.2 * p, 0.35 + 0.65 * p)


def test_vanish_finds_the_switch_of_a_shrinking_caption():
    g = _gray(_frames())
    x = S.vanish_fraction(g, FPS)
    for f in SWITCH:
        assert x[f - 1:f + 3].max() >= S.VANISH_MIN, (f, x[f - 3:f + 5])
    heads = [e.onset for e in S.find_events(g, S.change_fraction(g, FPS), FPS)]
    for f in SWITCH:
        assert any(abs(h - f) <= 2 for h in heads), (f, heads)


def _gray(frames):
    return np.stack([cv2.resize(cv2.cvtColor(f, cv2.COLOR_RGB2GRAY), (S.SCAN_W, 320), interpolation=cv2.INTER_AREA) for f in frames])


def _growing(n=150, start=70):
    """流れる模様の上に、0.15 秒で膨らみながら出る小さい絵。前に消える物は無い。"""
    rng = np.random.default_rng(4)
    wall = cv2.resize(rng.integers(90, 170, (64, 220, 3), np.uint8), (2200, 640), interpolation=cv2.INTER_CUBIC)
    for i in range(n):
        img = wall[:, i * 6:i * 6 + 360].copy()
        r = int(60 * min((i - start + 1) / 9, 1.0)) if i >= start else 0
        for k, c in ((r, (0, 0, 0)), (int(r * .8), (255, 220, 0)), (int(r * .4), (0, 0, 0))):
            if k:
                cv2.rectangle(img, (180 - k, 400 - k), (180 + k, 400 + k), c, -1)
        yield img


def test_a_small_picture_that_pops_in_over_moving_footage_is_found():
    g = _gray(_growing())
    events = S.find_events(g, S.change_fraction(g, FPS), FPS)
    assert any(68 <= e.onset <= 82 for e in events), [e.onset for e in events]


def _event(onset, boxes, soft=False):
    els = [S.Element(b, (b[2] - b[0]) * (b[3] - b[1]), 1.0, 0, look=onset + 18) for b in boxes]
    return S.Event(onset, onset, 0.0, False, els, soft=soft)


def test_settled_overlay_joins_the_event_it_belongs_to():
    big, small, other = (0.0, 0.3, 1.0, 0.6), (0.2, 0.36, 0.8, 0.48), (0.1, 0.8, 0.3, 0.9)
    [e] = S._join_settling([_event(100, [big, other]), _event(114, [small], soft=True)], FPS)
    assert e.onset == 100 and [x.box for x in e.elements] == [other, small]
    assert [x.look for x in e.elements] == [118, 132]                                # 箱を取ったコマは重ね物ごとに持つ
    assert len(S._join_settling([_event(100, [big]), _event(140, [small], soft=True)], FPS)) == 2   # 間が空けば別の出
    assert len(S._join_settling([_event(100, [big]), _event(114, [small])], FPS)) == 2              # 切り替わりで見つけた出は別
    assert len(S._join_settling([_event(100, [big]), _event(114, [other], soft=True)], FPS)) == 2   # 場所が違えば別


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg が無い")
def test_read_at_takes_more_frames_than_the_depth_of_an_ffmpeg_expression(tmp_path):
    p = tmp_path / "a.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=64x64:r=60:d=4,geq=lum='N':cb=128:cr=128",
                    "-c:v", "libx264", "-qp", "0", "-pix_fmt", "yuv420p", str(p)], check=True)
    v = S.probe(p)
    got = S.read_at(v, list(range(0, 230)), 64, gray=True)
    assert len(got) == 230
    level = [float(got[f].mean()) for f in range(20, 220)]
    assert all(b > a for a, b in zip(level, level[1:]))
