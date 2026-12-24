import json
import math
import shutil
import struct
import wave
from pathlib import Path

import pytest

from mini_env import Env
from src import bgm
from src import bgm_similar as bs
from src.errors import RyousanError

need_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg が無い環境では音を測れない")
SOURCES = bgm.load_sources()
DISTS = {d["id"]: d for d in SOURCES["distributors"]}


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch).ws


def beat_wav(p: Path, bpm: float, sec: float = 20.0, freq: float = 60.0, hiss: float = 0.0, sr: int = 16000) -> Path:
    """拍ごとに減衰する低い音（キックの代わり）。hiss は高域の明るさの代わりの細かい音。"""
    p.parent.mkdir(parents=True, exist_ok=True)
    beat = 60.0 / bpm
    frames = []
    for i in range(int(sr * sec)):
        t = i / sr
        ph = t % beat
        v = math.exp(-ph * 30) * math.sin(2 * math.pi * freq * ph) * 12000
        v += hiss * math.sin(2 * math.pi * 6000 * t) * 3000
        v += 400 * math.sin(2 * math.pi * 440 * t)
        frames.append(struct.pack("<h", max(-32767, min(32767, int(v)))))
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"".join(frames))
    return p


# --- 数値の特徴 ---

def onset_at(bpm: float, sec: float = 20.0, fps: float = 100.0) -> list[float]:
    step = fps * 60 / bpm
    out = [0.0] * int(sec * fps)
    k = 0.0
    while int(k) < len(out):
        out[int(k)] = 10.0
        k += step
    return out


@pytest.mark.parametrize("bpm", [92.0, 120.0, 128.0, 150.0])
def test_tempo_finds_the_beat(bpm):
    got, conf = bs.tempo(onset_at(bpm))
    assert got == pytest.approx(bpm, rel=0.03)
    assert conf > 0.5


def test_tempo_needs_enough_sound():
    assert bs.tempo([1.0] * 300) == (None, 0.0)


def test_voice_level_separates_steady_speech_band_from_music():
    n = 2000
    music_full = [-20.0 + 6 * math.sin(i / 7) for i in range(n)]
    music_mid = [f - 4 + 5 * math.sin(i / 3) for i, f in enumerate(music_full)]
    music_low = [f - 2 for f in music_full]
    music_high = [f - 15 for f in music_full]
    voice_full = [-18.0 + 6 * math.sin(i / 5) for i in range(n)]
    voice_mid = [f - 1 for f in voice_full]
    voice_low = [f - 12 for f in voice_full]
    voice_high = [f - 16 for f in voice_full]
    assert bs.voice_level(music_full, music_mid, music_low, music_high) < bs.VOICE_SOME
    assert bs.voice_level(voice_full, voice_mid, voice_low, voice_high) >= bs.VOICE_STRONG


def feats(**kw):
    f = {"duration_sec": 20.0, "bpm": 120.0, "bpm_confidence": 0.9, "loudness_db": -20.0, "brightness_db": -18.0,
         "low_db": -6.0, "voice": 0.1, "build_up": [], "peak_sec": 4.0, "curve_db": []}
    f.update(kw)
    return f


def test_limits_are_honest_about_voice_and_beat():
    strong = bs.limits(feats(voice=0.9), from_youtube=True)
    assert any("声が強く入っている" in s for s in strong)
    assert any("YouTube" in s and "消す" in s for s in strong)
    assert any("ピアノの独奏" in s for s in strong) and not any("ピアノの独奏" in s for s in bs.limits(feats(), True))
    weak_beat = bs.limits(feats(bpm=None, bpm_confidence=0.0), from_youtube=False)
    assert any("拍がはっきりしない" in s for s in weak_beat)
    assert any("曲調" in s for s in weak_beat)
    assert bs.words(feats(voice=0.9))["voice"] == "声が強く入っている"


