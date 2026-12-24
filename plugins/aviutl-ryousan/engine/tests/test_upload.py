"""src.upload・src.youtube（YouTube への投稿。YMM4 版 P44〜P51）のテスト。通信は FakeHttp に差し替え、ネットには出ない。"""
import datetime as dt
import json
import shutil
import threading
import urllib.parse
import urllib.request

import pytest

from src import config, doctor, upload, youtube
from mini_env import ENVS, Env

JST = dt.timezone(dt.timedelta(hours=9))
NOW = dt.datetime(2026, 11, 18, 12, 0, tzinfo=JST)  # 2026-11-18 03:00 UTC
TITLE = "【マイクラ統合版】日本語のタイトル！ #shorts #マイクラ"
SECRET = "SECRET-client-xyz"
REFRESH = "REFRESH-token-abc"
ACCESS = "ACCESS-token-123"
CH = "UCtesttesttesttesttest00"
CH_B = "UCbbbbbbbbbbbbbbbbbbbbbb"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENVS + [youtube.DATA_ENV]:
        monkeypatch.delenv(k, raising=False)


class FakeHttp:
    """(method, url の頭) → Response の表で答え、受けたリクエストを残す。"""

    def __init__(self, routes=None):
        self.routes = routes or []
        self.reqs = []

    def add(self, method, prefix, resp):
        self.routes.append((method, prefix, resp))
        return self

    def request(self, method, url, headers=None, body=None):
        self.reqs.append({"method": method, "url": url, "headers": headers or {}, "body": body})
        for m, prefix, resp in self.routes:
            if m == method and url.startswith(prefix):
                r = resp(url, headers or {}, body) if callable(resp) else resp
                return r
        raise AssertionError(f"思わないリクエスト: {method} {url}")

    def find(self, method, prefix):
        return [r for r in self.reqs if r["method"] == method and r["url"].startswith(prefix)]


def js(status, d, headers=None):
    return youtube.Response(status, headers or {}, json.dumps(d).encode())


def api_error(status, reason, message="msg"):
    return js(status, {"error": {"code": status, "message": message, "errors": [{"reason": reason}]}})


def channel_resp(cid=CH, title="テストのチャンネル", handle="@test_handle"):
    return js(200, {"items": [{"id": cid, "snippet": {"title": title, "customUrl": handle},
                               "contentDetails": {"relatedPlaylists": {"uploads": "UU" + cid[2:]}}}]})


CHANNEL = channel_resp()


def youtube_http(insert_status=None, scheduled=(), insert_error=None):
    h = FakeHttp()
    h.add("POST", youtube.TOKEN_URI, js(200, {"access_token": ACCESS, "expires_in": 3600}))
    h.add("GET", f"{youtube.API}/channels", CHANNEL)
    h.add("GET", f"{youtube.API}/playlistItems", js(200, {"items": [{"contentDetails": {"videoId": f"v{i}"}}
                                                                    for i, _ in enumerate(scheduled)]}))
    h.add("GET", f"{youtube.API}/videos", js(200, {"items": [{"status": {"privacyStatus": "private", "publishAt": p}}
                                                             for p in scheduled]}))
    if insert_error:
        h.add("POST", youtube.UPLOAD_API, insert_error)
    else:
        h.add("POST", youtube.UPLOAD_API, youtube.Response(200, {"location": "https://upload.example/session1"}, b""))

    def put(url, headers, body):
        total = int(headers["Content-Range"].rsplit("/", 1)[1])
        end = int(headers["Content-Range"].split(" ")[1].split("/")[0].split("-")[1])
        if end + 1 < total:
            return youtube.Response(308, {"range": f"bytes=0-{end}"}, b"")
        sent = json.loads(h.find("POST", youtube.UPLOAD_API)[0]["body"])
        st = insert_status if insert_status is not None else sent["status"]
        return js(200, {"id": "VID123", "status": {**st, "uploadStatus": "uploaded"}})
    h.add("PUT", "https://upload.example/session1", put)
    return h


class Ws(Env):
    """minipack で 1 本作った作業フォルダに、mp4・タイトル案・認証の置き場所を足す。"""

    def __init__(self, root, monkeypatch):
        super().__init__(root, monkeypatch)
        self.set_channel("minipack", CH)
        assert self.run() == 0
        self.mp4 = self.out.with_suffix(".mp4")
        self.mp4.write_bytes(b"\x00" * 3000)
        self.data = root / "plugin-data"
        monkeypatch.setenv(youtube.DATA_ENV, str(self.data))
        monkeypatch.setattr(upload, "probe", lambda p: {"width": 1080, "height": 1920, "duration": 45.0})
        self.monkeypatch = monkeypatch

    def titles(self, title=TITLE, recorded=True):
        d = self.ws / "titles"
        (d / "UCx").mkdir(parents=True, exist_ok=True)
        (d / "案.json").write_text(json.dumps({"version": 1, "topic": "テストの題材", "recommended": 1,
                                               "candidates": [{"title": title}, {"title": "別の案"}]},
                                              ensure_ascii=False), encoding="utf-8")
        if recorded:
            (d / "UCx" / "過去の案.jsonl").write_text(json.dumps({"title": title}, ensure_ascii=False) + "\n",
                                                      encoding="utf-8")

    def set_channel(self, pack, channel):
        f = self.packs / pack / "pack.json"
        d = json.loads(f.read_text(encoding="utf-8-sig"))
        if channel is None:
            d.pop("channel", None)
        else:
            d["channel"] = {"youtube_channel_id": channel}
        f.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")

    def client(self):
        youtube._write_private(youtube.client_path(), {"client_id": "cid", "client_secret": SECRET,
                                                       "auth_uri": youtube.AUTH_URI, "token_uri": youtube.TOKEN_URI})

    def login(self, cid=CH, refresh=REFRESH, title="テストのチャンネル", handle="@test_handle"):
        self.client()
        youtube.save_token({"refresh_token": refresh, "access_token": "old", "expires_at": 0, "channel_id": cid,
                            "channel_title": title, "channel_handle": handle})

    def post(self, http=None, **kw):
        kw.setdefault("dry_run", False)
        lines = []
        try:
            rc = upload.post(self.mp4, http=http, now=NOW, tz=JST, say=lines.append, **kw)
        except upload.Stop as e:
            lines.append(str(e))
            rc = e.code
        except youtube.AuthNeeded as e:
            lines.append(str(e))
            rc = 2
        except youtube.QuotaExceeded as e:
            lines.append(str(e))
            rc = 5
        return rc, "\n".join(lines)


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    return Ws(tmp_path, monkeypatch)


# --- 設定 ---

def test_defaults_are_youtube_scheduled_auto(ws):
    s, have = upload.load_settings()
    assert not have
    assert (s["destination"], s["privacy"], s["metadata"]) == ("youtube", "scheduled", "auto")
    assert upload.describe(s) == "YouTube ショート・予約公開（18:00、次の空き枠）・タイトル・説明・タグは自動（確認なし）"


def test_set_settings_writes_and_validates(ws):
    s = upload.set_settings(["privacy=public", "metadata=confirm", "schedule_times=21:00、7:05", "tags=#マイクラ,統合版",
                             "made_for_kids=no", "daily_upload_limit=6"])
    assert s["schedule_times"] == ["07:05", "21:00"] and s["tags"] == ["マイクラ", "統合版"]
    again, have = upload.load_settings()
    assert have and again == s
    for bad in ("privacy=open", "schedule_times=25:00", "nope=1", "daily_upload_limit=0", "category_id=game",
                "channel=チャンネルの名前"):
        with pytest.raises(upload.RyousanError):
            upload.set_settings([bad])
    assert upload.load_settings()[0] == s  # 失敗した変更は書かれない


def test_description_head_accepts_escaped_newlines(ws):
    s = upload.set_settings(["description_head=【Discordはこちら】\\nhttps://example.com/x\\n\\n#マイクラ"])
    assert s["description_head"] == "【Discordはこちら】\nhttps://example.com/x\n\n#マイクラ"
    text, _ = upload.build_description(s["description_head"], ws.out)
    assert text.startswith(s["description_head"] + "\n\nクレジット:\n")


