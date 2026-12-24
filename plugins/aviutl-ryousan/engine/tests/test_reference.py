"""参考ショートの探索（src.reference。決定 P27・P31）のテスト。yt-dlp・ffmpeg は偽物に差し替える。"""
import datetime as dt
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from src import config, reference as ref

TODAY = dt.date(2026, 11, 22)
O = ref.Opts(sleep=0, list_workers=1)


# --- 数・ID ---

@pytest.mark.parametrize("raw,want", [
    (12345, 12345), (12345.0, 12345), ("12,345", 12345), ("12,345 views", 12345), ("1.2万 回視聴", 12000),
    ("3億", 300000000), ("4千", 4000), ("3.4M", 3400000), ("11K views", 11000), ("2k", 2000), ("980 回視聴", 980),
    (None, None), ("", None), ("不明", None), (True, None), (-1, None)])
def test_to_count(raw, want):
    assert ref.to_count(raw) == want


@pytest.mark.parametrize("raw,want", [
    ("AbCdEfGh_01", "AbCdEfGh_01"), ("https://www.youtube.com/shorts/AbCdEfGh_01", "AbCdEfGh_01"),
    ("https://youtu.be/AbCdEfGh_01?si=x", "AbCdEfGh_01"), ("https://www.youtube.com/watch?v=AbCdEfGh_01&t=3", "AbCdEfGh_01"),
    ("abc", None), ("", None)])
def test_video_id(raw, want):
    assert ref.video_id(raw) == want


# --- 絞り込み ---

def _e(**kw):
    return {"id": "aaaaaaaaaaa", "title": "マイクラの小ネタ", "duration": 30} | kw


def test_early_reason_length_and_exclusions():
    ex, seen = {"exexexexexe"}, {"seenseenxxx"}
    assert ref.early_reason(_e(), ex, seen, O, need_duration=True) is None
    assert ref.early_reason(_e(duration=61), ex, seen, O, True) == "長さ 61 秒"
    assert ref.early_reason(_e(duration=60), ex, seen, O, True) is None
    assert ref.early_reason(_e(duration=14), ex, seen, O, True) == "長さ 14 秒"
    assert ref.early_reason(_e(duration=None), ex, seen, O, True) == "長さ不明"
    assert ref.early_reason(_e(duration=None), ex, seen, O, False) is None
    assert ref.early_reason(_e(id="exexexexexe"), ex, seen, O, True) == "既存の参考"
    assert ref.early_reason(_e(id="seenseenxxx"), ex, seen, O, True) == "見せた本"
    assert ref.early_reason(_e(title="Cooking video"), ex, seen, O, True) == "マイクラ以外"
    # 一覧の題は自動翻訳のことがあるので、言語は詳細でだけ見る
    assert ref.early_reason(_e(title="Minecraft trick"), ex, seen, O, True) is None
    assert ref.early_reason(_e(title="Minecraft trick"), ex, seen, O, True, check_lang=True) == "日本語でない"


def test_growth_uses_median_and_falls_back_to_subs():
    st = {"median": 1000, "n_shorts": 10, "subs": 500}
    assert ref.growth(5000, st, 8) == (5.0, 10.0)
    assert ref.growth(5000, st | {"n_shorts": 7}, 8) == (None, 10.0)  # 本数が少なく中央値を基準にしない
    assert ref.growth(5000, None, 8) == (None, None)
    assert ref.growth_reason(9999, 50.0, None, O) == "再生 9999"
    assert ref.growth_reason(20000, 1.9, None, O) == "中央値比 1.9"
    assert ref.growth_reason(20000, 2.0, None, O) is None
    assert ref.growth_reason(20000, None, 0.5, O) == "基準なし・登録者比 < 1"
    assert ref.growth_reason(20000, None, None, O) == "基準なし・登録者比 < 1"
    assert ref.growth_reason(20000, None, 3.0, O) is None


def test_channel_stat_skips_unknown_views():
    r = {"channel_follower_count": "1.5万", "entries": [{"id": f"v{i:010d}", "view_count": v}
                                                        for i, v in enumerate([100, 200, None, 300, "1.2万"])]}
    st, es = ref.channel_stat(r, "ch")
    assert st == {"channel": "ch", "subs": 15000, "n_shorts": 4, "median": 250.0} and len(es) == 4
    st, es = ref.channel_stat({"_error": "x"}, "ch")
    assert st["median"] is None and st["subs"] is None and es == []


