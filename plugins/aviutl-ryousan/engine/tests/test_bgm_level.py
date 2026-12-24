"""BGM の音量合わせと、手持ちの BGM のフォルダ（決定 P29）。合成した音で確かめる。"""
import json
import math
import shutil
import sys
import wave

import pytest

np = pytest.importorskip("numpy")

from mini_env import Env as MiniEnv  # noqa: E402
from src import audio, aup2, bgm, bgm_level, bgm_local, build, config, credits, doctor, format_register as fr, formats  # noqa: E402
from src.config import load_json  # noqa: E402
from src.errors import RyousanError  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg が無い")
SR = 16000
YT_NAME = "曲 [testvideo01] (音声).wav"

# 1 文字 0.5 秒・一定の大きさの声
LOUD_TTS = ("import sys, wave, math, struct\n"
            "n = int(8000 * 0.5 * len(sys.argv[1]))\n"
            "w = wave.open(sys.argv[2], 'wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)\n"
            "w.writeframes(b''.join(struct.pack('<h', int(9000 * math.sin(i / 5))) for i in range(n))); w.close()\n")


def wav(p, x, sr=SR, ch=1):
    p.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(p), "wb") as w:
        w.setnchannels(ch)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.clip(np.repeat(x[:, None], ch, 1), -1, 1) * 32767).astype("<i2").tobytes())
    return p


def noise(sec, amp, seed=0, sr=SR):
    return amp * np.random.default_rng(seed).uniform(-1, 1, int(sec * sr))


class Env(MiniEnv):
    def __init__(self, root, monkeypatch):
        super().__init__(root, monkeypatch)
        t = self.parent.read_text(encoding="utf-8").replace("layer=4\nscene=1\nframe=0,89", "layer=4\nscene=1\nframe=0,179")
        self.parent.write_bytes(t.replace("\n", "\r\n").encode("utf-8"))
        tts = root / "loud.py"
        tts.write_text(LOUD_TTS, encoding="utf-8")
        (self.ws / config.VOICES_FILE).write_text(json.dumps(
            {"engines": {"fake": {"type": "command", "command": [sys.executable, str(tts), "{text}", "{out}"]}}}), encoding="utf-8")
        self.songs = root / "shortbgm"
        self.songs.mkdir()
        config.set_pc([f"bgm_dirs={self.songs}"])

    def build(self, choice, lines=("あ" * 20, "い" * 20)):
        d = json.loads(self.script.read_text(encoding="utf-8"))
        d.update(bgm=choice, lines=[{"text": "字幕", "read": x} for x in lines])
        self.script.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        return self.run()

    def pieces(self):
        return sorted((o for o in aup2.load(self.out).objects(1) if o.layer == 4), key=lambda o: o.start)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def vol(o):
    return float(o.effects[1].get("音量"))


# --- 音量合わせ ---

def test_level_keeps_the_gap_and_splits_where_the_song_gets_louder(env, capsys):
    song = wav(env.songs / "だんだん.wav", np.concatenate([noise(9, 0.3, 1), noise(20, 0.3 * 10 ** (8 / 20), 2)]))
    assert env.build("shortbgm:だんだん.wav") == 0
    out = capsys.readouterr().out
    assert "BGM の音量:" in out and "1 か所で分けて" in out
    a, b = env.pieces()
    # 2 行目の声（親の間 10 フレームのあと）の途中ではなく、曲が大きくなる 9 秒の近くか、声の間で分ける
    assert a.end + 1 == b.start and vol(b) < vol(a)
    assert float(b.effects[0].get("再生位置")) == pytest.approx(b.start / 30, abs=0.002)
    assert a.effects[0].get("ファイル") == b.effects[0].get("ファイル") == str(song)
    rows = bgm_level.check(env.out)
    assert min(r["diff_db"] for r in rows) == pytest.approx(10.0, abs=0.15)
    rec = load_json(env.work / "mini_01.build.json", "記録")["bgm"]["level"]
    assert rec["changed"] and rec["pieces"] == 2 and rec["parent_volumes"] == ["100.00"]