def test_compare_counts_double_tempo_as_close_and_says_the_difference():
    c = bs.compare(feats(bpm=120.0), feats(bpm=60.5, brightness_db=-10.0))
    assert c["bpm"]["octave"] == "候補が半分"
    assert c["closeness"] > 0
    w = bs.compare_words(c)
    assert any("半分" in s for s in w) and any("明るい" in s for s in w)
    same = bs.compare(feats(), feats(bpm=121.0))
    assert same["closeness"] > c["closeness"]
    assert bs.compare_words(same)[0].startswith("速さはほぼ同じ")


@need_ffmpeg
def test_measure_reads_real_audio(tmp_path):
    f = bs.measure(beat_wav(tmp_path / "a.wav", 128.0))
    assert f["bpm"] == pytest.approx(128.0, rel=0.03)
    assert f["voice"] < bs.VOICE_SOME
    bright = bs.measure(beat_wav(tmp_path / "b.wav", 128.0, hiss=1.0))
    assert bright["brightness_db"] > f["brightness_db"]


@need_ffmpeg
def test_measure_refuses_silence(tmp_path):
    p = tmp_path / "s.wav"
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0\0" * 16000 * 5)
    with pytest.raises(RyousanError, match="無音"):
        bs.measure(p)


# --- Gemini の答え ---

def test_parse_describe_and_compare_skip_broken_lines():
    d = bs.parse_describe("前置き\nFEATURE|BPM|128\nFEATURE|主な楽器|ベース、キック\nFEATURE|知らない|x\nRECEIVED|はい|聞けた")
    assert d == {"bpm": "128", "instruments": "ベース、キック", "received": "はい"}
    got = bs.parse_compare("SIM|c1.wav|8|速さが同じ|音色が軽い\nSIM|c2.wav|高い|x|y\nSIM|c9.wav|5|x|y\nSIM|c3.wav|12|a|b",
                           ["c1.wav", "c2.wav", "c3.wav"])
    assert got["c1.wav"]["score"] == 8 and got["c1.wav"]["unlike"] == "音色が軽い"
    assert "c2.wav" not in got and "c9.wav" not in got
    assert got["c3.wav"]["score"] == 10


def test_gemini_compare_sends_at_most_five_files_and_keeps_each_run(tmp_path):
    ref = tmp_path / "ref.wav"
    ref.write_bytes(b"r")
    clips = []
    for i in range(6):
        p = tmp_path / f"x{i}.wav"
        p.write_bytes(b"c")
        clips.append((f"k{i}", p))
    seen = []

    def runner(agy, folder, text):
        files = sorted(x.name for x in Path(folder).iterdir())
        seen.append(len(files))
        names = [n for n in files if n != "ref.wav"]
        if folder.name.startswith("gemini_2_1"):
            return None, "時間切れ"
        return "\n".join(f"SIM|{n}|{len(n) + int(folder.name[7])}|似|違" for n in names), ""

    got = bs.gemini_compare("agy", ref, clips, tmp_path, runs=3, runner=runner, workers=2)
    assert len(seen) == 6 and max(seen) <= bs.MAX_AUDIO_PER_CALL
    assert all(len(v) == 3 for v in got.values())
    failed = [r for r in got["k5"] if "error" in r]
    assert [r["run"] for r in failed] == [2]
    s = bs.gemini_summary(got["k5"])
    assert s["n"] == 2 and s["mean"] is not None and s["spread"][0] <= s["spread"][1]


# --- YouTube の候補の確かめ ---

def info(cid, desc, title="ピアノ14", vid="jrOpx6ho94M", channel="Koichi Morita Channel"):
    return {"id": vid, "title": title, "channel": channel, "channel_id": cid, "description": desc, "duration": 92}


MAOU_CH = "UCvNnyy0_KxpJegpv3ytVM5Q"
MUSMUS_CH = "UCQuMmwxT25MPI1E0YXwARhA"
SHAROU_CH = "UCfjca6Z_wpyinTqHdIYJ49Q"
DORAICHI_CH = "UCurPccxRqopg3hTXsrgzNLw"


def test_reupload_channel_is_left_out():
    c, why = bs.check_video(info("UCxxxxxxxxxxxxxxxxxxxxxx", "https://amachamusic.chagasi.com/music_yume.html",
                                 channel="上げ直しのチャンネル"), SOURCES)
    assert c is None and "公式チャンネルではない" in why and "上げ直しのチャンネル" in why


