"""投稿の済んだ mp4 の片づけ（src.mp4_cleanup・src.export_log。YMM4 版 P377〜P382）のテスト。

書き出しは src.export と同じく mp4 を書いて書き出しの記録を残し（AviUtl2 の描画は偽物にしない。src.export のテストが受け持つ）、
投稿は upload の入口から偽の YouTube に送る。
"""
import json
import shutil

import pytest

from src import doctor, export_log, mp4_cleanup, upload, youtube
from test_upload import (ACCESS, CH, CH_B, NOW, REFRESH_B, Ws, api_error, clean_env, js,  # noqa: F401
                         two_channel_http, youtube_http)

DONE = {"upload": "processed", "processing": "succeeded"}


class Tube:
    """偽の YouTube。投稿した動画の取り込みの状態を、動画 ID ごとに持つ。"""

    def __init__(self, ws, monkeypatch, two=False, default=DONE):
        self.http = two_channel_http() if two else youtube_http()
        self.states, self.default, self.n, self.asked = {}, default, 0, []
        for i, (m, prefix, resp) in enumerate(self.http.routes):
            if m == "GET" and prefix.endswith("/videos"):
                self.http.routes[i] = (m, prefix, self.videos)
            if m == "PUT":
                self.http.routes[i] = (m, prefix, self.put(resp))
        monkeypatch.setattr(youtube, "Http", lambda *a, **k: self.http)

    def put(self, resp):
        def f(url, headers, body):
            r = resp(url, headers, body)
            if r.status != 200:
                return r
            self.n += 1
            return js(200, {**r.json(), "id": f"VID{self.n:08d}"})
        return f

    def videos(self, url, headers, body):
        ids = url.split("id=")[1].split("&")[0].split("%2C")
        self.asked.append(ids)
        out = []
        for v in ids:
            st = self.states.get(v, self.default)
            if isinstance(st, youtube.Response):
                return st
            if st is not None:
                out.append({"id": v, "status": {"uploadStatus": st["upload"], "rejectionReason": st.get("why")},
                            "processingDetails": {"processingStatus": st["processing"]}})
        return js(200, {"items": out})


class Place(Ws):
    """量産 1 本（日本語と空白を含む作業フォルダ）。mp4 は export の入口で作る。"""

    def __init__(self, root, monkeypatch):
        super().__init__(root, monkeypatch)
        self.mp4.unlink()
        self.titles()
        self.login()
        self.body = b"\x00\x01"

    def export(self, aup2=None, out=None, body=None):
        """src.export の書き出しの終わりと同じ: mp4 を置き、書き出しの記録を残す。"""
        self.body = body or self.body
        aup2 = aup2 or self.out
        mp4 = out or aup2.with_suffix(".mp4")
        mp4.write_bytes(self.body * 2000)
        assert export_log.append(mp4, aup2, export_log.sha256(aup2), "src.export") is None
        return mp4

    def row(self, i=-1):
        return upload.read_log()[i]


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    root = tmp_path / "日本語 と 空白"
    root.mkdir()
    return Place(root, monkeypatch)


@pytest.fixture()
def tube(ws, monkeypatch):
    return Tube(ws, monkeypatch)


def delete_on(*more):
    upload.set_settings(["mp4_after_upload=delete", *more])


def cleanup(*args):
    return upload.main(["cleanup", *map(str, args)])


# --- 受け入れ 1: 消えて、記録が残る ---

def test_exported_and_posted_mp4_is_deleted_and_recorded(ws, tube):
    delete_on()
    ws.export()
    size, digest = ws.mp4.stat().st_size, upload.sha256(ws.mp4)
    rc, out = ws.post()
    assert rc == 0 and "mp4: 消しました: mini_01.mp4" in out, out
    assert not ws.mp4.exists() and ws.out.is_file()
    d = ws.row()["mp4_deleted"]
    assert d["file"] == str(ws.mp4) and d["bytes"] == size and d["at"].startswith("2026-11-18T")
    assert ws.row()["sha256"] == digest and len(upload.read_log()) == 1
    assert (ws.work.parent.parent / "youtube" / upload.LOG_NAME).read_text(encoding="utf-8").count("\n") == 1


