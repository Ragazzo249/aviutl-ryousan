"""文字起こし（src.transcribe。YMM4 版 P305）。モデルは読まない（入っていないときの案内と、無音・置き場所だけ）。"""
import importlib.util
import shutil
import subprocess

import pytest

from src import transcribe as T


def test_missing_faster_whisper_says_how_to_install(monkeypatch):
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: None if name == "faster_whisper" else real(name, *a))
    with pytest.raises(T.Missing, match="setup して"):
        T.need()


def test_model_root_and_cache(tmp_path, monkeypatch):
    monkeypatch.setenv(T.DATA_ENV, str(tmp_path))
    root = T.model_root()
    assert root == tmp_path / "whisper"
    assert not T.cached(root)
    snap = root / f"models--{T.REPO_ID.replace('/', '--')}" / "snapshots" / "abc"
    snap.mkdir(parents=True)
    assert not T.cached(root)
    (snap / "model.bin").write_bytes(b"x")
    assert T.cached(root)
    monkeypatch.delenv(T.DATA_ENV)
    assert T.model_root() is None


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg が無い")
def test_silent_audio_does_not_load_the_model(tmp_path, monkeypatch):
    if importlib.util.find_spec("numpy") is None:
        pytest.skip("numpy が無い")
    monkeypatch.setattr(T, "need", lambda: None)
    monkeypatch.setattr(T, "_run", lambda *a: pytest.fail("無音でモデルを読んではいけない"))
    p = tmp_path / "s.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", "2", str(p)], check=True)
    r = T.transcribe(p)
    assert r["words"] == [] and r["segments"] == [] and "無音" in r["note"]


def test_confident_text_survives_a_high_no_speech():
    """ゆっくりの声に BGM が重なると no_speech が 0.9 を超える。聞き取れている文まで落とすと、動画の後ろ半分が抜けた。"""
    from types import SimpleNamespace as N
    assert not T.not_speech(N(no_speech_prob=0.91, avg_logprob=-0.08))
    assert T.not_speech(N(no_speech_prob=0.91, avg_logprob=-0.9))
    assert not T.not_speech(N(no_speech_prob=0.1, avg_logprob=-0.9))


def test_snap_heads_moves_only_the_head_of_a_line_to_the_voice():
    np = pytest.importorskip("numpy")
    t = np.arange(3 * T.SR) / T.SR
    x = 0.02 * np.sin(2 * np.pi * 300 * t)                                  # 鳴り続ける BGM
    x[(t >= 1.0) & (t < 1.8)] += 0.3 * np.sin(2 * np.pi * 500 * t[(t >= 1.0) & (t < 1.8)])
    words = [{"word": "お", "start": 0.7, "end": 1.12}, {"word": "やつ", "start": 1.12, "end": 1.8}]
    segs = [{"start": 0.7, "end": 1.8, "text": "おやつ"}]
    T.snap_heads(x.astype(np.float32), words, segs)
    assert words[0]["start"] == pytest.approx(1.0, abs=0.02) and segs[0]["start"] == words[0]["start"]
    assert words[1] == {"word": "やつ", "start": 1.12, "end": 1.8}
    T.snap_heads(np.zeros(10, np.float32), words, segs)                     # 短すぎる音では何もしない