def test_comments_written_by_0_46_is_dropped_not_an_error(ws):
    p = upload.settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({**upload.DEFAULTS, "privacy": "public", "comments": {"UCxxxxxxxxxxxxxxxxxxxxxx": "文面"}},
                            ensure_ascii=False), encoding="utf-8")
    s, have = upload.load_settings()
    assert have and s["privacy"] == "public" and "comments" not in s
    upload.set_settings(["metadata=confirm"])
    assert "comments" not in json.loads(p.read_text(encoding="utf-8"))
    with pytest.raises(upload.RyousanError):
        upload.set_settings(["comments=x"])


def test_broken_settings_file_is_one_line_error(ws):
    upload.settings_path().parent.mkdir(parents=True, exist_ok=True)
    upload.settings_path().write_text("{壊れ", encoding="utf-8")
    with pytest.raises(upload.RyousanError, match="壊れています"):
        upload.load_settings()


# --- 予約の時刻 ---

def S(**kw):
    return {**upload.DEFAULTS, **kw}


def test_next_slot_today_or_tomorrow():
    t, skipped = upload.next_slot(NOW, S(), set(), JST)
    assert t == dt.datetime(2026, 11, 18, 18, 0, tzinfo=JST) and skipped == []
    late = dt.datetime(2026, 11, 18, 17, 45, tzinfo=JST)  # 18:00 は 30 分の余裕より近い
    assert upload.next_slot(late, S(), set(), JST)[0] == dt.datetime(2026, 11, 19, 18, 0, tzinfo=JST)


def test_next_free_skips_taken_but_fixed_does_not():
    taken = {upload.slot_key(dt.datetime(2026, 11, 18, 18, 0, tzinfo=JST)),
             upload.slot_key(dt.datetime(2026, 11, 19, 18, 0, tzinfo=JST))}
    t, skipped = upload.next_slot(NOW, S(), taken, JST)
    assert t == dt.datetime(2026, 11, 20, 18, 0, tzinfo=JST) and len(skipped) == 2
    assert upload.next_slot(NOW, S(schedule_rule="fixed"), taken, JST)[0] == dt.datetime(2026, 11, 18, 18, 0, tzinfo=JST)
    two = S(schedule_times=["12:00", "18:00"])
    assert upload.next_slot(NOW, two, taken, JST)[0] == dt.datetime(2026, 11, 19, 12, 0, tzinfo=JST)


def test_at_in_past_or_too_close_stops():
    with pytest.raises(upload.Stop, match="過去か"):
        upload.parse_at("2026-11-17 18:00", NOW, S(), JST)
    with pytest.raises(upload.Stop, match="過去か"):
        upload.parse_at("2026-11-18 12:10", NOW, S(), JST)
    with pytest.raises(upload.Stop, match="読めません"):
        upload.parse_at("あした", NOW, S(), JST)
    assert upload.parse_at("2026/11/20 07:30", NOW, S(), JST) == dt.datetime(2026, 11, 20, 7, 30, tzinfo=JST)


def test_quota_day_follows_pacific_time_and_dst():
    assert upload.quota_day(dt.datetime(2026, 11, 18, 16, 59, tzinfo=JST)) == "2026-11-17"  # PST: JST 17 時で切り替わる
    assert upload.quota_day(dt.datetime(2026, 11, 18, 17, 0, tzinfo=JST)) == "2026-11-18"
    assert upload.quota_day(dt.datetime(2026, 7, 1, 15, 59, tzinfo=JST)) == "2026-06-30"  # PDT: JST 16 時
    assert upload.quota_day(dt.datetime(2026, 7, 1, 16, 0, tzinfo=JST)) == "2026-07-01"
    assert upload.quota_reset(NOW) == dt.datetime(2026, 11, 18, 17, 0, tzinfo=JST)
    assert upload.quota_reset(dt.datetime(2026, 7, 1, 10, 0, tzinfo=JST)) == dt.datetime(2026, 7, 1, 16, 0, tzinfo=JST)


# --- メタデータ ---

def test_tags_from_settings_and_title_hashtags_deduped_and_capped():
    tags, notes = upload.build_tags(TITLE, ["マイクラ", "統合版"])
    assert tags == ["マイクラ", "統合版", "shorts"] and notes == []
    many, notes = upload.build_tags("t", [f"タグ{i:03d}" for i in range(200)])
    assert sum(len(t) for t in many) + len(many) - 1 <= upload.TAGS_MAX and notes


def test_title_limits_and_angle_brackets():
    t, notes = upload.check_title("<新作> 日本語")
    assert t == "＜新作＞ 日本語" and notes
    with pytest.raises(upload.Stop, match="100 字"):
        upload.check_title("あ" * 101)
    with pytest.raises(upload.Stop, match="空"):
        upload.check_title("  ")


def test_request_body_per_privacy():
    at = dt.datetime(2026, 11, 18, 18, 0, tzinfo=JST)
    b = upload.request_body("T", "D", ["a"], S(), at)
    assert b["status"] == {"privacyStatus": "private", "selfDeclaredMadeForKids": False, "publishAt": "2026-11-18T09:00:00Z"}
    assert b["snippet"] == {"title": "T", "description": "D", "tags": ["a"], "categoryId": "22"}
    assert upload.request_body("T", "D", [], S(privacy="public"), None)["status"]["privacyStatus"] == "public"
    assert "publishAt" not in upload.request_body("T", "D", [], S(privacy="private"), None)["status"]


def test_lock_problem_detection():
    sched = {"privacyStatus": "private", "publishAt": "2026-11-18T09:00:00Z"}
    assert upload.lock_problem(sched, sched) is None
    assert "予約を外して" in upload.lock_problem(sched, {"privacyStatus": "private"})
    assert "即時公開" in upload.lock_problem({"privacyStatus": "public"}, {"privacyStatus": "private"})
    assert "受け付けません" in upload.lock_problem(sched, {"uploadStatus": "rejected", "rejectionReason": "duplicate"})


def test_recommended_title_needs_record_and_must_be_newer(ws):
    with pytest.raises(upload.Stop, match="タイトル案がありません"):
        upload.recommended_title(ws.out)
    ws.titles(recorded=False)
    with pytest.raises(upload.Stop, match="記録されていません"):
        upload.recommended_title(ws.out)
    ws.titles()
    assert upload.recommended_title(ws.out)[0] == TITLE
    import os
    p = ws.ws / "titles" / "案.json"
    t = p.stat().st_mtime
    os.utime(ws.out, (t + 100,) * 2)  # タイトル案のあとに YMM4 で手直しして保存しても止めない
    assert upload.recommended_title(ws.out)[0] == TITLE
    for f in ws.work.glob("*.json"):  # エンジンで組み直した（別の動画の案が残っている）
        os.utime(f, (t + 100,) * 2)
    with pytest.raises(upload.Stop, match="より前"):
        upload.recommended_title(ws.out)


def test_description_has_head_and_credits_but_not_internal_sources(ws):
    ws.set_assets(lambda a: {**a, "source": "出典未確認（テスト）"} if a["id"] == "pon" else
                  {**a, "credit": "BGM: テストの作曲者"} if a["id"] == "bgm" else a)
    text, notes = upload.build_description("テストの紹介です", ws.out)
    # 目録の source（内部の記録）は出さず、source の URL だけを表記の下に出す。声のクレジットは最後
    assert text == ("テストの紹介です\n\nクレジット:\n効果音: テストの効果音\nBGM: テストの作曲者\nhttps://example.com/bgm"
                    "\n声: テストの声")
    assert any("出典未確認の素材が 1 件" in n for n in notes)
    text, notes = upload.build_description("", None)
    assert text == "" and any(".aup2 が見つからない" in n for n in notes)


@pytest.mark.parametrize("required", [True, False])
def test_description_file_needs_the_required_credit(ws, tmp_path, required):
    """声のクレジットはいつも、素材は目録の credit_required が true のときだけ、説明のファイルに要る。"""
    ws.set_assets(lambda a: {**a, "credit_required": required} if a["id"] == "bgm" else a)
    ws.titles()
    desc = tmp_path / "説明.txt"
    desc.write_text("テストの紹介です\n\n声: テストの声", encoding="utf-8")
    rc, out = ws.post(dry_run=True, desc_file=desc)
    if required:
        assert rc == 1 and "規約が表記を求めるクレジットがありません: BGM: テストの曲" in out
    else:
        assert rc == 0
    desc.write_text("テストの紹介です", encoding="utf-8")
    rc, out = ws.post(dry_run=True, desc_file=desc)
    assert rc == 1 and "声: テストの声" in out
    desc.write_text("テストの紹介です\n\n声: テストの声\nBGM: テストの曲", encoding="utf-8")
    rc, out = ws.post(dry_run=True, desc_file=desc)
    assert rc == 0


