import asyncio
import json
import math
import os
import shutil
import struct
import subprocess
import urllib.error
import wave
from pathlib import Path

import pytest

from mini_env import Env as MiniEnv, sine
from src import aup2, bgm, build, config, credits, doctor, format_register as fr, formats, upload, validate
from src.config import load_json
from src.errors import RyousanError

SHAROU = {"title": "3:03 PM", "artist": "しゃろう"}


def tone(p: Path, sec: float = 12.0, freq: float = 440.0) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * freq * i / 8000)))
                               for i in range(int(8000 * sec))))
    return p


class Env(MiniEnv):
    def __init__(self, root: Path, monkeypatch):
        super().__init__(root, monkeypatch)
        self.dl = root / "ダウンロード"

    def record(self, key: str, song: dict | None, confidence: str = "shazam") -> Path:
        s = None if song is None else {**song, "how": "shazam", "confidence": confidence, "agree_votes": 1}
        rec = {"version": 1, "key": key, "song": s, "classification": {"status": "free"}}  # 分類は register が作り直す
        p = bgm.record_path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        return p

    def download(self, name: str = "3_03 PM.mp3", freq: float = 440.0) -> Path:
        p = self.dl / name
        if p.suffix.lower() != ".mp3" or not shutil.which("ffmpeg"):
            return tone(p, freq=freq)  # ffmpeg が無ければ中身の検査も飛ぶので、WAV のままでよい
        src = tone(self.dl / "_src" / f"{p.stem}.wav", freq=freq)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-c:a", "libmp3lame", str(p)], check=True)
        return p

    def assets(self) -> list[dict]:
        return json.loads((self.pack / "assets.json").read_text(encoding="utf-8"))["assets"]

    def music(self) -> dict:
        return json.loads((self.pack / bgm.MUSIC_FILE).read_text(encoding="utf-8"))

    def script_bgm(self, choice) -> None:
        d = json.loads(self.script.read_text(encoding="utf-8"))
        d["bgm"] = choice
        self.script.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def reg(env, file=None, ref="testvideo01", **kw):
    return bgm.register(ref, str(file or env.download()), verify=False, today="2026-11-21", **kw)


# --- ショートのページの「サウンド」表示 ---

NOTE = {"imageName": "MUSIC_NOTE_SYMBOL"}


def page(vid: str, sound: str, note: str | None = None, other: str = "") -> str:
    """実物の形: 今のショートは ytInitialData の overlay の下、次に流れるショートの表示は別の JS の文字列に入る。"""
    items = [{"reelCarouselViewModel": {"titleFormatted": {"content": note}, "iconImage": {"clientResource": NOTE}}}] if note else []
    data = {"overlay": {"reelPlayerOverlayRenderer": {"playerOverlay": {"reelPlayerOverlayViewModel": {
        "metapanel": {"reelMetapanelViewModel": {"metadataItems": items}},
        "actionBar": {"reelActionBarViewModel": {"buttonViewModels": [
            {"pivotButtonViewModel": {"soundAttributionTitle": {"content": sound}}}]}}}}}},
        "engagementPanels": [{"titleFormatted": {"content": "Panel Song · Someone"}, "iconImage": {"clientResource": NOTE}}]}
    return (f"<script>var next = '{other}';</script>"
            f"<script>var ytInitialData = {json.dumps(data, ensure_ascii=False)};</script>"
            f"<script>var ytInitialPlayerResponse = {json.dumps({'videoDetails': {'videoId': vid}})};var meta = 1;</script>")


NEXT_ORIGINAL = r"\x22soundAttributionTitle\x22:\x7b\x22content\x22:\x22オリジナルの音声\x22"
NEXT_MUSIC = (r"\x22titleFormatted\x22:\x7b\x22content\x22:\x22Brand New · Mrs. GREEN APPLE\x22\x7d,"
              r"\x22iconImage\x22:\x7b\x22clientResource\x22:\x7b\x22imageName\x22:\x22MUSIC_NOTE_SYMBOL\x22")
PAGE_MUSIC = page("testvideo02", "Brand New", "Brand New · Mrs. GREEN APPLE", other=NEXT_ORIGINAL)
PAGE_ORIGINAL = page("testvideo01", "オリジナルの音声", other=NEXT_MUSIC)


def test_page_music_note_gives_title_and_artist():
    r = bgm.parse_page(PAGE_MUSIC, "testvideo02")
    assert r["song"] == {"title": "Brand New", "artist": "Mrs. GREEN APPLE"}
    assert r["sound"] == "Brand New"


def test_page_reads_only_this_short_not_the_next_one():
    r = bgm.parse_page(PAGE_ORIGINAL, "testvideo01")
    assert r["sound"] == "オリジナルの音声"
    assert r["song"] is None  # 次に流れるショートの「Brand New」は拾わない


