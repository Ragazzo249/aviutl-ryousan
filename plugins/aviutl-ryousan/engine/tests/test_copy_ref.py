"""参考を測る（src.copy_ref。決定 P36〜P39）。合成の参考で、文字起こし・BGM・演出の検出は差し替えて通す。"""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("cv2")

from src import bgm, config, effect_detect, titles, transcribe  # noqa: E402
from src import copy_ref as R  # noqa: E402
from src import sfx_lib_match as L  # noqa: E402
from src import sfx_pick as P  # noqa: E402
from test_sfx_pick import _bgm, _material, _voice  # noqa: E402
from src.errors import RyousanError  # noqa: E402

FPS = 60
BARS = [(0.5, 1.5, (0.2, 0.15, 0.8, 0.25)), (1.5, 2.5, (0.15, 0.45, 0.85, 0.55)), (3.0, 4.0, (0.25, 0.75, 0.75, 0.82))]
CUT = 2.5
POPS = [0.5, 1.5]                # 素材の音を鳴らす出（2.5 秒のカットと 3.0 秒の出には鳴らさない）
SEC = 6.0                        # 素材の一致の比は短い音ほど小さい（4.5 秒では閾値に届かない）


def _make(path: Path, size=(360, 640), audio=True):
    """地の模様に、BARS の時刻だけ黒い帯（字幕の代わり）を置き、CUT で地を替える。音は BGM と声の代わりに、POPS で素材の音。"""
    w, h = size
    wav = path.with_suffix(".wav")
    x = _bgm(SEC) + _voice(SEC)
    for s in POPS:
        i = int((s + 1 / FPS) * P.SR)
        x[i:i + len(_material())] += _material()[:len(x) - i]
    P.write_wav(wav, x)
    yy, xx = np.mgrid[0:h, 0:w]
    first = (110 + ((xx // 24 + yy // 24) % 2 * 14)).astype(np.uint8)
    second = (90 + ((xx // 17 + yy // 31) % 3 * 20)).astype(np.uint8)
    a_in = ["-i", str(wav)] if audio else []
    a_out = ["-c:a", "aac", "-shortest"] if audio else []
    proc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{w}x{h}", "-r", str(FPS),
                             "-i", "-", *a_in, "-c:v", "libx264", "-pix_fmt", "yuv420p", *a_out, str(path)], stdin=subprocess.PIPE)
    for k in range(int(SEC * FPS)):
        tt = k / FPS
        img = (first if tt < CUT else second).copy()
        for t0, t1, (x0, y0, x1, y1) in BARS:
            if t0 <= tt < t1:
                X0, Y0, X1, Y1 = int(x0 * w), int(y0 * h), int(x1 * w), int(y1 * h)
                img[Y0 - 3:Y1 + 3, X0 - 3:X1 + 3] = 250
                img[Y0:Y1, X0:X1] = 10
        proc.stdin.write(img.tobytes())
    proc.stdin.close()
    assert proc.wait() == 0
    return path, wav


@pytest.fixture()
def env(tmp_path, monkeypatch):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg が無い")
    w = tmp_path / "作業"
    w.mkdir()
    monkeypatch.setenv(config.env_name("workspace_dir"), str(w))
    monkeypatch.delenv(config.env_name("packs_dir"), raising=False)
    mat = tmp_path / "pop.wav"
    P.write_wav(mat, _material())
    monkeypatch.setattr(L, "sources", lambda catalog, packs, local=(), local_bgm=(): [("test:pop", mat)])
    monkeypatch.setattr(transcribe, "need", lambda: None)
    words = [{"word": "こん", "start": 0.48, "end": 0.6}, {"word": "にちは", "start": 0.6, "end": 0.9},
             {"word": "次", "start": 1.52, "end": 1.7}]
    monkeypatch.setattr(transcribe, "transcribe", lambda src, out=print: {
        "model": "large-v3", "device": "cpu・int8", "sec": 0.1, "words": words,
        "segments": [{"start": 0.48, "end": 0.9, "text": "こんにちは"}, {"start": 1.52, "end": 1.7, "text": "次"}], "dropped": [{"start": 4.0, "end": 5.0, "text": "ご視聴"}]})
    monkeypatch.setattr(bgm, "identify", lambda *a, **k: (_ for _ in ()).throw(RyousanError("指紋が取れない")))
    monkeypatch.setattr(effect_detect, "run", lambda p: {"fps": FPS, "events": [
        {"t0": 2.5, "t1": 2.5, "kind": "切り替え", "sub": "カット", "strength": "強", "origin": "編集", "why": "w"},
        {"t0": 3.0, "t1": 3.3, "kind": "寄り", "sub": "パルス", "strength": "中", "origin": "不明", "why": "画面が寄る"},
        {"t0": 3.5, "t1": 3.6, "kind": "揺れ", "sub": "-", "strength": "弱", "origin": "録画の中", "why": "w"}]})
    return tmp_path


def test_run_writes_everything(env):
    mp4, _ = _make(env / "ref.mp4")
    out = env / "out"
    doc, text = R.run(str(mp4), out, log=lambda s: None)
    for name in (R.MEASURE, R.TABLES, R.WORDS):
        assert (out / name).is_file(), name
    sheet = out / doc["sheet"]
    assert sheet.is_file() and "演出の候補" in sheet.read_text(encoding="utf-8")

    secs = [r["sec"] for r in doc["scenes"]]
    for t in (0.5, 1.5, CUT, 3.0):
        assert any(abs(s - t) <= 2 / FPS for s in secs), (t, secs)
    rows = {round(r["sec"], 1): r for r in doc["sfx"]["by_event"]}
    assert rows[0.5]["verdict"] == "あり（素材）" and rows[0.5]["material"] == "test:pop"
    assert rows[1.5]["verdict"] == "あり（素材）"
    # 素材と一致しない出は「なし」にせず要確認。要確認の出は判定シートで聞ける
    assert rows[3.0]["verdict"] == "要確認" and rows[3.0]["has"] is None and rows[3.0]["clip"]
    assert all(r["has"] is not False for r in doc["sfx"]["by_event"])
    assert rows[0.5]["sec"] == next(r["sec"] for r in doc["scenes"] if abs(r["sec"] - 0.5) < 0.1)
    assert next(r for r in doc["scenes"] if abs(r["sec"] - 0.5) < 0.1)["words"] == "こんにちは"

    assert "落とした所: 4.0〜5.0 秒「ご視聴」" in " ".join(doc["notes"])   # 黙って落とさない

    # 演出: ただのカットと録画の中は出さず、検出器の寄りは出す
    kinds = [(c["kind"], c["by"]) for c in doc["effects"]]
    assert ("寄り", "検出器") in kinds and all(k != "切り替え" for k, _ in kinds) and all(k != "揺れ" for k, _ in kinds)
    assert doc["bgm"]["status"] == "失敗" and "指紋" in doc["bgm"]["note"]

    assert "なし 0" in text and "| 字幕の出ごとの効果音 |" in text and len(text) < 2500
    md = (out / R.TABLES).read_text(encoding="utf-8")
    assert "## 字幕の出ごとの効果音" in md and "## 動き" in md and "## BGM" in md

    # 読み上げの文ごとの時刻と、その間に出た出来事
    v = doc["voice"]
    assert [r["text"] for r in v] == ["こんにちは", "次"] and "## 読み上げ" in md and "| 読み上げ |" in text
    assert (v[0]["start"], v[0]["end"], v[0]["gap"]) == (0.48, 0.9, 0.62) and v[1]["gap"] is None
    first = next(r["id"] for r in doc["scenes"] if abs(r["sec"] - 0.5) < 0.1)
    assert v[0]["events"] == [first] and len(v[1]["events"]) >= 3
    # 親の組み立てが使えるように、動きはコマごとの値も残す
    assert doc["motion"] and all({"frames", "ok", "series"} <= set(m) for m in doc["motion"])


def test_no_audio_and_landscape(env):
    mp4, _ = _make(env / "wide.mp4", size=(640, 360), audio=False)
    doc, text = R.run(str(mp4), env / "out", log=lambda s: None)
    notes = " ".join(doc["notes"])
    assert "縦長でない" in notes and "音声が無い" in notes
    assert {r["verdict"] for r in doc["sfx"]["by_event"]} == {R.NO_AUDIO}
    assert doc["bgm"]["status"] == "音声が無い" and doc["transcript"]["words"] == 0


def test_fetch_failure_is_explained(tmp_path, monkeypatch):
    monkeypatch.setattr(titles, "ytdlp_command", lambda: [sys.executable, "-c",
                        "import sys; sys.stderr.write('ERROR: [youtube] abcdefghijk: Video unavailable'); sys.exit(1)"])
    with pytest.raises(RyousanError, match="参考を取れませんでした"):
        R.fetch("https://www.youtube.com/shorts/abcdefghijk", tmp_path)
    with pytest.raises(RyousanError, match="YouTube の動画の URL ではありません"):
        R.key_of("https://example.com/a.mp4")
    assert R.key_of("https://youtu.be/abcdefghijk") == "abcdefghijk"
    assert R.key_of("C:/x/参考 1.mp4") == "参考_1"


def test_main_without_faster_whisper_points_to_setup(tmp_path, monkeypatch, capsys):
    def missing():
        raise transcribe.Missing(f"faster-whisper が入っていないので文字起こしができません。{transcribe.SETUP_GUIDE}")
    monkeypatch.setattr(transcribe, "need", missing)
    assert R.main([str(tmp_path / "x.mp4"), "-o", str(tmp_path / "o")]) == 1
    err = capsys.readouterr().err
    assert "faster-whisper" in err and "setup して" in err


def test_main_missing_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(transcribe, "need", lambda: None)
    assert R.main([str(tmp_path / "無い.mp4"), "-o", str(tmp_path / "o")]) == 1
    assert "参考の動画がありません" in capsys.readouterr().err


def test_summary_and_motion_text():
    rows = [{"verdict": "あり（素材）", "has": True}, {"verdict": "要確認", "has": None}]
    assert R.summary_sfx(rows) == "字幕の出 2 のうち あり（素材と一致）1・要確認 1・なし 0 → あり＋要確認 100%（あり 50%）"
    assert R.summary_sfx([]) == "字幕の出が無い"
    assert R._steps([0, 0, -2, -2, -4, -11, -14, -15, -20, -21], True, " px") == "+0→-21 px"
    assert R._steps([44, 100, 100], False, "%") == "44→100%"
    assert R._steps([100, 60, 62, 70, 80, 95], False, "%") == "100→60→95%"
    assert R.bgm_line({"status": "free", "title": "曲", "artist": "人", "distributors": ["配布元"]}) == "曲 / 人（free・配布元 配布元）"


def test_appear_is_the_first_frame_of_the_unbroken_run():
    res = {"frames": [10, 11, 12, 13, 14, 15], "ok": [True, False, False, True, True, True]}
    assert R.appear_frame(res, 15) == 13
    assert R.appear_frame({**res, "ok": [True] * 6}, 14) == 10
    assert R.appear_frame(res, 12) is None and R.appear_frame(res, 99) is None and R.appear_frame({"fit": None}, 15) is None


def test_speech_is_reused_only_for_the_same_video(tmp_path, monkeypatch):
    mp4, calls = tmp_path / "a.mp4", []
    mp4.write_bytes(b"x")
    monkeypatch.setattr(transcribe, "transcribe", lambda src, out=print: calls.append(1) or {
        "device": "cpu", "sec": 1.0, "words": [], "segments": [], "dropped": []})
    first = R.speech(mp4, tmp_path, lambda s: None)
    assert R.speech(mp4, tmp_path, lambda s: None) == first and len(calls) == 1
    mp4.write_bytes(b"xy")
    R.speech(mp4, tmp_path, lambda s: None)
    assert len(calls) == 2