def test_official_video_without_distributor_link_is_left_out():
    c, why = bs.check_video(info(MAOU_CH, "チャンネル登録 https://www.youtube.com/channel/x"), SOURCES)
    assert c is None and "配布元" in why


def test_old_maou_link_is_read_as_the_current_track_page():
    c, _ = bs.check_video(info(MAOU_CH, "【download】\nhttp://maoudamashii.jokersounds.com/archives/bgm_maoudamashii_piano14.html",
                               title="【魔王魂公式】フリーBGM素材 ピアノ14"), SOURCES)
    assert c["distributor"] == "maou" and c["page_url"] == "https://maou.audio/bgm_piano14/"
    assert c["title"] == "ピアノ14" and c["artist"] == "森田交一" and c["terms_url"] == "https://maou.audio/rule/"


def test_sharou_video_links_dova_through_youtube_redirect():
    desc = ("[Download] https://www.youtube.com/redirect?event=video_description&q=https%3A%2F%2Fdova-s.jp%2Fbgm%2Fplay12439.html\n"
            "[License] https://dova-s.jp/_contents/license/")
    c, _ = bs.check_video(info(SHAROU_CH, desc, title="【30分耐久フリーBGM】10℃ / しゃろう【公式】", channel="Sharou"), SOURCES)
    assert c["distributor"] == "opentracks" and c["page_url"] == "https://dova-s.jp/bgm/play12439.html"
    assert c["artist"] == "しゃろう" and c["title"] == "10℃" and c["terms_url"] == "https://dova-s.jp/_contents/license/"


def test_musmus_needs_site_and_terms_links():
    ok, _ = bs.check_video(info(MUSMUS_CH, "Download: https://musmus.main.jp/\nhttps://musmus.main.jp/info.html",
                                title="グッバイ・ハロー / フリーBGM・音楽素材MusMus", channel="MusMus Channel"), SOURCES)
    assert ok["page_url"] == "https://musmus.main.jp/" and ok["title"] == "グッバイ・ハロー" and ok["artist"] == "watson"
    no_terms, why = bs.check_video(info(MUSMUS_CH, "https://musmus.main.jp/", channel="MusMus Channel"), SOURCES)
    assert no_terms is None and "規約" in why


DORAICHI_DESC = ("📁 フリーBGMダウンロード＆利用規約\n\n各楽曲のダウンロードはこちらから！\n"
                 "https://drive.google.com/drive/folders/1la3en3Er192p46YVMaEVu_MD5z3PS4K8\n"
                 "※楽曲の著作権は『どらいち』が所有しています。")
DORAICHI_TITLE = "【1時間耐久 / フリーBGM】轟く重低音、限界を超えた者たちの最終決戦。『High Velocity』｜Dark Phonk【TRPG・配信用・作業用BGM】"


def test_doraichi_video_links_its_drive_folder_and_title_is_inside_the_brackets():
    c, _ = bs.check_video(info(DORAICHI_CH, DORAICHI_DESC, title=DORAICHI_TITLE, vid="BMDGZK9nW_s", channel="どらいち"), SOURCES)
    assert c["distributor"] == "doraichi" and c["title"] == "High Velocity" and c["artist"] == "どらいち"
    assert c["page_url"] == "https://drive.google.com/drive/folders/1la3en3Er192p46YVMaEVu_MD5z3PS4K8"
    other = DORAICHI_DESC.replace("1la3en3Er192p46YVMaEVu_MD5z3PS4K8", "1someoneElsesFolder000000000000")
    c, why = bs.check_video(info(DORAICHI_CH, other, title=DORAICHI_TITLE, channel="どらいち"), SOURCES)
    assert c is None and "配布元" in why


def test_doraichi_drive_folder_is_not_read():
    def fetch(url, timeout=30):
        raise AssertionError("読まない決まりのページを取りに行った")
    c, why = bs.check_page("https://drive.google.com/drive/folders/1la3en3Er192p46YVMaEVu_MD5z3PS4K8", SOURCES, fetch=fetch)
    assert c is None and "フォルダを読まない" in why


# --- サイトの曲のページ ---