def test_page_for_another_video_or_without_data_is_not_used():
    r = bgm.parse_page(PAGE_MUSIC, "testvideo01")
    assert r["song"] is None and "別の動画" in r["note"]
    r = bgm.parse_page("<html></html>")
    assert r["song"] is None and r["sound"] is None and "ytInitialData" in r["note"]


@pytest.mark.parametrize("url,vid", [
    ("https://www.youtube.com/shorts/testvideo01", "testvideo01"),
    ("https://youtu.be/testvideo02?si=x", "testvideo02"),
    ("https://www.youtube.com/watch?v=testvideo03&t=3", "testvideo03"),
    ("https://m.youtube.com/shorts/testvideo04", "testvideo04"),
    ("https://example.com/shorts/testvideo01", None),
    ("https://www.youtube.com/shorts/short", None),
])
def test_video_id(url, vid):
    assert bgm.video_id(url) == vid


def test_youtube_hosts():
    assert bgm.is_youtube_url("https://rr3---sn-x.googlevideo.com/videoplayback?x")
    assert bgm.is_youtube_url("https://music.youtube.com/watch?v=testvideo09")
    assert not bgm.is_youtube_url("https://dl.tracks.co.jp/?m=d0ff86")
    assert not bgm.is_youtube_url("https://notyoutube.com/x")


# --- 多数決と分類 ---

def _row(t, title=None, artist="しゃろう", skew=0.0, error=None):
    return {"t": t, "hit": {"title": title, "artist": artist, "skew": skew} if title else None, "error": error}


def test_vote_majority_and_skewed_answers_are_left_out():
    rows = [_row(0, "3:03 Pm"), _row(4, "3:03 PM"), _row(8, "What A Feeling", "Courtney", skew=-0.033), _row(12, error="時間切れ")]
    ranked = bgm.vote(rows)
    assert [(g["title"], g["votes"]) for g in ranked] == [("3:03 Pm", 2)]
    assert rows[2]["skewed"]
    d = bgm.decide(None, None, ranked)
    assert d["confidence"] == "shazam" and d["agree_votes"] == 2


def test_tie_or_single_hit_is_weak():
    tie = bgm.vote([_row(0, "Pappa Parappa", "Phalene"), _row(4, "Voyage (Remix)", "AndreiD")])
    assert bgm.decide(None, None, tie)["confidence"] == "weak"
    one = bgm.vote([_row(0, "Brand New", "Mrs. GREEN APPLE"), _row(4), _row(8)])
    assert bgm.decide(None, None, one)["confidence"] == "weak"


def test_page_song_wins_over_shazam_and_takes_its_artist():
    ranked = bgm.vote([_row(4, "Brand New", "Mrs. GREEN APPLE"), _row(8, "Brand New", "Mrs. GREEN APPLE")])
    d = bgm.decide({"title": "Brand New", "artist": None}, None, ranked)
    assert d == {"title": "Brand New", "artist": "Mrs. GREEN APPLE", "how": "page", "confidence": "page", "agree_votes": 2}
    assert bgm.decide(None, None, []) is None


def test_known_free_track_has_distributor_page_and_terms():
    c = bgm.classify(SHAROU)
    assert c["status"] == "free"
    [d] = c["distributors"]
    assert d["distributor"] == "sharou" and d["page_url"] == "https://dl.tracks.co.jp/?m=d0ff86"
    assert d["terms_url"] == "https://dl.tracks.co.jp/l?m=d0ff86"
    assert {"credit", "monetize", "modify", "redistribute", "content_id", "auto_download"} <= set(d["terms"])


def test_artist_with_two_distributors_needs_the_page_unless_track_is_known():
    assert [d["distributor"] for d in bgm.classify({"title": "2:23 AM", "artist": "しゃろう"})["distributors"]] == ["opentracks"]
    c = bgm.classify({"title": "知らない曲", "artist": "Sharou"})
    assert [d["distributor"] for d in c["distributors"]] == ["sharou", "opentracks"]
    assert all(d["page_url"] is None for d in c["distributors"])


@pytest.mark.parametrize("song,status", [
    ({"title": "Brand New", "artist": "Mrs. GREEN APPLE"}, "not_free"),
    ({"title": "Wii Shop Channel (Frutiger Aero Bitcrushed Old Speaker Lofi Mix)", "artist": "Nostalgiacore"}, "not_free"),
    ({"title": "Brand New", "artist": None}, "not_free"),
    (None, "unidentified"),
])
def test_unknown_distributor_is_title_only(song, status):
    assert bgm.classify(song)["status"] == status


@pytest.mark.parametrize("artist,parts", [
    ("BellyJay & Eluvo", ["bellyjay", "eluvo"]),
    ("Phalene feat. Someone", ["phalene", "someone"]),
    ("A x B", ["a", "b"]),
    ("Alex", ["alex"]),
    ("Max Fox", ["maxfox"]),
])
def test_artist_parts(artist, parts):
    assert bgm.artist_parts(artist) == parts


