"""src.titles（title スキルの材料。YMM4 版 P35〜P40）のテスト。yt-dlp は差し替え、ネットには出ない。"""
import json
from pathlib import Path

import pytest

from src import config, doctor, titles
from mini_env import ENVS

CH = "UCabcdefghijklmnopqrstuv"
CH2 = "UCzzzzzzzzzzzzzzzzzzzzzz"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENVS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(titles, "RETRY_WAIT_SEC", 0)


class Ws:
    def __init__(self, root: Path, monkeypatch):
        self.ws = root / "作業"
        self.ws.mkdir()
        self.packs = root / "packs"
        self.packs.mkdir()
        self.mp = monkeypatch
        monkeypatch.setenv(config.env_name("workspace_dir"), str(self.ws))
        monkeypatch.setenv(config.env_name("packs_dir"), str(self.packs))
        self.calls = []

    def pack(self, name, channel=None, guide=None):
        d = self.packs / name
        d.mkdir()
        data = {"version": 1, "name": name}
        if channel is not None:
            data["channel"] = channel
        (d / "pack.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        if guide:
            (d / guide).write_text("# 決まり\n", encoding="utf-8")
        return d

    def ytdlp(self, *results):
        """呼ばれるたびに results を順に返す（例外なら投げる）。"""
        seq = list(results)

        def fake(url):
            self.calls.append(url)
            r = seq.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        self.mp.setattr(titles, "run_ytdlp", fake)
        self.mp.setattr(titles, "ytdlp_command", lambda: ["yt-dlp"])

    def ref(self, key=CH):
        return self.ws / "titles" / key / titles.REF_NAME

    def past(self, key=CH):
        return titles.read_past(self.ws / "titles" / key / titles.PAST_NAME)

    def proposal(self, cands, recommended=1, topic="料理プラグインの紹介"):
        p = self.ws / "titles" / "案.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"version": 1, "topic": topic, "candidates": [{"title": t, "refs": [1]} for t in cands],
                                 "recommended": recommended}, ensure_ascii=False), encoding="utf-8")
        return str(p)


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    return Ws(tmp_path, monkeypatch)


ENTRIES = [
    {"id": "a", "title": "【マイクラ統合版】意外と知らない小ネタ3選！楽しすぎる生活サーバーも #shorts #マイクラ", "view_count": 12000},
    {"id": "b", "title": "新しい投稿 #shorts", "view_count": 8},
    {"id": "c", "title": "【マイクラ統合版鯖】リアルみたいな生活ができるサーバー！ #shorts", "view_count": 70000,
     "upload_date": "20250815"},
    {"id": "d", "title": "再生数の無い動画"},
    {"id": "e", "title": "ちょうど #shorts", "view_count": 5000},
]


# --- チャンネルの決め方 ---

@pytest.mark.parametrize("raw,key", [
    (CH, CH),
    (f"https://www.youtube.com/channel/{CH}/shorts", CH),
    ("@example_test", "@example_test"),
    ("https://www.youtube.com/@example_test/shorts", "@example_test"),
])
def test_parse_channel(raw, key):
    assert titles.parse_channel(raw) == key


@pytest.mark.parametrize("raw", ["", "よもぎ", "UCshort", "https://example.com/@abc"])
def test_parse_channel_rejects(raw):
    with pytest.raises(titles.RyousanError, match="読めません"):
        titles.parse_channel(raw)


def test_channel_from_pack_with_guide(ws):
    ws.pack("p", {"youtube_channel_id": CH, "min_views": 3000, "title_guide": "決まり.md"}, guide="決まり.md")
    c = titles.resolve_channel()
    assert (c.key, c.min_views, c.url) == (CH, 3000, f"https://www.youtube.com/channel/{CH}/shorts")
    assert c.guide == ws.packs / "p" / "決まり.md" and "素材パック p" in c.origin


def test_channel_guide_missing_is_error(ws):
    ws.pack("p", {"youtube_channel_id": CH, "title_guide": "無い.md"})
    with pytest.raises(titles.RyousanError, match="title_guide のファイルがありません"):
        titles.resolve_channel()