AMACHA = ('<html><head><title>夢｜フリー無料のBGM素材・音楽素材「甘茶の音楽工房」</title></head><body>'
          '<p>夢</p><p>2019.09 | 幻想的 | ピアノ | 2分37秒/2.40 MB</p><p>使用楽器：ピアノ</p>'
          '<a href="mp3/yume.mp3">ダウンロード</a></body></html>')


def test_amacha_track_page_is_read_once():
    calls = []

    def fetch(url, timeout=30):
        calls.append(url)
        return AMACHA.encode("utf-8")

    c, _ = bs.check_page("https://amachamusic.chagasi.com/music_yume.html", SOURCES, fetch=fetch)
    assert calls == ["https://amachamusic.chagasi.com/music_yume.html"]
    assert c["title"] == "夢" and c["tags"] == ["幻想的", "ピアノ"] and c["duration"] == 157
    assert c["audio_url"] == "https://amachamusic.chagasi.com/mp3/yume.mp3" and c["artist"] == "甘茶"


@pytest.mark.parametrize("url,word", [
    ("https://opentracks.com/bgm/detail/13494", "bot"),
    ("https://musmus.main.jp/bgm.html", "曲ごとのページが無く"),
    ("https://amachamusic.chagasi.com/genre_piano.html", "一覧"),
    ("https://example.com/bgm/1", "配布元のサイトではない"),
])
def test_pages_the_engine_does_not_read(url, word):
    def fetch(url, timeout=30):
        raise AssertionError("読まない決まりのページを取りに行った")
    c, why = bs.check_page(url, SOURCES, fetch=fetch)
    assert c is None and word in why


def test_listen_audio_follows_each_distributor(tmp_path):
    def fetch(url, timeout=30):
        raise AssertionError("取らない決まりの音を取りに行った")
    p, why = bs.listen_audio({"video_id": "abcdefghijk"}, DISTS["musmus"], tmp_path, "c1", fetch=fetch)
    assert p is None and "自動では取らない" in why
    p, why = bs.listen_audio({"audio_url": "https://evil.example.com/a.mp3"}, DISTS["amacha"], tmp_path, "c1", fetch=fetch)
    assert p is None and "配布元の外" in why
    got = []
    p, _ = bs.listen_audio({"video_id": "jrOpx6ho94M"}, DISTS["maou"], tmp_path, "c2",
                           yt_audio=lambda url, tmp, name: got.append(url) or (tmp / "x.wav"))
    assert got == ["https://www.youtube.com/watch?v=jrOpx6ho94M"]


def test_sources_have_listen_and_channel_rules():
    for d in SOURCES["distributors"]:
        assert d["listen"]["how"] in ("page_audio", "official_video", "none") and d["listen"]["note"]
        assert isinstance(d["ai_listen"], bool) and d["ai_note"]
        assert isinstance(d["page_fetch"], bool) and d["page_fetch_note"]
        for c in d["youtube_channels"]:
            assert c["id"].startswith("UC") and c["search_name"] and c["verified_by"]
    assert DISTS["opentracks"]["page_fetch"] is False and DISTS["opentracks"]["listen"]["how"] == "none"
    assert DISTS["musmus"]["ai_listen"] is False


def test_top_keeps_both_sources():
    ranked = [{"no": i, "source": "site"} for i in range(1, 5)] + [{"no": 5, "source": "youtube"}]
    assert [c["no"] for c in bs.pick_top(ranked)] == [1, 2, 5]
    assert [c["no"] for c in bs.pick_top(ranked[:2])] == [1, 2]


# --- 全体（外の通信と agy は偽物） ---