def test_cli_end_to_end(ws, tube, capsys):
    """export → post → cleanup を、実際のコマンドの入口だけで通す。"""
    assert upload.main(["settings", "mp4_after_upload=delete"]) == 0
    ws.export()
    tube.default = {"upload": "uploaded", "processing": "processing"}
    assert upload.main(["post", str(ws.mp4)]) == 0
    assert "mp4: 残しました: YouTube がまだ処理中" in capsys.readouterr().out and ws.mp4.is_file()
    tube.default = DONE
    assert cleanup("--dry-run") == 0
    assert "消す mp4: 1 本" in capsys.readouterr().out and ws.mp4.is_file() and "mp4_deleted" not in ws.row()
    assert cleanup() == 0
    assert "消した mp4: 1 本" in capsys.readouterr().out and not ws.mp4.exists()
    assert cleanup() == 0 and "消した mp4: 0 本" in capsys.readouterr().out  # 2 回流しても落ちない
    assert len(upload.read_log()) == 1 and ws.row()["mp4_deleted"]["bytes"] == 4000


def test_intermediate_mp4_of_the_same_video_goes_together(ws, tube, monkeypatch):
    delete_on()
    chk = ws.work / "chk_voice.aup2"
    shutil.copy(ws.out, chk)
    ws.export(chk)
    other = ws.ws / "_out" / "ほかの本"
    other.mkdir()
    shutil.copy(ws.out, other / "chk.aup2")
    ws.export(other / "chk.aup2")
    edited = ws.work / "chk_bgm.aup2"
    shutil.copy(ws.out, edited)
    ws.export(edited).write_bytes(b"edited")
    mine = ws.work / "my.mp4"
    mine.write_bytes(b"mine")
    ws.export()
    monkeypatch.setattr(export_log, "append", lambda *a: None)
    late = upload.parse_iso("2030-01-01T00:00:00Z")
    rc = upload.post(ws.mp4, dry_run=False, now=late, say=lambda s: None)
    assert rc == 0 and not ws.mp4.exists()
    assert not (ws.work / "chk_voice.mp4").exists() and chk.exists()
    assert (other / "chk.mp4").exists() and (ws.work / "chk_bgm.mp4").read_bytes() == b"edited" and mine.exists()
    assert {p["file"] for p in ws.row()["mp4_deleted"]["intermediate"]} == {str(ws.work / "chk_voice.mp4")}


def test_intermediate_exported_after_the_post_is_kept(ws, tube):
    """NOW（2026-11-18）より後に書き出した中間の mp4 は、次の版の作業中かもしれない。"""
    delete_on()
    chk = ws.work / "chk_voice.aup2"
    shutil.copy(ws.out, chk)
    ws.export(chk)
    entries = [json.loads(x) for x in export_log.log_path().read_text(encoding="utf-8").splitlines()]
    assert upload.parse_iso(entries[0]["at"]) > NOW
    ws.export()
    assert ws.post()[0] == 0
    assert not ws.mp4.exists() and (ws.work / "chk_voice.mp4").exists()


# --- 受け入れ 2: 消えない ---

def kept(ws, reason, rc=0):
    got, out = ws.post()
    assert got == rc, out
    assert ws.mp4.is_file() and "mp4_deleted" not in ws.row()
    assert f"mp4: 残しました: {reason}" in out, out
    return out


def test_mp4_brought_in_by_the_user_is_kept(ws, tube):
    delete_on()
    ws.mp4.write_bytes(b"user" * 1000)  # 量産と同じ名前・同じ場所でも、書き出しの記録が無い
    assert mp4_cleanup.NEXT not in kept(ws, "プラグインが書き出した記録が無い")
    assert tube.asked == []  # 消せないと分かっているものは YouTube に聞かない


def test_mp4_rewritten_by_the_user_after_export_is_kept(ws, tube):
    delete_on()
    ws.export()
    ws.mp4.write_bytes(b"edited" * 1000)  # 書き出したあとに編集して、それを投稿した
    kept(ws, "投稿した中身が、プラグインの書き出しの記録と違う")


def test_mp4_changed_after_the_post_is_kept(ws, tube, capsys):
    delete_on()
    ws.export()
    tube.default = {"upload": "uploaded", "processing": "processing"}
    kept(ws, "YouTube がまだ処理中")
    tube.default = DONE
    ws.mp4.write_bytes(b"v2" * 1000)
    assert cleanup() == 0
    assert "投稿したあとに中身が変わっている" in capsys.readouterr().out and ws.mp4.read_bytes() == b"v2" * 1000


