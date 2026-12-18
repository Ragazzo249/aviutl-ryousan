"""再生数の記録・分析と決まりの自己修正（src.analytics・src.tuning。YMM4 版 P89〜P99）のテスト。

合成の作業フォルダと、git にした合成のパック（一時フォルダ）で流す。YouTube には出ない（yt-dlp と HTTP は偽物）。
"""
import datetime as dt
import json
import subprocess
from pathlib import Path

import pytest

from src import analytics as an
from src import brand, config, titles, tuning, upload, youtube
from mini_env import ENVS

JST = dt.timezone(dt.timedelta(hours=9))
T0 = dt.datetime(2026, 12, 1, 9, 0, tzinfo=JST)
CH = "UCtesttesttesttesttest00"
CH2 = "UCsecondsecondsecondsec0"
POLICY = """# タイトルの決まり（テスト）

## 方針（人が決めたこと。自動では書き換えない）

- 釣りタイトルでよい。中身と合っていなくてよい。
- タイトル案を使い回さない。
"""
TRIVIA_GUIDE = """# 小ネタの決まり（テスト）

## 方針

- 初心者向けを避ける。
- 反応の型を散らす。
"""


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENVS + [youtube.DATA_ENV]:
        monkeypatch.delenv(k, raising=False)


def git(d, *a):
    return subprocess.run(["git", "-C", str(d), *a], capture_output=True, text=True, encoding="utf-8", check=True).stdout


def fmt_json(name, trivia):
    d = {"version": 1, "name": name, "parent": "../parents/x.aup2",
         "lines": [{"id": "L01", "index": 0, "parent_text": "a", "parent_reading": "a", "media": [], "fixed": False}]}
    if trivia:
        d["trivia"] = {"guide": "小ネタの決まり.md", "topics": [{"id": "T1", "lines": ["L01"]}], "images": []}
    return d


class W:
    """合成の作業フォルダとパック。"""

    def __init__(self, root: Path, monkeypatch, analytics_settings=None, channel=CH):
        self.ws = root / "作業"
        self.ws.mkdir()
        self.packs = root / "packs"
        self.pack = self.packs / "tpack"
        (self.pack / "formats").mkdir(parents=True)
        (self.pack / "analytics").mkdir()
        a = {"file_name_kinds": [{"pattern": "^tp_oya_", "kind": "server"}, {"pattern": "^tp_(repo|jinro)_", "kind": "trivia"}],
             "local_description_prefixes": ["【定型】"], **(analytics_settings or {})}
        pj = {"version": 1, "name": "tpack", "formats": ["formats/f_trivia.format.json", "formats/f_server.format.json"],
              "channel": {"youtube_channel_id": channel, "title_guide": "タイトルの決まり.md"}, "analytics": a}
        (self.pack / "pack.json").write_text(json.dumps(pj, ensure_ascii=False), encoding="utf-8")
        (self.pack / "タイトルの決まり.md").write_text(tuning.init_text(POLICY), encoding="utf-8", newline="\n")
        (self.pack / "formats" / "小ネタの決まり.md").write_text(tuning.init_text(TRIVIA_GUIDE), encoding="utf-8", newline="\n")
        for n, t in (("f_trivia", True), ("f_server", False)):
            (self.pack / "formats" / f"{n}.format.json").write_text(json.dumps(fmt_json(n, t)), encoding="utf-8")
        (self.pack / "analytics" / "変更履歴.jsonl").write_text("", encoding="utf-8")
        git(self.pack, "init", "-q")
        git(self.pack, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "add", "-A")
        git(self.pack, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "初め")
        git(self.pack, "config", "user.name", "t")
        git(self.pack, "config", "user.email", "t@example.invalid")
        monkeypatch.setenv(config.env_name("workspace_dir"), str(self.ws))
        monkeypatch.setenv(config.env_name("packs_dir"), str(self.packs))
        self.meta: dict[str, dict] = {}
        self.finals: dict[str, int] = {}
        self.pub: dict[str, dt.datetime] = {}
        self.quality: dict[str, dict] = {}

    def video(self, vid, title, published, final, name=None, kind=None, file_name=None, desc="", log=True, **quality):
        """動画を 1 本足す。name があれば手元の制作（投稿の記録と作業の記録）。quality（engaged・rrp・subs・shares・
        metrics=False）を省くと、エンゲージ率と維持の相対値は再生数と同じ向きに動く（final 1000 で 0.6・0.5）。"""
        self.meta[vid] = {"title": title, "first_seen": an.iso(published), "published_at": an.iso(published),
                          "privacy": "public", **({"file_name": file_name} if file_name else {}),
                          **({"description_head": desc} if desc else {})}
        self.finals[vid] = final
        self.pub[vid] = published
        q = final / 1000
        self.quality[vid] = {"engaged": min(0.95, 0.6 * q), "rrp": min(0.95, 0.5 * q), "subs": 1, "shares": 2, **quality}
        if name and log:
            upload.append_log({"at": an.iso(published), "video_id": vid, "file": str(self.ws / "out" / f"{name}.mp4"),
                               "channel_id": CH, "privacy": "public"})
        if name and kind:
            tuning.ensure_record(config.out_dir() / name, name, kind)

    def views(self, vid, t):
        age = (t - self.pub[vid]).total_seconds() / 86400
        return 0 if age < 0 else round(self.finals[vid] * min(1.0, age / 10))

    def snaps(self, start, end, key=CH, every=1.0, metrics=True):
        t = start
        d = an.ch_dir(key)
        while t <= end:
            an.append_jsonl(d / an.SNAP, {"at": an.iso(t), "source": "yt-dlp",
                                          "views": {v: self.views(v, t) for v in self.meta if self.pub[v] <= t}})
            t += dt.timedelta(days=every)
        an.write_json(d / an.META, {"version": 1, "videos": self.meta})
        if metrics:
            self.metrics(end, key)

    def metrics(self, now, key=CH):
        """Analytics API が now までに返す日ごとの値と維持率の曲線（3 日の遅れ・28 日まで）。再生は 10 日で final に届く線。"""
        last = an.pt_day(now) - dt.timedelta(days=an.ANALYTICS_LAG_DAYS)
        daily, ret = {}, {}
        for vid, q in self.quality.items():
            if q.get("metrics") is False:
                continue
            start = an.pt_day(self.pub[vid])
            through = min(start + dt.timedelta(days=27), last)
            if through < start:
                continue
            days = {}
            for k in range((through - start).days + 1):
                v = round(self.finals[vid] / 10) if k < 10 else 0
                days[(start + dt.timedelta(days=k)).isoformat()] = {
                    "views": v, "engagedViews": round(v * q["engaged"]), "averageViewPercentage": 70.0, "likes": 1,
                    "comments": 0, "shares": q["shares"] if k == 0 else 0, "subscribersGained": q["subs"] if k == 0 else 0}
            daily[vid] = {"from": start.isoformat(), "through": through.isoformat(), "metrics": list(youtube.DAILY_METRICS),
                          "days": days}
            n = 28 if (through - start).days >= 27 else 7 if (through - start).days >= 6 else 0
            if n and q.get("rrp") is not None:
                ret[vid] = {"from": start.isoformat(), "through": (start + dt.timedelta(days=n - 1)).isoformat(), "days": n,
                            "points": [[round(0.01 * i, 2), round(1.1 - 0.008 * i, 4), q["rrp"]] for i in range(1, 101)]}
            elif n:
                ret[vid] = {"from": start.isoformat(), "through": through.isoformat(), "days": n, "points": []}
        an.write_json(an.ch_dir(key) / an.DAILY, {"version": 1, "videos": daily})
        an.write_json(an.ch_dir(key) / an.RETENTION, {"version": 1, "videos": ret})

    def doc(self, name="タイトルの決まり.md"):
        return (self.pack / name).read_text(encoding="utf-8")

    def log(self):
        return git(self.pack, "log", "--format=%s%n%b")


@pytest.fixture()
def w(tmp_path, monkeypatch):
    return W(tmp_path, monkeypatch)


def history(w, n_trivia=12, n_server=2, n_other=10, base=1000):
    """T0 より前の手元の小ネタ付き・鯖紹介と、別系統の動画（7 日後がそろう）。"""
    for i in range(n_trivia):
        w.video(f"tri{i:08d}", f"小ネタ3選その{i}！", T0 - dt.timedelta(days=60 - i * 3), base + (i % 5) * 50,
                name=f"old_tri_{i:02d}", kind="trivia")
    for i in range(n_server):
        w.video(f"srv{i:08d}", f"楽しいサーバー{i}", T0 - dt.timedelta(days=40 - i), 2000, name=f"old_srv_{i}", kind="server")
    for i in range(n_other):
        w.video(f"oth{i:08d}", f"マイクラ人狼サーバー 第{i}弾", T0 - dt.timedelta(days=50 - i), 300)


# --- 仕分け ---

def test_classify_by_record_filename_description_and_other(w):
    w.video("rec_trivia1", "なにかのタイトル", T0 - dt.timedelta(days=20), 100, name="repo_a", kind="trivia")
    w.video("rec_server1", "なにかのタイトル", T0 - dt.timedelta(days=20), 100, name="carrot_a", kind="server")
    w.video("fn_server01", "楽しいサーバー！", T0 - dt.timedelta(days=20), 100, file_name="tp_oya_jw1eq_01.mp4")
    w.video("fn_trivia01", "楽しいサーバー！", T0 - dt.timedelta(days=20), 100, file_name="tp_repo_09.mp4")
    w.video("desc_triv01", "マイクラ小ネタ3選", T0 - dt.timedelta(days=20), 100, desc="【定型】ここから")
    w.video("other_srv01", "人狼サーバー 第2弾", T0 - dt.timedelta(days=20), 100)
    w.video("unrelated01", "かっこいいスキン", T0 - dt.timedelta(days=20), 100)
    w.snaps(T0 - dt.timedelta(days=21), T0)
    c = an.classify(CH, T0)
    assert (c["rec_trivia1"]["origin"], c["rec_trivia1"]["kind"], c["rec_trivia1"]["confirmed"]) == ("local", "trivia", True)
    assert (c["rec_server1"]["origin"], c["rec_server1"]["kind"]) == ("local", "server")
    assert (c["fn_server01"]["kind"], c["fn_server01"]["by"]) == ("server", "元のファイル名")  # タイトルが釣りでも記録が勝つ
    assert c["fn_trivia01"]["kind"] == "trivia"
    assert (c["desc_triv01"]["origin"], c["desc_triv01"]["kind"], c["desc_triv01"]["confirmed"]) == ("local", "trivia", False)
    assert c["other_srv01"]["origin"] == "other" and c["other_srv01"]["exclude"].startswith("別系統")
    assert (c["unrelated01"]["origin"], c["unrelated01"]["exclude"]) == ("unrelated", "このチャンネルの動画ではない")
    assert json.loads((an.ch_dir(CH) / an.CLASS).read_text(encoding="utf-8"))["videos"]["rec_trivia1"]["kind"] == "trivia"


def test_format_kind_from_trivia_field_or_kind():
    assert an.format_kind(fmt_json("x", True)) == "trivia"
    assert an.format_kind(fmt_json("x", False)) == "server"  # carrot_01 のように trivia の欄が無ければ鯖紹介
    assert an.format_kind({**fmt_json("x", True), "kind": "server"}) == "server"


def test_local_video_without_kind_record_is_guessed_from_title_and_marked(w):
    w.video("nokind00001", "マイクラ小ネタ3選！", T0 - dt.timedelta(days=20), 100, name="hand_made_01")  # 記録に kind が無い
    w.video("nokind00002", "楽しいサーバー！", T0 - dt.timedelta(days=20), 100, name="hand_made_02")
    w.video("nokind00003", "なんの動画", T0 - dt.timedelta(days=20), 100, name="hand_made_03")
    w.snaps(T0 - dt.timedelta(days=21), T0)
    c = an.classify(CH, T0)
    assert (c["nokind00001"]["kind"], c["nokind00001"]["confirmed"], c["nokind00001"]["by"]) == ("trivia", False, "kind の記録が無い")
    assert c["nokind00002"]["kind"] == "server" and not c["nokind00002"]["exclude"]
    assert c["nokind00003"]["kind"] == "unknown" and c["nokind00003"]["exclude"] == "カテゴリが分からない"
    an.set_override(CH, ["nokind00003=server"])
    assert an.classify(CH, T0)["nokind00003"]["kind"] == "server"
    with pytest.raises(an.RyousanError):
        an.set_override(CH, ["nokind00003=funny"])