# --- dry-run（量産の終わりから） ---

def test_dry_run_shows_request_without_network(ws):
    ws.titles()
    rc, out = ws.post(dry_run=True)
    assert rc == 0
    assert "dry-run: YouTube には何も送っていません" in out
    assert f"タイトル: {TITLE}" in out and "privacyStatus: private" in out
    assert "publishAt: 2026-11-18T09:00:00Z（2026-11-18 18:00 (+0900)" in out
    assert f"投稿先のチャンネル: {CH}（素材パック minipack の設定（動画が素材を使うパック））" in out
    assert f"チャンネルの照合: {CH} の認証が無いので、本番は投稿せずに止まる（終了コード 2。認証済み: なし）" in out
    body = json.loads(out[out.index("{"):])
    assert body["snippet"]["tags"] == ["shorts", "マイクラ"]
    assert body["snippet"]["description"].startswith("クレジット:\n") and "声: テストの声" in body["snippet"]["description"]
    assert not upload.log_path().exists()  # dry-run は記録しない


def test_dry_run_without_settings_or_titles(ws):
    rc, out = ws.post(dry_run=True)
    assert rc == 1 and "タイトル案がありません" in out
    rc, out = ws.post(dry_run=True, title="手で決めたタイトル")
    assert rc == 0 and "（--title で指定）" in out


def test_shorts_rule_stops_before_upload(ws, monkeypatch):
    ws.titles()
    monkeypatch.setattr(upload, "probe", lambda p: {"width": 1920, "height": 1080, "duration": 200.0})
    rc, out = ws.post(dry_run=True)
    assert rc == 1 and "横長" in out and "180 秒" in out
    monkeypatch.setattr(upload, "probe", lambda p: None)
    rc, out = ws.post(dry_run=True)
    assert rc == 0 and "ffprobe が無い" in out


def test_destination_none_does_nothing(ws):
    upload.set_settings(["destination=none"])
    rc, out = ws.post()
    assert rc == 0 and "投稿しません" in out


# --- 本番（FakeHttp） ---

def test_real_upload_sends_metadata_and_records(ws, monkeypatch):
    ws.titles()
    ws.login()
    monkeypatch.setattr(youtube, "CHUNK", 1024)
    h = youtube_http(scheduled=["2026-11-18T09:00:00Z"])  # 今日の 18:00 は YouTube 側で予約済み
    rc, out = ws.post(h)
    assert rc == 0, out
    [start] = h.find("POST", youtube.UPLOAD_API)
    q = urllib.parse.parse_qs(urllib.parse.urlparse(start["url"]).query)
    assert q["uploadType"] == ["resumable"] and q["part"] == ["snippet,status"] and q["notifySubscribers"] == ["true"]
    assert start["headers"]["X-Upload-Content-Length"] == "3000"
    assert start["headers"]["Authorization"] == f"Bearer {ACCESS}"
    body = json.loads(start["body"].decode("utf-8"))
    assert body["snippet"]["title"] == TITLE
    assert body["status"] == {"privacyStatus": "private", "selfDeclaredMadeForKids": False,
                              "publishAt": "2026-11-19T09:00:00Z"}
    puts = h.find("PUT", "https://upload.example/session1")
    assert [p["headers"]["Content-Range"] for p in puts] == ["bytes 0-1023/3000", "bytes 1024-2047/3000",
                                                            "bytes 2048-2999/3000"]
    [rec] = upload.read_log()
    assert rec["video_id"] == "VID123" and rec["publish_at"] == "2026-11-19T09:00:00Z" and not rec["locked"]
    assert "https://youtube.com/shorts/VID123" in out
    stored = json.loads(youtube.token_path(CH).read_text(encoding="utf-8"))
    assert stored["access_token"] == ACCESS
    assert rec["channel_id"] == CH and f"チャンネルの照合: 一致（YouTube に問い合わせた認証のチャンネル「テストのチャンネル」（{CH}））" in out
    for secret in (SECRET, REFRESH, ACCESS):
        assert secret not in out
    rc, out = ws.post(youtube_http())
    assert rc == 1 and "投稿済み" in out
    rc, out = ws.post(youtube_http(), again=True)
    assert rc == 0 and len(upload.read_log()) == 2
    assert upload.read_log()[1]["publish_at"] == "2026-11-18T09:00:00Z"  # 記録の予約は 19 日。今日の枠は手元では空き


def test_real_upload_locked_private_is_reported(ws, capsys, monkeypatch):
    ws.titles()
    ws.login()
    h = youtube_http(insert_status={"privacyStatus": "private"})
    rc, out = ws.post(h)
    assert rc == 3 and "予約を外して非公開" in out and "監査" in out
    assert upload.read_log()[0]["locked"]
    monkeypatch.setattr(upload, "used_today", lambda log, now: 0)
    rows = {i["id"]: i for i in doctor.check_upload()}
    assert rows["upload.audit"]["status"] == "warn" and "非公開に変えられた" in rows["upload.audit"]["detail"]


# --- 同じ日の同じフォーマット（YMM4 版 P156〜P158） ---

def fmt_of(ws):
    return json.loads((ws.work / "mini_01.build.json").read_text(encoding="utf-8"))["format"]


def rec(vid, publish_at, fmt=None, channel=CH, name="other_01", **kw):
    d = {"video_id": vid, "channel_id": channel, "publish_at": publish_at, "privacy": "scheduled", "name": name,
         "sha256": vid, "locked": False, **kw}
    if fmt:
        d["format"] = fmt
    return d


def test_same_format_same_day_warns_in_dry_run(ws):
    ws.titles()
    f = fmt_of(ws)
    upload.append_log(rec("SAMEFMT0001", "2026-11-18T01:00:00Z", f))  # 今日の 10:00（日本時間）
    rc, out = ws.post(dry_run=True)
    assert rc == 0
    assert f"フォーマット: {f}" in out
    assert (f"警告: 同じチャンネル・同じ日（2026-11-18）に、同じフォーマット {f} の動画が予約・公開されています（投稿は止めません）: "
            f"SAMEFMT0001・2026-11-18 10:00 (+0900)・{f}（other_01）") in out
    upload.append_log(rec("PUBLIC00001", None, f, privacy="public", at="2026-11-18T08:00:00+09:00"))  # 即時公開した
    rc, out = ws.post(dry_run=True)
    assert "PUBLIC00001・2026-11-18 08:00 (+0900)" in out


def test_other_format_channel_or_day_does_not_warn(ws):
    ws.titles()
    f = fmt_of(ws)
    for r in [rec("OTHERFMT001", "2026-11-18T01:00:00Z", "別のフォーマット"),
              rec("OTHERCH0001", "2026-11-18T01:00:00Z", f, channel=CH_B),
              rec("NEXTDAY0001", "2026-11-18T15:30:00Z", f),  # 19 日 0:30（日本時間）。UTC では同じ 18 日
              rec("LOCKED00001", "2026-11-18T01:00:00Z", f, locked=True),  # 非公開に固定された
              rec("PRIVATE0001", None, f, privacy="private", at="2026-11-18T08:00:00+09:00")]:
        upload.append_log(r)
    rc, out = ws.post(dry_run=True)
    assert rc == 0 and "警告" not in out and "フォーマットが分からない" not in out
    upload.append_log(rec("PREVDAY0001", "2026-11-17T15:30:00Z", f))  # 18 日 0:30（日本時間）。UTC では 17 日
    rc, out = ws.post(dry_run=True)
    assert "警告" in out and "PREVDAY0001" in out and "NEXTDAY0001" not in out and "OTHERCH0001" not in out