def fake_world(tmp_path, agy_ok=True, searcher_hits=True):
    ref = beat_wav(tmp_path / "src" / "ref.wav", 120.0)
    amacha_audio = beat_wav(tmp_path / "src" / "yume.wav", 118.0).read_bytes()
    maou_audio = beat_wav(tmp_path / "src" / "maou.wav", 90.0, hiss=1.0)
    calls = {"agy": 0, "fetch": [], "search": []}

    def ref_fetch(url, tmp):
        p = Path(tmp) / "ref.wav"
        shutil.copy(ref, p)
        return {}, p

    def searcher(q, channel=None):
        calls["search"].append((q, channel))
        if not searcher_hits:
            return []
        return [{"id": "Ohbf6QsNEbk", "title": "【甘茶の音楽工房☆明るい】22曲", "channel": "上げ直しのチャンネル",
                 "channel_id": "UCxxxxxxxxxxxxxxxxxxxxxx"},
                {"id": "jrOpx6ho94M", "title": "【魔王魂公式】フリーBGM素材 ピアノ14", "channel": None, "channel_id": None}]

    def info_getter(vid):
        return info(MAOU_CH, "http://maoudamashii.jokersounds.com/archives/bgm_maoudamashii_piano14.html",
                    title="【魔王魂公式】フリーBGM素材 ピアノ14", vid=vid)

    def page_fetch(url, timeout=30):
        calls["fetch"].append(url)
        if url.endswith(".mp3"):
            return amacha_audio
        return AMACHA.encode("utf-8")

    def yt_audio(url, tmp, name):
        p = Path(tmp) / f"{name}.wav"
        shutil.copy(maou_audio, p)
        return p

    def agy_runner(agy, folder, text):
        calls["agy"] += 1
        names = sorted(x.name for x in Path(folder).iterdir() if x.name != "ref.wav")
        if not names:
            return "FEATURE|BPM|120\nFEATURE|検索語|明るい ポップ\nRECEIVED|はい|聞けた", ""
        return "\n".join(f"SIM|{n}|{7 if n == 'c1.wav' else 4}|速さが近い|楽器が違う" for n in names), ""

    kw = dict(ref_fetch=ref_fetch, searcher=searcher, info_getter=info_getter, page_fetch=page_fetch, yt_audio=yt_audio,
              agy_check=(lambda: ("agy", "使える")) if agy_ok else (lambda: (None, "agy が見つからない")),
              agy_runner=agy_runner, today="2026-11-21")
    return kw, calls


@need_ffmpeg
def test_similar_lists_candidates_from_youtube_and_sites_with_gemini_and_numbers(ws, tmp_path):
    kw, calls = fake_world(tmp_path)
    rec = bs.similar("https://www.youtube.com/shorts/testvideo01", ["https://amachamusic.chagasi.com/music_yume.html"],
                     runs=2, **kw)
    assert rec["gemini"]["used"] and rec["description"]["keywords"] == "明るい ポップ"
    assert any("魔王魂" in q for q in rec["queries"]["youtube"]) and rec["queries"]["site"][0].startswith("site:")
    assert [x["channel"] for x in rec["excluded"]] == ["上げ直しのチャンネル"]
    srcs = {c["source"] for c in rec["candidates"]}
    assert srcs == {"site", "youtube"} and len(rec["top"]) == 2
    for c in rec["candidates"]:
        assert c["numeric"]["bpm"]["ref"] == pytest.approx(120.0, rel=0.03)
        assert len(c["gemini"]["runs"]) == 2
    assert calls["agy"] == 1 + 2  # 言葉の特徴 1 回 + 聴き比べ 2 回（候補 2 曲は 1 回に収まる）
    assert rec["temp_removed"]
    assert bs.record_path("testvideo01").is_file()
    lines = []
    bs.print_similar(rec, say=lines.append)
    text = "\n".join(lines)
    for word in ("BPM", "試聴: https://", "配布ページ: https://", "規約: https://", "Gemini の似ている度合い", "1 回目",
                 "数値の比較", "参考との違い", "外した候補", "一時ファイル", "--candidate"):
        assert word in text, word


@need_ffmpeg
def test_same_video_from_page_and_channel_is_one_candidate(ws, tmp_path):
    kw, _ = fake_world(tmp_path, agy_ok=False)
    page = ('<title>また会える日まで（ピアノ14）｜魔王魂</title>'
            '<iframe src="https://www.youtube.com/embed/jrOpx6ho94M"></iframe>').encode("utf-8")
    kw["page_fetch"] = lambda url, timeout=30: page
    rec = bs.similar("https://www.youtube.com/shorts/testvideo01", ["https://maou.audio/bgm_piano14/"], **kw)
    assert [c["title"] for c in rec["candidates"]] == ["また会える日まで（ピアノ14）"]
    assert "also" not in rec["candidates"][0] and rec["candidates"][0]["numeric"]