def test_sources_file_lists_checked_terms():
    for d in bgm.load_sources()["distributors"]:
        assert d["checked"] and d["formats"] and d["page_hosts"]
        assert not any(bgm.host_matches(h, bgm.YOUTUBE_HOSTS) for h in d["page_hosts"])
        assert {k for k, _ in bgm.TERM_LABELS} <= set(d["terms"])


# --- 指紋照合 ---

def test_fingerprint_gives_up_after_failures_and_closes_client():
    calls, closed = [], []

    async def rec(data):
        calls.append(len(data))
        await asyncio.sleep(1)

    async def close():
        closed.append(True)
    rec.aclose = close
    rows = bgm.fingerprint([(t, b"x") for t in range(6)], rec, pause=0, timeout=0.01)
    assert len(calls) == bgm.GIVE_UP_AFTER
    assert [r["error"].startswith("時間切れ") for r in rows[:3]] == [True] * 3
    assert all("打ち切った" in r["error"] for r in rows[3:])
    assert closed == [True]


def test_fingerprint_records_errors_and_hits():
    seq = iter([RuntimeError("429"), {"track": {"title": "3:03 PM", "subtitle": "しゃろう"}, "matches": [{"timeskew": 0.001}]}, {}])

    async def rec(data):
        x = next(seq)
        if isinstance(x, Exception):
            raise x
        return x
    rows = bgm.fingerprint([(0, b""), (4, b""), (8, b"")], rec, pause=0)
    assert rows[0]["error"] == "RuntimeError: 429"
    assert rows[1]["hit"]["title"] == "3:03 PM" and rows[2]["hit"] is None and rows[2]["error"] is None


def test_windows_skip_silence_and_cap():
    loud = struct.pack("<h", 3000) * (bgm.SR * 60)
    ws = bgm.windows(loud)
    assert len(ws) == bgm.MAX_WINDOWS and ws[0][0] == 0.0 and ws[0][1][:4] == b"RIFF"
    assert bgm.windows(b"\x00\x00" * (bgm.SR * 20)) == []


# --- identify（偽のページ・yt-dlp・Shazam） ---

def _fake_ytdlp(info):
    def f(url, tmp):
        a = tone(tmp / "ref.wav", 20.0)
        f.audio = a
        return info, a
    return f


def _hits(title, artist):
    async def rec(data):
        return {"track": {"title": title, "subtitle": artist}, "matches": [{"timeskew": 0.0}]}
    return rec


def test_identify_free_song_saves_record_and_removes_reference_audio(env, monkeypatch):
    monkeypatch.setattr(bgm, "PAUSE_SEC", 0)
    yt = _fake_ytdlp({"title": "x", "description": "BGM: しゃろう\n本文"})
    rec = bgm.identify("https://www.youtube.com/shorts/testvideo01", recognize=_hits("3:03 Pm", "しゃろう"),
                       page_fetcher=lambda v: PAGE_ORIGINAL, ytdlp=yt, today="2026-11-21")
    assert rec["song"]["title"] == "3:03 PM" and rec["song"]["heard_title"] == "3:03 Pm"
    assert rec["song"]["confidence"] == "shazam"
    assert rec["classification"]["status"] == "free"
    assert rec["metadata"]["description_hints"] == ["BGM: しゃろう"]
    assert not yt.audio.exists()  # 指紋を作るためだけの音声は残さない
    saved = load_json(bgm.record_path("testvideo01"), "記録")
    assert saved["classification"]["distributors"][0]["distributor"] == "sharou"


def test_identify_title_only_offers_three_choices(env, monkeypatch, capsys):
    monkeypatch.setattr(bgm, "PAUSE_SEC", 0)
    rec = bgm.identify("https://youtu.be/testvideo02", recognize=_hits("Brand New", "Mrs. GREEN APPLE"),
                       page_fetcher=lambda v: PAGE_MUSIC, ytdlp=_fake_ytdlp({}))
    assert rec["classification"]["status"] == "not_free"
    assert [o["id"] for o in rec["options"]] == ["app", "free", "keep"]
    bgm.print_identify(rec)
    out = capsys.readouterr().out
    assert "曲: Brand New / Mrs. GREEN APPLE（ページのサウンド表示）" in out
    assert "YouTube アプリのサウンドで付ける" in out and "配布ページ" not in out