def test_unknown_format_is_noted_not_warned_and_old_records_read_work(ws):
    ws.titles()
    upload.append_log(rec("NOFMT000001", "2026-11-18T01:00:00Z", name="made_outside"))
    rc, out = ws.post(dry_run=True)
    assert rc == 0 and "警告" not in out
    assert ("注意: 同じ日（2026-11-18）の動画 1 本はフォーマットが分からないので、比べていません: "
            "NOFMT000001・2026-11-18 10:00 (+0900)・フォーマット不明（made_outside）") in out
    work = config.out_dir() / "old_01"  # 0.18.0 までの記録（format が無い）は、作業の記録から引く
    work.mkdir(parents=True)
    (work / "old_01.build.json").write_text(json.dumps({"format": fmt_of(ws)}), encoding="utf-8")
    upload.append_log(rec("OLDREC00001", "2026-11-18T02:00:00Z", name=None, file=str(ws.ws / "out" / "old_01.mp4")))
    rc, out = ws.post(dry_run=True)
    assert "警告" in out and "OLDREC00001" in out and "1 本はフォーマットが分からない" in out


def test_this_video_without_format_or_private_is_not_checked(ws):
    ws.titles()
    upload.append_log(rec("SAMEFMT0001", "2026-11-18T01:00:00Z", fmt_of(ws)))
    upload.set_settings(["privacy=private"])
    rc, out = ws.post(dry_run=True)
    assert rc == 0 and "警告" not in out and "同じ日" not in out
    upload.set_settings(["privacy=scheduled"])
    (ws.work / "mini_01.build.json").unlink()
    rc, out = ws.post(dry_run=True)
    assert rc == 0 and "警告" not in out and "フォーマット: 不明" in out
    assert "この動画のフォーマットが分からない" in out


def test_real_upload_warns_posts_and_records_format(ws):
    ws.titles()
    ws.login()
    f = fmt_of(ws)
    upload.append_log(rec("SAMEFMT0001", "2026-11-18T02:00:00Z", f))  # 今日の 11:00（日本時間）
    h = youtube_http(scheduled=["2026-11-18T01:00:00Z", "2026-11-18T02:00:00Z"])  # 10:00 は手元の記録に無い予約
    rc, out = ws.post(h)
    assert rc == 0, out
    assert "警告: 同じチャンネル・同じ日（2026-11-18）に、同じフォーマット" in out and "SAMEFMT0001" in out
    stray = next(x for x in out.splitlines() if "手元の記録に無い動画" in x)
    assert "同じ日（2026-11-18）に 1 本あります" in stray and "2026-11-18 10:00" in stray and "11:00" not in stray
    assert h.find("POST", youtube.UPLOAD_API)  # 警告しても投稿は続く
    new = upload.read_log()[-1]
    assert new["video_id"] == "VID123" and new["format"] == f
    rc, out = ws.post(youtube_http(), again=True, at="2026-11-18 21:00")  # 同じ動画の上げ直しは、前の投稿と比べない
    [warn] = [x for x in out.splitlines() if "警告" in x]
    assert rc == 0 and "SAMEFMT0001" in warn and "VID123" not in warn


def test_quota_exceeded_from_api_records_nothing(ws):
    ws.titles()
    ws.login()
    rc, out = ws.post(youtube_http(insert_error=api_error(403, "quotaExceeded")))
    assert rc == 5 and "1 日の上限" in out
    assert upload.read_log() == []


def test_daily_limit_stops_before_network(ws):
    ws.titles()
    ws.login()
    upload.set_settings(["daily_upload_limit=1"])
    upload.append_log({"quota_day": upload.quota_day(NOW), "video_id": "old", "sha256": "x"})
    h = FakeHttp()
    rc, out = ws.post(h)
    assert rc == 5 and "上限 1 本" in out and "2026-11-18 17:00 (+0900)" in out
    assert h.reqs == []


def test_no_token_and_expired_token_need_auth(ws):
    ws.titles()
    h = FakeHttp()
    rc, out = ws.post(h)
    assert rc == 2 and f"投稿先のチャンネル {CH} の認証がありません（認証済み: なし）" in out and "setup して" in out
    assert h.reqs == []
    ws.login()
    h = FakeHttp().add("POST", youtube.TOKEN_URI, js(400, {"error": "invalid_grant", "error_description": "expired"}))
    rc, out = ws.post(h)
    assert rc == 2 and "invalid_grant" in out and "7 日" in out and f"「テストのチャンネル」（{CH}）の認証" in out
    assert not h.find("POST", youtube.UPLOAD_API)


def test_confirm_and_manual_modes_wait(ws):
    ws.titles()
    ws.login()
    upload.set_settings(["metadata=confirm"])
    rc, out = ws.post(youtube_http())
    assert rc == 4 and "--yes" in out and upload.read_log() == []
    rc, out = ws.post(youtube_http(), yes=True)
    assert rc == 0
    upload.set_settings(["metadata=manual"])
    rc, out = ws.post(FakeHttp(), again=True)
    assert rc == 4 and "手入力" in out


def test_api_error_mapping():
    with pytest.raises(youtube.QuotaExceeded):
        youtube.raise_for(api_error(403, "dailyLimitExceeded"), "x")
    with pytest.raises(youtube.QuotaExceeded, match="チャンネル"):
        youtube.raise_for(api_error(400, "uploadLimitExceeded"), "x")
    with pytest.raises(youtube.AuthNeeded):
        youtube.raise_for(api_error(401, "authError"), "x")
    with pytest.raises(youtube.AuthNeeded, match="権限"):
        youtube.raise_for(api_error(403, "insufficientPermissions"), "x")
    with pytest.raises(youtube.ApiError, match="予約の時刻"):
        youtube.raise_for(api_error(400, "invalidPublishAt"), "x")
    youtube.raise_for(js(200, {}), "x")


def test_resumable_upload_retries_after_server_error(ws, monkeypatch):
    monkeypatch.setattr(youtube, "CHUNK", 1024)
    monkeypatch.setattr(youtube.time, "sleep", lambda s: None)
    ws.login()
    state = {"fail": True}
    h = youtube_http()

    def flaky(url, headers, body):
        rng = headers["Content-Range"]
        if rng.startswith("bytes */"):
            return youtube.Response(308, {"range": "bytes=0-1023"}, b"")
        if rng.startswith("bytes 1024") and state["fail"]:
            state["fail"] = False
            return youtube.Response(503, {}, b"")
        end = int(rng.split(" ")[1].split("/")[0].split("-")[1])
        if end + 1 < 3000:
            return youtube.Response(308, {"range": f"bytes=0-{end}"}, b"")
        return js(200, {"id": "V", "status": {"privacyStatus": "private"}})
    h.routes = [r for r in h.routes if r[0] != "PUT"] + [("PUT", "https://upload.example/session1", flaky)]
    got = youtube.Api(h, now=lambda: NOW.timestamp(), channel_id=CH).insert(ws.mp4, {"snippet": {}, "status": {}}, True, say=lambda s: None)
    assert got["id"] == "V"
    ranges = [r["headers"]["Content-Range"] for r in h.find("PUT", "https://upload.example")]
    assert ranges == ["bytes 0-1023/3000", "bytes 1024-2047/3000", "bytes */3000", "bytes 1024-2047/3000",
                      "bytes 2048-2999/3000"]


# --- 認証 ---

def test_client_json_must_be_desktop_app(tmp_path, monkeypatch):
    monkeypatch.setenv(youtube.DATA_ENV, str(tmp_path / "data"))
    web = tmp_path / "web.json"
    web.write_text(json.dumps({"web": {"client_id": "a", "client_secret": "b"}}), encoding="utf-8")
    with pytest.raises(youtube.RyousanError, match="デスクトップ アプリ"):
        youtube.save_client(web)
    with pytest.raises(youtube.RyousanError, match="ありません"):
        youtube.save_client(tmp_path / "none.json")


def test_data_dir_must_be_passed(monkeypatch):
    with pytest.raises(config.ConfigError, match="CLAUDE_PLUGIN_DATA"):
        youtube.data_dir()
    monkeypatch.setenv(youtube.DATA_ENV, "${CLAUDE_PLUGIN_DATA}")
    with pytest.raises(config.ConfigError):
        youtube.data_dir()