@need_ffmpeg
def test_similar_without_agy_ranks_by_numbers_and_says_so(ws, tmp_path):
    kw, calls = fake_world(tmp_path, agy_ok=False)
    rec = bs.similar("https://www.youtube.com/shorts/testvideo01", ["https://amachamusic.chagasi.com/music_yume.html"], **kw)
    assert calls["agy"] == 0 and not rec["gemini"]["used"]
    assert rec["ranking"].startswith("数値の近さだけ")
    assert rec["candidates"][0]["title"] == "夢"  # 118 BPM のほうが 90 BPM より参考（120）に近い
    lines = []
    bs.print_similar(rec, say=lines.append)
    assert any("使っていません（agy が見つからない）" in s for s in lines)


@need_ffmpeg
def test_similar_with_no_candidates(ws, tmp_path):
    kw, _ = fake_world(tmp_path, searcher_hits=False)
    rec = bs.similar("https://www.youtube.com/shorts/testvideo01", [], **kw)
    assert rec["candidates"] == [] and rec["temp_removed"]
    lines = []
    bs.print_similar(rec, say=lines.append)
    assert any("見つかりませんでした" in s for s in lines)


@need_ffmpeg
def test_local_mp4_is_not_sent_to_gemini(ws, tmp_path):
    kw, calls = fake_world(tmp_path)
    local = beat_wav(tmp_path / "自作.wav", 120.0)
    rec = bs.similar(str(local), ["https://amachamusic.chagasi.com/music_yume.html"], use_youtube=False, **kw)
    assert calls["agy"] == 0 and "手元の mp4" in rec["gemini"]["reason"]
    assert rec["candidates"][0]["numeric"]


# --- 候補から選んだ曲の登録 ---

def write_similar(key: str, cand: dict) -> None:
    p = bs.record_path(key)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"version": 1, "key": key, "candidates": [cand]}, ensure_ascii=False), encoding="utf-8")


def test_register_candidate_writes_the_chosen_track(ws, tmp_path):
    write_similar("testvideo01", {"no": 1, "title": "夢", "artist": "甘茶", "distributor": "amacha",
                                  "page_url": "https://amachamusic.chagasi.com/music_yume.html",
                                  "terms_url": "https://amachamusic.chagasi.com/terms.html"})
    f = beat_wav(tmp_path / "dl" / "yume.wav", 118.0)
    mp3 = f.with_suffix(".mp3")
    if shutil.which("ffmpeg"):
        import subprocess
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(f), "-c:a", "libmp3lame", str(mp3)], check=True)
    else:
        shutil.copy(f, mp3)
    r = bgm.register("https://www.youtube.com/shorts/testvideo01", str(mp3), verify=False, today="2026-11-21", candidate=1)
    assert r["status"] == "registered" and r["id"].endswith("bgm_amacha_夢")
    assert r["credit"] == "BGM: 夢 / 甘茶（甘茶の音楽工房）"
    music = json.loads((Path(r["files"][0])).read_text(encoding="utf-8"))
    row = next(t for t in music["tracks"] if t["distributor"] == "amacha")
    assert row["found_in"] == [{"ref": "testvideo01", "how": "similar", "date": "2026-11-21"}]
    assert row["page_url"] == "https://amachamusic.chagasi.com/music_yume.html"


def test_register_candidate_refuses_a_youtube_page_and_unknown_numbers(ws, tmp_path):
    write_similar("testvideo01", {"no": 1, "title": "x", "artist": "y", "distributor": "maou",
                                  "page_url": "https://www.youtube.com/watch?v=jrOpx6ho94M"})
    f = beat_wav(tmp_path / "dl" / "x.wav", 100.0)
    with pytest.raises(RyousanError, match="サイトではありません"):
        bgm.register("testvideo01", str(f), verify=False, candidate=1)
    with pytest.raises(RyousanError, match="候補 2 は記録にありません"):
        bgm.register("testvideo01", str(f), verify=False, candidate=2)