def test_no_channel_asks_then_remembers(ws, capsys):
    ws.pack("p", {"youtube_channel_id": "", "min_views": 5000})  # ひな形のまま
    ws.ytdlp(ENTRIES, ENTRIES)
    assert titles.main(["fetch"]) == 2
    assert "--channel で渡してください" in capsys.readouterr().err and not ws.calls
    assert titles.main(["fetch", "--channel", "https://www.youtube.com/@example_test"]) == 0
    assert ws.calls == ["https://www.youtube.com/@example_test/shorts"]
    assert ws.ref("@example_test").is_file()
    assert titles.main(["fetch"]) == 0  # 覚えたので尋ねない
    assert "作業フォルダに覚えたチャンネル" in capsys.readouterr().out


def test_guide_without_channel_id_is_used_with_given_channel(ws):
    ws.pack("p", {"youtube_channel_id": "", "title_guide": "決まり.md"}, guide="決まり.md")  # ひな形から作ったばかり
    assert titles.resolve_channel(channel=CH).guide == ws.packs / "p" / "決まり.md"
    assert titles.resolve_channel().guide == ws.packs / "p" / "決まり.md"  # 覚えたチャンネルでも


def test_two_packs_with_channel_ask_which(ws, capsys):
    ws.pack("a", {"youtube_channel_id": CH})
    ws.pack("b", {"youtube_channel_id": CH2})
    ws.ytdlp(ENTRIES)
    assert titles.main(["fetch"]) == 2
    assert "--pack" in capsys.readouterr().err
    assert titles.main(["fetch", "--pack", "b"]) == 0
    assert ws.calls == [f"https://www.youtube.com/channel/{CH2}/shorts"]


def test_channel_arg_does_not_overwrite_remembered(ws, capsys):
    ws.pack("p", {"youtube_channel_id": ""})
    saved = ws.ws / "titles" / "channel.json"
    saved.parent.mkdir(parents=True)
    before = json.dumps({"youtube_channel_id": CH, "min_views": 5000}, indent=2).encode() + b"\r\n"  # 前の版が Windows で書いた形
    saved.write_bytes(before)
    ws.ytdlp(ENTRIES, ENTRIES)
    assert titles.main(["fetch", "--channel", CH2]) == 0
    out = capsys.readouterr().out
    assert f"チャンネル: {CH2}（--channel で指定）" in out
    assert ws.calls == [f"https://www.youtube.com/channel/{CH2}/shorts"]
    assert saved.read_bytes() == before
    assert titles.main(["fetch"]) == 0
    assert f"チャンネル: {CH}（作業フォルダに覚えたチャンネル）" in capsys.readouterr().out


def test_channel_arg_is_not_remembered_when_a_pack_decides(ws, capsys):
    ws.pack("p", {"youtube_channel_id": CH})
    ws.ytdlp(ENTRIES)
    assert titles.main(["fetch", "--channel", CH2]) == 0
    assert "作業フォルダに覚えた" not in capsys.readouterr().out
    assert not (ws.ws / "titles" / "channel.json").exists()