def test_identify_without_shazam_and_with_network_failure(env, monkeypatch):
    def offline(v):
        raise urllib.error.URLError("no network")

    def no_ytdlp(url, tmp):
        raise RyousanError("YouTube につながりません")

    def no_shazam():
        raise bgm.ShazamUnavailable("指紋照合の部品（shazamio）が入っていません")
    monkeypatch.setattr(bgm, "shazam_recognizer", no_shazam)
    rec = bgm.identify("https://www.youtube.com/shorts/testvideo04", page_fetcher=offline, ytdlp=no_ytdlp)
    assert rec["song"] is None and rec["classification"]["status"] == "unidentified"
    assert any("ページを読めません" in n for n in rec["notes"]) and any("yt-dlp" in n for n in rec["notes"])
    assert rec["fingerprint"]["used"] is False


def test_identify_shazam_unavailable_uses_page_only(env, monkeypatch):
    def no_shazam():
        raise bgm.ShazamUnavailable("指紋照合の部品（shazamio）が入っていません")
    monkeypatch.setattr(bgm, "shazam_recognizer", no_shazam)
    rec = bgm.identify("https://youtu.be/testvideo02", page_fetcher=lambda v: PAGE_MUSIC, ytdlp=_fake_ytdlp({}))
    assert rec["song"]["how"] == "page" and "shazamio" in rec["fingerprint"]["reason"]


def test_identify_cli_exit_code_for_unknown(env, monkeypatch, tmp_path):
    monkeypatch.setattr(bgm, "_have", lambda t: False)
    clip = tmp_path / "効果音だけ.mp4"
    clip.write_bytes(b"\x00")
    assert bgm.main(["identify", str(clip)]) == 3
    assert bgm.main(["identify", str(tmp_path / "無い.mp4")]) == 1
    assert bgm.main(["identify", "https://example.com/x"]) == 1


# --- 登録 ---

def test_register_copies_to_workspace_and_writes_rows(env):
    env.record("testvideo01", {"title": "3:03 Pm", "artist": "しゃろう"})  # Shazam の表記でも、目録の表記で書く
    r = reg(env)
    assert r["status"] == "registered" and r["id"] == "minipack:bgm_sharou_3-03-pm"
    dest = env.ws / "bgm" / "sharou" / "3_03 PM.mp3"
    assert dest.is_file() and not list(env.pack.rglob("3_03 PM.mp3"))  # 音源はパックに入れない
    row = next(a for a in env.assets() if a.get("id") == "bgm_sharou_3-03-pm")
    assert row["path"] == "${WORKSPACE}/bgm/sharou/3_03 PM.mp3" and row["redistribute"] == "no"
    assert row["credit"] == "BGM: 3:03 PM / しゃろう"
    assert row["source"] == "3:03 PM / しゃろう https://dl.tracks.co.jp/?m=d0ff86" and "dl.tracks.co.jp/l?m=d0ff86" in row["license"]
    m = env.music()
    validate.check("music", m, "music")
    [t] = m["tracks"]
    assert t["found_in"] == [{"ref": "testvideo01", "how": "shazam", "date": "2026-11-21"}]
    assert t["terms"]["redistribute"].startswith("不可")


def test_register_same_song_twice_changes_nothing(env):
    env.record("testvideo01", SHAROU)
    reg(env)
    before = ((env.pack / "assets.json").read_bytes(), (env.pack / "music.json").read_bytes())
    r = reg(env)
    assert r["status"] == "known" and not r["pack_changed"]
    assert before == ((env.pack / "assets.json").read_bytes(), (env.pack / "music.json").read_bytes())
    env.record("testvideo05", SHAROU)
    r = reg(env, ref="testvideo05")
    assert r["status"] == "known" and r["pack_changed"]
    assert [f["ref"] for f in env.music()["tracks"][0]["found_in"]] == ["testvideo01", "testvideo05"]
    assert len([a for a in env.assets() if a.get("id") == "bgm_sharou_3-03-pm"]) == 1


def test_register_other_file_for_same_song_needs_replace(env):
    env.record("testvideo01", SHAROU)
    reg(env)
    other = env.download("3_03 PM.mp3", freq=660.0)
    with pytest.raises(RyousanError, match="別の音源で登録済み"):
        reg(env, other)
    r = reg(env, other, replace=True)
    assert r["status"] == "registered"
    assert env.music()["tracks"][0]["sha256"] == bgm._sha(other)


@pytest.mark.parametrize("file,msg", [
    ("https://www.youtube.com/watch?v=testvideo06", "YouTube の URL は音源として登録できません"),
    ("https://rr1---sn-a.googlevideo.com/videoplayback?id=1", "YouTube の URL は音源として登録できません"),
    ("https://dl.tracks.co.jp/?m=d0ff86", "URL からは落としません"),
])
def test_register_refuses_urls(env, file, msg):
    env.record("testvideo01", SHAROU)
    with pytest.raises(RyousanError, match=msg):
        bgm.register("testvideo01", file, verify=False)
    assert not (env.pack / "music.json").exists()