def test_authorize_with_loopback_and_pkce(tmp_path, monkeypatch):
    monkeypatch.setenv(youtube.DATA_ENV, str(tmp_path / "data"))
    src = tmp_path / "client_secret_123.json"
    src.write_text(json.dumps({"installed": {"client_id": "cid", "client_secret": SECRET}}), encoding="utf-8")
    youtube.save_client(src)
    h = FakeHttp()

    def token(url, headers, body):
        form = urllib.parse.parse_qs(body.decode())
        assert form["grant_type"] == ["authorization_code"] and form["code"] == ["THECODE"]
        assert form["code_verifier"][0] and form["redirect_uri"][0].startswith("http://127.0.0.1:")
        return js(200, {"access_token": ACCESS, "refresh_token": REFRESH, "expires_in": 3600,
                        "scope": " ".join(youtube.SCOPES)})
    h.add("POST", youtube.TOKEN_URI, token).add("GET", f"{youtube.API}/channels", CHANNEL)

    def browser(url):  # 利用者がブラウザで許可した体で、リダイレクト先を叩く
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        assert q["code_challenge_method"] == ["S256"] and q["access_type"] == ["offline"]
        assert set(q["scope"][0].split()) == set(youtube.SCOPES + youtube.OPTIONAL_SCOPES)
        back = q["redirect_uri"][0] + "?" + urllib.parse.urlencode({"code": "THECODE", "state": q["state"][0]})
        threading.Thread(target=lambda: urllib.request.urlopen(back, timeout=10).read(), daemon=True).start()
    said = []
    st = youtube.authorize(http=h, open_browser=browser, timeout=10, say=said.append)
    assert st["channel_id"] == CH and st["channel_title"] == "テストのチャンネル" and not st["replaced"]
    assert st["optional_missing"] == ["yt-analytics.readonly"]  # Analytics を許可しなくても認証は通る（YMM4 版 P92）
    saved = json.loads(youtube.token_path(CH).read_text(encoding="utf-8"))
    assert saved["refresh_token"] == REFRESH and saved["channel_handle"] == "@test_handle"
    text = "\n".join(said)
    assert SECRET not in text and REFRESH not in text and ACCESS not in text


def test_authorize_wrong_state_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv(youtube.DATA_ENV, str(tmp_path / "data"))
    youtube._write_private(youtube.client_path(), {"client_id": "c", "client_secret": "s", "auth_uri": youtube.AUTH_URI,
                                                   "token_uri": youtube.TOKEN_URI})

    def browser(url):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        back = q["redirect_uri"][0] + "?code=X&state=other"
        threading.Thread(target=lambda: urllib.request.urlopen(back, timeout=10).read(), daemon=True).start()
    with pytest.raises(youtube.AuthNeeded, match="state"):
        youtube.authorize(http=FakeHttp(), open_browser=browser, timeout=10, say=lambda s: None)
    assert youtube.tokens() == [] and not (youtube.data_dir() / youtube.TOKENS_DIR).exists()


# --- 点検 ---

def test_doctor_upload_rows(ws):
    rows = {i["id"]: i for i in doctor.check_upload()}
    assert rows["upload.settings"]["status"] == "ok" and "既定のまま" in rows["upload.settings"]["detail"]
    assert rows["upload.auth"]["status"] == "warn" and "未認証" in rows["upload.auth"]["detail"]
    assert rows["upload.audit"]["status"] == "warn" and "非公開に固定" in rows["upload.audit"]["detail"]
    assert rows["upload.quota"]["status"] == "ok"
    ws.login()
    upload.set_settings(["audited=yes"])
    rows = {i["id"]: i for i in doctor.check_upload()}
    assert rows["upload.auth"]["status"] == "ok" and "テストのチャンネル" in rows["upload.auth"]["detail"]
    assert rows["upload.channel.minipack"]["status"] == "ok" and "認証あり" in rows["upload.channel.minipack"]["detail"]
    assert rows["upload.audit"]["status"] == "ok"
    upload.set_settings(["destination=none"])
    assert [i["id"] for i in doctor.check_upload()] == ["upload.settings"]


def test_doctor_without_plugin_data_skips_auth(ws, monkeypatch):
    monkeypatch.delenv(youtube.DATA_ENV)
    rows = {i["id"]: i for i in doctor.check_upload()}
    assert rows["upload.auth"]["status"] == "skip"


