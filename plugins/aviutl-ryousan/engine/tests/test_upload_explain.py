"""横の解説動画の投稿（src.upload。決定 P54〜P56）。通信は FakeHttp、声のソフトは偽物。"""
import json

import pytest
from PIL import Image

from src import doctor, explain, explain_check, export_log, upload, youtube
from test_explain_check import CH as CHAPTER, OPEN, SRC, _script
from test_upload import CH_B, JST, NOW, Ws, clean_env, js, youtube_http  # noqa: F401

TITLE = "なぜ、世界は細い海峡に頼るのか"


class Long(Ws):
    """パックのチャンネル（CH）とは別のチャンネル（CH_B）に上げる解説動画を、別のフォルダに書き出した形で置く。"""

    def __init__(self, root, monkeypatch):
        super().__init__(root, monkeypatch)
        monkeypatch.setattr(explain, "line_wav", lambda v, text, d: (self.ws / "voices" / "a.wav", 12.0, False))
        self.aup2, _, _ = explain.build(_script(self.ws, [OPEN, CHAPTER("一つ目"), CHAPTER("二つ目")], sources=SRC, description="頭の文。"))
        t = explain_check.timing(self.aup2)
        self.sec = (t["scenes"][-1]["end"] + 1) / t["fps"]
        self.mp4 = root / "別のドライブ" / "海峡.mp4"
        self.mp4.parent.mkdir()
        self.mp4.write_bytes(b"\x01" * 3000)
        assert export_log.append(self.mp4, self.aup2, export_log.sha256(self.aup2), "src.export") is None
        self.size(self.sec)

    def size(self, sec, w=1920, h=1080):
        self.monkeypatch.setattr(upload, "probe", lambda p: {"width": w, "height": h, "duration": sec})


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    return Long(tmp_path, monkeypatch)


def http(state="allowed", thumb=None):
    h = youtube_http()
    h.routes = [("GET", f"{youtube.API}/channels?part=status", js(200, {"items": [{"status": {"longUploadsStatus": state}}]})),
                ("POST", youtube.THUMB_API, thumb or js(200, {"items": []})),
                ("GET", f"{youtube.API}/channels", js(200, {"items": [{"id": CH_B, "snippet": {"title": "解説"}, "contentDetails": {}}]}))] + h.routes
    return h


def sent(h):
    return json.loads(h.find("POST", youtube.UPLOAD_API)[0]["body"])


def test_target_is_never_taken_from_the_pack(ws):
    rc, out = ws.post(dry_run=True, title=TITLE)
    assert rc == 1 and "explain.channel" in out
    upload.set_settings([f"channel={CH_B}"])                 # ショートの投稿先も引き継がない
    assert ws.post(dry_run=True, title=TITLE)[0] == 1
    upload.set_settings(["channel=", f"explain.channel={CH_B}"])
    rc, out = ws.post(dry_run=True, title=TITLE)
    assert rc == 0 and f"投稿先のチャンネル: {CH_B}（投稿の設定の explain.channel）" in out


def test_dry_run_uses_the_long_video_description_and_settings(ws):
    upload.set_settings([f"explain.channel={CH_B}", "tags=マイクラ", "description_head=ショートの頭"])
    ws.titles()                                              # ショートのタイトル案は使わない
    rc, out = ws.post(dry_run=True)
    assert rc == 4 and "--title" in out
    rc, out = ws.post(dry_run=True, title=TITLE)
    body = json.JSONDecoder().raw_decode(out[out.index("{"):])[0]["snippet"]
    assert body["categoryId"] == "27" and body["tags"] == []
    assert body["description"].startswith("頭の文。\n\n【目次】\n0:00 ") and "・U.S. EIA（2026年3月）" in body["description"]
    assert "フォーマット" not in out and "ショートの条件" not in out


def test_edited_description_is_not_dropped_silently(ws):
    upload.set_settings([f"explain.channel={CH_B}"])
    ws.aup2.with_name(ws.aup2.stem + "_概要欄.txt").write_text("手で直した文", encoding="utf-8")
    assert "手で直した文を使うなら" in ws.post(dry_run=True, title=TITLE)[1]


def test_stops_when_the_video_and_scenes_do_not_match(ws):
    upload.set_settings([f"explain.channel={CH_B}"])
    ws.size(ws.sec + 5)
    rc, out = ws.post(dry_run=True, title=TITLE)
    assert rc == 1 and "目次の時刻がずれます" in out
    ws.size(ws.sec, 1080, 1920)
    rc, out = ws.post(dry_run=True, title=TITLE)
    assert rc == 1 and "横長ではない" in out


