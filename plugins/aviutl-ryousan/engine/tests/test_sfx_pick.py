"""参考の効果音（src.sfx_pick・src.sfx_lib_match。YMM4 版 P306〜P308）。合成音で確かめる。"""
import shutil
import tempfile
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")

from src import sfx_lib_match as L  # noqa: E402
from src import sfx_pick as P  # noqa: E402

SR = P.SR
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg が無い")


def _add(x, at, s):
    i = int(at * SR)
    x[i:i + len(s)] += s[:len(x) - i]


def _bgm(sec):
    """拍ごとの低いキック（0.43 秒ごと）と、ずっと鳴る低い和音。"""
    t = np.arange(int(sec * SR)) / SR
    x = 0.05 * np.sin(2 * np.pi * 110 * t) + 0.04 * np.sin(2 * np.pi * 165 * t)
    for k in np.arange(0.1, sec, 0.43):
        n = np.arange(int(0.12 * SR)) / SR
        _add(x, k, 0.5 * np.sin(2 * np.pi * 60 * n) * np.exp(-n * 30))
    return x.astype(np.float32)


def _pop(sec=0.2, hz=2400.0):
    n = np.arange(int(sec * SR)) / SR
    return (0.5 * np.sin(2 * np.pi * hz * n) * np.exp(-n * 25)).astype(np.float32)


def _hiss(sec=0.25, seed=1):
    rng = np.random.default_rng(seed)
    n = np.arange(int(sec * SR)) / SR
    h = rng.standard_normal(len(n)) * np.exp(-n * 12)
    return (0.4 * np.convolve(h, [1, -1], mode="same")).astype(np.float32)


def _hats(sec, step=0.25, amp=0.15):
    rng = np.random.default_rng(5)
    m = np.arange(int(0.06 * SR)) / SR
    h = (rng.standard_normal(len(m)) * np.exp(-m * 60) * amp).astype(np.float32)
    x = (0.03 * np.sin(2 * np.pi * 110 * np.arange(int(sec * SR)) / SR)).astype(np.float32)
    for k in np.arange(0.1, sec, step):
        _add(x, k, h)
    return x


def _rt(x):
    """参考の音と同じ道（16 bit の wav を ffmpeg で読む）を通す。"""
    with tempfile.TemporaryDirectory() as d:
        P.write_wav(Path(d) / "x.wav", x)
        return L.decode(Path(d) / "x.wav")


def _near(cands, t, tol=0.08):
    return [c for c in cands if abs(c["t"] - t) <= tol]


# ---------- 拾う・判定 ----------

@needs_ffmpeg
def test_pick_finds_sfx_not_kicks():
    x = _bgm(6.0)
    _add(x, 2.0, _hiss())
    n = np.arange(int(0.8 * SR)) / SR
    _add(x, 4.0, (0.3 * np.sin(2 * np.pi * (1500 * n + 2500 * n ** 2)) * np.minimum(1, n / 0.02) * np.exp(-n * 2)).astype(np.float32))
    events, _, _ = P.pick(_rt(x))
    ts = [e["on"] / P.FR for e in events]
    assert any(abs(t - 2.0) <= 0.05 for t in ts) and any(abs(t - 4.0) <= 0.05 for t in ts)
    assert len(ts) == 2          # キックは低い帯だけなので拾わない


def test_pick_on_silence_and_very_short_audio():
    assert P.pick(np.zeros(SR * 2, np.float32))[0] == []
    # 頭の数フレームだけで終わる音でも落ちない（空の配列の argmin を呼ばない）
    x = np.zeros(int(0.05 * SR), np.float32)
    x[100:300] = _pop(0.05)[:200]
    P.pick(x)