def test_two_channels_keep_their_own_reference_and_past(ws, capsys):
    """パックの HT と --channel の別チャンネルを交互に流しても、参考・過去の案・覚えたチャンネルが混ざらない。"""
    ws.pack("p", {"youtube_channel_id": CH})
    other = [dict(e, id=e["id"] + "2", title="最強連盟 " + e["title"]) for e in ENTRIES]
    ws.ytdlp(ENTRIES, other)
    assert titles.main(["fetch"]) == 0
    assert titles.main(["fetch", "--channel", CH2]) == 0
    assert all("最強連盟" not in r["タイトル"] for r in titles.read_refs(ws.ref(CH)))
    assert all("最強連盟" in r["タイトル"] for r in titles.read_refs(ws.ref(CH2)))
    mine = ["【マイクラ統合版】" + t + " #shorts" for t in ("畑で野菜を育てる暮らし", "釣った魚を店で売る話",
                                                         "土地を買って家を建てた", "車で街を走り回る一日", "カジノで全財産を賭けた")]
    theirs = ["【最強連盟】" + t + " #shorts" for t in ("連盟の新しい拠点を公開", "最強の装備を集めてみた",
                                                    "ボス戦に全員で挑んだ結果", "隠し部屋の作り方", "冒険の途中で迷子になった")]
    capsys.readouterr()
    assert titles.main(["propose", ws.proposal(theirs, topic="連盟"), "--channel", CH2]) == 0
    assert f"チャンネル: {CH2}（--channel で指定）" in capsys.readouterr().out
    assert titles.main(["propose", ws.proposal(mine, topic="HT")]) == 0
    assert [p["topic"] for p in ws.past(CH)] == ["HT"] * 5
    assert [p["topic"] for p in ws.past(CH2)] == ["連盟"] * 5
    capsys.readouterr()
    assert titles.main(["propose", ws.proposal(theirs), "--channel", CH2, "--dry-run"]) == 3  # 自分のチャンネルの過去の案で止まる
    assert "に出した案と同じです" in capsys.readouterr().out
    assert titles.main(["propose", ws.proposal(theirs), "--dry-run"]) == 0  # HT の過去の案には無い
    assert not (ws.ws / "titles" / "channel.json").exists()


def test_bad_channel_in_pack_is_error(ws, capsys):
    ws.pack("p", {"youtube_channel_id": "よもぎ"})
    assert titles.main(["fetch"]) == 1
    assert "pack.json の channel" in capsys.readouterr().err


# --- 取得 ---

def test_fetch_writes_reference_and_trends(ws, capsys):
    ws.pack("p", {"youtube_channel_id": CH})
    ws.ytdlp(ENTRIES)
    assert titles.main(["fetch"]) == 0
    out = capsys.readouterr().out
    assert "取得総数: 5" in out and "5000 再生以上: 3" in out and "再生数不明（除外）: 1" in out
    assert "書き出しの【】: 【マイクラ統合版鯖】 1、【マイクラ統合版】 1" in out and "#shorts 3" in out
    refs = titles.read_refs(ws.ref())
    assert [(r["番号"], r["再生数"], r["並び順"], r["投稿日"]) for r in refs] == [
        ("1", "70000", "3", "2025-08-15"), ("2", "12000", "1", ""), ("3", "5000", "5", "")]  # しきい値ちょうどを含む
    assert refs[1]["URL"] == "https://www.youtube.com/shorts/a"


def test_fetch_retries_once_then_succeeds(ws, capsys):
    ws.pack("p", {"youtube_channel_id": CH})
    ws.ytdlp(titles.FetchFailed("YouTube に断られました"), ENTRIES)
    assert titles.main(["fetch"]) == 0
    assert len(ws.calls) == 2 and "取り直し: あり" in capsys.readouterr().out


def test_fetch_failure_keeps_saved_reference(ws, capsys):
    ws.pack("p", {"youtube_channel_id": CH})
    ws.ytdlp(ENTRIES)
    assert titles.main(["fetch"]) == 0
    before = ws.ref().read_bytes()
    net = titles.FetchFailed("YouTube につながりません（ネットにつながっているかを確かめてください）")
    ws.ytdlp(net, net)
    capsys.readouterr()
    assert titles.main(["fetch"]) == 3
    out = capsys.readouterr().out
    assert "YouTube につながりません" in out and "保存済みの参考（取得日時" in out and "3 本" in out
    assert ws.ref().read_bytes() == before


def test_fetch_failure_without_saved_reference(ws, capsys):
    ws.pack("p", {"youtube_channel_id": CH})
    nf = titles.FetchFailed("チャンネルのショートが見つかりません（…）")
    ws.ytdlp(nf)
    assert titles.main(["fetch"]) == 1
    assert len(ws.calls) == 1  # 見つからないときは取り直さない
    assert "保存済みの参考もありません" in capsys.readouterr().err