def test_register_refuses_youtube_named_and_webm_files(env):
    env.record("testvideo01", SHAROU)
    with pytest.raises(RyousanError, match="yt-dlp の既定の形"):
        reg(env, env.download("3：03 PM [testvideo06].mp3"))
    with pytest.raises(RyousanError, match=r"\.webm"):
        reg(env, env.download("song.webm"))
    assert not (env.pack / "music.json").exists() and not (env.ws / "bgm" / "sharou").exists()


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg で opus の音を作る")
def test_register_refuses_renamed_opus(env, tmp_path):
    env.record("testvideo01", SHAROU)
    fake = env.dl / "3_03 PM.mp3"
    fake.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(tone(tmp_path / "t.wav")), "-c:a", "libopus", "-f", "webm", str(fake)],
                   check=True)
    with pytest.raises(RyousanError, match="中身は opus"):
        reg(env, fake)


def test_register_refuses_youtube_tags(env, monkeypatch):
    env.record("testvideo01", SHAROU)
    monkeypatch.setattr(bgm, "media_tags", lambda p: {"purl": "https://www.youtube.com/watch?v=testvideo06"})
    with pytest.raises(RyousanError, match="ファイルの情報（purl）に YouTube"):
        reg(env)


@pytest.mark.skipif(os.name != "nt", reason="Zone.Identifier は Windows の NTFS だけ")
def test_register_reads_download_record(env):
    env.record("testvideo01", SHAROU)
    bad = env.download("from_yt.mp3")
    Path(f"{bad}:Zone.Identifier").write_text("[ZoneTransfer]\nZoneId=3\nHostUrl=https://rr2---sn-x.googlevideo.com/videoplayback\n",
                                              encoding="utf-8")
    with pytest.raises(RyousanError, match="Zone.Identifier の HostUrl"):
        reg(env, bad)
    good = env.download("3_03 PM.mp3")
    Path(f"{good}:Zone.Identifier").write_text("[ZoneTransfer]\nZoneId=3\nHostUrl=https://dl.tracks.co.jp/download?x\n", encoding="utf-8")
    assert reg(env, good)["checks"] == ["ダウンロードの記録（HostUrl）が配布元（dl.tracks.co.jp）"]


def test_register_refuses_title_only_and_unidentified(env):
    env.record("testvideo02", {"title": "Brand New", "artist": "Mrs. GREEN APPLE"})
    with pytest.raises(RyousanError, match="フリー BGM として登録できません"):
        reg(env, ref="testvideo02")
    env.record("testvideo04", None)
    with pytest.raises(RyousanError, match="フリー BGM として登録できません"):
        reg(env, ref="testvideo04")
    with pytest.raises(RyousanError, match="特定の記録がありません"):
        reg(env, ref="xxxxxxxxxxx")


def test_register_weak_identification_needs_confirmation(env):
    env.record("testvideo01", SHAROU, confidence="weak")
    with pytest.raises(RyousanError, match="--confirm-song"):
        reg(env)
    assert reg(env, confirm_song=True)["status"] == "registered"


def test_register_page_must_be_the_distributor(env):
    env.record("testvideo07", {"title": "Pappa Parappa", "artist": "Phalene"})
    with pytest.raises(RyousanError, match="--page"):
        reg(env, env.download("pappa.mp3"), ref="testvideo07")
    with pytest.raises(RyousanError, match="YouTube は配布元ではありません"):
        reg(env, env.download("pappa.mp3"), ref="testvideo07", page="https://www.youtube.com/watch?v=testvideo10")
    with pytest.raises(RyousanError, match="配布元のサイトではありません"):
        reg(env, env.download("pappa.mp3"), ref="testvideo07", page="https://example.com/pappa")
    r = reg(env, env.download("pappa.mp3"), ref="testvideo07", page="https://opentracks.com/bgm/detail/99999")
    assert r["id"] == "minipack:bgm_opentracks_pappa-parappa" and r["credit"] == "BGM: Pappa Parappa / Phalene（OpenTracks）"


DORAICHI = {"title": "High Velocity", "artist": "どらいち"}
DORAICHI_DIR = "https://drive.google.com/drive/folders/1la3en3Er192p46YVMaEVu_MD5z3PS4K8"


@pytest.mark.parametrize("page", [
    None,
    DORAICHI_DIR,
    DORAICHI_DIR + "?usp=sharing",
    DORAICHI_DIR + "/",
    "https://drive.google.com/drive/u/0/folders/1la3en3Er192p46YVMaEVu_MD5z3PS4K8?usp=drive_link",
])
def test_doraichi_registers_from_its_drive_folder_with_required_credit(env, page):
    env.record("testvideo08", DORAICHI)
    r = reg(env, env.download("high velocity.wav"), ref="testvideo08", page=page)
    assert r["id"] == "minipack:bgm_doraichi_high-velocity" and r["page_url"] == DORAICHI_DIR
    assert r["credit"] == "BGM: High Velocity / どらいち"
    row = next(a for a in env.assets() if a.get("id") == "bgm_doraichi_high-velocity")
    assert row["path"] == "${WORKSPACE}/bgm/doraichi/high velocity.wav" and row["redistribute"] == "no"
    assert row["source"] == f"High Velocity / どらいち {DORAICHI_DIR}" and "クレジットの表記が要る" in row["license"]
    [t] = env.music()["tracks"]
    assert t["terms"]["credit"].startswith("必要") and t["terms"]["monetize"].startswith("記載なし")
    assert bgm.credit_required(t["distributor"]) and not bgm.credit_required("sharou")