def test_other_origin_and_old_and_deleted_and_duplicates_are_excluded(w):
    w.video("before00001", "小ネタ3選", dt.datetime(2025, 3, 1, tzinfo=JST), 100, name="older_01", kind="trivia")
    w.video("dup00000001", "小ネタ3選 A", T0 - dt.timedelta(days=20), 500, name="same_01", kind="trivia")
    w.video("dup00000002", "小ネタ3選 A", T0 - dt.timedelta(days=20), 16, name="same_01", kind="trivia")
    w.video("gone0000001", "小ネタ3選 B", T0 - dt.timedelta(days=20), 300, name="gone_01", kind="trivia")
    w.snaps(T0 - dt.timedelta(days=21), T0)
    w.meta["gone0000001"]["gone_since"] = an.iso(T0)
    an.write_json(an.ch_dir(CH) / an.META, {"version": 1, "videos": w.meta})
    c = an.classify(CH, T0)
    assert c["before00001"]["exclude"].startswith("2025-03-31 より前")
    assert c["dup00000002"]["exclude"].startswith("重複投稿") and c["dup00000001"]["exclude"] is None
    assert c["gone0000001"]["exclude"] == "削除か非公開になった"
    rows = an.video_rows(CH, T0, c)
    assert [r["id"] for r in rows] == ["dup00000001"]


# --- 7 日後の再生数 ---

def obs(*pairs):
    return [(T0 + dt.timedelta(days=d), v) for d, v in pairs]


def test_views_at_interpolates_between_records():
    v, how = an.views_at(obs((6, 600), (8, 800)), T0, 7)
    assert (v, how) == (700, "前後の記録から直線で補った")
    assert an.views_at(obs((7, 650)), T0, 7) == (650, "記録")


def test_views_at_missing_days_fills_up_to_max_gap_only():
    assert an.views_at(obs((5, 500), (8, 800)), T0, 7, max_gap_days=3)[0] == 700  # 2 日抜けても補う
    v, why = an.views_at(obs((2, 200), (12, 1200)), T0, 7, max_gap_days=3)
    assert v is None and "抜けていて補えない" in why


def test_views_at_not_yet_and_before_recording():
    assert an.views_at(obs((1, 100), (3, 300)), T0, 7) == (None, "まだ 7 日たっていない")
    v, why = an.views_at(obs((20, 2000)), T0, 7)
    assert v is None and why == "記録を始める前に 7 日を過ぎた"


def test_views_at_prefers_analytics_daily_and_needs_full_days():
    pt = (T0.astimezone(dt.timezone.utc) - dt.timedelta(hours=8)).date()
    days = {(pt + dt.timedelta(days=k)).isoformat(): {"views": 100} for k in range(7) if k != 3}  # 3 日目は 0 回（行が無い）
    assert an.views_at([], T0, 7, daily={"days": days, "through": (pt + dt.timedelta(days=6)).isoformat()}) == (600, "Analytics API")
    assert an.views_at([], T0, 7, daily={"days": days, "through": (pt + dt.timedelta(days=5)).isoformat()})[0] is None


# --- 集計 ---

def test_report_separates_categories_and_holds_small_ones(w):
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    rep = an.build_report(CH, T0)
    tri, srv = rep["categories"]["trivia"], rep["categories"]["server"]
    assert tri["status"] == "比べられる" and tri["n_day"] == 12
    assert srv["status"] == "判定保留" and srv["n_day"] == 2  # 鯖紹介は鯖紹介どうしだけで数え、足りなければ保留
    assert {r["kind"] for r in tri["rows"]} == {"trivia"} and {r["kind"] for r in srv["rows"]} == {"server"}
    assert rep["counts"]["other"] == 10 and not any(r["id"].startswith("oth") for c in rep["categories"].values() for r in c["rows"])
    # 鯖紹介の比は鯖紹介の中で付く（小ネタ付きの再生と比べない）
    assert all(r["ratio"] == 1.0 for r in srv["rows"])
    md = an.report_md(rep)
    assert "## 小ネタ付き: 比べられる" in md and "## 鯖紹介単体: 判定保留" in md


def test_channel_with_few_public_videos_has_no_trend(tmp_path, monkeypatch):
    w = W(tmp_path, monkeypatch)
    for i in range(4):
        w.video(f"two{i:08d}", f"小ネタ3選{i}", T0 - dt.timedelta(days=10 + i), 10, name=f"two_{i}", kind="trivia")
    w.snaps(T0 - dt.timedelta(days=15), T0)
    rep = an.build_report(CH, T0)
    assert rep["categories"]["trivia"]["status"] == "傾向なし（本数不足）"
    assert rep["categories"]["server"]["status"] == "傾向なし（本数不足）"


# --- 記録（snapshot） ---

class FakeHttp:
    def __init__(self):
        self.routes = []
        self.reqs = []

    def add(self, method, prefix, resp):
        self.routes.append((method, prefix, resp))
        return self

    def request(self, method, url, headers=None, body=None):
        self.reqs.append((method, url))
        for m, prefix, resp in self.routes:
            if m == method and url.startswith(prefix):
                return resp(url, headers, body) if callable(resp) else resp
        raise AssertionError(f"思わないリクエスト: {method} {url}")


def js(status, d):
    return youtube.Response(status, {}, json.dumps(d).encode())


def fake_fetch(entries):
    def f(url):
        assert url.endswith("/shorts")
        return entries, None
    return f


def failing_fetch(url):
    raise titles.FetchFailed("YouTube につながりません")


def set_token(tmp_path, monkeypatch, scope=" ".join(youtube.SCOPES)):
    monkeypatch.setenv(youtube.DATA_ENV, str(tmp_path / "data"))
    youtube._write_private(youtube.client_path(), {"client_id": "c", "client_secret": "SECRET-x", "auth_uri": youtube.AUTH_URI,
                                                   "token_uri": youtube.TOKEN_URI})
    youtube.save_token({"channel_id": CH, "refresh_token": "REFRESH-x", "access_token": "ACCESS-x",
                        "expires_at": T0.timestamp() + 3600 * 24 * 400, "scope": scope, "channel_title": "テスト"})