def test_verdict_rules():
    v, m, s = P.verdict, P.REP_MAX, P.SFX_DB
    assert v(s + 5, 0) == "効果音"
    assert v(s - 5, 0) == "要確認（弱い）"
    assert v(P.WEAK_DB - 1, 0) == "BGM の見込み"
    assert v(s + 5, m) == "要確認（繰り返す）"
    assert v(s + 5, m, True) == "効果音"
    assert v(s + 5, m * P.REP_SURE) == "BGM の見込み"
    assert v(s - 5, m) == "BGM の見込み"


@needs_ffmpeg
def test_repeating_bgm_element_is_not_sfx():
    x = _hats(12.0, step=0.5)
    _add(x, 6.35, _pop(0.5, 3000))
    cands, _ = P.analyze(_rt(x), [], None)
    assert [c["verdict_tool"] for c in _near(cands, 6.35)] == ["効果音"]
    hats = [c for c in cands if not _near([c], 6.35, 0.2)]
    assert hats and all(c["verdict_tool"] == "BGM の見込み" for c in hats)


def test_vis_on_grid_and_sync():
    cuts = [0.1 + k * 0.5 for k in range(20)]
    assert P.vis_on_grid(cuts, 0.5) == [1.0] * 20
    irregular = [1.03, 2.71, 3.38, 5.96, 7.12, 9.47, 11.05, 13.66]
    g = P.vis_on_grid(irregular, 0.5)
    assert max(g) < P.VIS_GRID_FRAC
    assert P.vis_on_grid(cuts, None) == [0.0] * 20
    assert P.sync_ok(2.71 + 3 / 60, irregular, g) and not P.sync_ok(2.71 + 4 / 60, irregular, g)
    assert not P.sync_ok(1.0, [], [])


def test_family_rules():
    base = {"sec": 0.2, "attack_ms": 10, "centroid_hz": 3000, "move": 1.0, "flatness": 0.05, "low_ratio": 0.0}
    assert P.family({**base, "low_ratio": 0.6, "sec": 0.9}) == "爆発"
    assert P.family({**base, "low_ratio": 0.6}) == "短い打撃"
    assert P.family({**base, "flatness": 0.5}) == "こすれる音"
    assert P.family({**base, "move": 1.6, "sec": 1.0}) == "上がる音"
    assert P.family({**base, "move": 0.6}) == "下がる音"
    assert P.family({**base, "centroid_hz": 800}) == "短い鳴り"


def test_measure_at_a_sound_the_picker_missed():
    x = _bgm(4.0)
    _add(x, 2.0, _hiss())
    z = P.stft(x)
    m, f, clip = P.measure_at(z, 2.0, 0.25)
    assert m["family"] == "こすれる音" and m["sound"] == P.ONOMATOPOEIA["こすれる音"] and len(clip)
    assert P.measure_at(z, 5.0, 0.25)[0] == {}         # 音の終わりより後は測れない


# ---------- 素材との一致（声も入った音の閾値。YMM4 版 P307） ----------

def _material():
    rng = np.random.default_rng(11)
    n = np.arange(int(0.6 * SR)) / SR
    x = sum(np.sin(2 * np.pi * f * n + 3 * np.sin(2 * np.pi * 7 * n)) * np.exp(-n * d)
            for f, d in ((523, 4), (1390, 6), (2950, 9)))
    x += rng.standard_normal(len(n)) * np.exp(-n * 40)
    return (0.3 * x / np.abs(x).max()).astype(np.float32)