@pytest.mark.parametrize("page,msg", [
    ("https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUvWxYz012345", "誰でもファイルを置ける"),
    ("https://drive.google.com/drive/folders/1la3en3Er192p46YVMaEVu_MD5z3PS4K8x", "誰でもファイルを置ける"),
    ("https://drive.google.com/file/d/1la3en3Er192p46YVMaEVu_MD5z3PS4K8/view?usp=sharing", "誰でもファイルを置ける"),
    ("https://drive.google.com/open?id=1la3en3Er192p46YVMaEVu_MD5z3PS4K8", "誰でもファイルを置ける"),
    ("http://drive.google.com/drive/folders/1la3en3Er192p46YVMaEVu_MD5z3PS4K8", "https://"),
    ("https://docs.google.com/drive/folders/1la3en3Er192p46YVMaEVu_MD5z3PS4K8", "配布元のサイトではありません"),
])
def test_doraichi_refuses_other_drive_urls(env, page, msg):
    env.record("testvideo08", DORAICHI)
    with pytest.raises(RyousanError, match=msg):
        reg(env, env.download("high velocity.wav"), ref="testvideo08", page=page)
    assert not (env.pack / "music.json").exists() and not (env.ws / "bgm" / "doraichi").exists()


def test_doraichi_takes_only_wav(env):
    env.record("testvideo08", DORAICHI)
    with pytest.raises(RyousanError, match=r"\.wav で配っています"):
        reg(env, env.download("high velocity.mp3"), ref="testvideo08")


def test_doraichi_similar_candidate_checks_the_folder(env):
    from src import bgm_similar
    rec = {"candidates": [{"no": 1, "title": "High Velocity", "artist": "どらいち", "distributor": "doraichi",
                           "page_url": DORAICHI_DIR + "?usp=sharing"},
                          {"no": 2, "title": "High Velocity", "artist": "どらいち", "distributor": "doraichi",
                           "page_url": "https://drive.google.com/drive/folders/1someoneElsesFolder000000000000"}]}
    p = bgm_similar.record_path("testvideo02")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    f = env.download("high velocity.wav")
    with pytest.raises(RyousanError, match="候補 2 の配布ページ"):
        reg(env, f, ref="testvideo02", candidate=2)
    r = reg(env, f, ref="testvideo02", candidate=1)
    assert r["page_url"] == DORAICHI_DIR and r["credit"] == "BGM: High Velocity / どらいち"
    assert env.music()["tracks"][0]["found_in"] == [{"ref": "testvideo02", "how": "similar", "date": "2026-11-21"}]


def test_other_member_registers_by_catalog_id(env):
    env.record("testvideo01", SHAROU)
    reg(env)
    shutil.rmtree(env.ws / "bgm")  # ほかのメンバーの PC: パックの行はあるが音源が無い
    [row] = doctor.check_free_bgm(config.packs())
    assert row.result == "OK" and "1 曲（手元に 0 曲）" in row.detail  # 親が使わない曲は、手元に無くても注意にしない
    before = (env.pack / "music.json").read_bytes()
    r = bgm.register("minipack:bgm_sharou_3-03-pm", str(env.download("dl.mp3")), verify=False)
    assert r["status"] == "copied" and not r["pack_changed"] and before == (env.pack / "music.json").read_bytes()
    assert (env.ws / "bgm" / "sharou" / "3_03 PM.mp3").is_file()
    with pytest.raises(RyousanError, match="登録した音源と違います"):
        bgm.register("bgm_sharou_3-03-pm", str(env.download("x.mp3", freq=880.0)), verify=False)


def test_list_cli(env, capsys):
    assert bgm.main(["list"]) == 0
    assert "ありません" in capsys.readouterr().out
    env.record("testvideo01", SHAROU)
    reg(env)
    assert bgm.main(["list"]) == 0
    assert "minipack:bgm_sharou_3-03-pm: 3:03 PM / しゃろう" in capsys.readouterr().out


# --- 台本の BGM の差し替え（build。決定 P28） ---

def _registered(env):
    env.record("testvideo01", SHAROU)
    reg(env)
    return env.ws / "bgm" / "sharou" / "3_03 PM.mp3"