def test_not_free_options_offer_the_similar_search(ws):
    opt = next(o for o in bgm.options_for_not_free() if o["id"] == "free")
    assert opt["label"] == "似た雰囲気のフリー BGM に替える"
    assert any("src.bgm similar" in s for s in opt["steps"])


def test_youtube_queries_search_inside_official_channels_and_once_overall():
    qs = bs.youtube_queries({"keywords": "明るい ポップ 爽やか"}, feats(), SOURCES, [])
    inside = [q for q in qs if q["channel"]]
    assert {q["query"] for q in inside} == {"明るい", "ポップ", "爽やか"}
    assert {q["channel"] for q in inside} == {SHAROU_CH, MAOU_CH, MUSMUS_CH, DORAICHI_CH}
    assert [q["query"] for q in qs if not q["channel"]] == ["明るい ポップ 爽やか フリーBGM"]
    assert bs.youtube_queries({}, feats(), SOURCES, ["和風"])[0]["query"] == "和風"


def test_sharou_terms_come_from_the_track_page():
    assert bs.terms_for("https://dl.tracks.co.jp/?m=c3dfb7", DISTS["sharou"]) == "https://dl.tracks.co.jp/l?m=c3dfb7"
    assert bs.terms_for("https://maou.audio/bgm_piano14/", DISTS["maou"]) == "https://maou.audio/rule/"


def test_gemini_reasons_do_not_show_file_names():
    got = bs.parse_compare("SIM|c2.wav|6|ref.wavと同じく軽快|ref.wavより c2.wav は軽い", ["c2.wav"])
    assert got["c2.wav"]["like"] == "参考と同じく軽快" and got["c2.wav"]["unlike"] == "参考より この候補は軽い"


@need_ffmpeg
def test_candidates_without_preview_do_not_use_up_the_listening_slots(ws, tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "MAX_LISTEN", 2)
    kw, _ = fake_world(tmp_path)
    maou_info = kw["info_getter"]

    def searcher(q, channel=None):
        return [{"id": "SharouVid01", "title": "x", "channel": "Sharou", "channel_id": SHAROU_CH},
                {"id": "jrOpx6ho94M", "title": "y", "channel": None, "channel_id": None}]

    def info_getter(vid):
        if vid == "SharouVid01":
            return info(SHAROU_CH, "https://dova-s.jp/bgm/play12439.html https://dova-s.jp/_contents/license/",
                        title="10℃ / しゃろう【公式】", vid=vid, channel="Sharou")
        return maou_info(vid)

    kw.update(searcher=searcher, info_getter=info_getter)
    rec = bs.similar("https://www.youtube.com/shorts/testvideo01", ["https://amachamusic.chagasi.com/music_yume.html"],
                     runs=1, **kw)
    by = {c["distributor"]: c for c in rec["candidates"]}
    assert by["amacha"]["listen"]["done"] and by["maou"]["listen"]["done"]
    assert not by["opentracks"]["listen"]["done"] and "自動の収集" in by["opentracks"]["listen"]["reason"]
    assert rec["candidates"][-1]["distributor"] == "opentracks"


def test_desc_summary_takes_the_track_description_not_links():
    desc = ("music - しゃろう\n\nTwitter: https://twitter.com/x\nSpotify: https://open.spotify.com/a\n\n"
            "アコースティックギターのアルペジオをフィーチャーしたChill／Lofi系の楽曲です。\n作業用、勉強用などにどうぞ。")
    assert bs.desc_summary(desc) == "アコースティックギターのアルペジオをフィーチャーしたChill／Lofi系の楽曲です。"
    assert bs.desc_summary("https://a.example/\n#freebgm") is None


def test_search_words_without_gemini_use_tag_like_words():
    qs = bs.site_queries({}, feats(bpm=130.0, low_db=-2.0), SOURCES, [])
    assert qs[0] == "site:amachamusic.chagasi.com アップテンポ ダンス"
    assert bs.site_queries({}, feats(bpm=None, bpm_confidence=0.0), SOURCES, [])[0].endswith(" BGM")