def test_export_of_the_users_own_aup2_is_kept(ws, tube):
    delete_on()
    (ws.work / "mini_01.build.json").unlink()
    (ws.work / "mini_01.retime.json").unlink(missing_ok=True)
    ws.export()
    kept(ws, "量産の記録が無い")


def test_failed_upload_keeps_the_mp4(ws, tube):
    delete_on()
    ws.export()
    tube.http.routes = [r for r in tube.http.routes if r[0] != "PUT"] + \
        [("PUT", "https://upload.example/session1", api_error(400, "badRequest"))]
    assert upload.main(["post", str(ws.mp4)]) == 1
    assert ws.mp4.is_file() and upload.read_log() == []
    assert cleanup() == 0 and ws.mp4.is_file()


def test_interrupted_upload_keeps_the_mp4(ws, tube):
    delete_on()
    ws.export()

    def stop(*a):
        raise KeyboardInterrupt
    tube.http.routes = [("PUT", "https://upload.example/session1", stop)] + [r for r in tube.http.routes if r[0] != "PUT"]
    with pytest.raises(KeyboardInterrupt):
        ws.post()
    assert ws.mp4.is_file() and upload.read_log() == []


def test_dry_run_keeps_the_mp4_even_when_another_is_ready(ws, tube):
    delete_on()
    ws.export()
    rc, out = ws.post(dry_run=True)
    assert rc == 0 and ws.mp4.is_file() and tube.http.reqs == [] and upload.read_log() == []


@pytest.mark.parametrize("state,reason", [
    ({"upload": "uploaded", "processing": "processing"}, "YouTube がまだ処理中"),
    ({"upload": "processed", "processing": "processing"}, "YouTube がまだ処理中"),
    ({"upload": "failed", "processing": "failed"}, "YouTube の取り込みに失敗している"),
    ({"upload": "rejected", "processing": "terminated", "why": "duplicate"}, "YouTube の取り込みに失敗している（VID00000001: duplicate）"),
    ({"upload": None, "processing": None}, "YouTube がまだ処理中"),
    (None, "YouTube に動画が見つからない"),
    (api_error(403, "quotaExceeded"), "YouTube の取り込みを確かめられない"),
    (api_error(500, "backendError"), "YouTube の取り込みを確かめられない"),
])
def test_youtube_not_ready_keeps_the_mp4(ws, tube, state, reason):
    delete_on()
    ws.export()
    tube.default = state
    kept(ws, reason)


def test_locked_private_post_keeps_the_mp4(ws, tube, capsys):
    delete_on()
    ws.export()
    http = youtube_http(insert_status={"privacyStatus": "private"})
    rc, out = ws.post(http)
    assert rc == 3 and "mp4: 残しました: 投稿に気になる点がある" in out and ws.mp4.is_file()
    assert cleanup() == 0 and ws.mp4.is_file()
    assert "YouTube が非公開に変えたか" in capsys.readouterr().out


@pytest.mark.parametrize("pairs", [[], ["mp4_after_upload=keep"]])
def test_default_and_keep_do_nothing(ws, tube, pairs, capsys):
    if pairs:
        upload.set_settings(pairs)
    ws.export()
    rc, out = ws.post()
    assert rc == 0 and ws.mp4.is_file() and "mp4: " not in out and tube.asked == []
    assert cleanup() == 0 and ws.mp4.is_file() and "消しません" in capsys.readouterr().out


# --- 2 つのチャンネル ---

@pytest.fixture()
def two(ws, monkeypatch):
    ws.login(CH_B, REFRESH_B, "チャンネルB")
    ws.login(title="チャンネルA")
    return Tube(ws, monkeypatch, two=True)


@pytest.mark.parametrize("rule", ["ask", "allow"])
def test_second_channel_still_to_come_keeps_then_deletes(ws, two, rule):
    delete_on(f"cross_post={rule}")
    ws.export()
    out = kept(ws, "ほかのチャンネルに上げるかもしれない（「チャンネルB」")
    assert f"cross_post が {rule}" in out and "--last" in out and two.asked == []
    rc, out = ws.post(channel=CH_B, again=rule == "ask")
    assert rc == 0 and "mp4: 消しました" in out and not ws.mp4.exists()
    assert [bool(r["mp4_deleted"]) for r in upload.read_log()] == [True, True]