def test_fetch_without_ytdlp_gives_guide(ws, monkeypatch, capsys):
    ws.pack("p", {"youtube_channel_id": CH})
    monkeypatch.setattr(titles.shutil, "which", lambda name: None)
    monkeypatch.setattr(titles.importlib.util, "find_spec", lambda name: None)
    assert titles.main(["fetch"]) == 1
    assert "「setup して」" in capsys.readouterr().err


def test_ytdlp_prefers_venv_over_path(monkeypatch):
    monkeypatch.setattr(titles.shutil, "which", lambda name: "C:/bin/yt-dlp.exe")
    monkeypatch.setattr(titles.importlib.util, "find_spec", lambda name: object())
    cmd = titles.ytdlp_command()
    assert cmd == [titles.sys.executable, "-m", "yt_dlp", *titles.YTDLP_PLUGINS] and titles.ytdlp_where(cmd).startswith("venv: ")
    monkeypatch.setattr(titles.importlib.util, "find_spec", lambda name: None)
    cmd = titles.ytdlp_command()
    assert cmd == ["C:/bin/yt-dlp.exe", *titles.YTDLP_PLUGINS] and titles.ytdlp_where(cmd) == "PATH: C:/bin/yt-dlp.exe"


@pytest.mark.parametrize("err,head", [
    ("ERROR: [youtube:tab] UCx: Unable to download API page: <urlopen error [Errno 11001] getaddrinfo failed>",
     "YouTube につながりません"),
    ("ERROR: [youtube:tab] UCx: HTTP Error 404: Not Found", "チャンネルのショートが見つかりません"),
    ("ERROR: [youtube:tab] UCx/shorts: Unable to download API page: [WinError 10061] 対象のコンピューターによって拒否された"
     "ため、接続できませんでした。 (caused by TransportError('[WinError 10061] …'))", "YouTube につながりません"),
    ("ERROR: [youtube:tab] UCx: YouTube said: This channel does not exist.", "チャンネルのショートが見つかりません"),
    ("ERROR: Unable to download API page: HTTP Error 403: Forbidden (caused by urlopen error)", "YouTube に断られました"),
])
def test_explain(err, head):
    assert titles._explain(err).startswith(head)


# --- 案の検査と記録 ---

FIVE = [
    "【マイクラ統合版】長く遊んでも気づかない仕様3選！生活サーバーの紹介も #shorts #マイクラ",
    "【マイクラ統合版】料理が作れるサーバーがあるって知ってた！？ #shorts #マイクラ",
    "【マイクラ統合版鯖】料理の腕をみがける生活サーバー！ #shorts",
    "【マイクラ統合版】ごはん作りが楽しすぎる生活サーバー！！ #shorts #マイクラ",
    "【マイクラ統合版】この料理、ぜんぶサーバーで作れます #shorts #マイクラ",
]


@pytest.fixture()
def fetched(ws):
    ws.pack("p", {"youtube_channel_id": CH})
    ws.ytdlp(ENTRIES)
    assert titles.main(["fetch"]) == 0
    return ws


def test_propose_records_then_second_time_blocks(fetched, capsys):
    ws = fetched
    capsys.readouterr()
    assert titles.main(["propose", ws.proposal(FIVE, recommended=2)]) == 0
    out = capsys.readouterr().out
    assert "| 2（推奨） |" in out and "5 件を記録しました" in out
    past = ws.past()
    assert len(past) == 5 and [p["recommended"] for p in past] == [False, True, False, False, False]
    assert past[0]["topic"] == "料理プラグインの紹介"
    again = [FIVE[0].replace("！", "!"), "【マイクラ統合版】まったく別の新しい案 #shorts"]
    assert titles.main(["propose", ws.proposal(again)]) == 3
    out = capsys.readouterr().out
    assert "案 1:" in out and "に出した案と同じです" in out and "案 2:" not in out
    assert len(ws.past()) == 5  # 止めたら記録しない
    assert titles.main(["past"]) == 0
    assert "★" in capsys.readouterr().out