def _long_bgm(env, frames="0,89"):
    """minipack の親の BGM は 3 秒なので、台詞のあとまで鳴る 5 秒以上の BGM にする。"""
    t = env.parent.read_text(encoding="utf-8").replace("layer=4\nscene=1\nframe=0,89", f"layer=4\nscene=1\nframe={frames}")
    assert f"frame={frames}" in t
    env.parent.write_bytes(t.replace("\n", "\r\n").encode("utf-8"))


def _audio(doc, layer):
    return [o for o in doc.objects(1) if o.layer == layer]


@pytest.fixture()
def lenv(env):
    _long_bgm(env, "0,179")
    return env


def test_build_swaps_bgm_and_upload_description_has_credit(lenv, capsys):
    song = _registered(lenv)
    lenv.script_bgm("bgm_sharou_3-03-pm")
    assert lenv.run() == 0
    assert "BGM: song.wav → minipack:bgm_sharou_3-03-pm（1 片、曲の 0 秒から）" in capsys.readouterr().out
    doc = aup2.load(lenv.out)
    [b] = _audio(doc, 4)
    assert b.effects[0].get("ファイル") == str(song) and float(b.effects[0].get("再生位置")) == 0
    assert b.effects[1].get("音量") == "100.00"
    assert all(str(lenv.pack) not in o.effects[0].get("ファイル") for o in _audio(doc, 1))  # 声はそのまま
    text, _ = upload.build_description("", lenv.out)
    assert "BGM: 3:03 PM / しゃろう\nhttps://dl.tracks.co.jp/?m=d0ff86" in text and "BGM: テストの曲" not in text
    assert "BGM: 3:03 PM / しゃろう" not in credits.credits(lenv.out)["required"]
    assert load_json(lenv.work / "mini_01.build.json", "記録")["bgm"]["use"] == "minipack:bgm_sharou_3-03-pm"


def test_credit_required_by_the_distributor(lenv):
    lenv.record("testvideo08", DORAICHI)
    reg(lenv, lenv.download("high velocity.wav"), ref="testvideo08")
    lenv.script_bgm("bgm_doraichi_high-velocity")
    assert lenv.run() == 0
    assert "BGM: High Velocity / どらいち" in credits.credits(lenv.out)["required"]
    assert "BGM: High Velocity / どらいち" in upload.required_credits(lenv.out)


def test_build_bgm_none_removes_the_object(lenv, capsys):
    before = len(aup2.load(lenv.parent).objects(1))
    lenv.script_bgm("none")
    assert lenv.run() == 0
    out = capsys.readouterr().out
    assert "BGM: song.wav を外した（1 片）" in out and "動画が短くなった" in out
    doc = aup2.load(lenv.out)
    assert _audio(doc, 4) == [] and len(doc.objects(1)) == before - 1
    assert sorted(o.id for o in doc.objects()) == list(range(before - 1))  # 番号は詰め直す（決定 P23）
    assert "BGM: テストの曲" not in credits.credits(lenv.out)["credits"]


def test_volume_and_start_are_written(lenv):
    _registered(lenv)
    lenv.script_bgm({"use": "bgm_sharou_3-03-pm", "start_sec": 2.5, "volume": 35})
    assert lenv.run() == 0
    [b] = _audio(aup2.load(lenv.out), 4)
    assert b.effects[0].get("再生位置") == "2.500" and b.effects[1].get("音量") == "35.00"


@pytest.mark.parametrize("choice,msg", [
    ("bgm_無い曲", "素材パックの目録にも手持ちの"),
    ({"use": "none", "replace": "other.mp3"}, "親の BGM にありません"),
    ("pon", "BGM ではありません"),
    ("bgm", "フォルダの行です"),
    ({"use": "bgm_sharou_3-03-pm", "volume": "loud"}, "volume は 0 以上の数"),
    ({"use": "none", "start": 1}, "知らない項目"),
    (["none"], "台本の bgm は"),
])
def test_bad_bgm_choice_stops_before_making_voices(lenv, capsys, choice, msg):
    lenv.script_bgm(choice)
    assert lenv.run() == 1
    assert msg in capsys.readouterr().err
    assert not lenv.out.exists() and not (lenv.ws / build.VOICE_DIR).exists()


def test_build_bgm_missing_locally_points_to_register(lenv, capsys):
    _registered(lenv)
    shutil.rmtree(lenv.ws / "bgm")
    lenv.script_bgm("minipack:bgm_sharou_3-03-pm")
    assert lenv.run() == 1
    assert "python -m src.bgm register minipack:bgm_sharou_3-03-pm" in capsys.readouterr().err


def test_build_refuses_youtube_origin_bgm(lenv, capsys, monkeypatch):
    _registered(lenv)
    lenv.script_bgm("bgm_sharou_3-03-pm")
    monkeypatch.setattr(bgm, "media_tags", lambda p: {"comment": "https://youtu.be/testvideo06"})
    assert lenv.run() == 1
    assert "YouTube から抜いた音・動画の見込み" in capsys.readouterr().err