def test_second_channel_still_processing_keeps(ws, two):
    delete_on("cross_post=allow")
    ws.export()
    kept(ws, "ほかのチャンネルに")
    two.states["VID00000001"] = {"upload": "uploaded", "processing": "processing"}  # 1 つ目のほうが終わっていない
    rc, out = ws.post(channel=CH_B)
    assert rc == 0 and "残しました: YouTube がまだ処理中" in out and ws.mp4.is_file()


def test_forbid_deletes_after_the_first_channel_and_channel_value_wins(ws, two):
    delete_on("cross_post=ask", f"channels.{CH_B}.cross_post=forbid")
    ws.export()
    rc, out = ws.post()
    assert rc == 0 and "mp4: 消しました" in out and not ws.mp4.exists()


def test_answer_last_deletes_and_is_remembered(ws, two, capsys):
    delete_on()
    ws.export()
    kept(ws, "ほかのチャンネルに")
    two.default = {"upload": "uploaded", "processing": "processing"}
    assert cleanup(ws.mp4, "--last") == 0
    assert "YouTube がまだ処理中" in capsys.readouterr().out and ws.mp4.is_file() and ws.row()["no_more_channels"] is True
    two.default = DONE
    assert cleanup() == 0 and not ws.mp4.exists()
    assert cleanup("--last") == 1 and cleanup(ws.mp4, "--last", "--dry-run") == 1


def test_unreadable_auth_keeps(ws, two, monkeypatch, capsys):
    delete_on("cross_post=forbid")
    ws.export()
    two.default = {"upload": "uploaded", "processing": "processing"}
    ws.post()
    two.default = DONE
    monkeypatch.delenv(youtube.DATA_ENV)
    assert cleanup() == 0 and ws.mp4.is_file()
    assert "ほかに上げるチャンネルがあるかを確かめられない" in capsys.readouterr().out


# --- 受け入れ 3: 次の機会に消える ---

def test_locked_file_is_deleted_at_the_next_post(ws, tube):
    delete_on()
    ws.export()
    with open(ws.mp4, "rb"):  # Windows は、開いているファイルを消させない
        rc, out = ws.post()
        assert rc == 0 and "投稿しました" in out
        assert "mp4: 残しました: 消せない" in out and ws.mp4.is_file() and "mp4_deleted" not in ws.row()
    script = json.loads(ws.script.read_text(encoding="utf-8-sig"))
    nxt = ws.out.with_name("mini_02.aup2")
    ws.script.write_text(json.dumps({**script, "name": nxt.stem}, ensure_ascii=False), encoding="utf-8")
    assert ws.run() == 0
    first, ws.mp4 = ws.mp4, ws.export(nxt, body=b"\x02\x03")
    ws.titles()
    rc, out = ws.post()
    assert rc == 0 and "mp4: 消しました: mini_02.mp4" in out and "前の投稿の mp4 を消しました" in out and "mini_01.mp4" in out
    assert not first.exists() and not ws.mp4.exists()
    assert all(r["mp4_deleted"]["bytes"] == 4000 for r in upload.read_log())


def test_locked_intermediate_is_deleted_at_the_next_chance(ws, tube, capsys):
    delete_on()
    chk = ws.work / "chk_voice.aup2"
    shutil.copy(ws.out, chk)
    part = ws.export(chk)
    ws.export()
    late = upload.parse_iso("2030-01-01T00:00:00Z")
    lines = []
    with open(part, "rb"):
        assert upload.post(ws.mp4, dry_run=False, now=late, say=lines.append) == 0
    assert not ws.mp4.exists() and part.exists() and "中間の mp4 1 本は消せませんでした" in "\n".join(lines)
    asked = len(tube.asked)
    assert cleanup() == 0 and not part.exists() and len(tube.asked) == asked
    assert [p["file"] for p in ws.row()["mp4_deleted"]["intermediate"]] == [str(part)] and "中間の mp4 1 本" in capsys.readouterr().out