def test_cli_settings_and_dry_run_japanese(ws, capsys):
    ws.titles()
    assert upload.main(["settings", "schedule_times=09:00"]) == 0
    assert "09:00" in capsys.readouterr().out
    assert upload.main(["post", str(ws.mp4), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert TITLE in out and "publishAt:" in out
    assert upload.main(["post", str(ws.mp4.with_name("無い.mp4")), "--dry-run"]) == 1


# --- チャンネルごとの認証と投稿の前の照合（YMM4 版 P50・P51） ---

REFRESH_B = "REFRESH-token-bbb"


def two_channel_http():
    """リフレッシュトークンごとにアクセストークンを出し、channels はアクセストークンのチャンネルを返す。"""
    h = youtube_http()
    by_refresh = {REFRESH: ("ACC-A", CH, "チャンネルA"), REFRESH_B: ("ACC-B", CH_B, "チャンネルB")}

    def token(url, headers, body):
        form = urllib.parse.parse_qs(body.decode())
        return js(200, {"access_token": by_refresh[form["refresh_token"][0]][0], "expires_in": 3600})

    def channels(url, headers, body):
        for acc, cid, title in by_refresh.values():
            if headers.get("Authorization") == f"Bearer {acc}":
                return channel_resp(cid, title, "@" + title)
        return api_error(401, "authError")
    h.routes = [("POST", youtube.TOKEN_URI, token), ("GET", f"{youtube.API}/channels", channels)] + \
        [r for r in h.routes if not (r[0] == "POST" and r[1] == youtube.TOKEN_URI) and "/channels" not in r[1]]
    return h


def make_pack_b(ws):
    """minipack を写した otherpack と、その素材を使う動画（out/other.mp4・.aup2）。"""
    src, dst = ws.packs / "minipack", ws.packs / "otherpack"
    shutil.copytree(src, dst)
    d = json.loads((dst / "pack.json").read_text(encoding="utf-8-sig"))
    d["name"] = "otherpack"
    (dst / "pack.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    ws.set_channel("otherpack", CH_B)
    text = ws.out.read_text(encoding="utf-8-sig")
    a, b = str(src.resolve()), str(dst.resolve())
    text = text.replace(a, b)
    assert b in text
    aup2 = ws.out.with_name("other.aup2")
    aup2.write_text(text, encoding="utf-8-sig")
    mp4 = aup2.with_suffix(".mp4")
    mp4.write_bytes(b"\x01" * 3000)
    return mp4


def test_two_channels_each_pack_posts_with_its_own_auth(ws):
    ws.titles()
    ws.login(CH, REFRESH, "チャンネルA", "@チャンネルA")
    ws.login(CH_B, REFRESH_B, "チャンネルB", "@チャンネルB")
    mp4_b = make_pack_b(ws)
    h = two_channel_http()
    rc, out = ws.post(h, title="Aの動画")
    assert rc == 0, out
    [start] = h.find("POST", youtube.UPLOAD_API)
    assert start["headers"]["Authorization"] == "Bearer ACC-A"
    assert f"投稿先のチャンネル: {CH}（素材パック minipack" in out
    ws.mp4 = mp4_b
    h = two_channel_http()
    rc, out = ws.post(h, title="Bの動画")
    assert rc == 0, out
    [start] = h.find("POST", youtube.UPLOAD_API)
    assert start["headers"]["Authorization"] == "Bearer ACC-B"
    assert f"投稿先のチャンネル: {CH_B}（素材パック otherpack" in out and "「チャンネルB」" in out
    assert [r["channel_id"] for r in upload.read_log()] == [CH, CH_B]
    assert {t["channel_id"] for t in youtube.tokens()} == {CH, CH_B}  # どちらも残っていて、認証し直していない
    for secret in (SECRET, REFRESH, REFRESH_B, "ACC-A", "ACC-B"):
        assert secret not in out


def test_missing_auth_for_target_stops_without_network(ws):
    ws.titles()
    ws.login(CH_B, REFRESH_B, "チャンネルB")
    h = two_channel_http()
    rc, out = ws.post(h)
    assert rc == 2 and f"投稿先のチャンネル {CH} の認証がありません（認証済み: 「チャンネルB」（{CH_B}））" in out
    assert f"{CH} のチャンネルのアカウントを選んで認証" in out
    assert h.reqs == []
    rc, out = ws.post(dry_run=True)
    assert rc == 0 and f"{CH} の認証が無いので、本番は投稿せずに止まる" in out


def test_auth_pointing_to_other_channel_is_not_used(ws):
    ws.titles()
    ws.login(CH)
    h = two_channel_http()
    h.routes = [("POST", youtube.TOKEN_URI, js(200, {"access_token": "ACC-B", "expires_in": 3600}))] + h.routes
    rc, out = ws.post(h)
    assert rc == 2 and "別のチャンネル「チャンネルB」" in out
    assert not h.find("POST", youtube.UPLOAD_API) and upload.read_log() == []


def test_handle_target_is_verified_against_custom_url(ws):
    ws.titles()
    ws.set_channel("minipack", "@Test_Handle")
    ws.login(CH, handle=None)  # 前の版から移した認証にはハンドルが無い
    h = youtube_http()
    rc, out = ws.post(h)
    assert rc == 0, out
    assert json.loads(youtube.token_path(CH).read_text(encoding="utf-8"))["channel_handle"] == "@test_handle"
    ws.set_channel("minipack", "@someone_else")
    rc, out = ws.post(youtube_http(), again=True)
    assert rc == 2 and "@someone_else の認証がありません" in out


def test_pack_without_channel_stops_and_channel_arg_overrides(ws):
    ws.titles()
    ws.login()
    ws.set_channel("minipack", None)
    titles_saved = ws.ws / "titles" / "channel.json"
    titles_saved.write_text(json.dumps({"youtube_channel_id": CH}), encoding="utf-8")  # タイトル案で覚えたチャンネル
    h = FakeHttp()
    rc, out = ws.post(h)
    assert rc == 1 and "channel.youtube_channel_id がない" in out and "推測はしません" in out and h.reqs == []
    rc, out = ws.post(dry_run=True)
    assert rc == 1
    rc, out = ws.post(youtube_http(), channel=f"https://www.youtube.com/channel/{CH}")
    assert rc == 0 and f"投稿先のチャンネル: {CH}（--channel で指定）" in out


def test_packs_with_different_channels_need_pack_choice(ws):
    ws.titles()
    make_pack_b(ws)
    ws.mp4.with_suffix(".aup2").rename(ws.mp4.with_name("動画の無い.aup2"))  # 動画のパックが分からない
    rc, out = ws.post(dry_run=True)
    assert rc == 1 and "channel を持つパックが複数あり" in out and "--pack" in out
    rc, out = ws.post(dry_run=True, pack_name="otherpack")
    assert rc == 0 and f"投稿先のチャンネル: {CH_B}（素材パック otherpack の設定）" in out


def test_settings_channel_is_used_before_pack_but_after_explicit_args(ws):
    ws.titles()
    make_pack_b(ws)
    s = upload.set_settings([f"channel=https://www.youtube.com/channel/{CH_B}"])
    assert s["channel"] == CH_B and upload.describe(s).startswith(f"YouTube ショート（投稿先 {CH_B}）")
    rc, out = ws.post(dry_run=True)  # 動画は minipack（CH）の素材だけを使う
    assert rc == 0 and f"投稿先のチャンネル: {CH_B}（投稿の設定の channel）" in out
    rc, out = ws.post(dry_run=True, pack_name="minipack")
    assert rc == 0 and f"投稿先のチャンネル: {CH}（素材パック minipack の設定）" in out
    rc, out = ws.post(dry_run=True, channel=CH)
    assert rc == 0 and f"投稿先のチャンネル: {CH}（--channel で指定）" in out
    upload.set_settings(["channel="])
    rc, out = ws.post(dry_run=True)
    assert rc == 0 and f"投稿先のチャンネル: {CH}（素材パック minipack の設定（動画が素材を使うパック））" in out

    upload.set_settings([f"channel={CH_B}"])
    ws.login(CH, REFRESH, "チャンネルA")
    ws.login(CH_B, REFRESH_B, "チャンネルB")
    h = two_channel_http()
    rc, out = ws.post(h)
    assert rc == 0, out
    [start] = h.find("POST", youtube.UPLOAD_API)
    assert start["headers"]["Authorization"] == "Bearer ACC-B"
    assert [r["channel_id"] for r in upload.read_log()] == [CH_B]


def test_settings_channel_is_the_only_target_in_doctor_and_check(ws, capsys, monkeypatch):
    make_pack_b(ws)
    ws.login(CH, REFRESH, "チャンネルA")
    upload.set_settings([f"channel={CH_B}"])
    rows = {i["id"]: i for i in doctor.check_upload()}
    assert rows["upload.channel"]["status"] == "warn" and f"{CH_B} の認証が無い" in rows["upload.channel"]["detail"]
    assert not any(k.startswith("upload.channel.") for k in rows)  # パックごとの投稿先は出さない
    ws.login(CH_B, REFRESH_B, "チャンネルB")
    rows = {i["id"]: i for i in doctor.check_upload()}
    assert rows["upload.channel"]["status"] == "ok" and "「チャンネルB」" in rows["upload.channel"]["detail"]
    monkeypatch.setattr(youtube, "Http", lambda *a, **k: two_channel_http())
    assert upload.main(["check"]) == 0
    out = capsys.readouterr().out
    assert f"投稿の設定: 投稿先 {CH_B} → 認証あり" in out and "パック otherpack" not in out


def test_legacy_single_token_is_migrated_without_reauth(ws):
    ws.titles()
    ws.client()
    youtube._write_private(youtube.legacy_token_path(), {"refresh_token": REFRESH, "access_token": "old", "expires_at": 0,
                                                         "channel_id": CH, "channel_title": "テストのチャンネル"})
    st = youtube.auth_state()
    assert [c["channel_id"] for c in st["channels"]] == [CH] and st["legacy"] is None
    assert not youtube.legacy_token_path().exists()
    rc, out = ws.post(youtube_http())
    assert rc == 0, out


def test_legacy_token_without_channel_id_is_identified_online(ws):
    ws.titles()
    ws.client()
    youtube._write_private(youtube.legacy_token_path(), {"refresh_token": REFRESH, "access_token": "old", "expires_at": 0})
    rc, out = ws.post(dry_run=True)
    assert rc == 0 and "どのチャンネルのものかが記録されていません" in out
    rows = {i["id"]: i for i in doctor.check_upload()}
    assert rows["upload.auth"]["status"] == "warn" and "記録されていません" in rows["upload.auth"]["detail"]
    rc, out = ws.post(youtube_http())
    assert rc == 0, out
    assert not youtube.legacy_token_path().exists() and [c["channel_id"] for c in youtube.tokens()] == [CH]


def test_same_channel_authorized_twice_replaces(tmp_path, monkeypatch):
    monkeypatch.setenv(youtube.DATA_ENV, str(tmp_path / "data"))
    youtube._write_private(youtube.client_path(), {"client_id": "c", "client_secret": SECRET,
                                                   "auth_uri": youtube.AUTH_URI, "token_uri": youtube.TOKEN_URI})
    h = FakeHttp().add("POST", youtube.TOKEN_URI, js(200, {"access_token": ACCESS, "refresh_token": REFRESH,
                                                           "expires_in": 3600, "scope": " ".join(youtube.SCOPES)}))
    h.add("GET", f"{youtube.API}/channels", CHANNEL)

    def browser(url):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        back = q["redirect_uri"][0] + "?" + urllib.parse.urlencode({"code": "C", "state": q["state"][0]})
        threading.Thread(target=lambda: urllib.request.urlopen(back, timeout=10).read(), daemon=True).start()
    first = youtube.authorize(http=h, open_browser=browser, timeout=10, say=lambda s: None)
    second = youtube.authorize(http=h, open_browser=browser, timeout=10, say=lambda s: None)
    assert not first["replaced"] and second["replaced"]
    assert [c["channel_id"] for c in youtube.tokens()] == [CH]


def test_token_path_rejects_non_channel_ids(tmp_path, monkeypatch):
    monkeypatch.setenv(youtube.DATA_ENV, str(tmp_path / "data"))
    for bad in ("../x", "UCshort", "", "UC" + "a" * 21 + "/"):
        with pytest.raises(youtube.RyousanError, match="チャンネル ID の形"):
            youtube.token_path(bad)


def test_doctor_lists_channels_and_pack_targets(ws):
    make_pack_b(ws)
    ws.login(CH, title="チャンネルA")
    rows = {i["id"]: i for i in doctor.check_upload()}
    assert "チャンネルA" in rows["upload.auth"]["detail"] and "1 個" in rows["upload.auth"]["detail"]
    assert rows["upload.channel.minipack"]["status"] == "ok"
    assert rows["upload.channel.otherpack"]["status"] == "warn" and f"{CH_B} の認証が無い" in rows["upload.channel.otherpack"]["detail"]
    assert CH_B in rows["upload.channel.otherpack"]["fix"]
    ws.set_channel("otherpack", None)
    rows = {i["id"]: i for i in doctor.check_upload()}
    assert rows["upload.channel.otherpack"]["status"] == "skip"
    ws.set_channel("minipack", None)
    rows = {i["id"]: i for i in doctor.check_upload()}
    assert rows["upload.channel.minipack"]["status"] == "warn"


def test_cli_check_reports_each_channel(ws, capsys, monkeypatch):
    make_pack_b(ws)
    ws.login(CH, REFRESH, "チャンネルA")
    ws.login(CH_B, REFRESH_B, "チャンネルB")
    h = two_channel_http()
    monkeypatch.setattr(youtube, "Http", lambda *a, **k: h)
    assert upload.main(["check"]) == 0
    out = capsys.readouterr().out
    assert f"認証は生きています: チャンネル「チャンネルA」（{CH}）" in out and "「チャンネルB」" in out
    assert f"パック otherpack: 投稿先 {CH_B} → 認証あり" in out

    def token(url, headers, body):
        form = urllib.parse.parse_qs(body.decode())
        if form["refresh_token"] == [REFRESH_B]:
            return js(400, {"error": "invalid_grant"})
        return js(200, {"access_token": "ACC-A", "expires_in": 3600})
    h.routes = [("POST", youtube.TOKEN_URI, token)] + h.routes
    for c in (CH, CH_B):
        t = youtube.load_token(c)
        t["expires_at"] = 0
        youtube.save_token(t)
    assert upload.main(["check"]) == 2
    cap = capsys.readouterr()
    assert "認証が使えません: チャンネル「チャンネルB」" in cap.out and CH_B in cap.err
    for secret in (SECRET, REFRESH, REFRESH_B):
        assert secret not in cap.out + cap.err


def test_cli_auth_lists_channels_and_missing_targets(ws, capsys, monkeypatch):
    make_pack_b(ws)
    ws.client()

    def fake_authorize(say=print):
        youtube.save_token({"refresh_token": REFRESH, "channel_id": CH, "channel_title": "チャンネルA"})
        return {"channel_id": CH, "channel_title": "チャンネルA", "replaced": False}
    monkeypatch.setattr(youtube, "authorize", fake_authorize)
    assert upload.main(["auth"]) == 0
    out = capsys.readouterr().out
    assert f"認証しました: チャンネル「チャンネルA」（{CH}）" in out and "認証済みのチャンネル（1）" in out
    assert f"パック minipack: 投稿先 {CH} → 認証あり" in out and f"パック otherpack: 投稿先 {CH_B} → 認証が無い" in out
    assert f"まだ認証の無い投稿先: {CH_B}" in out


def test_expired_legacy_token_does_not_block_new_auth(ws):
    ws.titles()
    ws.login()
    youtube._write_private(youtube.legacy_token_path(), {"refresh_token": "OLD-refresh", "access_token": "x", "expires_at": 0})
    h = youtube_http()

    def token(url, headers, body):
        form = urllib.parse.parse_qs(body.decode())
        if form["refresh_token"] == ["OLD-refresh"]:
            return js(400, {"error": "invalid_grant"})
        return js(200, {"access_token": ACCESS, "expires_in": 3600})
    h.routes = [("POST", youtube.TOKEN_URI, token)] + h.routes
    rc, out = ws.post(h)
    assert rc == 0, out
    assert youtube.legacy_token_path().exists() and "OLD-refresh" not in out


# --- チャンネルごとの予約の枠と同じ動画（YMM4 版 P364〜P367） ---

THREE = "10:00,15:00,18:00"


def test_channel_slots_are_written_and_shown_per_channel(ws, capsys):
    ws.login(CH, REFRESH, "チャンネルA")
    assert upload.main(["settings", f"channels.{CH_B}.schedule_times={THREE}", f"channels.{CH_B}.label=最強連盟"]) == 0
    out = capsys.readouterr().out
    s, _ = upload.load_settings()
    assert s["channels"] == {CH_B: {"schedule_times": ["10:00", "15:00", "18:00"], "label": "最強連盟"}}
    assert "チャンネルごと（channels.<チャンネル ID>.<項目>。書いていない項目は上の値）:" in out
    assert f"最強連盟（{CH_B}）: 予約の枠 10:00・15:00・18:00・次の空き枠（共通）・同じ動画を別のチャンネルに 毎回確かめる（--again が要る）（共通）" in out
    assert f"「チャンネルA」（{CH}）: 予約の枠 18:00（共通）・次の空き枠（共通）" in out
    assert "最強連盟 は 10:00・15:00・18:00、次の空き枠" in upload.describe(s)
    assert upload.main(["settings"]) == 0  # 引数なしでも同じ表が出る
    assert f"最強連盟（{CH_B}）: 予約の枠 10:00・15:00・18:00・" in capsys.readouterr().out
    s = upload.set_settings([f"channels.{CH_B}.schedule_times=", f"channels.{CH_B}.label="])  # 空で外すと上の値に戻る
    assert s["channels"] == {} and upload.for_channel(s, CH_B)["schedule_times"] == ["18:00"]


def test_channel_settings_reject_like_top_level(ws):
    upload.set_settings([f"channels.{CH_B}.schedule_times=09:00"])
    cases = {f"channels.{CH_B}.schedule_times=25:00": "時刻は 24 時間の HH:MM で書いてください: '25:00'",
             f"channels.{CH_B}.schedule_times=、": "投稿の設定の schedule_times が空です",
             f"channels.{CH_B}.schedule_rule=always": "投稿の設定の schedule_rule は ['next_free', 'fixed'] のどれかです",
             f"channels.{CH_B}.cross_post=maybe": "投稿の設定の cross_post は ['ask', 'allow', 'forbid'] のどれかです: 'maybe'",
             "cross_post=sometimes": "投稿の設定の cross_post は ['ask', 'allow', 'forbid'] のどれかです",
             "channels.UCshort.schedule_times=10:00": "channels のキーはチャンネル ID（UC で始まる 24 文字）です: 'UCshort'",
             "channels.@最強連盟.schedule_times=10:00": "チャンネル ID（UC で始まる 24 文字）です",
             f"channels.{CH_B}.privacy=public": f"投稿の設定の channels.{CH_B} に知らない項目があります: 'privacy'",
             f"channels.{CH_B}=x": "channels.<チャンネル ID>.<項目>=<値> の形で",
             "channels=x": "channels.<チャンネル ID>.<項目>=<値> の形で"}
    for pair, msg in cases.items():
        with pytest.raises(upload.RyousanError) as e:
            upload.set_settings([pair])
        assert msg in str(e.value), (pair, str(e.value))
    assert upload.load_settings()[0]["channels"] == {CH_B: {"schedule_times": ["09:00"]}}  # 失敗した変更は書かれない
    p = upload.settings_path()
    for bad in ({"UCshort": {}}, {CH_B: {"schedule_times": ["7時"]}}, {CH_B: ["10:00"]}, ["x"]):
        p.write_text(json.dumps({**upload.DEFAULTS, "channels": bad}, ensure_ascii=False), encoding="utf-8")
        with pytest.raises(upload.RyousanError, match="投稿の設定の|時刻は"):
            upload.load_settings()


def test_old_settings_without_channels_keep_slots_and_stops(ws):
    """この PC の今の形（channels・cross_post が無い）を読んでも、枠と止まり方は変わらない。"""
    ws.titles()
    p = upload.settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    old = {k: v for k, v in upload.DEFAULTS.items() if k not in ("channels", "cross_post")}
    p.write_text(json.dumps({**old, "schedule_times": ["10:00", "18:00"]}, indent=2), encoding="utf-8")
    s, have = upload.load_settings()
    assert have and s["channels"] == {} and s["cross_post"] == "ask"
    assert upload.for_channel(s, CH) == upload.for_channel(s, CH_B) == s
    assert upload.describe(s) == "YouTube ショート・予約公開（10:00・18:00、次の空き枠）・タイトル・説明・タグは自動（確認なし）"
    rc, out = ws.post(dry_run=True)
    assert rc == 0 and "publishAt: 2026-11-18T09:00:00Z（2026-11-18 18:00 (+0900)。毎日 10:00・18:00 の次の空き枠）" in out
    rc, out = ws.post(dry_run=True, channel=CH_B)
    assert rc == 0 and "2026-11-18 18:00 (+0900)。毎日 10:00・18:00 の次の空き枠）" in out
    digest = upload.sha256(ws.mp4)
    upload.append_log({**rec("DUPCH_B0001", "2026-11-19T01:00:00Z", channel=CH_B), "sha256": digest,
                       "at": "2026-11-17T20:00:00+09:00", "url": "https://youtube.com/shorts/DUPCH_B0001"})
    rc, out = ws.post(dry_run=True)
    assert rc == 1 and out.endswith("この動画は 2026-11-17T20:00:00+09:00 に投稿済みです（https://youtube.com/shorts/DUPCH_B0001）。"
                                    "もう一度上げるときは --again を付けてください")
    assert json.loads(p.read_text(encoding="utf-8")) == {**old, "schedule_times": ["10:00", "18:00"]}  # 読むだけでは書き換えない


def test_taken_from_log_counts_only_the_same_channel():
    rows = [rec("A0000000001", "2026-11-18T06:00:00Z", channel=CH),  # 15:00（日本時間）
            rec("B0000000001", "2026-11-18T09:00:00Z", channel=CH_B),  # 18:00
            {**rec("OLD00000001", "2026-11-19T01:00:00Z"), "channel_id": None}]  # チャンネルの分からない記録
    a, b, old = "2026-11-18T06:00", "2026-11-18T09:00", "2026-11-19T01:00"
    assert upload.taken_from_log(rows, NOW) == {a, b, old}  # チャンネルを渡さなければ今までどおり
    assert upload.taken_from_log(rows, NOW, CH) == {a, old}
    assert upload.taken_from_log(rows, NOW, CH_B) == {b, old}


def test_dry_run_picks_from_the_channels_own_slots(ws):
    ws.titles()
    upload.set_settings(["schedule_times=18:00", f"channels.{CH_B}.schedule_times={THREE}"])
    upload.append_log(rec("A0000000001", "2026-11-18T06:00:00Z", channel=CH))  # A の 15:00
    rc, out = ws.post(dry_run=True, channel=CH_B)
    assert rc == 0, out
    assert "publishAt: 2026-11-18T06:00:00Z（2026-11-18 15:00 (+0900)。毎日 10:00・15:00・18:00 の次の空き枠。このチャンネルの枠）" in out
    assert "埋まっていて飛ばした枠" not in out  # 別のチャンネルの予約は B の枠を埋めない
    upload.append_log(rec("B0000000001", "2026-11-18T06:00:00Z", channel=CH_B))  # B の 15:00
    rc, out = ws.post(dry_run=True, channel=CH_B)
    assert "publishAt: 2026-11-18T09:00:00Z（2026-11-18 18:00 (+0900)" in out
    assert "埋まっていて飛ばした枠: 2026-11-18 15:00 (+0900)" in out  # 同じチャンネルの予約は埋める
    rc, out = ws.post(dry_run=True)  # A（パックのチャンネル）は共通の枠
    assert "publishAt: 2026-11-18T09:00:00Z（2026-11-18 18:00 (+0900)。毎日 18:00 の次の空き枠）" in out


def test_full_day_moves_to_the_next_day_per_channel(ws):
    ws.titles()
    upload.set_settings([f"channels.{CH_B}.schedule_times={THREE}"])
    for i, hm in enumerate(("06:00", "09:00")):  # B の今日の 15:00・18:00（10:00 は過ぎている）
        upload.append_log(rec(f"B000000000{i}", f"2026-11-18T{hm}:00Z", channel=CH_B))
    rc, out = ws.post(dry_run=True, channel=CH_B)
    assert "publishAt: 2026-11-19T01:00:00Z（2026-11-19 10:00 (+0900)" in out
    assert "埋まっていて飛ばした枠: 2026-11-18 15:00 (+0900)、2026-11-18 18:00 (+0900)" in out
    rc, out = ws.post(dry_run=True)  # A は B の予約に関係なく今日の 18:00
    assert "publishAt: 2026-11-18T09:00:00Z" in out


def dup_rec(ws, channel, vid="DUP00000001"):
    return {**rec(vid, "2026-11-19T01:00:00Z", channel=channel), "sha256": upload.sha256(ws.mp4),
            "at": "2026-11-17T20:00:00+09:00", "url": f"https://youtube.com/shorts/{vid}"}


ASK_MSG = "この動画は 2026-11-17T20:00:00+09:00 に投稿済みです（https://youtube.com/shorts/DUP00000001）。もう一度上げるときは --again を付けてください"


def test_cross_post_rules_for_another_channel(ws):
    ws.titles()
    upload.append_log(dup_rec(ws, CH_B))  # B に上げた同じ mp4 を、A（パックのチャンネル）に上げる
    assert upload.load_settings()[0]["cross_post"] == "ask"
    rc, out = ws.post(dry_run=True)
    assert rc == 1 and out.endswith(ASK_MSG)
    assert ws.post(dry_run=True, again=True)[0] == 0
    upload.set_settings(["cross_post=allow"])
    rc, out = ws.post(dry_run=True)
    assert rc == 0 and (f"注意: この動画は別のチャンネル {CH_B} に 2026-11-17T20:00:00+09:00 に投稿済みです"
                        "（https://youtube.com/shorts/DUP00000001）。投稿の設定の cross_post が allow なので、このチャンネルにも上げます") in out
    assert "同じ動画を別のチャンネルに上げてよい" in out  # 投稿の設定のまとめ
    upload.set_settings(["cross_post=forbid"])
    for again in (False, True):
        rc, out = ws.post(dry_run=True, again=again)
        assert rc == 1 and f"この動画は別のチャンネル {CH_B} に" in out and "--again があっても投稿しません" in out
    upload.set_settings([f"channels.{CH}.cross_post=allow"])  # 投稿先のチャンネルの値が先
    assert ws.post(dry_run=True)[0] == 0


@pytest.mark.parametrize("rule", ["ask", "allow", "forbid"])
def test_same_channel_duplicate_is_unchanged_for_every_rule(ws, rule):
    ws.titles()
    upload.set_settings([f"cross_post={rule}"])
    upload.append_log(dup_rec(ws, CH))
    rc, out = ws.post(dry_run=True)
    assert rc == 1 and out.endswith(ASK_MSG)
    rc, out = ws.post(dry_run=True, again=True)
    assert rc == 0 and "この動画は別のチャンネル" not in out
    upload.append_log({**dup_rec(ws, CH, "DUP00000001"), "channel_id": None})  # チャンネルの無い記録も同じチャンネルとみる
    assert ws.post(dry_run=True)[0] == 1


def test_real_upload_forbid_stops_before_upload_and_allow_posts(ws):
    ws.titles()
    ws.login()
    upload.append_log(dup_rec(ws, CH_B))
    upload.set_settings(["cross_post=forbid"])
    h = youtube_http()
    rc, out = ws.post(h, again=True)
    assert rc == 1 and "--again があっても投稿しません" in out and h.reqs == []
    upload.set_settings(["cross_post=allow"])
    rc, out = ws.post(youtube_http())
    assert rc == 0, out
    assert [r["channel_id"] for r in upload.read_log()] == [CH_B, CH]


def test_handle_target_checks_duplicate_with_the_verified_channel(ws):
    """ハンドルの投稿先を手元の認証で引けないときは、YouTube に問い合わせたチャンネルで同じ動画を確かめる。"""
    ws.titles()
    ws.set_channel("minipack", "@Test_Handle")
    ws.login(CH, handle=None)
    upload.append_log(dup_rec(ws, CH_B))
    upload.set_settings(["cross_post=allow"])
    rc, out = ws.post(youtube_http())
    assert rc == 0 and "cross_post が allow" in out, out
    upload.set_settings(["cross_post=forbid"])
    rc, out = ws.post(youtube_http(), again=True)  # 今度はハンドルを引けるので、ネットに出る前に止まる
    assert rc == 1 and "--again があっても投稿しません" in out