def test_short_audio_and_long_voices_are_not_bgm(env, capsys):
    env.script_bgm("none")  # 親の BGM は 3 秒（短い音）なので、BGM とみなさない
    assert env.run() == 1
    assert "親に BGM" in capsys.readouterr().err
    text = env.parent.read_text(encoding="utf-8").replace("layer=1\nscene=1\nframe=40,69", "layer=1\nscene=1\nframe=40,239")
    doc = aup2.loads(text)
    objs = doc.objects(1)
    voice = {o.id for o in objs if o.layer == 1}
    assert bgm.bgm_objects(objs, voice, 30) == {}  # 5 秒より長い台詞の声も BGM ではない
    assert len(bgm.bgm_objects(objs, set(), 30)) == 1


def _two_songs(env):
    """BGM が 2 曲で、main.wav は 2 片（0〜149 が intro、150〜299 と 330〜479 が main）。"""
    for n in ("intro.wav", "main.wav"):
        sine(env.pack / "bgm" / n, 20)
    doc = aup2.load(env.parent)
    [b] = _audio(doc, 4)
    tpl = doc.dumps().split("[5]\r\n")[1].split("[layer.0]")[0]
    out = doc.dumps().replace("[5]\r\n" + tpl, "@@")
    parts = []
    for k, (fr, name) in enumerate((("0,149", "intro.wav"), ("150,299", "main.wav"), ("330,479", "main.wav"))):
        s = tpl.replace("[5.", f"[{5 + k}.").replace("frame=0,89", f"frame={fr}").replace("song.wav", name)
        parts.append(f"[{5 + k}]\r\n{s}")
    env.parent.write_bytes(out.replace("@@", "".join(parts)).encode("utf-8"))


def test_two_songs_need_replace_and_pieces_play_on(env, capsys, monkeypatch):
    song = _registered(env)
    _two_songs(env)
    env.script_bgm("bgm_sharou_3-03-pm")
    assert env.run() == 1
    assert "親の BGM が 2 曲あります（intro.wav、main.wav）" in capsys.readouterr().err
    env.script_bgm({"use": "bgm_sharou_3-03-pm", "replace": "main.wav", "start_sec": 2})
    monkeypatch.setattr(bgm, "media_duration", lambda p: 5.0)
    assert env.run() == 0
    out = capsys.readouterr().out
    intro, a, b = sorted(_audio(aup2.load(env.out), 4), key=lambda o: o.start)
    assert intro.effects[0].get("ファイル").endswith("intro.wav")
    assert {a.effects[0].get("ファイル"), b.effects[0].get("ファイル")} == {str(song)}
    # 曲の位置は、声の長さに合わせて動いたあとの時刻で続ける
    assert float(a.effects[0].get("再生位置")) == 2.0
    assert float(b.effects[0].get("再生位置")) == pytest.approx(2.0 + (b.start - a.start) / 30, abs=0.001)
    assert "2 片に分けていた" in out and "鳴らない" in out


def test_register_format_points_to_workspace_and_does_not_copy_free_bgm(lenv):
    song = _registered(lenv)
    own = lenv.ws / "own.aup2"
    own.write_bytes(lenv.parent.read_bytes().replace(str(lenv.pack / "bgm" / "song.wav").encode(), str(song).encode()))
    fr.draft(own, "free")
    fr.promote("free", "minipack")
    text = (lenv.pack / "parents" / "free.aup2").read_text(encoding="utf-8")
    assert "ファイル=${WORKSPACE}\\bgm\\sharou\\3_03 PM.mp3" in text
    assert not list(lenv.pack.rglob("*.mp3"))
    f = formats.find("free")
    assert str(song) in credits.files_of_doc(formats.load_parent(f))
    [row] = doctor.check_free_bgm(config.packs())
    assert row.result == "OK"
    song.unlink()
    [row] = doctor.check_free_bgm(config.packs())
    assert row.result == "注意" and "bgm_sharou_3-03-pm" in row.fix


def test_register_format_stops_for_free_bgm_not_in_this_pack(lenv):
    song = tone(lenv.ws / "bgm" / "sharou" / "x.wav")
    own = lenv.ws / "own.aup2"
    own.write_bytes(lenv.parent.read_bytes().replace(str(lenv.pack / "bgm" / "song.wav").encode(), str(song).encode()))
    fr.draft(own, "free")
    with pytest.raises(fr.RegisterError, match="src.bgm register"):
        fr.promote("free", "minipack")
    assert not (lenv.pack / "parents" / "free.aup2").exists()


def test_doctor_has_fingerprint_row():
    [row] = doctor.check_shazam()
    assert row["id"] == "shazamio" and row["status"] in ("ok", "warn")