def _voice(sec, seed=4):
    """声の代わり: 200 Hz 前後で揺れる倍音の列を、0.25 秒ごとに区切って鳴らす。"""
    rng = np.random.default_rng(seed)
    t = np.arange(int(sec * SR)) / SR
    f0 = 200 + 40 * np.sin(2 * np.pi * 3 * t)
    ph = 2 * np.pi * np.cumsum(f0) / SR
    x = sum(np.sin(k * ph) / k for k in range(1, 12))
    gate = np.repeat(rng.random(int(sec * 4) + 1) > 0.3, SR // 4)[:len(t)]
    return (0.08 * x * gate).astype(np.float32)


@pytest.fixture
def index(tmp_path):
    a = tmp_path / "a.wav"
    P.write_wav(a, _material())
    song = tmp_path / "song.wav"
    P.write_wav(song, (0.1 * np.sin(2 * np.pi * 440 * np.arange(int(11 * SR)) / SR)).astype(np.float32))
    return L.load_index([("pack:se/a", a), ("pack:bgm/song", song)], tmp_path / "cache")


@needs_ffmpeg
def test_index_keeps_short_sounds_and_caches(tmp_path, index):
    assert index["names"] == ["pack:se/a"]
    assert index["cache"] and (tmp_path / "cache").is_dir()
    again = L.load_index([("pack:se/a", tmp_path / "a.wav"), ("pack:bgm/song", tmp_path / "song.wav")], tmp_path / "cache")
    assert again["names"] == ["pack:se/a"] and again["cache"] == index["cache"]
    assert L.load_index([], None)["names"] == []


@needs_ffmpeg
def test_material_found_under_voice_and_bgm(index):
    x = _bgm(8.0) + _voice(8.0)
    _add(x, 3.0, _material())
    _add(x, 6.0, 3 * _hiss(0.4, seed=9))           # 素材に無い音
    cands, ctx = P.analyze(_rt(x), [3.0, 6.0], index)
    assert [round(m["t"], 1) for m in ctx["matches"]] == [3.0]
    assert ctx["matches"][0]["name"] == "pack:se/a"
    assert _near(cands, 3.0) and _near(cands, 3.0)[0].get("match") == "pack:se/a"


def test_accept_thresholds():
    ok = {"ratio": L.MATCH_RATIO, "level_db": L.MATCH_LEVEL_DB, "halves": [L.MATCH_HALF, 0.9]}
    assert L.accept(ok)
    assert not L.accept({**ok, "ratio": L.MATCH_RATIO - 0.1})
    assert not L.accept({**ok, "level_db": L.MATCH_LEVEL_DB - 0.1})
    assert not L.accept({**ok, "halves": [L.MATCH_HALF - 0.01, 0.9]})
    assert not L.accept({**ok, "halves": [None, 0.9]})


# ---------- 字幕の出ごとの表（YMM4 版 P308） ----------

def _cand(i, t, verdict="要確認（弱い）"):
    return {"id": f"S{i:02d}", "t": t, "family": "短い打撃", "verdict_tool": verdict}


def test_event_rows_never_says_none_without_evidence():
    times = [1.0, 2.0, 3.0, 4.0, 5.0]
    cands = [_cand(1, 1.02), _cand(2, 3.05, "BGM の見込み"), _cand(3, 4.4)]
    matches = [{"name": "pack:se/a", "t": 1.03, "c": 0.5, "ratio": 12.0}]
    rows = P.event_rows(times, cands, matches)
    assert [r["verdict"] for r in rows] == ["あり（素材）"] + ["要確認"] * 4
    assert [r["has"] for r in rows] == [True, None, None, None, None]
    assert rows[0]["material"] == "pack:se/a" and rows[0]["lag_f60"] == pytest.approx(1.8)
    assert rows[2]["candidates"] == ["S02"] and rows[2]["onset"] == 3.05
    assert rows[3]["candidates"] == []          # 0.4 秒後の候補は窓（−0.1〜+0.25 秒）の外
    assert all(r["has"] is not False for r in rows)


def test_match_window_edges():
    m = lambda t: [{"name": "x", "t": t, "c": 0.5, "ratio": 10.0}]  # noqa: E731
    lo, hi = P.WINDOW
    assert P.event_rows([1.0], [], m(1.0 + lo))[0]["verdict"] == "あり（素材）"
    assert P.event_rows([1.0], [], m(1.0 + hi))[0]["verdict"] == "あり（素材）"
    assert P.event_rows([1.0], [], m(1.0 + lo - 0.01))[0]["verdict"] == "要確認"
    assert P.event_rows([1.0], [], m(1.0 + hi + 0.01))[0]["verdict"] == "要確認"