def test_detail_reason():
    m = {"id": "aaaaaaaaaaa", "title": "マイクラの小ネタ", "duration": 30, "upload_date": "20260101",
         "live_status": "not_live", "availability": "public"}
    assert ref.detail_reason(m, set(), set(), O, TODAY) is None
    assert ref.detail_reason(m | {"upload_date": "20231101"}, set(), set(), O, TODAY).startswith("古い")
    assert ref.detail_reason(m | {"live_status": "is_live"}, set(), set(), O, TODAY) == "ライブ"
    assert ref.detail_reason(m | {"availability": "needs_auth"}, set(), set(), O, TODAY) == "公開でない（needs_auth）"
    assert ref.detail_reason(m | {"duration": 75}, set(), set(), O, TODAY) == "長さ 75 秒"
    assert ref.detail_reason(m | {"title": "Minecraft tips"}, set(), set(), O, TODAY) == "日本語でない"


def test_make_record_scores_growth():
    m = {"id": "aaaaaaaaaaa", "title": "マイクラ サーバー 紹介", "duration": 30, "view_count": 100000,
         "channel_follower_count": 1000, "description": "VOICEVOX:ずんだもん", "upload_date": "20260101"}
    r = ref.make_record(m, "UCx", {"median": 1000, "n_shorts": 20}, "検索: x")
    assert r["ratio_median"] == 100.0 and r["ratio_subs"] == 100.0 and r["small_channel_spike"]
    assert r["synth_voice_hint"] == ["VOICEVOX", "ずんだもん"] and "サーバー" in r["genre_hint"]
    assert r["auto_score"] == 2.5 and r["url"] == "https://www.youtube.com/shorts/aaaaaaaaaaa"


# --- 判定 ---

def _judge(overall=8, reliant="いいえ", score=8, share=7):
    return {"edit": {"cut": 7, "caption": 7, "visual": 7, "motion": 0, "structure": 8, "overall": overall},
            "edit_evidence": "1〜3 コマ目で…", "topic": {"share": share, "reliant": reliant},
            "topic_evidence": "素の録画では…", "score": score, "reason": "構成が…"}


@pytest.mark.parametrize("kw,usable", [({}, True), ({"overall": 7}, True), ({"overall": 6}, False),
                                       ({"reliant": "はい"}, False), ({"reliant": "不明"}, True)])
def test_engine_decides_usable(kw, usable):
    j, why = ref.parse_judge(_judge(**kw))
    assert why == "" and j["usable"] is usable


@pytest.mark.parametrize("d,why", [
    ("使える", "判定が { } の形ではない"),
    ({"edit": {}}, "edit か topic が無い"),
    (_judge() | {"edit": _judge()["edit"] | {"cut": "速い"}}, "edit.cut"),
    (_judge(overall=0), "edit.overall"),
    (_judge(score=11), "score"),
    (_judge(score=True), "score"),
    (_judge(share=-1), "topic.share"),
    (_judge(reliant="多少"), "topic.reliant"),
    (_judge() | {"reason": " "}, "reason"),
])
def test_parse_judge_rejects(d, why):
    j, err = ref.parse_judge(d)
    assert j is None and why in err


# --- 偽の YouTube と判定 ---

def _vid(n: int) -> str:
    return f"vid{n:08d}"