def test_real_upload_waits_for_confirmation_then_posts(ws, tmp_path):
    upload.set_settings([f"explain.channel={CH_B}"])
    ws.login(CH_B, title="解説")
    png = tmp_path / "サムネ.png"
    Image.new("RGB", (1280, 720)).save(png)
    h = http()
    rc, out = ws.post(h, title=TITLE)
    assert rc == 4 and not h.find("POST", youtube.UPLOAD_API)
    rc, out = ws.post(h, title=TITLE, yes=True, thumbnail=png)
    assert rc == 0, out
    assert "https://www.youtube.com/watch?v=VID123" in out and "サムネイルを付けました" in out
    [t] = h.find("POST", youtube.THUMB_API)
    assert "videoId=VID123" in t["url"] and t["body"] == png.read_bytes() and t["headers"]["Content-Type"] == "image/png"
    [rec] = upload.read_log()
    assert rec["kind"] == "explain" and rec["channel_id"] == CH_B and rec["name"] == ws.aup2.stem
    assert not h.find("GET", f"{youtube.API}/channels?part=status")   # 15 分までは問い合わせない


def test_failed_thumbnail_still_records_the_post(ws, tmp_path):
    upload.set_settings([f"explain.channel={CH_B}", "explain.metadata=auto"])
    ws.login(CH_B, title="解説")
    png = tmp_path / "a.png"
    Image.new("RGB", (1280, 720)).save(png)
    rc, out = ws.post(http(thumb=js(403, {"error": {"errors": [{"reason": "forbidden"}]}})), title=TITLE, thumbnail=png)
    assert rc == 3 and "動画は投稿しました" in out and len(upload.read_log()) == 1
    (tmp_path / "b.png").write_bytes(b"not an image")
    h = http()
    rc, out = ws.post(h, title=TITLE, thumbnail=tmp_path / "b.png", again=True)
    assert rc == 1 and "読めません" in out and not h.reqs


@pytest.mark.parametrize("state, ok", [("allowed", True), ("eligible", False), ("disallowed", False), ("longUploadsUnspecified", True)])
def test_over_15_minutes_is_checked_before_sending(ws, tmp_path, state, ok):
    upload.set_settings([f"explain.channel={CH_B}", "explain.metadata=auto"])
    ws.login(CH_B, title="解説")
    ws.size(1044.0)
    desc = tmp_path / "d.txt"
    desc.write_text("説明\n" + "\n".join(upload.required_credits(ws.aup2)), encoding="utf-8")
    h = http(state)
    rc, out = ws.post(h, title=TITLE, desc_file=desc)
    assert (rc == 0) == ok and bool(h.find("POST", youtube.UPLOAD_API)) == ok, out
    assert ("youtube.com/verify" in out) == (state == "eligible")


def test_video_without_scenes_needs_the_flag_and_a_description(ws, tmp_path):
    upload.set_settings([f"explain.channel={CH_B}"])
    ws.aup2.with_suffix(".scenes.json").unlink()
    rc, out = ws.post(dry_run=True, title=TITLE)
    assert rc == 1 and "ショートの条件" in out
    rc, out = ws.post(dry_run=True, title=TITLE, explain=True)
    assert rc == 1 and "--description-file" in out
    desc = tmp_path / "d.txt"
    desc.write_text("説明\n" + "\n".join(upload.required_credits(ws.aup2)), encoding="utf-8")
    assert ws.post(dry_run=True, title=TITLE, explain=True, desc_file=desc)[0] == 0


def test_shorts_off_and_long_videos_on(ws, capsys):
    s = upload.set_settings(["destination=none", "explain.destination=youtube", f"explain.channel={CH_B}", "explain.tags=地理,経済"])
    assert upload.describe(s) == f"ショートは投稿しない。横の解説動画は投稿先 {CH_B}・予約公開・投稿前に確認"
    assert upload.upload_targets() == [("横の解説動画（投稿の設定）", CH_B)]
    assert ws.post(dry_run=True, title=TITLE)[0] == 0
    ws.login(CH_B, title="解説")
    rows = {i["id"]: i for i in doctor.check_upload()}
    assert rows["upload.explain"]["status"] == "ok" and "upload.channel.minipack" not in rows
    assert upload.main(["settings"]) == 0 and "explain.<項目>" in capsys.readouterr().out
    s = upload.set_settings(["explain.destination="])
    assert "destination" not in s["explain"]
    assert "投稿しません" in ws.post(title=TITLE)[1]
    for bad in ("explain.nope=1", "explain.channel=名前", "explain=x"):
        with pytest.raises(upload.RyousanError):
            upload.set_settings([bad])


def test_settings_file_has_no_explain_until_it_is_used(ws):
    upload.set_settings(["privacy=private"])
    assert "explain" not in json.loads(upload.settings_path().read_text(encoding="utf-8"))   # 前の版が知らない項目で止まらない