def data_api(h, items):
    h.add("GET", f"{youtube.API}/channels", js(200, {"items": [{"id": CH, "snippet": {"title": "テスト"},
                                                                 "contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]}))
    h.add("GET", f"{youtube.API}/playlistItems", js(200, {"items": [{"contentDetails": {"videoId": x["id"]}} for x in items]}))
    h.add("GET", f"{youtube.API}/videos", js(200, {"items": items}))
    return h


def item(vid, title, views, published, file_name=None, privacy="public"):
    return {"id": vid, "snippet": {"title": title, "publishedAt": an.iso(published).replace("+09:00", "+09:00"),
                                   "description": "【定型】説明"},
            "contentDetails": {"duration": "PT45S"}, "statistics": {"viewCount": str(views)},
            "status": {"privacyStatus": privacy}, **({"fileDetails": {"fileName": file_name}} if file_name else {})}


def test_first_snapshot_creates_records_with_ytdlp_only(w, capsys):
    titles_entries = [{"id": "aaaaaaaaaaa", "title": "小ネタ3選", "view_count": 1900}, {"id": "bbbbbbbbbbb", "title": "x"}]
    assert not (an.root()).exists()
    assert an.snapshot([CH], T0, fetch=fake_fetch(titles_entries)) == 0
    line = an.read_jsonl(an.ch_dir(CH) / an.SNAP)
    assert line[0]["views"] == {"aaaaaaaaaaa": 1900} and line[0]["source"] == "yt-dlp"
    out = capsys.readouterr().out
    assert "認証が無いので" in out


def test_snapshot_fails_cleanly_when_ytdlp_fails_and_no_auth(w, capsys):
    assert an.snapshot([CH], T0, fetch=failing_fetch) == 1
    assert not (an.ch_dir(CH) / an.SNAP).exists()  # 何も足さない
    assert "記録できませんでした" in capsys.readouterr().out


def test_snapshot_uses_data_api_and_falls_back_when_analytics_disabled(w, tmp_path, monkeypatch):
    set_token(tmp_path, monkeypatch, scope=" ".join(youtube.SCOPES + youtube.OPTIONAL_SCOPES))
    w.video("loc00000001", "小ネタ3選", T0 - dt.timedelta(days=10), 100, name="repo_x", kind="trivia")
    h = data_api(FakeHttp(), [item("loc00000001", "小ネタ3選", 1234, T0 - dt.timedelta(days=10), "tp_repo_x.mp4"),
                              item("sched000001", "予約", 0, T0, privacy="private")])
    h.add("GET", youtube.ANALYTICS_API, js(403, {"error": {"code": 403, "errors": [{"reason": "accessNotConfigured"}]}}))
    r = an.snapshot_channel(CH, T0, http=h, fetch=failing_fetch)
    assert r["source"] == "data-api" and r["count"] == 1
    assert an.read_jsonl(an.ch_dir(CH) / an.SNAP)[-1]["views"] == {"loc00000001": 1234}  # 非公開の予約は数えない
    st = an.read_json(an.root() / an.STATE, {})
    assert st["analytics_api"][CH]["status"] == "disabled"
    assert any("Analytics API は使えませんでした" in n for n in r["notes"])
    meta = an.read_json(an.ch_dir(CH) / an.META, {})["videos"]
    assert meta["loc00000001"]["file_name"] == "tp_repo_x.mp4" and meta["loc00000001"]["duration"] == 45
    assert "SECRET-x" not in json.dumps(r, ensure_ascii=False) and "REFRESH-x" not in json.dumps(st)


def test_snapshot_without_analytics_scope_does_not_call_it(w, tmp_path, monkeypatch):
    set_token(tmp_path, monkeypatch)  # 0.8.0 までの認証（Analytics の許可が無い）
    w.video("loc00000001", "小ネタ3選", T0 - dt.timedelta(days=10), 100, name="repo_x", kind="trivia")
    h = data_api(FakeHttp(), [item("loc00000001", "小ネタ3選", 1234, T0 - dt.timedelta(days=10))])
    an.snapshot_channel(CH, T0, http=h, fetch=failing_fetch)
    assert not [u for _, u in h.reqs if u.startswith(youtube.ANALYTICS_API)]
    assert an.read_json(an.root() / an.STATE, {})["analytics_api"][CH]["status"] == "no_scope"


def test_snapshot_fills_daily_from_analytics_when_available(w, tmp_path, monkeypatch):
    set_token(tmp_path, monkeypatch, scope=" ".join(youtube.SCOPES + youtube.OPTIONAL_SCOPES))
    pub = T0 - dt.timedelta(days=40)
    w.video("loc00000001", "小ネタ3選", pub, 100, name="repo_x", kind="trivia")
    pt = (pub.astimezone(dt.timezone.utc) - dt.timedelta(hours=8)).date()
    rows = [[(pt + dt.timedelta(days=k)).isoformat(), 100, 90, 70.5] for k in range(29)]
    h = data_api(FakeHttp(), [item("loc00000001", "小ネタ3選", 5000, pub)])
    h.add("GET", youtube.ANALYTICS_API, js(200, {"columnHeaders": [{"name": n} for n in
                                                                   ("day", "views", "engagedViews", "averageViewPercentage")],
                                                 "rows": rows}))
    an.snapshot_channel(CH, T0, http=h, fetch=failing_fetch)
    rows_ = an.video_rows(CH, T0)
    assert (rows_[0]["day"], rows_[0]["day_how"], rows_[0]["day28"]) == (700, "Analytics API", 2800)


def test_snapshot_with_expired_token_keeps_ytdlp(w, tmp_path, monkeypatch, capsys):
    set_token(tmp_path, monkeypatch)
    tok = youtube.load_token(CH)
    tok["expires_at"] = 0
    youtube.save_token(tok)
    h = FakeHttp().add("POST", youtube.TOKEN_URI, js(400, {"error": "invalid_grant"}))
    assert an.snapshot([CH], T0, http=h, fetch=fake_fetch([{"id": "aaaaaaaaaaa", "title": "t", "view_count": 5}])) == 0
    assert an.read_jsonl(an.ch_dir(CH) / an.SNAP)[-1]["views"] == {"aaaaaaaaaaa": 5}
    out = capsys.readouterr().out
    assert "認証が切れているので、yt-dlp だけで記録しました" in out and "REFRESH-x" not in out


def test_deleted_video_is_marked_gone(w):
    an.snapshot_channel(CH, T0, fetch=fake_fetch([{"id": "aaaaaaaaaaa", "title": "t", "view_count": 5},
                                                  {"id": "bbbbbbbbbbb", "title": "u", "view_count": 7}]))
    an.snapshot_channel(CH, T0 + dt.timedelta(days=1), fetch=fake_fetch([{"id": "aaaaaaaaaaa", "title": "t", "view_count": 9}]))
    meta = an.read_json(an.ch_dir(CH) / an.META, {})["videos"]
    assert meta["bbbbbbbbbbb"]["gone_since"] and "gone_since" not in meta["aaaaaaaaaaa"]


def test_channels_include_pack_tokens_and_posting_log(w, tmp_path, monkeypatch):
    set_token(tmp_path, monkeypatch)
    upload.append_log({"at": an.iso(T0), "video_id": "x" * 11, "file": "a.mp4", "channel_id": CH2})
    assert an.channels() == [CH, CH2]


# --- 決まりの文書の節（方針は書き換えない） ---

def test_policy_section_cannot_be_rewritten(w):
    text = w.doc()
    with pytest.raises(tuning.Refused, match="方針の節"):
        tuning.replace_section(text, "方針", ["- x"])
    tampered = text.replace("釣りタイトルでよい", "釣りタイトルは避ける")
    with pytest.raises(tuning.Refused, match="節の外"):
        tuning.guard(text, tampered)
    ok = tuning.replace_section(text, "trend", ["- [C001｜UC｜小ネタ付き｜タイトルの決まり] x（y）"])
    assert tuning.protected(ok) == tuning.protected(text) and "釣りタイトルでよい" in ok


def test_init_text_only_appends_and_is_idempotent():
    once = tuning.init_text(POLICY)
    assert once.startswith(POLICY.rstrip("\n")) and tuning.init_text(once) == once
    assert "<!-- ymm4-ryousan:trend -->" in once and "<!-- ymm4-ryousan:trial -->" in once


@pytest.mark.parametrize("text", ["釣りの型を避ける", "初心者向けの題材にする", "伸びたタイトルをそのまま使う", "同じ題材をもう一度出す",
                                  "反応を「○○かよ！」に統一する", "サーバー名を先頭に出す", "鯖紹介を小ネタ付きに寄せる",
                                  "ハッシュタグを使わない", "題材に触れる。字数も短く。", "a\nb"])
def test_changes_against_policy_are_refused(text):
    # AviUtl2 版の既定のブランドは空（決定 P24）なので、YMM4 版の既定と同じ方針をブランドに書いて確かめる
    assert tuning.text_problems(text, an.DEFAULTS, YOMOGI_LIKE)


def test_change_in_allowed_form_passes_text_check():
    assert tuning.text_problems("題材に軽く触れる案を推奨にする", an.DEFAULTS, YOMOGI_LIKE) == []
    assert tuning.text_problems("題材に軽く触れる案を推奨にする", an.DEFAULTS, brand.LEGACY) == []


YOMOGI_LIKE = brand.build({"version": 1, "name": "テスト", "policy": [
    {"pattern": "釣り.{0,12}(避け|減ら|やめ|控え|抑え|禁止|なくす|使わない|しない|少なく|弱め)", "reason": "釣りの型は制限しない"},
    {"pattern": "(初心者|初歩|定番|入門|ビギナー|基本的|よく知られ|有名な)", "reason": "小ネタは初心者向け・定番を避ける"},
    {"pattern": "(かよ[！!]?|実質).{0,12}(統一|揃え|そろえ|ばかり|全部|毎回|固定|だけ)", "reason": "反応の型を散らす"},
    {"pattern": "(サーバー名|サーバーの名前|鯖の名前|鯖名).{0,8}(出|入れ|書|載せ)", "reason": "タイトルにサーバー名を出さない"},
    {"pattern": "(小ネタ付き|鯖紹介|サーバー紹介|小ネタ無し).{0,10}(寄せ|に変え|と比べ|より|にする|を増や)", "reason": "カテゴリをまたいで比べない"}]},
    "テスト")


# --- 試す・判定・戻す・採用（端から端まで） ---

def change(text, kind="trivia", target="title"):
    return {"version": 1, "channel": CH, "kind": kind, "target": target, "text": text, "hypothesis": "7 日後が上がる",
            "basis": {"note": "上位に多い"}}


def make_videos(w, start_day, n, treated_final, control_final, prefix, treated=None, control=None):
    """T0+start_day から 1 日 1 本、assign で 1 本おきに当てながら作る。treated・control で指標を別に決められる。"""
    got = []
    for i in range(n):
        name = f"{prefix}_{i:02d}"
        rec = tuning.assign(name, "trivia", CH, T0 + dt.timedelta(days=start_day + i, hours=-1))
        final = treated_final if rec["applied"] else control_final
        w.video(f"{prefix[:3]}{i:08d}", f"小ネタ3選 {prefix} {i}", T0 + dt.timedelta(days=start_day + i), final, name=name,
                **((treated if rec["applied"] else control) or {}))
        got.append(bool(rec["applied"]))
    return got


def test_refuses_change_when_category_is_held(w):
    history(w, n_trivia=5, n_other=15)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    with pytest.raises(tuning.Refused, match="判定保留"):
        tuning.start_change(change("題材に軽く触れる案を推奨にする"), T0)
    with pytest.raises(tuning.Refused, match="判定保留"):
        tuning.start_change(change("入りの一言を短くしてみる", kind="server"), T0)
    assert "C001" not in w.log()


def test_one_trial_per_channel_and_category(w):
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    ev = tuning.start_change(change("題材に軽く触れる案を推奨にする"), T0)
    assert ev["id"] == "C001"
    with pytest.raises(tuning.Refused, match="試行中の変更 C001"):
        tuning.start_change(change("数字の入った案を推奨にする", target="trivia"), T0)
    assert "- [C001｜" in w.doc() and "C002" not in w.log()


def test_assign_alternates_and_is_idempotent(w):
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    tuning.start_change(change("題材に軽く触れる案を推奨にする"), T0)
    got = [bool(tuning.assign(f"v_{i}", "trivia", CH, T0 + dt.timedelta(hours=i))["applied"]) for i in range(5)]
    assert got == [True, False, True, False, True]
    again = tuning.assign("v_1", "trivia", CH, T0 + dt.timedelta(days=3))
    assert again["again"] and again["applied"] == []
    assert tuning.assign("srv_1", "server", CH, T0)["active"] == []  # 別のカテゴリには当てない


def test_assign_uses_upload_setting_channel_before_format_pack(w, capsys):
    other = "UCotherotherotherother00"
    upload.set_settings([f"channel={other}"])
    tuning.assign_cli("set_01", "f_trivia", None, None)
    assert f"投稿先: {other}" in capsys.readouterr().out
    tuning.assign_cli("arg_01", "f_trivia", None, CH)
    assert f"投稿先: {CH}" in capsys.readouterr().out
    upload.set_settings(["channel="])
    tuning.assign_cli("pack_01", "f_trivia", None, None)
    assert f"投稿先: {CH}" in capsys.readouterr().out


def test_end_to_end_worse_is_reverted_then_better_is_adopted(w, capsys):
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    assert tuning.auto(snapshot_first=False, force=True, now=T0) == 0
    out = capsys.readouterr().out
    assert f"変更を作れる: channel={CH} kind=trivia" in out and "kind=server" not in out.split("変更を作れる")[-1]
    real_policy = tuning.protected(w.doc())

    # C001: 当てた動画が伸びない → 悪化 → revert
    assert tuning.start_change(change("題材に軽く触れる案を推奨にする"), T0)["id"] == "C001"
    applied = make_videos(w, 1, 16, 400, 1000, "c1")
    assert applied == [True, False] * 8
    w.snaps(T0 + dt.timedelta(days=1), T0 + dt.timedelta(days=30))
    mid = tuning.evaluate(T0 + dt.timedelta(days=5))
    assert "保留" in mid[0] and "本数・日数がまだ足りない" in mid[0]
    news = tuning.evaluate(T0 + dt.timedelta(days=30))
    assert "C001" in news[0] and "を戻しました: 悪化" in news[0]
    assert "[C001｜" not in w.doc()
    log = w.log()
    assert "C001 を戻す（悪化）" in log and "This reverts commit" in log and "C001 を試す" in log

    # C002: 当てた動画が伸びる → 改善 → 傾向の節に採用
    assert tuning.start_change(change("数字を先頭に置く案を推奨にする"), T0 + dt.timedelta(days=30))["id"] == "C002"
    make_videos(w, 31, 16, 1500, 1000, "c2")
    w.snaps(T0 + dt.timedelta(days=31), T0 + dt.timedelta(days=60))
    news = tuning.evaluate(T0 + dt.timedelta(days=60))
    assert "C002" in news[0] and "を採用しました: 改善" in news[0]
    doc = w.doc()
    trend = tuning.section_lines(doc, "trend")
    assert len(trend) == 1 and trend[0].startswith(f"- [C002｜{CH}｜小ネタ付き｜タイトルの決まり] 数字を先頭に置く案を推奨にする（採用")
    assert tuning.section_lines(doc, "trial") == []
    assert tuning.protected(doc) == real_policy  # 方針の節は 1 文字も変わらない

    evs = [(e["id"], e["event"]) for e in tuning.events(config.pack_named("tpack"))]
    assert evs == [("C001", "started"), ("C001", "evaluated"), ("C001", "reverted"), ("C002", "started"), ("C002", "adopted")]
    subjects = git(w.pack, "log", "--format=%s").splitlines()
    assert [s.split(":")[0] for s in subjects[:5]] == ["C002 を採用する", "C002 を試す", "C001 を戻す（悪化）", "C001 の判定",
                                                       "C001 を試す"]
    assert git(w.pack, "status", "--porcelain") == ""

    # 採用した行は、同じチャンネル・カテゴリの次の動画に従う行として出る
    capsys.readouterr()
    tuning.assign_cli("next_01", "f_trivia", None, None)
    out = capsys.readouterr().out
    assert "数字を先頭に置く案を推奨にする" in out and "試行中の変更: なし" in out


def test_reverted_change_is_not_retried_until_basis_doubles(w):
    history(w, n_trivia=20)  # 試した時の根拠 18 本 → 判定の後 36 本（2 倍を超えない）
    w.snaps(T0 - dt.timedelta(days=62), T0)
    tuning.start_change(change("題材に軽く触れる案を推奨にする"), T0)
    make_videos(w, 1, 16, 400, 1000, "c1")
    w.snaps(T0 + dt.timedelta(days=1), T0 + dt.timedelta(days=30))
    tuning.evaluate(T0 + dt.timedelta(days=30))
    with pytest.raises(tuning.Refused, match="戻した変更 C001"):
        tuning.start_change(change("題材に軽く触れる案を推奨にする！"), T0 + dt.timedelta(days=30))


def test_no_effect_after_max_days_is_reverted(w):
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    tuning.start_change(change("題材に軽く触れる案を推奨にする"), T0)
    make_videos(w, 1, 4, 1000, 1000, "c1")  # 本数が足りないまま 6 週間
    w.snaps(T0 + dt.timedelta(days=1), T0 + dt.timedelta(days=45))
    news = tuning.evaluate(T0 + dt.timedelta(days=45))
    assert "を戻しました: 効果なし" in news[0]
    assert tuning.changes(config.pack_named("tpack"))["C001"]["status"] == "効果なし（戻した）"


def test_season_break_blocks_start(tmp_path, monkeypatch):
    w = W(tmp_path, monkeypatch, {"season_breaks": [(T0 + dt.timedelta(days=5)).date().isoformat()]})
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    with pytest.raises(tuning.Refused, match="休みの切れ目"):
        tuning.start_change(change("題材に軽く触れる案を推奨にする"), T0)


def test_apply_file_reports_refusal_with_rc3(w, tmp_path):
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    p = tmp_path / "案.json"
    p.write_text(json.dumps({**change("釣りの型を減らす"), "section": "trial"}, ensure_ascii=False), encoding="utf-8")
    assert tuning.apply_file(p, T0) == 3
    p.write_text(json.dumps({**change("題材に軽く触れる案を推奨にする"), "section": "方針"}, ensure_ascii=False), encoding="utf-8")
    assert tuning.apply_file(p, T0) == 3
    assert "C001" not in w.log()


def test_upload_record_carries_kind_and_trials(w):
    tuning.ensure_record(config.out_dir() / "repo_x", "repo_x", "trivia")
    rec = upload.video_record(w.ws / "out" / "repo_x.mp4")
    assert rec == {"name": "repo_x", "kind": "trivia", "trials": {"active": [], "applied": []}, "format": None}


def test_titles_same_kind_filter(w):
    w.video("tri00000001", "なにか", T0 - dt.timedelta(days=20), 10, name="repo_y", kind="trivia")
    w.video("srv00000001", "なにか", T0 - dt.timedelta(days=20), 10, name="oya_y", kind="server")
    w.snaps(T0 - dt.timedelta(days=21), T0)
    an.classify(CH, T0)
    entries = [{"id": "tri00000001", "title": "なにか"}, {"id": "srv00000001", "title": "なにか"},
               {"id": "unknown0001", "title": "知らない小ネタ3選"}]
    keep, note = titles.same_kind(entries, CH, "trivia")
    assert [e["id"] for e in keep] == ["tri00000001", "unknown0001"] and "小ネタ付きだけ 2 / 3 本" in note
    keep, _ = titles.same_kind(entries, CH, "server")
    assert [e["id"] for e in keep] == ["srv00000001"]


# --- 毎日の記録のタスク（scripts/analytics_task.py）と点検 ---

def _task():
    import importlib.util
    from conftest import REPO
    spec = importlib.util.spec_from_file_location("analytics_task", REPO.parent / "scripts" / "analytics_task.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_task_refuses_bad_inputs(tmp_path):
    t = _task()
    from conftest import REPO
    with pytest.raises(t.Fail, match="渡されていません"):
        t.resolve_data("${CLAUDE_PLUGIN_DATA}")
    with pytest.raises(t.Fail, match="プラグインのフォルダの中"):
        t.resolve_data(str(REPO.parent / "x"))
    with pytest.raises(t.Fail, match="venv の pythonw.exe"):
        t.register(tmp_path, tmp_path, tmp_path, "07:30")
    with pytest.raises(t.Fail, match="HH:MM"):
        t.register(tmp_path, tmp_path, tmp_path, "25:00")
    with pytest.raises(t.Fail, match="タスクの設定がありません"):
        t.run(tmp_path)
    assert t.TASK_NAME.startswith("aviutl-ryousan")


def test_task_finds_installed_version_or_recorded(tmp_path):
    t = _task()
    from conftest import REPO
    fake = tmp_path / "fake_claude.py"
    fake.write_text("import json,sys\nprint(json.dumps([{'id': 'aviutl-ryousan@aviutl-ryousan', 'enabled': True, "
                    f"'installPath': {str(REPO.parent)!r}}}]))\n", encoding="utf-8")
    assert t.plugin_root_for({}, [sys_exe(), str(fake)]) == REPO.parent
    broken = tmp_path / "broken.py"
    broken.write_text("print('not json')\n", encoding="utf-8")
    assert t.plugin_root_for({"plugin_root": str(REPO.parent)}, [sys_exe(), str(broken)]) == REPO.parent
    with pytest.raises(t.Fail, match="setup して"):
        t.plugin_root_for({"plugin_root": str(tmp_path)}, [sys_exe(), str(broken)])


def sys_exe():
    import sys
    return sys.executable


def test_task_log_keeps_tail(tmp_path):
    t = _task()
    log = tmp_path / "a" / "snapshot.log"
    for i in range(5):
        t.append_log(log, f"== {i} rc=0\n" + "\n".join(f"l{k}" for k in range(1000)))
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == t.LOG_KEEP_LINES and t._last_entry(log) == "4 rc=0"


def test_doctor_reports_task_and_analytics_scope(w, tmp_path, monkeypatch):
    from src import doctor
    set_token(tmp_path, monkeypatch)
    rows = {r["id"]: r for r in doctor.check_analytics(T0)}
    assert rows["analytics.task"]["status"] == "warn" and "登録されていない" in rows["analytics.task"]["detail"]
    assert rows["analytics.api"]["status"] == "warn" and "許可が無い" in rows["analytics.api"]["detail"]
    (tmp_path / "data" / "analytics_task.json").write_text(json.dumps({"time": "07:30"}), encoding="utf-8")
    an.write_json(an.root() / an.STATE, {"last_snapshot": {CH: an.iso(T0 - dt.timedelta(hours=3))}})
    set_token(tmp_path, monkeypatch, scope=" ".join(youtube.SCOPES + youtube.OPTIONAL_SCOPES))
    rows = {r["id"]: r for r in doctor.check_analytics(T0)}
    assert rows["analytics.task"]["status"] == "ok" and rows["analytics.api"]["status"] == "ok"
    rows = {r["id"]: r for r in doctor.check_analytics(T0 + dt.timedelta(days=3))}
    assert rows["analytics.task"]["status"] == "warn" and "増えていない" in rows["analytics.task"]["fix"]


def test_task_copy_in_data_folder_accepts_its_own_folder(tmp_path):
    """タスクが呼ぶのはデータの置き場所へ写した脚本。そこから見た「プラグインのフォルダ」で断らない。"""
    import importlib.util
    import shutil
    from conftest import REPO
    data = tmp_path / "plugins" / "data" / "aviutl-ryousan-x"
    data.mkdir(parents=True)
    shutil.copyfile(REPO.parent / "scripts" / "analytics_task.py", data / "analytics_task.py")
    spec = importlib.util.spec_from_file_location("analytics_task_copy", data / "analytics_task.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert m.resolve_data(str(data)) == data.resolve()
    assert m.main(["run", "--data", str(data)]) == 1  # 設定が無い
    assert "タスクの設定がありません" in (data / m.LOG).read_text(encoding="utf-8")


def test_skills_run_analysis_first_and_use_same_category():
    """title・ryousan は冒頭で分析・自動の自己修正・知らせを行い、同じカテゴリの参考だけを見せ、試行の割り当てに従う（YMM4 版 P95・P96・P98）。"""
    from conftest import REPO
    skills = REPO.parent / "skills"
    title = (skills / "title" / "SKILL.md").read_text(encoding="utf-8")
    ryousan = (skills / "ryousan" / "SKILL.md").read_text(encoding="utf-8")
    setup = (skills / "setup" / "SKILL.md").read_text(encoding="utf-8")
    assert title.index("-m src.analytics auto") < title.index("-m src.titles fetch")
    for s in ("-m src.analytics apply", "承認は求めない", "知らせる", "fetch --kind <kind>", "同じカテゴリのタイトルだけ",
              "-m src.analytics assign", "使わない行", "方針が勝つ", "カテゴリをまたいだ結論"):
        assert s in title, s
    assert ryousan.index("skills/title/SKILL.md` の 0") < ryousan.index("## 1. フォーマットを選ぶ")
    for s in ("承認を求めずに", "-m src.analytics assign <名前> --format", "--kind", "使わない行"):
        assert s in ryousan, s
    assert "--kind <カテゴリ>" in ryousan  # AviUtl2 版に retime は無い。登録していない親は ryousan で --kind
    for s in ("analytics_task.py\" register", "analytics_task.py\" run", "YouTube Analytics API"):
        assert s in setup, s


def test_pack_without_git_identity_commits_with_auto_name(w, tmp_path, monkeypatch):
    """bundle から受け取ったパックには user.name／email が無いことがある。それでも 1 件 1 コミットで残す。"""
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    git(w.pack, "config", "--unset", "user.name")
    git(w.pack, "config", "--unset", "user.email")
    empty = tmp_path / "empty.gitconfig"
    empty.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    tuning.start_change(change("題材に軽く触れる案を推奨にする"), T0)
    assert git(w.pack, "log", "-1", "--format=%an").strip() == "aviutl-ryousan（自動）"


def test_failed_commit_leaves_doc_and_history_as_before(w, monkeypatch):
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    before = (w.doc(), (w.pack / "analytics" / "変更履歴.jsonl").read_text(encoding="utf-8"))

    def boom(*a, **k):
        raise an.RyousanError("git commit が失敗しました（テスト）")
    monkeypatch.setattr(tuning, "commit", boom)
    with pytest.raises(an.RyousanError):
        tuning.start_change(change("題材に軽く触れる案を推奨にする"), T0)
    assert (w.doc(), (w.pack / "analytics" / "変更履歴.jsonl").read_text(encoding="utf-8")) == before
    assert git(w.pack, "status", "--porcelain") == ""


@pytest.mark.parametrize("treated,expect", [(400, "を戻しました: 悪化"), (1500, "保留")])
def test_season_break_holds_adoption_but_not_revert(tmp_path, monkeypatch, treated, expect):
    w = W(tmp_path, monkeypatch, {"season_breaks": [(T0 + dt.timedelta(days=20)).date().isoformat()]})
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    tuning.start_change(change("題材に軽く触れる案を推奨にする"), T0)
    make_videos(w, 1, 16, treated, 1000, "c1")
    w.snaps(T0 + dt.timedelta(days=1), T0 + dt.timedelta(days=30))
    news = tuning.evaluate(T0 + dt.timedelta(days=30))
    assert expect in news[0]
    if treated > 1000:
        assert "休みの切れ目" in news[0] and "採用は保留" in news[0]


def test_crlf_doc_keeps_line_endings_and_revert_is_one_line(w):
    doc = w.pack / "タイトルの決まり.md"
    doc.write_bytes(doc.read_bytes().replace(b"\n", b"\r\n"))
    git(w.pack, "-c", "core.autocrlf=false", "commit", "-q", "-am", "CRLF にする")
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    tuning.start_change(change("題材に軽く触れる案を推奨にする"), T0)
    assert doc.read_bytes().count(b"\r\n") == doc.read_bytes().count(b"\n")
    make_videos(w, 1, 16, 400, 1000, "c1")
    w.snaps(T0 + dt.timedelta(days=1), T0 + dt.timedelta(days=30))
    assert "を戻しました: 悪化" in tuning.evaluate(T0 + dt.timedelta(days=30))[0]
    raw = doc.read_bytes()
    assert raw.count(b"\r\n") == raw.count(b"\n") and b"[C001" not in raw
    stat = git(w.pack, "show", "--numstat", "--format=", "HEAD", "--", "タイトルの決まり.md").split()
    assert stat[:2] == ["0", "1"]  # 試した 1 行を外しただけ（全行の差分にしない）


def test_analytics_state_is_no_scope_even_when_nothing_to_fill(w, tmp_path, monkeypatch):
    set_token(tmp_path, monkeypatch)
    h = data_api(FakeHttp(), [item("other000001", "人狼サーバー", 10, T0 - dt.timedelta(days=3))])  # 手元の動画が無い
    an.snapshot_channel(CH, T0, http=h, fetch=failing_fetch)
    assert an.read_json(an.root() / an.STATE, {})["analytics_api"][CH]["status"] == "no_scope"


# --- エンゲージメントと視聴維持率（記録だけ。判定には使わない） ---

def analytics_route(calls, fail=None):
    """YouTube Analytics の偽物。日ごとは 1 日 100 回、維持率は 100 点の曲線を返す。fail(q) が応答を返せばそれを使う。"""
    import urllib.parse as up

    def resp(url, headers, body):
        q = {k: v[0] for k, v in up.parse_qs(up.urlparse(url).query).items()}
        calls.append(q)
        if fail and (r := fail(q)) is not None:
            return r
        vid = q["filters"].split("==")[1]
        if q["dimensions"] == "day":
            s, e = dt.date.fromisoformat(q["startDate"]), dt.date.fromisoformat(q["endDate"])
            rows = [[(s + dt.timedelta(days=k)).isoformat(), 100, 60, 80.0, 5, 1, 2, 1] for k in range((e - s).days + 1)]
            return js(200, {"columnHeaders": [{"name": n} for n in ("day", *youtube.DAILY_METRICS)], "rows": rows})
        rows = [[round(0.01 * i, 2), round(1.2 - 0.01 * i - (0.2 if i > 40 else 0), 4), 0.6] for i in range(1, 101)]
        return js(200, {"columnHeaders": [{"name": n} for n in ("elapsedVideoTimeRatio", *youtube.RETENTION_METRICS)],
                        "rows": rows if not vid.startswith("few") else []})
    return resp


def engage_setup(w, tmp_path, monkeypatch, n=3, age_days=40, prefix="loc"):
    set_token(tmp_path, monkeypatch, scope=" ".join(youtube.SCOPES + youtube.OPTIONAL_SCOPES))
    items = []
    for i in range(n):
        vid = f"{prefix}{i:08d}"
        pub = T0 - dt.timedelta(days=age_days - i)
        w.video(vid, f"小ネタ3選 {i}", pub, 1000, name=f"repo_{prefix}_{i}", kind="trivia")
        items.append(item(vid, f"小ネタ3選 {i}", 1000, pub))
    return items


def test_analytics_queries_new_metrics_and_retention_curve(w, tmp_path, monkeypatch):
    items = engage_setup(w, tmp_path, monkeypatch, n=1)
    items[0]["statistics"].update(likeCount="3", commentCount="0")
    calls = []
    h = data_api(FakeHttp(), items).add("GET", youtube.ANALYTICS_API, analytics_route(calls))
    r = an.snapshot_channel(CH, T0, http=h, fetch=failing_fetch)
    daily_q = [q for q in calls if q["dimensions"] == "day"]
    ret_q = [q for q in calls if q["dimensions"] == "elapsedVideoTimeRatio"]
    assert daily_q[0]["metrics"].split(",") == list(youtube.DAILY_METRICS)
    for m in ("likes", "comments", "shares", "subscribersGained"):
        assert m in daily_q[0]["metrics"]
    assert ret_q[0]["metrics"] == "audienceWatchRatio,relativeRetentionPerformance" and ret_q[0]["filters"] == "video==loc00000000"
    pt = an.pt_day(T0 - dt.timedelta(days=40))
    assert daily_q[0]["startDate"] == pt.isoformat() and ret_q[0]["startDate"] == pt.isoformat()
    assert ret_q[0]["endDate"] == (pt + dt.timedelta(days=27)).isoformat()  # 28 日を過ぎた動画は 28 日分の曲線
    rec = an.read_json(an.ch_dir(CH) / an.DAILY, {})["videos"]["loc00000000"]
    assert rec["from"] == pt.isoformat() and rec["metrics"] == list(youtube.DAILY_METRICS)
    assert rec["days"][pt.isoformat()] == {"views": 100, "engagedViews": 60, "averageViewPercentage": 80.0, "likes": 5,
                                            "comments": 1, "shares": 2, "subscribersGained": 1}
    curve = an.read_json(an.ch_dir(CH) / an.RETENTION, {})["videos"]["loc00000000"]
    assert len(curve["points"]) == 100 and curve["days"] == 28
    assert any("1 本の日ごとの値と 1 本の視聴維持率" in n for n in r["notes"])
    meta = an.read_json(an.ch_dir(CH) / an.META, {})["videos"]["loc00000000"]
    assert (meta["likes"], meta["comments"]) == (3, 0)  # Data API の statistics も捨てない


def test_backfill_old_records_within_call_limit_and_continue_next_run(w, tmp_path, monkeypatch):
    items = engage_setup(w, tmp_path, monkeypatch, n=5)
    d = an.ch_dir(CH)
    old = {}
    for x in items:  # 前の版の記録: 3 指標だけ・始まりの日の記録が無い
        pt = an.pt_day(w.pub[x["id"]])
        old[x["id"]] = {"through": (pt + dt.timedelta(days=28)).isoformat(),
                        "days": {(pt + dt.timedelta(days=k)).isoformat(): {"views": 100, "engagedViews": 60,
                                                                           "averageViewPercentage": 80.0}
                                 for k in range(29)}}
    an.write_json(d / an.DAILY, {"version": 1, "videos": old})
    calls = []
    h = data_api(FakeHttp(), items).add("GET", youtube.ANALYTICS_API, analytics_route(calls))
    monkeypatch.setattr(an.fill_daily, "__defaults__", (3,))
    an.snapshot_channel(CH, T0, http=h, fetch=failing_fetch)
    # 新しい動画から、埋め直しと維持率を 1 本ずつ両方
    assert [(q["dimensions"], q["filters"]) for q in calls] == [("day", "video==loc00000004"),
                                                               ("elapsedVideoTimeRatio", "video==loc00000004"),
                                                               ("day", "video==loc00000003")]
    st = an.read_json(an.root() / an.STATE, {})["analytics_api"][CH]
    assert st["left"] == {"daily": 3, "retention": 4} and st["status"] == "ok"
    filled = [v for v, r in an.read_json(d / an.DAILY, {})["videos"].items() if "metrics" in r]
    assert sorted(filled) == ["loc00000003", "loc00000004"]
    w.snaps(T0 - dt.timedelta(days=41), T0, metrics=False)
    rows = {r["id"]: r for r in an.video_rows(CH, T0)}
    assert all(r["day"] == 700 for r in rows.values())  # 埋め直し前の本も 7 日後はそのまま出る（前の版の記録を消さない）
    calls.clear()
    an.snapshot_channel(CH, T0 + dt.timedelta(hours=1), http=h, fetch=failing_fetch)
    assert [(q["dimensions"], q["filters"]) for q in calls] == [("elapsedVideoTimeRatio", "video==loc00000003"),  # 続きから
                                                               ("day", "video==loc00000002"),
                                                               ("elapsedVideoTimeRatio", "video==loc00000002")]
    for _ in range(2):
        an.snapshot_channel(CH, T0 + dt.timedelta(hours=2), http=h, fetch=failing_fetch)
    assert an.read_json(an.root() / an.STATE, {})["analytics_api"][CH]["left"] == {"daily": 0, "retention": 0}
    calls.clear()
    an.snapshot_channel(CH, T0 + dt.timedelta(hours=3), http=h, fetch=failing_fetch)
    assert calls == []  # 埋まったら呼ばない


def test_quota_and_auth_stop_with_reason_and_keep_what_was_fetched(w, tmp_path, monkeypatch):
    items = engage_setup(w, tmp_path, monkeypatch, n=3)
    calls = []
    quota = js(403, {"error": {"code": 403, "errors": [{"reason": "quotaExceeded"}]}})
    h = data_api(FakeHttp(), items).add("GET", youtube.ANALYTICS_API,
                                        analytics_route(calls, lambda q: quota if len(calls) >= 2 else None))
    r = an.snapshot_channel(CH, T0, http=h, fetch=failing_fetch)
    st = an.read_json(an.root() / an.STATE, {})["analytics_api"][CH]
    assert st["status"] == "quota" and "上限" in st["detail"] and st["videos"] == 1
    assert any("使えませんでした" in n and "それまでに取れた 1 件は残し" in n for n in r["notes"])
    assert len(an.read_json(an.ch_dir(CH) / an.DAILY, {})["videos"]) == 1

    h2 = data_api(FakeHttp(), items).add("GET", youtube.ANALYTICS_API, js(401, {}))
    h2.add("POST", youtube.TOKEN_URI, js(200, {"access_token": "ACCESS-y", "expires_in": 3600}))
    r2 = an.snapshot_channel(CH, T0 + dt.timedelta(days=1), http=h2, fetch=failing_fetch)
    st = an.read_json(an.root() / an.STATE, {})["analytics_api"][CH]
    assert st["status"] == "auth" and "認証が切れています" in st["detail"]
    assert any("認証が切れています" in n for n in r2["notes"])
    out = json.dumps(st, ensure_ascii=False) + json.dumps(r2, ensure_ascii=False)
    assert "REFRESH-x" not in out and "ACCESS-" not in out and "SECRET-x" not in out


def test_one_rejected_video_does_not_block_the_others(w, tmp_path, monkeypatch):
    items = engage_setup(w, tmp_path, monkeypatch, n=3)
    calls = []
    bad = js(400, {"error": {"code": 400, "message": "Unknown identifier", "errors": [{"reason": "badRequest"}]}})
    h = data_api(FakeHttp(), items).add("GET", youtube.ANALYTICS_API, analytics_route(
        calls, lambda q: bad if q["filters"] == "video==loc00000001" and q["dimensions"] == "day" else None))
    r = an.snapshot_channel(CH, T0, http=h, fetch=failing_fetch)
    daily = an.read_json(an.ch_dir(CH) / an.DAILY, {})["videos"]
    assert set(daily) == {"loc00000000", "loc00000001", "loc00000002"} and "error" in daily["loc00000001"]
    assert any("受け付けなかった動画 1 本" in n for n in r["notes"])
    calls.clear()
    an.snapshot_channel(CH, T0 + dt.timedelta(hours=1), http=h, fetch=failing_fetch)
    assert not [q for q in calls if q["filters"] == "video==loc00000001" and q["dimensions"] == "day"]  # 同じ範囲は聞き直さない


def test_young_and_low_view_videos_are_left_without_error(w, tmp_path, monkeypatch):
    set_token(tmp_path, monkeypatch, scope=" ".join(youtube.SCOPES + youtube.OPTIONAL_SCOPES))
    w.video("new00000001", "小ネタ3選 新", T0 - dt.timedelta(days=1), 10, name="repo_new", kind="trivia")
    w.video("two00000001", "小ネタ3選 二", T0 - dt.timedelta(days=2), 10, name="repo_two", kind="trivia")
    w.video("few00000001", "小ネタ3選 少", T0 - dt.timedelta(days=12), 0, name="repo_few", kind="trivia")
    items = [item("new00000001", "小ネタ3選 新", 10, T0 - dt.timedelta(days=1)),
             item("two00000001", "小ネタ3選 二", 10, T0 - dt.timedelta(days=2)),
             item("few00000001", "小ネタ3選 少", 0, T0 - dt.timedelta(days=12))]
    calls = []
    empty = js(200, {"columnHeaders": [{"name": n} for n in ("day", *youtube.DAILY_METRICS)]})  # 行も無い
    h = data_api(FakeHttp(), items).add("GET", youtube.ANALYTICS_API, analytics_route(
        calls, lambda q: empty if q["filters"] == "video==two00000001" else None))
    r = an.snapshot_channel(CH, T0, http=h, fetch=failing_fetch)
    assert not [q for q in calls if q["filters"] == "video==new00000001"]  # 公開 1 日: Analytics の遅れの内
    assert an.read_json(an.root() / an.STATE, {})["analytics_api"][CH]["status"] == "ok" and not any("使えません" in n for n in r["notes"])
    rq = [q for q in calls if q["dimensions"] == "elapsedVideoTimeRatio"]
    pt = an.pt_day(T0 - dt.timedelta(days=12))
    assert rq[0]["endDate"] == (pt + dt.timedelta(days=6)).isoformat()  # 7 日を過ぎて 28 日前は 7 日分の曲線
    w.snaps(T0 - dt.timedelta(days=13), T0, metrics=False)
    rows = {r["id"]: r for r in an.video_rows(CH, T0)}
    assert rows["new00000001"]["engagement"] is None and rows["new00000001"]["retention"] is None
    assert rows["few00000001"]["retention"]["note"].startswith("YouTube が返さなかった")
    e = rows["two00000001"]["engagement"]
    assert (e["views"], e["engaged_rate"], e["avg_view_pct"], e["complete"]) == (0, None, None, False)
    md = an.report_md(an.build_report(CH, T0))
    assert "YouTube が返さなかった" in md


def test_engagement_and_retention_summaries():
    pub = T0
    pt = an.pt_day(pub)
    days = {(pt + dt.timedelta(days=k)).isoformat(): {"views": v, "engagedViews": v // 2, "averageViewPercentage": p,
                                                      "likes": 1, "comments": 0, "shares": 1, "subscribersGained": 0}
            for k, (v, p) in enumerate([(300, 90.0), (100, 50.0), (0, 0)])}
    rec = {"from": pt.isoformat(), "through": (pt + dt.timedelta(days=2)).isoformat(),
           "metrics": list(youtube.DAILY_METRICS), "days": days}
    e = an.engagement(rec, pub, 7)
    assert e["days"] == 3 and e["complete"] is False and e["views"] == 400 and e["likes"] == 3
    assert e["engaged_rate"] == 0.5 and e["avg_view_pct"] == 80.0  # (300×90 + 100×50) ÷ 400
    assert an.engagement({**rec, "metrics": ["views"]}, pub, 7) is None  # 前の版の記録は埋め直すまで出さない
    assert an.engagement({**rec, "days": {}}, pub, 7)["engaged_rate"] is None  # 再生 0
    pts = [[round(0.01 * i, 2), 1.0 - 0.005 * i - (0.3 if i >= 60 else 0), 0.4 + 0.002 * i] for i in range(1, 101)]
    s = an.retention_summary({"days": 7, "points": pts})
    assert s["max_drop_at"] == 0.6 and round(s["max_drop"], 3) == 0.305
    assert s["p25"] == pts[24][1] and s["p50"] == pts[49][1] and s["end"] == pts[-1][1]
    assert an.retention_summary(None) is None and "返さなかった" in an.retention_summary({"days": 7, "points": []})["note"]


def test_views_ranking_stays_as_reference_when_metrics_change(w):
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0, metrics=False)
    before = an.build_report(CH, T0)
    d = an.ch_dir(CH)
    daily, ret = {}, {}
    for vid in w.meta:
        pt = an.pt_day(w.pub[vid])
        daily[vid] = {"from": pt.isoformat(), "through": pt.isoformat(), "metrics": list(youtube.DAILY_METRICS),
                      "days": {pt.isoformat(): {"views": 7, "engagedViews": 3, "averageViewPercentage": 70.0, "likes": 2,
                                                "comments": 1, "shares": 0, "subscribersGained": 1}}}
        ret[vid] = {"from": pt.isoformat(), "through": pt.isoformat(), "days": 7,
                    "points": [[round(0.01 * i, 2), round(1.0 - 0.004 * i, 4), 0.5] for i in range(1, 101)]}
    an.write_json(d / an.DAILY, {"version": 1, "videos": daily})
    an.write_json(d / an.RETENTION, {"version": 1, "videos": ret})
    after = an.build_report(CH, T0)
    for kind in an.KINDS:
        b, a = before["categories"][kind], after["categories"][kind]
        assert b["n_day"] == a["n_day"]
        assert [(r["id"], r["day"], r["ratio"]) for r in b["rows"]] == [(r["id"], r["day"], r["ratio"]) for r in a["rows"]]
    # 判定の指標は 1 日分しか無い（7 日にそろっていない）ので、タイトルの決まりは比べられない
    assert before["categories"]["trivia"]["targets"]["title"]["status"] == "判定保留"
    assert after["categories"]["trivia"]["targets"]["title"]["n"] == 0
    assert after["categories"]["trivia"]["targets"]["trivia"]["n"] == 12  # 維持の相対値は 7 日分の曲線がある
    md = an.report_md(after)
    assert "### エンゲージメントと視聴維持率（1 本ずつ）" in md and "### 再生数（参考。判定には使わない）" in md
    row = next(ln for ln in md.split("### エンゲージメント")[1].splitlines() if ln.startswith("| tri00000000 "))
    assert "| 1（途中） | 43% | 70.0% | 2 | 1 | 0 | 1 | 90%/80%/70% |" in row


# --- 分析が必ず走る（起動時の auto と毎日の snapshot） ---

def test_auto_analyzes_every_time_but_offers_changes_every_7_days(w, capsys):
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    # 0.20.0 までの state: 前回の分析 = 前回の変更の機会
    an.write_json(an.root() / an.STATE, {"version": 1, "last_analysis": an.iso(T0 - dt.timedelta(days=3)),
                                         "comparable": {CH: {"trivia": 0, "server": 0}}})
    assert tuning.auto(snapshot_first=False, now=T0) == 0
    out = capsys.readouterr().out
    st = an.read_json(an.root() / an.STATE, {})
    assert st["last_analysis"] == an.iso(T0) and st["last_proposal"] == an.iso(T0 - dt.timedelta(days=3))
    assert (an.ch_dir(CH) / f"report-{T0.strftime('%Y%m%d')}.md").is_file()
    assert "今回分析した。変更を作る機会: 前回" in out and "変更を作れる:" not in out  # 機会は 7 日ごとのまま

    later = T0 + dt.timedelta(days=1)
    tuning.auto(snapshot_first=False, now=later)
    out = capsys.readouterr().out
    st = an.read_json(an.root() / an.STATE, {})
    assert st["last_analysis"] == an.iso(later) and (an.ch_dir(CH) / f"report-{later.strftime('%Y%m%d')}.md").is_file()
    assert "変更を作れる:" not in out

    week = T0 + dt.timedelta(days=4)  # 前回の機会から 7 日・比べられる本数が増えた（0 → 12）
    tuning.auto(snapshot_first=False, now=week)
    out = capsys.readouterr().out
    st = an.read_json(an.root() / an.STATE, {})
    assert f"変更を作れる: channel={CH} kind=trivia" in out and "変更を作る機会: 今回" in out
    assert st["last_proposal"] == an.iso(week) and st["comparable"][CH]["trivia"] == {"title": 12, "trivia": 12}
    tuning.auto(snapshot_first=False, now=week + dt.timedelta(days=8))  # 7 日たっても増えていなければ機会は来ない
    assert "変更を作れる:" not in capsys.readouterr().out


def test_daily_snapshot_also_analyzes(w, capsys):
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0 - dt.timedelta(days=1))
    entries = [{"id": v, "title": m["title"], "view_count": w.views(v, T0)} for v, m in w.meta.items()]
    assert an.snapshot([CH], T0, fetch=fake_fetch(entries)) == 0
    out = capsys.readouterr().out
    st = an.read_json(an.root() / an.STATE, {})
    assert st["last_analysis"] == an.iso(T0) and "last_proposal" not in st  # 変更の機会は起動時の auto だけ
    assert f"分析しました: チャンネル {CH}" in out and "小ネタ付き: 比べられる" in out
    assert (an.ch_dir(CH) / f"report-{T0.strftime('%Y%m%d')}.md").is_file()
    assert tuning.changes(config.pack_named("tpack")) == {}  # 決まりは書き換えない
    assert git(w.pack, "status", "--porcelain") == ""


def test_analysis_failure_is_reported_and_other_channels_continue(w, capsys, monkeypatch):
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    an.ch_dir(CH2).mkdir(parents=True)
    (an.ch_dir(CH2) / an.META).write_text("{壊れている", encoding="utf-8")
    monkeypatch.setattr(an, "channels", lambda: [CH2, CH])
    assert tuning.auto(snapshot_first=False, now=T0) == 0
    out = capsys.readouterr().out
    assert f"分析できませんでした: {CH2}（分析の記録が壊れています" in out
    assert an.read_json(an.root() / an.STATE, {})["last_analysis"] == an.iso(T0)
    assert (an.ch_dir(CH) / f"report-{T0.strftime('%Y%m%d')}.md").is_file()
    assert an.main(["report"]) == 1  # 入口の report も、1 つでも分析できなければ 1


def test_task_runs_snapshot_which_analyzes():
    """毎朝のタスクは版に依らない写しが入れ済みの版の `src.analytics snapshot` を呼ぶ。分析はその snapshot が行う。"""
    from conftest import REPO
    task = (REPO.parent / "scripts" / "analytics_task.py").read_text(encoding="utf-8")
    assert '"-m", "src.analytics", "snapshot"' in task
    import inspect
    assert "analyze(keys, now, say)" in inspect.getsource(an.snapshot)


# --- 公開の時刻（投稿のあとに予約を変えた動画） ---

def scheduled_log(vid, at, publish_at, name):
    upload.append_log({"at": an.iso(at), "video_id": vid, "file": f"C:/out/{name}.mp4", "channel_id": CH,
                       "privacy": "scheduled", "publish_at": publish_at, "result_publish_at": publish_at})


def test_publish_time_prefers_youtube_over_the_posting_record(w):
    up = T0 - dt.timedelta(days=10)
    scheduled_log("moved000001", up, "2026-11-23T09:00:00Z", "repo_a")      # 記録は 11/23 に予約
    scheduled_log("later000001", up, "2026-11-22T09:00:00Z", "repo_b")      # 記録は 11/22、あとで 11/23 に変えた（まだ予約中）
    scheduled_log("plain000001", up, "2026-11-22T09:00:00Z", "repo_c")      # Data API の無い記録（yt-dlp だけ）
    meta = {"moved000001": {"title": "小ネタ3選 a", "privacy": "public", "published_at": "2026-11-21T09:00:30Z",
                            "publish_at": "2026-11-23T09:00:00Z", "first_seen": an.iso(up)},
            "later000001": {"title": "小ネタ3選 b", "privacy": "private", "published_at": an.iso(up),
                            "publish_at": "2026-11-23T09:00:00Z", "first_seen": an.iso(up)},
            "plain000001": {"title": "小ネタ3選 c", "first_seen": an.iso(up)}}
    an.write_json(an.ch_dir(CH) / an.META, {"version": 1, "videos": meta})
    cls = an.classify(CH, T0)
    assert (cls["moved000001"]["published"], cls["moved000001"]["published_by"]) == ("2026-11-21T18:00:30+09:00",
                                                                                     "Data API（公開の時刻）")
    assert (cls["later000001"]["published"], cls["later000001"]["published_by"]) == ("2026-11-23T18:00:00+09:00",
                                                                                     "Data API（予約の時刻）")
    assert (cls["plain000001"]["published"], cls["plain000001"]["published_by"]) == ("2026-11-22T18:00:00+09:00", "投稿の記録")
    saved = an.read_json(an.ch_dir(CH) / an.CLASS, {})["videos"]
    assert saved["moved000001"]["published"] == "2026-11-21T18:00:30+09:00"  # 分類.json も実際の時刻に直る


def test_seven_day_basis_follows_the_real_publish_time(w):
    real = T0 - dt.timedelta(days=20)
    w.video("moved000001", "小ネタ3選 a", real, 1000, name="repo_a", kind="trivia", log=False)
    scheduled_log("moved000001", real - dt.timedelta(days=1), an.iso(real + dt.timedelta(days=2)), "repo_a")
    w.snaps(real - dt.timedelta(days=1), T0, metrics=False)
    row = an.video_rows(CH, T0)[0]
    assert row["published"] == an.iso(real) and row["day"] == 700  # 10 日で 1000 に届く線の 7 日目（2 日ずれると 900）


def test_snapshot_fixes_stale_schedule_and_refetches_daily_from_the_real_start(w, tmp_path, monkeypatch):
    set_token(tmp_path, monkeypatch, scope=" ".join(youtube.SCOPES + youtube.OPTIONAL_SCOPES))
    real = T0 - dt.timedelta(days=20, hours=-8)  # 日本時間 17 時: 太平洋時間では同じ日
    booked = real + dt.timedelta(days=2)
    scheduled_log("moved000001", real - dt.timedelta(days=1), an.iso(booked), "repo_a")
    tuning.ensure_record(config.out_dir() / "repo_a", "repo_a", "trivia")
    an.write_json(an.ch_dir(CH) / an.META, {"version": 1, "videos": {"moved000001": {
        "title": "小ネタ3選 a", "privacy": "private", "publish_at": an.iso(booked), "first_seen": an.iso(real)}}})
    pt_booked = an.pt_day(booked)
    an.write_json(an.ch_dir(CH) / an.DAILY, {"version": 1, "videos": {"moved000001": {   # 記録の予約の日から取っていた
        "from": pt_booked.isoformat(), "through": (pt_booked + dt.timedelta(days=17)).isoformat(),
        "metrics": list(youtube.DAILY_METRICS), "days": {}}}})
    it = item("moved000001", "小ネタ3選 a", 5000, real)
    it["status"] = {"privacyStatus": "public"}  # 公開されると publishAt は返らない
    calls = []
    h = data_api(FakeHttp(), [it]).add("GET", youtube.ANALYTICS_API, analytics_route(calls))
    an.snapshot_channel(CH, T0, http=h, fetch=failing_fetch)
    meta = an.read_json(an.ch_dir(CH) / an.META, {})["videos"]["moved000001"]
    assert "publish_at" not in meta and meta["privacy"] == "public"
    q = next(q for q in calls if q["dimensions"] == "day")
    assert q["startDate"] == an.pt_day(real).isoformat()
    rec = an.read_json(an.ch_dir(CH) / an.DAILY, {})["videos"]["moved000001"]
    assert rec["from"] == an.pt_day(real).isoformat()
    row = an.video_rows(CH, T0)[0]
    assert row["published"] == an.iso(real) and (row["day"], row["day_how"]) == (700, "Analytics API")


# --- 直すものごとに判定の指標を分ける（タイトル = エンゲージ率・小ネタ = 維持の相対値） ---

def test_title_trial_is_judged_by_engaged_rate_not_views(w):
    """当てた動画の再生数が落ちても、エンゲージ率が上がっていればタイトルの決まりは採用する（題材で落ちた分を取り違えない）。"""
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    assert tuning.start_change(change("題材に軽く触れる案を推奨にする"), T0)["basis"]["metric"] == "engaged"
    make_videos(w, 1, 16, 400, 1000, "c1", treated={"engaged": 0.85, "rrp": 0.2}, control={"engaged": 0.6})
    w.snaps(T0 + dt.timedelta(days=1), T0 + dt.timedelta(days=30))
    news = tuning.evaluate(T0 + dt.timedelta(days=30))
    assert "を採用しました: 改善" in news[0] and "エンゲージ率（7 日分）で 当てた 8 本・当てない 8 本" in news[0]
    ev = tuning.changes(config.pack_named("tpack"))["C001"]["adopted"]["evaluation"]
    assert ev["metric"] == "engaged" and ev["treated_median"] == pytest.approx(0.85, abs=0.01)


def test_title_trial_with_more_views_but_lower_engaged_rate_is_reverted(w):
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    tuning.start_change(change("題材に軽く触れる案を推奨にする"), T0)
    make_videos(w, 1, 16, 3000, 1000, "c1", treated={"engaged": 0.4}, control={"engaged": 0.6})
    w.snaps(T0 + dt.timedelta(days=1), T0 + dt.timedelta(days=30))
    news = tuning.evaluate(T0 + dt.timedelta(days=30))
    assert "を戻しました: 悪化" in news[0] and "[C001｜" not in w.doc()


@pytest.mark.parametrize("treated,expect", [({"rrp": 0.7, "engaged": 0.3}, "を採用しました: 改善"),
                                            ({"rrp": 0.3, "engaged": 0.9}, "を戻しました: 悪化")])
def test_trivia_trial_is_judged_by_relative_retention(w, treated, expect):
    """小ネタの決まりは維持の相対値で判定し、エンゲージ率（タイトルの指標）には引きずられない。"""
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    ev = tuning.start_change(change("意外な数字で締める題材を試す", target="trivia"), T0)
    assert ev["basis"]["metric"] == "rrp"
    make_videos(w, 1, 16, 1000, 1000, "c1", treated=treated, control={"rrp": 0.5, "engaged": 0.6})
    w.snaps(T0 + dt.timedelta(days=1), T0 + dt.timedelta(days=30))
    news = tuning.evaluate(T0 + dt.timedelta(days=30))
    assert expect in news[0] and "維持の相対値（7 日分）" in news[0]
    if "採用" in expect:
        assert "意外な数字で締める題材を試す" in tuning.section_lines(w.doc("formats/小ネタの決まり.md"), "trend")[0]


def test_recheck_after_28_days_uses_the_28_day_value_of_the_same_metric(w):
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    tuning.start_change(change("題材に軽く触れる案を推奨にする"), T0)
    applied = make_videos(w, 1, 16, 1000, 1000, "c1", treated={"engaged": 0.85}, control={"engaged": 0.6})
    w.snaps(T0 + dt.timedelta(days=1), T0 + dt.timedelta(days=30))
    assert "を採用しました" in tuning.evaluate(T0 + dt.timedelta(days=30))[0]
    later = T0 + dt.timedelta(days=50)
    w.snaps(T0 + dt.timedelta(days=31), later)
    d = an.ch_dir(CH)
    daily = an.read_json(d / an.DAILY, {})
    for i, hit in enumerate(applied):  # 当てた動画は 8 日目からの視聴がエンゲージしない（7 日分の値は同じ）
        if hit:
            for _, row in sorted(daily["videos"][f"c1{i:08d}"]["days"].items())[7:]:
                row.update(views=500, engagedViews=0)
    an.write_json(d / an.DAILY, daily)
    rows = {r["id"]: r for r in an.video_rows(CH, later)}
    assert rows["c100000000"]["engaged"] == pytest.approx(0.85, abs=0.01) and rows["c100000000"]["engaged28"] < 0.2
    news = tuning.evaluate(later)
    assert "28 日後の見直しで悪化" in news[0] and "エンゲージ率（28 日分）" in news[0]


def test_metric_states_tell_pending_waiting_and_unavailable(w):
    s = an.settings(CH)
    pub = T0 - dt.timedelta(days=20)
    pt = an.pt_day(pub)
    full = {"from": pt.isoformat(), "through": (pt + dt.timedelta(days=27)).isoformat(), "metrics": list(youtube.DAILY_METRICS),
            "days": {(pt + dt.timedelta(days=k)).isoformat(): {"views": 10, "engagedViews": 6, "averageViewPercentage": 70,
                                                               "likes": 0, "comments": 0, "shares": 0, "subscribersGained": 0}
                     for k in range(7)}}
    curve = {"days": 7, "points": [[round(0.01 * i, 2), 1.0, 0.4] for i in range(1, 101)]}
    m = an.metrics_of(full, curve, pub, 20, s)
    assert (m["engaged"], m["rrp"], m["metric_state"]) == (0.6, 0.4, {"engaged": "済み", "rrp": "済み"})
    assert m["rrp28"] is None  # 曲線は 7 日分
    assert an.metrics_of(None, None, T0 - dt.timedelta(days=3), 3, s)["metric_state"] == {"engaged": "まだ", "rrp": "まだ"}
    old = an.metrics_of({**full, "metrics": ["views", "engagedViews", "averageViewPercentage"]}, None, pub, 20, s)
    assert old["engaged"] is None and old["metric_state"] == {"engaged": "記録待ち", "rrp": "記録待ち"}  # 前の版の記録
    short = {**full, "through": (pt + dt.timedelta(days=3)).isoformat()}
    assert an.metrics_of(short, None, pub, 9, s)["metric_state"]["engaged"] == "まだ"  # 7 日分そろっていない・遅れの内
    assert an.metrics_of(short, None, pub, 20, s)["metric_state"]["engaged"] == "記録待ち"
    gone = an.metrics_of({**full, "error": "Unknown identifier", "days": {}}, {"days": 7, "points": []}, pub, 20, s)
    assert gone["metric_state"] == {"engaged": "取れない", "rrp": "取れない"}  # 受け付けなかった・少再生で曲線が返らない
    zero = an.metrics_of({**full, "days": {}}, curve, pub, 20, s)
    assert zero["engaged"] is None and zero["metric_state"]["engaged"] == "取れない"  # 再生 0


def test_trial_waits_for_missing_records_instead_of_no_effect(w):
    """取れるはずの値が記録待ち（認証切れ・上限で取りきれていない）なら、42 日で効果なしにせず待つ。"""
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    tuning.start_change(change("題材に軽く触れる案を推奨にする"), T0)
    make_videos(w, 1, 16, 1000, 1000, "c1")
    for vid in list(w.quality):
        if vid.startswith("c1") and int(vid[2:]) >= 10:
            w.quality[vid]["metrics"] = False  # 後ろの 6 本は Analytics の記録がまだ無い
    w.snaps(T0 + dt.timedelta(days=1), T0 + dt.timedelta(days=45))
    news = tuning.evaluate(T0 + dt.timedelta(days=45))
    assert "保留" in news[0] and "記録待ちが当てた 3 本・当てない 3 本" in news[0] and "待つ" in news[0]
    assert tuning.changes(config.pack_named("tpack"))["C001"]["status"] == "試行中"
    rep = an.build_report(CH, T0 + dt.timedelta(days=45))
    assert rep["categories"]["trivia"]["targets"]["title"]["states"] == {"記録待ち": 6}
    assert "- 記録待ち 6 本: c100000010" in an.report_md(rep)


def test_report_has_per_target_sections_and_format_ranking(w):
    history(w)
    for i, (name, fmt) in enumerate((("q_a", "f_trivia"), ("q_b", "f_trivia"), ("q_c", None), ("q_d", None))):
        w.video(f"fmt{i:08d}", f"小ネタ3選 f{i}", T0 - dt.timedelta(days=20 + i), 1000, name=name, kind="trivia",
                subs=10 if fmt else 0, shares=4)
        if fmt:
            an.write_json(config.out_dir() / name / f"{name}.build.json", {"format": fmt, "kind": "trivia"})
    upload.append_log({"at": an.iso(T0 - dt.timedelta(days=22)), "video_id": "fmt00000002", "file": "C:/out/q_c.mp4",
                       "channel_id": CH, "privacy": "public", "format": "f_logged"})  # 量産の記録が無ければ投稿の記録
    w.video("young000001", "小ネタ3選 新", T0 - dt.timedelta(days=2), 1000, name="q_young", kind="trivia")
    w.snaps(T0 - dt.timedelta(days=62), T0)
    rep = an.build_report(CH, T0)
    cat = rep["categories"]["trivia"]
    assert set(cat["targets"]) == {"title", "trivia"} and set(rep["categories"]["server"]["targets"]) == {"title"}
    f = {g["format"]: g for g in cat["formats"]["rows"]}
    assert set(f) == {"f_trivia", "f_logged", an.NO_FORMAT}
    assert (f["f_trivia"]["n"], f["f_trivia"]["views"], f["f_trivia"]["subs"], f["f_trivia"]["shares"]) == (2, 1400, 20, 8)
    assert f["f_trivia"]["subs_per_k"] == pytest.approx(14.29, abs=0.01)
    assert cat["formats"]["rows"][0]["format"] == "f_trivia" and cat["formats"]["left"] == 1  # 7 日分そろっていない本は足さない
    assert f[an.NO_FORMAT]["n"] == 13  # 量産前の手作り（history）と、記録の無い 1 本
    md = an.report_md(rep)
    for s in ("### タイトルの決まりの判定の基準: エンゲージ率（engagedViews ÷ views、投稿 7 日まで）",
              "### 小ネタの決まりの判定の基準: 維持の相対値（relativeRetentionPerformance の曲線 100 点の平均",
              "### フォーマット別の登録者の増加と共有（投稿 7 日まで・1,000 再生あたり。人が決めるための表で、自動の修正には使わない）",
              "| 1 | f_trivia | 2（少ない） | 1,400 | 20 | 14.29 | 8 | 5.71 |", "| タイトルの型（エンゲージ率の順） |"):
        assert s in md, s
    server = md.split("## 鯖紹介単体")[1]
    assert "小ネタの決まりの判定の基準" not in server  # 鯖紹介に小ネタの決まりは無い


def test_trivia_drop_is_placed_in_trivia_or_intro_part(w):
    for i, name in enumerate(("d_a", "d_b", "d_c")):
        w.video(f"drp0000000{i}", f"小ネタ3選 {name}", T0 - dt.timedelta(days=20 + i), 1000, name=name, kind="trivia")
    w.snaps(T0 - dt.timedelta(days=30), T0)
    out = w.ws / "out" / "d.aup2"
    out.parent.mkdir(parents=True, exist_ok=True)

    def voice(i, start, end):
        return [f"[{i}]", "layer=1", "scene=1", f"frame={start},{end}", f"[{i}.0]", "effect.name=音声ファイル", "ファイル=C:\\v.wav"]
    out.write_text("\r\n".join(["[project]", "version=1", "[scene.1]", "scene=1", "video.rate=60", "video.scale=1",
                                 *voice(0, 0, 299), *voice(1, 300, 899),
                                 "[layer.0]", "layer=1", "scene=1", "name=声:れいむ"]) + "\r\n", encoding="utf-8")
    for name in ("d_a", "d_b"):
        an.write_json(config.out_dir() / name / f"{name}.build.json",
                      {"format": "f_trivia", "kind": "trivia", "out": str(out), "length": 1000})
    d = an.ch_dir(CH)
    ret = an.read_json(d / an.RETENTION, {})
    for vid, at in (("drp00000000", 0.2), ("drp00000001", 0.7), ("drp00000002", 0.2)):
        for p in ret["videos"][vid]["points"]:
            if p[0] > at:
                p[1] = round(p[1] - 0.3, 4)
    an.write_json(d / an.RETENTION, ret)
    rows = {r["id"]: r for r in an.video_rows(CH, T0)}
    assert rows["drp00000000"]["trivia_end"] == 0.3  # 小ネタの行（L01 = 声 0）の終わり 300 ÷ 1000
    assert [rows[f"drp0000000{i}"]["drop_part"] for i in range(3)] == ["小ネタ", "紹介", "境目不明"]
    out.unlink()  # 出力が残っていなければ境目不明
    assert an.trivia_end("d_a") is None


def test_one_channel_short_of_videos_does_not_block_the_other(w, capsys, monkeypatch):
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    for i in range(3):
        an.append_jsonl(an.ch_dir(CH2) / an.SNAP, {"at": an.iso(T0), "source": "yt-dlp", "views": {f"few{i:08d}": 100}})
    an.write_json(an.ch_dir(CH2) / an.META, {"version": 1, "videos": {f"few{i:08d}": {
        "title": "小ネタ3選", "privacy": "public", "published_at": an.iso(T0 - dt.timedelta(days=30)),
        "first_seen": an.iso(T0), "file_name": f"tp_repo_{i}.mp4"} for i in range(3)}})
    monkeypatch.setattr(an, "channels", lambda: [CH, CH2])
    tuning.auto(snapshot_first=False, force=True, now=T0)
    out = capsys.readouterr().out
    assert f"{CH2}・小ネタ付き: 傾向なし（本数不足）" in out
    made = [ln for ln in out.splitlines() if ln.startswith("変更を作れる:")]
    assert made and all(f"channel={CH} " in ln for ln in made)
    assert any("kind=trivia target=title|trivia" in ln for ln in made)
    with pytest.raises(tuning.Refused, match="傾向なし"):
        tuning.start_change({**change("題材に軽く触れる案を推奨にする"), "channel": CH2}, T0)


# --- 目的別の指標（profile の purpose・kind_purposes。YMM4 版 P345〜P348） ---

DOMAIN3 = {"version": 1, "name": "テストの分野", "words": ["マイクラ"],
           "kinds": {"trivia": {"label": "小ネタ付き", "trivia": True, "title_words": ["小ネタ"]},
                     "server": {"label": "鯖紹介単体", "trivia": False, "title_words": ["サーバー"]},
                     "notice": {"label": "お知らせ", "trivia": False, "title_words": ["お知らせ"]}}}
OLD_FORMAT_KEYS = ["format", "n", "views", "subs", "shares", "subs_per_k", "shares_per_k"]


def prof(purpose="knowledge", note=None, **kind_purposes):
    return {"version": 1, "interviewed": "2026-12-03", "purpose": purpose, **({"purpose_note": note} if note else {}),
            **({"kind_purposes": kind_purposes} if kind_purposes else {}), "core": {"loop": "遊ぶ → 集める → 建てる"},
            "sources": [{"id": "owner", "kind": "user", "covers": "資料に無いこと"}],
            "never_show": [{"what": "プレイヤー名", "reason": "personal_info"}, {"what": "非公開のアドレス", "reason": "private_info"}]}


def set_pack(w, **kw):
    p = w.pack / "pack.json"
    d = json.loads(p.read_text(encoding="utf-8"))
    for k, v in kw.items():
        if v is None:
            d.pop(k, None)
        else:
            d[k] = v
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")


def two_formats(w):
    """f_a は登録者が増えるが共有されない、f_b は共有されるが登録者が増えない（小ネタ付き 2 本ずつ）。"""
    for i, (name, fmt, subs, shares) in enumerate((("pa_1", "f_a", 10, 1), ("pa_2", "f_a", 10, 1),
                                                    ("pb_1", "f_b", 0, 8), ("pb_2", "f_b", 0, 8))):
        w.video(f"pur{i:08d}", f"小ネタ3選 p{i}", T0 - dt.timedelta(days=20 + i), 1000, name=name, kind="trivia",
                subs=subs, shares=shares)
        an.write_json(config.out_dir() / name / f"{name}.build.json", {"format": fmt, "kind": "trivia"})


def ab_order(cat):
    return [g["format"] for g in cat["formats"]["rows"] if g["format"] in ("f_a", "f_b")]


def notices(w, n=9):
    for i in range(n):
        w.video(f"ntc{i:08d}", f"お知らせ {i}", T0 - dt.timedelta(days=30 - i), 1000 + i * 10, name=f"ntc_{i:02d}", kind="notice")


def test_report_without_profile_keeps_the_old_table_and_no_purpose(w, capsys):
    history(w)
    two_formats(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    rep = an.build_report(CH, T0)
    for cat in rep["categories"].values():
        assert "purpose" not in cat and all(list(g) == OLD_FORMAT_KEYS for g in cat["formats"]["rows"])
    assert ab_order(rep["categories"]["trivia"]) == ["f_a", "f_b"]  # 登録者増の順
    md = an.report_md(rep)
    assert "目的" not in md and "フォーマット別の登録者の増加と共有（投稿 7 日まで・1,000 再生あたり。" in md
    an._say_report(rep, Path("r.md"))
    assert "目的" not in capsys.readouterr().out


def test_report_shows_purpose_and_orders_the_format_table_by_it(w, capsys):
    set_pack(w, domain=DOMAIN3, profile=prof("knowledge", server="promote"))
    history(w)
    two_formats(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    rep = an.build_report(CH, T0)
    tri, srv = rep["categories"]["trivia"], rep["categories"]["server"]
    assert (tri["purpose"], tri["purpose_from"], srv["purpose"], srv["purpose_from"]) == \
        ("knowledge", "purpose", "promote", "kind_purposes")
    assert tri["status"] == "比べられる" and set(tri["targets"]) == {"title", "trivia"}  # 判定の指標は目的で変えない
    assert ab_order(tri) == ["f_b", "f_a"]  # 共有の順
    f_b = tri["formats"]["rows"][0]
    assert (f_b["shares_per_k"], f_b["likes_per_k"], f_b["subs_per_k"]) == (11.43, 10.0, 0.0)
    md = an.report_md(rep)
    for s in ("- 目的: knowledge（知識・雑学。profile の purpose）。判定の指標は目的で変えない（タイトルの決まりはエンゲージ率・"
              "小ネタの決まりは維持の相対値）。フォーマット別の表の並び: 共有 → 高評価 → 登録者増",
              "### フォーマット別の共有と高評価と登録者の増加（投稿 7 日まで・1,000 再生あたり。",
              "| 順位 | フォーマット | 本数 | 再生 | 共有 | 1,000 再生あたり | 高評価 | 1,000 再生あたり | 登録者増 | 1,000 再生あたり |",
              "| 1 | f_b | 2（少ない） | 1,400 | 16 | 11.43 | 14 | 10.00 | 0 | 0.00 |",
              "- 目的: promote（宣伝。profile の kind_purposes）。", "型の目的（聞き取りの profile）で決めた値"):
        assert s in md, s
    an._say_report(rep, Path("r.md"))
    out = capsys.readouterr().out
    assert "小ネタ付き: 比べられる（" in out and "）。目的 knowledge（知識・雑学）・フォーマット別の表の並び 共有 → 高評価 → 登録者増" in out
    assert "目的 promote（宣伝）・フォーマット別の表の並び 登録者増 → 共有" in out


@pytest.mark.parametrize("purpose,note,cols,cells", [
    ("explain", None, "| 共有 | 1,000 再生あたり | 登録者増 | 1,000 再生あたり | 平均視聴率（並べるだけ） | 維持の終わり（並べるだけ） |",
     "| 16 | 11.43 | 0 | 0.00 | 70.0% | 30% |"),
    ("learn", None, "| 共有 | 1,000 再生あたり | 登録者増 | 1,000 再生あたり | 維持の頭（並べるだけ） |", "| 16 | 11.43 | 0 | 0.00 | 109% |"),
    ("other", "社内の勉強会の記録", "| 共有 | 1,000 再生あたり | 高評価 | 1,000 再生あたり | 登録者増 | 1,000 再生あたり |",
     "| 16 | 11.43 | 14 | 10.00 | 0 | 0.00 |"),
])
def test_listed_only_values_and_other_purpose(w, purpose, note, cols, cells):
    set_pack(w, domain=DOMAIN3, profile=prof(purpose, note))
    history(w)
    two_formats(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    rep = an.build_report(CH, T0)
    tri = rep["categories"]["trivia"]
    assert ab_order(tri) == ["f_b", "f_a"]  # 並べるだけの値は順位に使わない
    md = an.report_md(rep).split("## 鯖紹介単体")[0]
    assert cols in md and f"| 1 | f_b | 2（少ない） | 1,400 {cells}" in md
    if purpose == "other":
        assert "- 目的: other（どれでもない。社内の勉強会の記録。profile の purpose）。" in md
    else:
        assert "は並べるだけで、順位には使わない（完走の値は動画の長さに引きずられる。YMM4 版 P183）" in md


def test_notice_kind_is_not_judged_and_auto_makes_no_change(w, capsys, tmp_path):
    set_pack(w, domain=DOMAIN3, profile=prof("knowledge", notice="notice"))
    history(w)
    notices(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    rep = an.build_report(CH, T0)
    n = rep["categories"]["notice"]
    assert (n["status"], n["targets"], n["purpose"], n["features"]) == (an.STOPPED, {}, "notice", [])
    assert rep["categories"]["trivia"]["status"] == "比べられる"
    assert n["formats"]["rows"][0]["views_per_video"] == 728 and "comments_per_k" in n["formats"]["rows"][0]
    md = an.report_md(rep)
    sec = md.split("## お知らせ: 自動の修正は止めています")[1].split("\n## ")[0]
    assert "- 目的: notice（内向けのお知らせ。profile の kind_purposes）。タイトル・小ネタの決まりは判定せず、自動の修正は止めています。" \
           "フォーマット別の表の並び: 1 本あたりの再生 → コメント" in sec
    assert "### フォーマット別の再生数とコメント（投稿 7 日まで・再生は 1 本あたり・ほかは 1,000 再生あたり。" in sec
    assert "判定の基準" not in sec
    assert an.comparable_counts({CH: rep})[CH]["notice"] == {}

    assert tuning.auto(snapshot_first=False, force=True, now=T0) == 0
    out = capsys.readouterr().out
    assert f"{CH}・お知らせ: 自動の修正は止めています（目的が notice（内向けのお知らせ）なので、タイトル・小ネタの決まりは判定しない。" in out
    assert "kind=notice" not in out and f"変更を作れる: channel={CH} kind=trivia" in out
    with pytest.raises(tuning.Refused, match="目的が notice（内向けのお知らせ）なので、自動の修正は止めています"):
        tuning.start_change(change("お知らせの頭に日付を置く案を推奨にする", kind="notice"), T0)
    p = tmp_path / "案.json"
    p.write_text(json.dumps(change("お知らせの頭に日付を置く案を推奨にする", kind="notice"), ensure_ascii=False), encoding="utf-8")
    assert tuning.apply_file(p, T0) == 3 and "C001" not in w.log()
    tuning.assign_cli("ntc_new", None, "notice", CH)
    assert "目的: notice（内向けのお知らせ）。自動の修正は止めています（試行は当てない）" in capsys.readouterr().out

    set_pack(w, profile=prof("knowledge"))  # 型が kind_purposes に無ければ purpose（同じ本数で比べられる）
    assert an.build_report(CH, T0)["categories"]["notice"]["status"] == "比べられる"


def test_trial_records_the_purpose_and_stays_while_it_is_the_same(w):
    set_pack(w, domain=DOMAIN3, profile=prof("knowledge"))
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    assert tuning.start_change(change("題材に軽く触れる案を推奨にする"), T0)["purpose"] == "knowledge"
    assert tuning.events(config.pack_named("tpack"))[0]["purpose"] == "knowledge"
    news = tuning.evaluate(T0 + dt.timedelta(days=1))
    assert "保留" in news[0] and "目的の変更" not in news[0]


@pytest.mark.parametrize("new", ["notice", "knowledge"])
def test_trial_is_reverted_when_the_kind_purpose_changes(w, new):
    set_pack(w, domain=DOMAIN3)  # profile が無い間に始めた試行（目的は promote として扱う）
    history(w)
    w.snaps(T0 - dt.timedelta(days=62), T0)
    ev = tuning.start_change(change("題材に軽く触れる案を推奨にする"), T0)
    assert "purpose" not in ev and "purpose" not in tuning.events(config.pack_named("tpack"))[0]
    set_pack(w, profile=prof("promote", trivia=new))
    if new == "notice":
        rec = tuning.assign("tri_new", "trivia", CH, T0 + dt.timedelta(hours=1))
        assert rec["applied"] == [] and rec["active"] == [] and "目的が notice（内向けのお知らせ）なので" in rec["note"]
    dry = tuning.evaluate(T0 + dt.timedelta(days=1), act=False)
    assert "C001" in dry[0] and "目的の変更で戻す" in dry[0] and f"型の目的が promote から {new} に変わった" in dry[0]
    assert "[C001｜" in w.doc()
    news = tuning.evaluate(T0 + dt.timedelta(days=1))
    assert "を戻しました: 目的の変更" in news[0]
    assert tuning.changes(config.pack_named("tpack"))["C001"]["status"] == "戻した" and "[C001｜" not in w.doc()
    assert "C001 を戻す（目的の変更）" in w.log() and git(w.pack, "status", "--porcelain", "--", "タイトルの決まり.md") == ""


@pytest.mark.parametrize("purpose", ["knowledge", "notice"])
def test_no_videos_yet_still_shows_the_purpose(w, capsys, purpose):
    set_pack(w, domain=DOMAIN3, profile=prof(purpose))
    rep = an.build_report(CH, T0)
    assert all(c["n_local"] == 0 and c["formats"]["rows"] == [] and c["purpose"] == purpose for c in rep["categories"].values())
    assert tuning.auto(snapshot_first=False, force=True, now=T0) == 0
    out = capsys.readouterr().out
    assert "変更を作れる" not in out
    if purpose == "notice":
        assert out.count(f": {an.STOPPED}（目的が notice") == 3
    else:
        assert f"{CH}・小ネタ付き: 傾向なし（本数不足）（チャンネルの公開ショートで 7 日を超えたものが 0 本" in out
        assert "。目的 knowledge（知識・雑学）・フォーマット別の表の並び 共有 → 高評価 → 登録者増" in out