def test_unexpected_error_in_cleanup_does_not_fail_the_post(ws, tube, monkeypatch):
    delete_on()
    ws.export()
    monkeypatch.setattr(mp4_cleanup, "sweep", lambda *a, **k: 1 / 0)
    rc, out = ws.post()
    assert rc == 0 and "投稿は済んでいます" in out and ws.mp4.is_file() and len(upload.read_log()) == 1


def test_record_failure_after_delete_is_told(ws, tube, monkeypatch):
    delete_on()
    ws.export()
    monkeypatch.setattr(upload, "rewrite_log", lambda *a: (_ for _ in ()).throw(PermissionError(13, "使用中")))
    rc, out = ws.post()
    assert rc == 0 and "消しましたが、投稿の記録に残せませんでした" in out


def test_posts_recorded_while_rewriting_are_not_lost(ws):
    """片づけが記録を書き直している間に、並行する投稿が足した行が消えない。"""
    import threading
    upload.append_log({"video_id": "BASE"})

    def add(k):
        for i in range(15):
            upload.append_log({"video_id": f"{k}-{i}"})

    def mark():
        for i in range(15):
            upload.rewrite_log(lambda r: r["video_id"] == "BASE", lambda r: r.update(n=i), "x")
    ts = [threading.Thread(target=add, args=(k,)) for k in "ab"] + [threading.Thread(target=mark)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    log = upload.read_log()
    assert len(log) == 31 and log[0] == {"video_id": "BASE", "n": 14}


# --- 端の場合 ---

def test_already_gone_and_broken_rows_do_not_crash(ws, tube, capsys):
    delete_on()
    ws.export()
    tube.default = {"upload": "uploaded", "processing": "processing"}
    ws.post()
    ws.mp4.unlink()  # 利用者が先に消した
    upload.append_log({"video_id": "X", "file": str(ws.ws / "out" / "無い.mp4")})
    upload.append_log({"video_id": "Y"})
    with export_log.log_path().open("a", encoding="utf-8") as f:
        f.write("壊れた行\n[]\n{}\n")
    tube.default = DONE
    assert cleanup() == 0 and "消した mp4: 0 本" in capsys.readouterr().out
    assert "mp4_deleted" not in ws.row(0)


def test_two_files_with_the_same_sha_only_the_exported_one_goes(ws, tube, capsys):
    delete_on()
    ws.export()
    copy = ws.mp4.with_name("利用者の 写し.mp4")
    shutil.copy(ws.mp4, copy)
    assert ws.post()[0] == 0
    assert not ws.mp4.exists() and copy.is_file()
    first, ws.mp4 = ws.mp4, copy  # 写しのほうを投稿しても、写しは書き出したファイルではないので残る
    rc, out = ws.post(again=True)
    assert rc == 0 and "残しました: プラグインが書き出した記録が無い" in out and copy.is_file()


def test_mp4_used_as_material_is_kept(ws, tube):
    delete_on()
    ws.export()
    (ws.ws / "parents").mkdir(exist_ok=True)
    (ws.ws / "parents" / "まとめ.aup2").write_text(f"[project]\r\n[0]\r\n[0.0]\r\nファイル={ws.mp4}\r\n", encoding="utf-8")
    kept(ws, "ほかの .aup2 が素材に使っている")


def test_mp4_without_its_aup2_is_kept(ws, tube):
    delete_on()
    ws.export()
    keep = ws.out.read_bytes()
    other = ws.out.with_name("写し.aup2")
    other.write_bytes(keep)
    ws.out.unlink()
    ws.titles()
    rc, out = ws.post(aup2=other)
    assert rc == 0 and "残しました: 書き出し元の .aup2 が無い" in out and ws.mp4.is_file()


def test_export_without_workspace_still_works(tmp_path, ws, monkeypatch):
    from src import config
    monkeypatch.delenv(config.env_name("workspace_dir"))
    y = tmp_path / "a.aup2"
    shutil.copy(ws.out, y)
    mp4 = y.with_suffix(".mp4")
    mp4.write_bytes(b"x")
    assert "書き出しの記録を残せませんでした" in export_log.append(mp4, y, export_log.sha256(y), "src.export")


# --- 受け入れ 4: 消えたあとの既存の処理 ---

def test_after_deletion_existing_readers_work(ws, tube, capsys):
    delete_on()
    ws.export()
    assert ws.post()[0] == 0 and not ws.mp4.exists()
    capsys.readouterr()
    assert upload.main(["post", str(ws.mp4)]) == 1
    err = capsys.readouterr().err
    assert "動画のファイルがありません" in err and "に消しました" in err and "src.export" in err and str(ws.out) in err
    assert upload.same_format_check(upload.read_log(), CH, "other", NOW, "")[0] == []
    assert upload.used_today(upload.read_log(), NOW) == 1 and upload.taken_from_log(upload.read_log(), NOW, CH)
    rows = {r["id"]: r for r in doctor.check_upload()}
    assert "残っているプラグインの mp4 は無い" in rows["upload.mp4"]["detail"]
    assert cleanup(ws.mp4) == 1 and "に消しました" in capsys.readouterr().err


def test_reexported_same_video_is_still_a_duplicate(ws, tube):
    """書き出し直した mp4 は sha256 が変わるが、同じ .aup2 からなら --again が要る。"""
    delete_on()
    ws.export()
    assert ws.post()[0] == 0
    ws.export(body=b"\x07\x08")
    rc, out = ws.post()
    assert rc == 1 and "投稿済みです" in out and "--again" in out and ws.mp4.is_file()
    rc, out = ws.post(again=True)
    assert rc == 0 and not ws.mp4.exists()
    text = ws.out.read_text(encoding="utf-8-sig")
    ws.out.write_text(text + "\n", encoding="utf-8-sig")  # .aup2 を直したら別の動画
    ws.export(body=b"\x09\x0a")
    ws.titles()
    assert ws.post()[0] == 0


def test_reexport_for_the_second_channel_counts_the_first(ws, two):
    delete_on("cross_post=forbid")
    ws.export()
    assert ws.post()[0] == 0 and not ws.mp4.exists()
    ws.export(body=b"\x07\x08")
    rc, out = ws.post(channel=CH_B, again=True)
    assert rc == 1 and "cross_post が forbid" in out  # 書き出し直しても、同じ動画の決まりは同じ
    upload.set_settings(["cross_post=allow"])
    rc, out = ws.post(channel=CH_B)
    assert rc == 0 and "mp4: 消しました" in out and not ws.mp4.exists()


# --- 設定と API の割り当て ---

def test_setting_is_written_only_when_changed(ws, capsys):
    upload.set_settings(["schedule_times=09:00"])
    f = upload.settings_path()
    assert "mp4_after_upload" not in json.loads(f.read_text(encoding="utf-8"))  # 前の版は知らない項目で止まる
    delete_on()
    assert json.loads(f.read_text(encoding="utf-8"))["mp4_after_upload"] == "delete"
    assert "上げ終わった mp4 は消す" in upload.describe(upload.load_settings()[0])
    upload.set_settings(["mp4_after_upload=keep"])
    assert "mp4_after_upload" not in json.loads(f.read_text(encoding="utf-8"))
    assert upload.main(["settings", "mp4_after_upload=はい"]) == 1


def test_settings_warn_about_undecided_channels(ws, two, capsys):
    assert upload.main(["settings", "mp4_after_upload=delete"]) == 0
    assert "cross_post が ask" in capsys.readouterr().out
    assert upload.main(["settings", "cross_post=forbid"]) == 0
    assert "注意: 同じ動画を上げるか" not in capsys.readouterr().out


def test_processing_details_refused_falls_back_to_upload_status(ws, tube):
    delete_on()
    ws.export()
    i, videos = next((i, r[2]) for i, r in enumerate(tube.http.routes) if r[0] == "GET" and r[1].endswith("/videos"))
    tube.http.routes[i] = ("GET", f"{youtube.API}/videos", lambda url, h, b: api_error(403, "forbidden")
                           if "processingDetails" in url else videos(url, h, b))
    assert ws.post()[0] == 0 and not ws.mp4.exists()


def test_states_are_asked_50_at_a_time():
    class Http:
        def __init__(self):
            self.urls = []

        def request(self, method, url, headers=None, body=None):
            self.urls.append(url)
            return js(200, {"items": []})
    h = Http()
    api = youtube.Api(h, now=lambda: 0, token={"refresh_token": "r", "access_token": ACCESS, "expires_at": 9e9})
    assert api.upload_states([f"v{i}" for i in range(51)]) == {} and len(h.urls) == 2