def test_steady_song_stays_one_piece_and_gap_is_a_setting(env):
    wav(env.songs / "s.wav", noise(40, 0.5, 3))
    config.set_pc(["bgm_gap_db=16"])
    assert env.build("shortbgm:s.wav") == 0
    [o] = env.pieces()
    assert min(r["diff_db"] for r in bgm_level.check(env.out)) == pytest.approx(16.0, abs=0.15)


def test_measured_gap_matches_the_exported_mix(env, tmp_path):
    """check の値が、実際に書き出す音（src.audio.mix）の大きさと合う。モノラルの声とステレオの曲で確かめる。"""
    # 白色雑音は書き出しの標本化の変換で高い音が削れるので、低い音で比べる
    wav(env.songs / "st.wav", 0.5 * np.sin(np.arange(40 * SR) / 9), ch=2)
    assert env.build("shortbgm:st.wav") == 0
    doc = aup2.load(env.out)
    segs, total = audio.plan(doc, 1, 30)
    voice = {o.id for o in doc.objects(1) if o.layer == 1}
    song = {o.id for o in doc.objects(1) if o.layer == 4}
    r = bgm_level.check(env.out)[0]
    got = []
    for ids in (voice, song):
        out = tmp_path / f"{len(got)}.wav"
        audio.mix([s for s in segs if s.oid in ids], total, out)
        x = bgm_level._decode(str(out)).astype(float)[int(1 * SR):int(8 * SR)]
        got.append(10 * math.log10(float((x ** 2).mean())))
    assert got[0] == pytest.approx(r["voice_db"], abs=0.2) and got[1] == pytest.approx(r["bgm_db"], abs=0.3)
    assert got[0] - got[1] == pytest.approx(10.0, abs=0.4)


def test_group_volume_over_the_bgm_is_counted(env):
    wav(env.songs / "s.wav", noise(40, 0.5, 3))
    assert env.build("shortbgm:s.wav") == 0
    [plain] = env.pieces()
    t = env.parent.read_text(encoding="utf-8").replace("[layer.0]", "\n".join([
        "[6]", "layer=3", "scene=1", "frame=0,179", "[6.0]", "effect.name=グループ制御(音声)", "音量=50.00", "左右=0.00",
        "対象レイヤー数=1", "[layer.0]"]), 1)
    t = t.replace("[4]\nlayer=3", "[4]\nlayer=5")  # 効果音をどかす
    env.parent.write_bytes(t.replace("\n", "\r\n").encode("utf-8"))
    assert env.build("shortbgm:s.wav") == 0
    ducked = env.pieces()
    # グループが 6 秒で半分にしている所より、掛かっていない所に合わせて決まる（声の区間の全体で 10 dB を保つ）
    assert min(r["diff_db"] for r in bgm_level.check(env.out)) >= 9.8
    assert max(vol(o) for o in ducked) >= vol(plain)


def test_silent_voices_leave_the_parent_volume(env, capsys):
    from mini_env import TTS
    (env.ws.parent / "loud.py").write_text(TTS, encoding="utf-8")
    wav(env.songs / "s.wav", noise(20, 0.5, 3))
    assert env.build("shortbgm:s.wav") == 0
    [o] = env.pieces()
    assert vol(o) == 100 and "音量は親のまま" in capsys.readouterr().out


def test_unsupported_audio_leaves_the_parent_volume_with_a_note(env, capsys):
    wav(env.songs / "s.wav", noise(20, 0.5, 3))
    t = env.parent.read_text(encoding="utf-8")
    head, tail = t.split("[4]\n", 1)
    env.parent.write_bytes((head + "[4]\n" + tail.replace("ループ再生=0", "ループ再生=1", 1)).replace("\n", "\r\n").encode("utf-8"))
    assert env.build("shortbgm:s.wav") == 0
    [o] = env.pieces()
    assert vol(o) == 100 and "声に合わせられなかった" in capsys.readouterr().out