BAIT = [
    "【マイクラ統合版】99%の人が知らない最強の裏技3選！ #shorts #マイクラ",
    "【マイクラ統合版】最強すぎて運営に消された神アイテム #shorts #マイクラ",
    "【マイクラ統合版】絶対に押してはいけないボタンを押した結果… #shorts",
    "【マイクラ統合版】知らないと100%損する10選！ #shorts #マイクラ",
    "【マイクラ統合版】ダイヤ1億個もらえるサーバーが実在した #shorts #マイクラ",
]


def test_propose_passes_bait_titles(fetched, capsys):
    """釣りの型・中身と無関係の煽りは止めない（YMM4 版 P40）。"""
    ws = fetched
    assert titles.main(["propose", ws.proposal(BAIT)]) == 0
    assert "5 件を記録しました" in capsys.readouterr().out


def test_propose_blocks_copy_and_near_copy_of_reference(fetched, capsys):
    ws = fetched
    copy = "【マイクラ統合版】意外と知らない小ネタ3選！楽しすぎる生活サーバーも #shorts"
    near = "【マイクラ統合版】意外と知らない小ネタ3選!!楽しすぎる生活サーバーもね"
    assert titles.main(["propose", ws.proposal([copy, near])]) == 3
    out = capsys.readouterr().out
    assert "案 1: 参考 2 の丸写しです" in out and "案 2: 参考 2 とほぼ同じです" in out


def test_propose_other_checks(fetched, capsys):
    ws = fetched
    long = "【マイクラ統合版】" + "あ" * 90 + " #shorts"
    p = ws.proposal([FIVE[0], FIVE[0] + " #追加", long, "#shorts #マイクラ"])
    d = json.loads(Path(p).read_text(encoding="utf-8"))
    d["candidates"][0]["refs"] = [99]
    Path(p).write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    assert titles.main(["propose", p]) == 3
    out = capsys.readouterr().out
    assert "案 1: 参考の番号 99 は参考.tsv にありません" in out
    assert "案 2: 案 1 と同じです" in out  # ハッシュタグの違いだけ
    assert "案 3: ハッシュタグ込みで 107 字" in out
    assert "案 4: 本文がありません" in out


def test_propose_dry_run_and_bad_input(fetched, capsys):
    ws = fetched
    assert titles.main(["propose", ws.proposal(FIVE), "--dry-run"]) == 0
    assert ws.past() == []
    bad = ws.ws / "titles" / "壊れ.json"
    bad.write_text("{", encoding="utf-8")
    assert titles.main(["propose", str(bad)]) == 1
    assert titles.main(["propose", ws.proposal(FIVE, recommended=6)]) == 1
    assert "recommended" in capsys.readouterr().err


def uploaded(ws, key=CH):
    return ws.ws / "titles" / key / titles.UPLOADED_NAME


def test_fetch_keeps_every_channel_title_for_the_duplicate_check(fetched, capsys):
    vids, at = titles.read_uploaded(uploaded(fetched))
    assert [v["title"] for v in vids] == [titles._clean(e["title"]) for e in ENTRIES]  # 5000 再生未満・再生数不明も
    assert vids[1]["url"] == "https://www.youtube.com/shorts/b" and at


def test_propose_blocks_title_already_on_the_channel(fetched, capsys):
    """過去の案に無くても、チャンネルに上がっているタイトル（参考に入らない少ない再生数の動画も）と同じ・ほぼ同じなら止める。"""
    ws = fetched
    assert ws.past() == []
    same = "新しい投稿 #shorts #マイクラ"           # 8 再生の動画と本文が同じ
    near = "再生数の無い動画だよ"                      # 再生数の取れない動画とほぼ同じ
    copy = "【マイクラ統合版】意外と知らない小ネタ3選！楽しすぎる生活サーバーも #shorts"  # 参考 2 にもある
    capsys.readouterr()
    assert titles.main(["propose", ws.proposal([same, near, copy, FIVE[0]]), "--dry-run"]) == 3
    out = capsys.readouterr().out
    assert "被りの検査: 参考 3 本・チャンネルのタイトル 5 本（取得日時 " in out
    assert "案 1: チャンネルに上がっている動画と同じです（新しい投稿 #shorts・https://www.youtube.com/shorts/b）" in out
    assert "案 2: チャンネルに上がっている動画とほぼ同じです（似ている度 0.89: 再生数の無い動画" in out
    assert "案 3: 参考 2 の丸写しです" in out and "案 3: チャンネル" not in out  # 参考と同じ動画は 1 回だけ言う
    assert "案 4:" not in out and ws.past() == []