class FakeYT:
    """チャンネル c0..c{n-1}。各チャンネルに伸びた本 1 本（検索に出る）と、普通の本 10 本。"""

    def __init__(self, n=8, titles=None, empty=False, broken=(), long=(), fail_dl=()):
        self.n, self.empty, self.broken, self.long, self.fail_dl = n, empty, set(broken), set(long), set(fail_dl)
        self.titles = titles or {}
        self.downloads = []

    def _title(self, i):
        return self.titles.get(i, f"マイクラ 小ネタ {i}")

    def search(self, q, n):
        if self.empty:
            return {"entries": []}
        return {"entries": [{"id": _vid(i), "title": self._title(i), "duration": 30, "view_count": 100000 - i * 1000,
                             "channel_id": f"c{i}", "channel": f"ch{i}"} for i in range(self.n)]}

    def hashtag_shorts(self, tag, n):
        return {"_error": "このテストではハッシュタグは失敗する"}

    def channel_shorts(self, cid, n):
        i = int(cid[1:])
        return {"channel_follower_count": 5000,
                "entries": [{"id": f"c{i}x{k:07d}", "title": "普通の本", "view_count": 1000} for k in range(10)]
                + [{"id": _vid(i), "title": self._title(i), "view_count": 100000 - i * 1000}]}

    def video(self, vid):
        if vid in self.broken:
            return {"_error": "yt-dlp が失敗しました。yt-dlp: ERROR: [youtube] x: Video unavailable"}
        i = int(vid[3:])
        return {"id": vid, "title": self._title(i), "duration": 75 if vid in self.long else 30,
                "view_count": 100000 - i * 1000, "channel_id": f"c{i}", "channel": f"ch{i}",
                "channel_follower_count": 5000, "upload_date": "20260901", "live_status": "not_live",
                "availability": "public", "description": ""}

    def download(self, vid, out_dir: Path):
        self.downloads.append(vid)
        if vid in self.fail_dl:
            return None
        out_dir.mkdir(parents=True, exist_ok=True)
        p = out_dir / f"{vid}.mp4"
        p.write_bytes(b"mp4")
        return p


def fake_probe(mp4):
    return {"duration": 30.0, "width": 720, "height": 1280, "has_audio": True}


def fake_sheet(mp4, dur, out_dir):
    p = out_dir / "sheet.jpg"
    p.write_bytes(b"jpg")
    return p


def _deps(yt):
    return ref.Deps(yt=yt, today=TODAY, sheet=fake_sheet, probe=fake_probe, cuts=lambda mp4: 9)


GOOD = {i: f"マイクラ 小ネタ 良い編集 {i}" for i in (1, 3, 4, 6, 7)}


def _write(out, **over):
    """判定を書く。題に「良」があれば使える、無ければ使えない。over で本ごとに替える（None なら書かない）。"""
    doc = {r["id"]: _judge() if "良" in r["title"] else _judge(overall=4, score=3) for r in out["pending"]}
    doc = {k: v for k, v in (doc | over).items() if v is not None}
    (Path(out["run_dir"]) / ref.JUDGE_FILE).write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def _opts(**kw):
    return ref.Opts(**{**O.__dict__, **kw})


def _round(yt, base, o=O, **over):
    rc, out = ref.find(o, _deps(yt), base)
    out["run"] = _unique(base, out)
    _write(out, **over)
    rc, res, judged = ref.pick(out["run"], base)
    return rc, out, res


def _unique(base, out):
    """回の名前は秒までなので、テストの中で続けて流した回が重ならないよう番号に替える。"""
    old = Path(out["run_dir"])
    name = f"20261122-{len(list((base / 'runs').iterdir())):06d}"
    out["run_dir"] = str(old.rename(base / "runs" / name))
    return name


def test_find_prepares_sheets_without_showing_numbers(tmp_path):
    rc, out = ref.find(_opts(max_judge=4), _deps(FakeYT(n=10, titles=GOOD)), tmp_path)
    assert rc == 0 and [r["id"] for r in out["pending"]] == [_vid(i) for i in range(4)]
    assert all(Path(r["sheet"]).is_file() and r["cuts"] == 9 for r in out["pending"])
    text = ref.render_pending(out)
    assert "カットの数: 9 回" in text and f"reference pick {out['run']}" in text and "reference_judge.md" in text
    # 再生数・伸び・チャンネルは、判定が引きずられるので出さない
    assert not any(w in text for w in ("再生", "倍", "100,000", "100000", "ch0"))
    assert not (tmp_path / "shown.jsonl").exists()