def test_moving_volume_becomes_one_value(env, capsys):
    wav(env.songs / "s.wav", noise(40, 0.5, 3))
    t = env.parent.read_text(encoding="utf-8")
    i = t.index("[5.1]")
    env.parent.write_bytes((t[:i] + t[i:].replace("音量=100.00", "音量=100.00,0.00,直線移動,0", 1)).replace("\n", "\r\n").encode("utf-8"))
    assert env.build("shortbgm:s.wav") == 0
    [o] = env.pieces()
    assert vol(o) < 100 and "1 つの値にした" in capsys.readouterr().out
    assert env.build({"use": "shortbgm:s.wav", "volume": "parent"}) == 0
    assert env.pieces()[0].effects[1].get("音量") == "100.00,0.00,直線移動,0"


def test_duplicate_keeps_order_and_ids_unique(env):
    doc = aup2.load(env.parent)
    o = doc.objects(1)[0]
    c = doc.duplicate(o)
    assert c.id == 6 and len(c.effects) == len(o.effects)
    c.effects[0].set("ファイル", "x")
    assert o.effects[0].get("ファイル") != "x"
    names = [s.name for s in doc.sections if s.name[0].isdigit()]
    assert names[:6] == ["0", "0.0", "0.1", "6", "6.0", "6.1"]


# --- 手持ちの曲のフォルダ ---

def test_local_song_skips_leading_silence_and_credit_is_its_title(env, capsys):
    song = wav(env.songs / YT_NAME, np.concatenate([np.zeros(int(2.5 * SR)), noise(30, 0.3, 3)]))
    assert bgm.youtube_origin(song)  # 名前は yt-dlp の形だが、手持ちのフォルダなので止めない
    assert env.build(f"shortbgm:{YT_NAME}") == 0
    assert "曲の頭の 2.5 秒は無音" in capsys.readouterr().out
    assert float(env.pieces()[0].effects[0].get("再生位置")) == pytest.approx(2.5, abs=0.02)
    c = credits.credits(env.out)
    assert "BGM: 曲" in c["credits"] and str(song) not in c["not_in_manifest"]
    assert bgm.main(["list"]) == 0
    assert f"- shortbgm:{YT_NAME}: 曲" in capsys.readouterr().out
    assert env.build({"use": "${BGM_DIRS}/" + YT_NAME, "start_sec": 0, "volume": 30}) == 0
    [o] = env.pieces()
    assert float(o.effects[0].get("再生位置")) == 0 and vol(o) == 30


def test_same_file_outside_the_local_dirs_is_still_refused(env, tmp_path):
    inside = wav(env.songs / YT_NAME, noise(12, 0.3))
    outside = wav(tmp_path / "ほか" / YT_NAME, noise(12, 0.3))
    bgm.refuse_youtube(inside, "BGM の音源", allow_local=True)
    for p, ok in ((inside, False), (outside, True)):
        with pytest.raises(RyousanError, match="YouTube から抜いた音"):
            bgm.refuse_youtube(p, "BGM の音源", allow_local=ok)
    assert bgm.local_credit(outside) is None


def test_short_sound_in_the_folder_is_not_a_song(env, capsys):
    wav(env.songs / "shutter.wav", noise(4.5, 0.3))
    assert bgm.local_tracks() == []
    assert env.build("shortbgm:shutter.wav") == 1
    assert "短い音なので BGM にしません" in capsys.readouterr().err


def test_register_format_points_to_the_local_folder(env):
    song = wav(env.songs / "sub" / "曲A.wav", noise(20, 0.3))
    own = env.ws / "own.aup2"
    own.write_bytes(env.parent.read_bytes().replace(str(env.pack / "bgm" / "song.wav").encode(), str(song).encode()))
    fr.draft(own, "mine")
    _, notes = fr.promote("mine", "minipack")
    text = (env.pack / "parents" / "mine.aup2").read_text(encoding="utf-8")
    assert "ファイル=${BGM_DIRS}\\sub\\曲A.wav" in text and not list(env.pack.rglob("曲A.wav"))
    assert any("パックに写していません" in n for n in notes)
    assert str(song) in credits.files_of_doc(formats.load_parent(formats.find("mine")))
    config.set_pc(["bgm_dirs="])
    with pytest.raises(RyousanError, match="手持ちの BGM のフォルダが決まっていない"):
        formats.load_parent(formats.find("mine"))