def test_propose_without_channel_title_list_warns_and_still_checks_past(fetched, capsys):
    """この版より前の fetch しか流していない作業フォルダ（一覧が無い）でも止まらず、過去の案とは今どおり比べる。"""
    ws = fetched
    uploaded(ws).unlink()
    assert titles.main(["propose", ws.proposal(FIVE)]) == 0
    out = capsys.readouterr().out
    assert "チャンネルのタイトルの一覧が無いので、チャンネルに上がっている動画とは比べていません" in out
    assert titles.main(["propose", ws.proposal(["新しい投稿 #shorts", FIVE[1]]), "--dry-run"]) == 3
    out = capsys.readouterr().out
    assert "案 1:" not in out and "案 2:" in out and "に出した案と同じです" in out


def test_failed_fetch_keeps_the_last_channel_title_list(fetched, capsys):
    ws = fetched
    before = uploaded(ws).read_bytes()
    net = titles.FetchFailed("YouTube につながりません（ネットにつながっているかを確かめてください）")
    ws.ytdlp(net, net)
    assert titles.main(["fetch"]) == 3
    assert uploaded(ws).read_bytes() == before
    capsys.readouterr()
    assert titles.main(["propose", ws.proposal(["新しい投稿 #shorts"]), "--dry-run"]) == 3
    assert "チャンネルに上がっている動画と同じです" in capsys.readouterr().out


def test_broken_channel_title_list_is_error(fetched, capsys):
    ws = fetched
    uploaded(ws).write_text("{", encoding="utf-8")
    assert titles.main(["propose", ws.proposal(FIVE), "--dry-run"]) == 1
    assert "チャンネルのタイトルの一覧が壊れています" in capsys.readouterr().err


def test_propose_needs_reference(ws, capsys):
    ws.pack("p", {"youtube_channel_id": CH})
    assert titles.main(["propose", ws.proposal(FIVE)]) == 1
    assert "先に fetch" in capsys.readouterr().err


def test_body_and_norm():
    t = "【マイクラ統合版】小ネタ３選！ #shorts ＃マイクラ"
    assert titles.body(t) == "【マイクラ統合版】小ネタ３選！"
    assert titles.hashtags(t) == ["#shorts", "＃マイクラ"]
    assert titles.norm(t) == "マイクラ統合版小ネタ3選" and titles.norm(t, True) == "小ネタ3選"


# --- setup の点検 ---

def test_doctor_reports_ytdlp(monkeypatch):
    monkeypatch.setattr(titles, "ytdlp_command", lambda: (_ for _ in ()).throw(titles.RyousanError("x")))
    row = doctor.check_ytdlp()
    assert row["status"] == "warn" and "「setup して」" in row["fix"] and "winget" not in row["fix"]
    monkeypatch.setattr(titles, "ytdlp_command", lambda: ["C:/venv/Scripts/python.exe", "-m", "yt_dlp"])
    monkeypatch.setattr(titles, "ytdlp_version", lambda: "2026.10.26")
    row = doctor.check_ytdlp()
    assert row["status"] == "ok" and row["detail"] == "2026.10.26（venv: C:/venv/Scripts/python.exe -m yt_dlp）"
    monkeypatch.setattr(titles, "ytdlp_version", lambda: None)
    row = doctor.check_ytdlp()
    assert row["status"] == "warn" and "最新に上げます" in row["fix"]