def test_pick_shows_picks_then_excludes_them_next_time(tmp_path):
    yt = FakeYT(n=10, titles=GOOD)
    rc, out, res = _round(yt, tmp_path, _opts(want=3, max_judge=6))
    assert rc == 0, res["notes"]
    first = [p["id"] for p in res["picks"]]
    assert first == [_vid(1), _vid(3), _vid(4)] and {p["kind"] for p in res["picks"]} == {"推し"}
    shown = [json.loads(x) for x in (tmp_path / "shown.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [s["id"] for s in shown] == first and {s["by"] for s in shown} == {"claude"}
    text = (Path(out["run_dir"]) / "候補.md").read_text(encoding="utf-8")
    assert "音は見ていない" in text and "1〜3 コマ目で…" in text and "カットの数: 9 回" in text
    # 使えない本の mp4 は消し、推しの mp4 は観察用に残す
    assert not (tmp_path / "videos" / _vid(0)).exists() and (tmp_path / "videos" / _vid(1) / f"{_vid(1)}.mp4").is_file()

    rc, out2 = ref.find(_opts(want=3, max_judge=6), _deps(yt), tmp_path)
    ids = {r["id"] for r in out2["pending"]}
    assert not ids & {_vid(i) for i in range(6)} and {_vid(6), _vid(7)} <= ids  # 見せた本・判定済みの本は出さない


def test_pick_twice_does_not_record_twice(tmp_path):
    rc, out, res = _round(FakeYT(n=5, titles=GOOD), tmp_path)
    before = (tmp_path / "shown.jsonl").read_bytes()
    rc2, res2, judged = ref.pick(out["run"], tmp_path)
    assert (rc2, res2["picks"]) == (rc, res["picks"]) and (tmp_path / "shown.jsonl").read_bytes() == before
    assert res["picks"][0]["title"] in ref.render(res2, judged, tmp_path)


def test_extra_picks_are_carried_over_without_rejudging(tmp_path):
    yt = FakeYT(n=5, titles=GOOD)
    o = _opts(want=1, min_show=1)
    rc, out, res = _round(yt, tmp_path, o)
    assert [p["id"] for p in res["picks"]] == [_vid(1)]
    rc, out = ref.find(o, _deps(yt), tmp_path)
    assert out["pending"] == [] and out["carried"] == [_vid(3), _vid(4)]
    assert "まだ見せていない本が 2 本" in ref.render_pending(out)
    rc, res, _ = ref.pick(_unique(tmp_path, out), tmp_path)  # 判定待ちが無ければ、判定のファイルは要らない
    assert rc == 0 and [p["id"] for p in res["picks"]] == [_vid(3)]


@pytest.mark.parametrize("over,why", [
    ({_vid(1): None}, "判定が無い"), ({_vid(1): _judge(score=99)}, "score"), ({"zzzzzzzzzzz": _judge()}, "判定待ちに無い ID")])
def test_pick_stops_without_recording_when_a_judgement_is_wrong(tmp_path, over, why):
    rc, out = ref.find(O, _deps(FakeYT(n=4, titles=GOOD)), tmp_path)
    with pytest.raises(ref.RyousanError, match="判定がありません"):
        ref.pick(out["run"], tmp_path)
    _write(out, **over)
    with pytest.raises(ref.RyousanError, match=why):
        ref.pick(out["run"], tmp_path)
    assert not (tmp_path / "shown.jsonl").exists() and not (tmp_path / "judge.json").exists()
    _write(out)
    assert ref.pick(out["run"], tmp_path)[1]["picks"]  # 直せば続きから進む


@pytest.mark.parametrize("run", ["20200101-000000", "../videos", ""])
def test_pick_unknown_run(tmp_path, run):
    with pytest.raises(ref.RyousanError, match="判定待ちの回がありません"):
        ref.pick(run, tmp_path)


def test_find_with_zero_search_results(tmp_path):
    rc, out = ref.find(O, _deps(FakeYT(empty=True)), tmp_path)
    assert rc == 3 and out["pending"] == [] and "検索結果が 0 件" in out["notes"][0]
    assert not (tmp_path / "runs").exists()


def test_find_drops_deleted_long_and_undownloadable(tmp_path):
    yt = FakeYT(n=8, titles=GOOD, broken=[_vid(1)], long=[_vid(3)], fail_dl=[_vid(4)])
    deps = _deps(yt)
    deps.sheet = lambda mp4, dur, d: None if d.name == _vid(5) else fake_sheet(mp4, dur, d)
    rc, out = ref.find(O, deps, tmp_path)
    why = {d["id"]: (d["stage"], d["why"]) for d in out["dropped"]}
    assert why[_vid(1)] == ("詳細", "yt-dlp が失敗しました。yt-dlp: ERROR: [youtube] x: Video unavailable")
    assert why[_vid(3)] == ("詳細", "長さ 75 秒")
    assert why[_vid(4)][0] == "取得" and why[_vid(5)] == ("取得", "コマ画像を作れない")
    assert [r["id"] for r in out["pending"]] == [_vid(0), _vid(2), _vid(6), _vid(7)]


def test_pick_fills_with_best_rejected_when_few_picks(tmp_path):
    rc, out, res = _round(FakeYT(n=6, titles={2: "マイクラ 小ネタ 良い編集 2"}), tmp_path,
                          **{_vid(4): _judge(overall=6, score=6)})
    assert rc == 2 and [p["kind"] for p in res["picks"]] == ["推し", "補い", "補い"]
    assert [p["id"] for p in res["picks"]][:2] == [_vid(2), _vid(4)] and "補いとして足しました" in " ".join(res["notes"])
    assert (tmp_path / "videos" / _vid(4)).is_dir()  # 見せた本の mp4 は残す


def test_exclude_list_and_own_search_file(tmp_path):
    terms = ref.search_terms(tmp_path)
    # 公開のリポジトリなので、既定の除外は空（各自の references/search.json に足す）
    assert terms["exclude"] == set() and len(terms["queries"]) == 12 and len(terms["hashtags"]) == 6
    (tmp_path / "search.json").write_text(json.dumps({"queries": ["マイクラ 建築"], "exclude": [
        "https://www.youtube.com/shorts/" + _vid(0)]}), encoding="utf-8")
    terms = ref.search_terms(tmp_path)
    assert terms["queries"] == ["マイクラ 建築"] and len(terms["hashtags"]) == 6
    assert terms["exclude"] == {_vid(0)}
    rc, out = ref.find(O, _deps(FakeYT(n=3)), tmp_path)
    assert _vid(0) not in [r["id"] for r in out["pending"]]
    assert ("種", "既存の参考") in {(d["stage"], d["why"]) for d in out["dropped"] if d["id"] == _vid(0)}


def test_criteria_name_the_genre_and_no_specific_video():
    text, sha = ref.load_criteria("料理")
    assert "分野: 料理" in text and "{genre}" not in text and sha != ref.load_criteria()[1]
    assert not re.search(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{11}(?![A-Za-z0-9_-])", text.replace("topic_evidence", ""))
    sample = json.loads(re.search(r"```json\n(.*?)```", text, re.S).group(1))
    assert ref.parse_judge(next(iter(sample.values())))[1] == ""  # 基準に載せた書き方の例が、検査を通る


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg が無い")
def test_count_cuts_and_sheet_on_a_real_video(tmp_path):
    p = tmp_path / "v.mp4"
    parts = "".join(f"color=c={c}:s=180x320:d=2:r=30[c{i}];" for i, c in enumerate(["red", "blue", "white"]))
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-filter_complex", parts + "[c0][c1][c2]concat=n=3[v]", "-map", "[v]",
                    "-pix_fmt", "yuv420p", str(p)], check=True)
    assert ref.count_cuts(p) == 2
    assert ref.contact_sheet(p, 6.0, tmp_path / "out").is_file()
    assert ref.count_cuts(tmp_path / "無い.mp4") is None


# --- 利用者の判定と集計 ---

def test_verdicts_mark_seen_and_tally_precision(tmp_path):
    rc, out, res = _round(FakeYT(n=10, titles=GOOD), tmp_path)
    ids = [p["id"] for p in res["picks"]]
    ref.record_verdict(tmp_path, ref.short_url(ids[0]), "良い", "字幕のテンポが良い")
    ref.record_verdict(tmp_path, ids[1], "ダメ", "シンプルに編集の質が低い")
    ref.record_verdict(tmp_path, ids[2], "good", "")
    ref.record_verdict(tmp_path, ids[1], "良い", "見直したら良い")  # 新しい判定が勝つ
    ref.record_verdict(tmp_path, "zzzzzzzzzzz", "ダメ", "題材の力で伸ばしている")
    with pytest.raises(ref.RyousanError, match="良い」か「ダメ"):
        ref.record_verdict(tmp_path, ids[0], "まあまあ", "")
    with pytest.raises(ref.RyousanError, match="ID か URL"):
        ref.record_verdict(tmp_path, "xyz", "良い", "")
    t = ref.tally(tmp_path)
    assert t["kinds"]["推し"] == {"良い": 3, "ダメ": 0, "未判定": len(ids) - 3}
    assert len(t["outside"]) == 1 and "zzzzzzzzzzz" in ref.seen_ids(tmp_path)
    text = ref.stats_text(t)
    assert "**推しの当たり: 3/3（100%）**" in text and "シンプルに編集の質が低い" not in text
    assert "見直したら良い" in text and "候補として見せていない本の判定: 1 本" in text


def test_stats_without_records(tmp_path):
    assert "推しの当たり: まだ判定が無い" in ref.stats_text(ref.tally(tmp_path))


def test_old_gemini_records_do_not_mix_into_the_hit_rate(tmp_path):
    (tmp_path / "shown.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in [
        {"id": "oldoldoldo1", "kind": "推し", "gemini": "使える", "run": "a"},
        {"id": "oldoldoldo2", "kind": "伸びの順", "gemini": None, "run": "a"}]), encoding="utf-8")
    ref.record_verdict(tmp_path, "oldoldoldo1", "良い", "")
    t = ref.tally(tmp_path)
    assert t["kinds"][ref.OLD_KIND] == {"良い": 1, "ダメ": 0, "未判定": 1} and t["kinds"]["推し"]["良い"] == 0
    assert "推しの当たり: まだ判定が無い" in ref.stats_text(t)
    assert "oldoldoldo2" in ref.seen_ids(tmp_path)  # 前に見せた本は、これからも出さない