def test_voices_under_the_local_folder_are_still_copied(env):
    """手持ちのフォルダを広く指しても、台詞の声と画像は手持ちの曲として扱わない。"""
    v = wav(env.songs / "v1.wav", noise(1, 0.3))
    own = env.ws / "own.aup2"
    own.write_bytes(env.parent.read_bytes().replace(str(env.pack / "parent" / "v1.wav").encode(), str(v).encode()))
    fr.draft(own, "mine")
    fr.promote("mine", "minipack")
    assert (env.pack / "materials" / "mine" / "v1.wav").is_file()
    assert "BGM_DIRS" not in (env.pack / "parents" / "mine.aup2").read_text(encoding="utf-8")


def test_settings_cli_and_doctor(env, tmp_path, capsys):
    assert config.main(["show"]) == 0
    assert str(env.songs) in capsys.readouterr().out
    assert config.main(["set", f"bgm_dirs={tmp_path / '無い'}"]) == 1
    assert config.main(["set", "bgm_gap_db=大きく"]) == 1
    assert config.main(["set", "workspace_dir=x"]) == 1
    assert config.local_dirs() == [env.songs]
    # YMM4 版が書いた項目は残す
    d = load_json(config.pc_path(), "設定") | {"opening": {"default": True}}
    config.save_json(config.pc_path(), d)
    config.set_pc(["bgm_gap_db=8"])
    assert load_json(config.pc_path(), "設定")["opening"] == {"default": True} and config.pc_setting("bgm_gap_db") == 8
    assert doctor.check_local_audio()[0]["status"] == "ok"
    shutil.rmtree(env.songs)
    assert doctor.check_local_audio()[0]["status"] == "warn"
    config.set_pc(["bgm_dirs="])
    assert doctor.check_local_audio() == []


# --- 参考の音との照合 ---

def _song(sec, seed):
    sr = bgm_local.SR
    t = np.arange(int(sec * sr)) / sr
    return 0.2 * np.random.default_rng(seed).standard_normal(len(t)) * (0.3 + (np.sin(4 * np.pi * t) > 0.95))


def test_identify_answers_with_the_local_song_first(env, tmp_path, capsys):
    sr = bgm_local.SR
    a = _song(40, 1)
    wav(env.songs / "曲A [testvideo01] (音声).wav", a, sr)
    wav(env.songs / "曲B.wav", _song(30, 2), sr)
    wav(env.songs / "短い.wav", a[:4 * sr], sr)
    rng = np.random.default_rng(3)
    ref = wav(tmp_path / "参考.wav", 0.5 * a[10 * sr:25 * sr] + 0.1 * rng.standard_normal(15 * sr), sr)
    rec = bgm.identify(str(ref), use_shazam=False)
    assert rec["song"]["how"] == "local" and rec["song"]["title"] == "曲A"
    assert rec["local"]["songs"] == 2 and rec["local"]["short"] == 1
    assert [w["at"] for w in rec["local"]["match"]["windows"]] == [10.0, 16.0]
    assert [o["id"] for o in rec["options"]] == ["local", "app", "free", "keep"]
    bgm.print_identify(rec)
    assert "（曲の 10, 16 秒）" in capsys.readouterr().out
    other = wav(tmp_path / "ほか.wav", 0.2 * rng.standard_normal(15 * sr), sr)
    assert bgm_local.match(other)["match"] is None


@pytest.mark.parametrize("name,title", [
    ("RAIZ [Krush] [testvideo02] (音声).mp3", "RAIZ [Krush]"), ("A (Super Slowed) [testvideo03] (音声).mp3", "A (Super Slowed)"),
    ("ふつうの曲.mp3", "ふつうの曲")])
def test_title_of(name, title):
    assert bgm_local.title_of(name) == title