def test_cli_verdict_and_stats_use_workspace(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(config.env_name("workspace_dir"), str(tmp_path))
    assert ref.main(["verdict", "AbCdEfGh_01", "良い", "簡素だが良い"]) == 0
    assert ref.main(["stats"]) == 0
    out = capsys.readouterr().out
    assert "記録しました: AbCdEfGh_01 良い（簡素だが良い）" in out
    assert (tmp_path / "references" / "verdicts.jsonl").is_file()
    assert ref.main(["verdict", "AbCdEfGh_01", "微妙"]) == 1


def test_yt_cache_and_errors(tmp_path):
    calls = []

    def runner(args, timeout):
        calls.append(args)
        if "bad" in args[-1]:
            return 1, b"", "ERROR: [youtube] bad: Private video"
        return 0, json.dumps({"entries": [{"id": "aaaaaaaaaaa", "view_count": 1}]}).encode(), ""

    yt = ref.YT(tmp_path, sleep=0, runner=runner)
    assert yt.search("マイクラ", 5)["entries"][0]["id"] == "aaaaaaaaaaa"
    yt.search("マイクラ", 5)
    assert len(calls) == 1  # キャッシュ
    assert "--extractor-args" not in calls[0]  # 一覧は既定の言語
    r = yt.video("bad")
    assert r["_error"].startswith("yt-dlp が失敗しました。yt-dlp: ERROR: [youtube] bad: Private video")
    assert calls[-1][3:5] == ["--extractor-args", "youtube:lang=ja"]  # 詳細だけ日本語
    yt.video("bad")
    assert len(calls) == 3  # 失敗はキャッシュしない
    assert ref.YT(tmp_path, fresh=True, sleep=0, runner=runner).search("マイクラ", 5) and len(calls) == 4


def test_yt_stops_after_bot_check(tmp_path):
    calls = []

    def runner(args, timeout):
        calls.append(args)
        return 1, b"", "ERROR: [youtube] aaaaaaaaaaa: ログインして bot ではないことを確認してください"

    yt = ref.YT(tmp_path, sleep=0, runner=runner)
    assert yt.video("aaaaaaaaaaa") == {"_error": ref.BLOCKED} and yt.blocked
    assert yt.video("bbbbbbbbbbb") == {"_error": ref.BLOCKED}
    assert yt.download("ccccccccccc", tmp_path / "v") is None
    assert len(calls) == 1  # 止まったあとは問い合わせない


def test_lists_without_views_are_not_cached(tmp_path):
    views = [None]

    def runner(args, timeout):
        return 0, json.dumps({"entries": [{"id": "aaaaaaaaaaa", "view_count": views[0]}]}).encode(), ""

    yt = ref.YT(tmp_path, sleep=0, runner=runner)
    assert yt.channel_shorts("UCx", 5)["entries"][0]["view_count"] is None
    views[0] = 5300
    assert yt.channel_shorts("UCx", 5)["entries"][0]["view_count"] == 5300  # 直ったら取り直す
    views[0] = 1
    assert yt.channel_shorts("UCx", 5)["entries"][0]["view_count"] == 5300  # 取れた一覧はキャッシュを使う


def test_find_explains_when_no_channel_has_views(tmp_path):
    yt = FakeYT(n=4, titles=GOOD)
    whole = yt.channel_shorts
    yt.channel_shorts = lambda cid, n: {"entries": [e | {"view_count": None} for e in whole(cid, n)["entries"]]}
    rc, out = ref.find(O, _deps(yt), tmp_path)
    assert ref.NO_BASE in out["notes"] and rc in (2, 3)
    rc, out = ref.find(O, _deps(FakeYT(n=4, titles=GOOD)), tmp_path)
    assert ref.NO_BASE not in out["notes"]
    rc, out = ref.find(O, _deps(FakeYT(n=2, titles={0: "料理 0", 1: "料理 1"})), tmp_path)
    assert out["funnel"]["再生の基準が取れたチャンネル"] == "0/0" and ref.NO_BASE not in out["notes"]  # 種が 1 本も残らない回


class BlockingYT(FakeYT):
    """2 本目の詳細で bot の確認を求められる。"""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.blocked = False
        self.after_block = 0

    def video(self, vid):
        if self.blocked:
            self.after_block += 1
            return {"_error": ref.BLOCKED}
        if vid == _vid(1):
            self.blocked = True
            return {"_error": ref.BLOCKED}
        return super().video(vid)

    def download(self, vid, out_dir):
        return None if self.blocked else super().download(vid, out_dir)


def test_find_stops_and_explains_when_youtube_asks_for_bot_check(tmp_path):
    yt = BlockingYT(n=6, titles=GOOD)
    rc, out = ref.find(O, _deps(yt), tmp_path)
    assert out["notes"][0] == ref.BLOCKED and yt.after_block == 0 and yt.downloads == []
    assert rc == 3 and out["pending"] == []


def test_judged_videos_do_not_use_up_the_detail_budget(tmp_path):
    yt = FakeYT(n=10, titles=GOOD)
    o = _opts(want=3, detail=6)
    _round(yt, tmp_path, o)
    rc, out = ref.find(o, _deps(yt), tmp_path)
    assert {d["id"] for d in out["dropped"] if d["why"] == "判定済み"} == {_vid(0), _vid(2), _vid(5)}
    assert [r["id"] for r in out["pending"]][:2] == [_vid(6), _vid(7)]  # 枠の 6 本は新しい本に回る


def test_cli_find_and_pick(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(config.env_name("workspace_dir"), str(tmp_path))
    monkeypatch.setattr(ref, "make_deps", lambda o, base: _deps(FakeYT(n=5, titles=GOOD)))
    assert ref.main(["find"]) == 0
    text = capsys.readouterr().out
    run = re.search(r"回の名前: (\S+?)）", text).group(1)
    assert ref.main(["pick", run]) == 1 and "判定がありません" in capsys.readouterr().out
    _write({"run_dir": str(tmp_path / "references" / "runs" / run),
            "pending": [{"id": _vid(i), "title": GOOD.get(i, "")} for i in range(5)]})
    assert ref.main(["pick", run]) == 0
    assert "推し（Claude がコマ画像を見て「使える」）" in capsys.readouterr().out


def test_make_deps_needs_ffmpeg(tmp_path, monkeypatch):
    monkeypatch.setattr(ref.titles, "ytdlp_command", lambda: ["yt-dlp"])
    monkeypatch.setattr(ref.shutil, "which", lambda name: None)
    with pytest.raises(ref.RyousanError, match="ffmpeg が無い"):
        ref.make_deps(O, tmp_path)
