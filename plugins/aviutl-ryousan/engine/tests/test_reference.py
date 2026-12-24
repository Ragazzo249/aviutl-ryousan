"""参考ショートの探索（src.reference。決定 P143〜P152）のテスト。yt-dlp・agy・ffmpeg は偽物に差し替える。"""
import datetime as dt
import json
import re
from pathlib import Path

import pytest

from src import config, doctor, reference as ref

TODAY = dt.date(2026, 11, 22)
O = ref.Opts(sleep=0, list_workers=1, parallel=2)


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


# --- 判定の JSON ---

def _judge(answer="使える", score=8, share=7, overall=8, received="映像+音声", topic="いいえ"):
    return {"received": received, "edit": {"cut": 7, "caption": 7, "visual": 7, "sound": 7, "motion": 7, "structure": 8,
                                           "overall": overall, "evidence": "0〜2 秒で…"},
            "topic_reliant": {"share": share, "answer": topic, "evidence": "素の録画では…"},
            "usable": {"answer": answer, "score": score, "reason": "構成が…"}}


def _resp(d):
    return "前置き\nJSON_BEGIN\n" + json.dumps(d, ensure_ascii=False) + "\nJSON_END\n"


def test_parse_judge_ok_and_fenced():
    j, why = ref.parse_judge(_resp(_judge()))
    assert why == "" and j["usable"] == {"answer": "使える", "score": 8, "reason": "構成が…"}
    assert j["topic_reliant"]["share"] == 7 and j["edit"]["overall"] == 8
    j, _ = ref.parse_judge("```json\n" + json.dumps(_judge("使えない")) + "\n```")
    assert j["usable"]["answer"] == "使えない"


@pytest.mark.parametrize("text,why", [
    ("", "JSON が無い"),
    ("判定できませんでした", "JSON が無い"),
    ('JSON_BEGIN\n{"received": "映像+音声", "edit": {\nJSON_END', "JSON が壊れている"),
    ('{"received": "映像+音声"}', "JSON の項目が足りない"),
    (_resp(_judge() | {"edit": _judge()["edit"] | {"cut": "速い"}}), "JSON の項目が足りない・型が違う"),
    (_resp(_judge(score=11)), "値が決まりの外: usable.score"),
    (_resp(_judge(share=-1)), "値が決まりの外: topic_reliant.share"),
    (_resp(_judge(answer="たぶん")), "値が決まりの外: usable.answer"),
    (_resp(_judge(received="見た")), "値が決まりの外: received"),
    (_resp(_judge(topic="多少")), "値が決まりの外: topic_reliant.answer"),
])
def test_parse_judge_rejects(text, why):
    j, err = ref.parse_judge(text)
    assert j is None and err.startswith(why)


def _round(answer, status="ok"):
    return {"status": status, "judge": _judge(answer) if status == "ok" else None}


def test_combine_and_rank():
    assert ref.combine([_round("使える"), _round("使える")], 2) == "使える"
    assert ref.combine([_round("使える")], 2) == "未定"
    assert ref.combine([_round("使えない")], 2) == "使えない"
    assert ref.combine([_round("使える"), _round("使えない")], 2) == "使えない"
    assert ref.combine([_round(None, "parse_error")], 2) == "未定"
    assert ref.combine([], 2) == "未定"
    assert ref.rank_key([_round("使える"), _round(None, "agy_error")]) == [8, 7, 8]
    assert ref.rank_key([]) == [-1, -1, -1]


# --- 偽の YouTube と agy ---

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


class FakeAgy:
    """題に「良」があれば使える、「壊」なら壊れた JSON、それ以外は使えない。見せられた題を記録する。"""

    def __init__(self):
        self.calls = []

    def __call__(self, agy, folder, text, model):
        assert [p.name for p in Path(folder).iterdir()] == ["v.mp4"]  # 見せるのは mp4 だけ
        self.calls.append(text)
        if "壊" in text:
            return 'JSON_BEGIN\n{"received": "映像+音声", "edit": {"cut": \nJSON_END', ""
        return _resp(_judge("使える" if "良" in text else "使えない", score=8 if "良" in text else 3)), ""


def _deps(yt, agy=True, runner=None):
    return ref.Deps(yt=yt, agy="agy" if agy else None, agy_why="使える" if agy else "agy が見つからない（テスト）",
                    runner=runner or FakeAgy(), today=TODAY, sheet=fake_sheet, probe=fake_probe)


GOOD = {i: f"マイクラ 小ネタ 良い編集 {i}" for i in (1, 3, 4, 6, 7)}


def test_find_shows_picks_then_excludes_them_next_time(tmp_path):
    yt = FakeYT(n=10, titles=GOOD)
    agy = FakeAgy()
    rc, out = ref.find(ref.Opts(**{**O.__dict__, "want": 3}), _deps(yt, runner=agy), tmp_path)
    assert rc == 0, out["notes"]
    first = [p["id"] for p in out["picks"]]
    assert first == [_vid(1), _vid(3), _vid(4)] and all(p["_kind"] == "推し" for p in out["picks"])
    assert all(Path(p["sheet"]).is_file() for p in out["picks"])
    # 1 回目が「使えない」なら 2 回目は流さない: 判定した 0〜5 のうち使える 1・3・4 だけ 2 回
    assert len(agy.calls) == 6 + 3
    shown = [json.loads(x) for x in (tmp_path / "shown.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [s["id"] for s in shown] == first and {s["kind"] for s in shown} == {"推し"}
    assert (Path(out["run_dir"]) / "候補.md").is_file()
    # 使えない本の mp4 は消し、推しの mp4 は観察用に残す
    assert not (tmp_path / "videos" / _vid(0)).exists() and (tmp_path / "videos" / _vid(1) / f"{_vid(1)}.mp4").is_file()

    agy2 = FakeAgy()
    rc, out2 = ref.find(ref.Opts(**{**O.__dict__, "want": 3}), _deps(yt, runner=agy2), tmp_path)
    second = [p["id"] for p in out2["picks"]]
    assert not set(first) & set(second)
    assert second[:2] == [_vid(6), _vid(7)]
    # 判定済みの本は判定し直さない
    assert not any(f"良い編集 {i}" in t for t in agy2.calls for i in (1, 3, 4))


def test_find_carries_over_extra_picks_without_rejudging(tmp_path):
    yt = FakeYT(n=10, titles=GOOD)
    o = ref.Opts(**{**O.__dict__, "want": 1, "min_show": 1, "parallel": 4})
    rc, out = ref.find(o, _deps(yt), tmp_path)
    assert [p["id"] for p in out["picks"]] == [_vid(1)]
    agy2 = FakeAgy()
    rc, out = ref.find(o, _deps(yt, runner=agy2), tmp_path)
    assert [p["id"] for p in out["picks"]] == [_vid(3)] and agy2.calls == []  # 前の回の推しの持ち越し


def test_find_without_agy_lists_by_growth(tmp_path):
    yt = FakeYT(n=6)
    rc, out = ref.find(O, _deps(yt, agy=False), tmp_path)
    assert rc == 2
    assert out["notes"][0].startswith("Gemini（agy）が使えないため判定を飛ばし、伸びの順で出しました（agy が見つからない")
    assert [p["id"] for p in out["picks"]] == [_vid(i) for i in range(5)]
    assert {p["_kind"] for p in out["picks"]} == {"伸びの順"} and out["judge"] is None
    assert "伸びの順（Gemini の判定を飛ばした）" in (Path(out["run_dir"]) / "候補.md").read_text(encoding="utf-8")


def test_find_with_zero_search_results(tmp_path):
    rc, out = ref.find(O, _deps(FakeYT(empty=True)), tmp_path)
    assert rc == 3 and out["picks"] == [] and "検索結果が 0 件" in out["notes"][0]
    assert not (tmp_path / "shown.jsonl").exists()


def test_find_drops_deleted_long_and_undownloadable(tmp_path):
    yt = FakeYT(n=8, titles=GOOD, broken=[_vid(1)], long=[_vid(3)], fail_dl=[_vid(4)])
    rc, out = ref.find(O, _deps(yt), tmp_path)
    why = {d["id"]: (d["stage"], d["why"]) for d in out["dropped"]}
    assert why[_vid(1)] == ("詳細", "yt-dlp が失敗しました。yt-dlp: ERROR: [youtube] x: Video unavailable")
    assert why[_vid(3)] == ("詳細", "長さ 75 秒")
    assert why[_vid(4)][0] == "取得"
    picked = [p["id"] for p in out["picks"]]
    assert picked[:2] == [_vid(6), _vid(7)] and not {_vid(1), _vid(3), _vid(4)} & set(picked)


def test_find_fills_with_best_rejected_when_few_picks(tmp_path):
    yt = FakeYT(n=6, titles={2: "マイクラ 小ネタ 良い編集 2"})
    rc, out = ref.find(O, _deps(yt), tmp_path)
    assert rc == 2 and [p["_kind"] for p in out["picks"]] == ["推し", "補い", "補い"]
    assert out["picks"][0]["id"] == _vid(2) and "補いとして足しました" in " ".join(out["notes"])


def test_find_broken_gemini_json_is_undecided_and_retried(tmp_path):
    yt = FakeYT(n=4, titles={0: "マイクラ 小ネタ 壊れる 0", 1: "マイクラ 小ネタ 良い編集 1"})
    agy = FakeAgy()
    rc, out = ref.find(O, _deps(yt, runner=agy), tmp_path)
    assert rc == 2 and sum("壊れる" in t for t in agy.calls) == 2  # 1 回取り直して未定
    assert "読めなかった・失敗した回が 1 回" in " ".join(out["notes"])
    judged = ref.load_judged(tmp_path, ref.load_prompt()[1])
    assert _vid(0) not in judged and judged[_vid(1)]["final"] == "使える"  # 未定は記録せず次の回に判定し直す


def test_find_falls_back_to_growth_when_every_judge_fails(tmp_path):
    rc, out = ref.find(O, _deps(FakeYT(n=3, titles={i: f"マイクラ 壊れる {i}" for i in range(3)})), tmp_path)
    assert rc == 2 and [p["_kind"] for p in out["picks"]] == ["伸びの順"] * 3
    assert "Gemini の判定がすべて失敗したので、伸びの順で出しました" in out["notes"]


def test_exclude_list_and_own_search_file(tmp_path):
    terms = ref.search_terms(tmp_path)
    # 公開のリポジトリなので、既定の除外は空（各自の references/search.json に足す）
    assert terms["exclude"] == set() and len(terms["queries"]) == 12 and len(terms["hashtags"]) == 6
    (tmp_path / "search.json").write_text(json.dumps({"queries": ["マイクラ 建築"], "exclude": [
        "https://www.youtube.com/shorts/" + _vid(0)]}), encoding="utf-8")
    terms = ref.search_terms(tmp_path)
    assert terms["queries"] == ["マイクラ 建築"] and len(terms["hashtags"]) == 6
    assert terms["exclude"] == {_vid(0)}
    rc, out = ref.find(O, _deps(FakeYT(n=3), agy=False), tmp_path)
    assert _vid(0) not in [p["id"] for p in out["picks"]]
    assert ("種", "既存の参考") in {(d["stage"], d["why"]) for d in out["dropped"] if d["id"] == _vid(0)}


def test_prompt_is_the_fixed_v2_without_specific_videos():
    text, sha = ref.load_prompt()
    assert "{title}" in text and "{duration}" in text and "JSON_BEGIN" in text
    assert not re.search(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{11}(?![A-Za-z0-9_-])", text)  # 特定の動画の ID を入れない
    text.format(title="題", duration=30)


# --- 利用者の判定と集計 ---

def test_verdicts_mark_seen_and_tally_precision(tmp_path):
    rc, out = ref.find(O, _deps(FakeYT(n=10, titles=GOOD)), tmp_path)
    ids = [p["id"] for p in out["picks"]]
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
    assert "**Gemini の推しの当たり: 3/3（100%）**" in text and "シンプルに編集の質が低い" not in text
    assert "見直したら良い" in text and "候補として見せていない本の判定: 1 本" in text


def test_stats_without_records(tmp_path):
    assert "Gemini の推しの当たり: まだ判定が無い" in ref.stats_text(ref.tally(tmp_path))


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
        return 0, json.dumps({"entries": [{"id": "aaaaaaaaaaa"}]}).encode(), ""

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


def test_doctor_has_agy_row(monkeypatch):
    monkeypatch.setattr(ref.agy_mod, "find_agy", lambda: None)
    [row] = doctor.check_agy()
    assert row["status"] == "warn" and "伸びの順" in row["fix"]
    monkeypatch.setattr(ref.agy_mod, "find_agy", lambda: "C:/agy/agy.exe")
    monkeypatch.setattr(ref.agy_mod, "agy_availability", lambda model=None: ("C:/agy/agy.exe", "使える"))
    [row] = doctor.check_agy()
    assert row["status"] == "ok"
    monkeypatch.setattr(ref.agy_mod, "agy_availability", lambda model=None: (None, "agy models に x が無い"))
    [row] = doctor.check_agy()
    assert row["status"] == "warn" and "使えない: agy models に x が無い" in row["detail"]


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
    agy = FakeAgy()
    rc, out = ref.find(O, _deps(yt, runner=agy), tmp_path)
    assert out["notes"][0] == ref.BLOCKED and yt.after_block == 0 and yt.downloads == []
    assert rc == 3 and agy.calls == []


def test_judged_videos_do_not_use_up_the_detail_budget(tmp_path):
    yt = FakeYT(n=10, titles=GOOD)
    o = ref.Opts(**{**O.__dict__, "want": 3, "detail": 6})
    ref.find(o, _deps(yt), tmp_path)
    rc, out = ref.find(o, _deps(yt), tmp_path)
    assert {d["id"] for d in out["dropped"] if d["why"] == "判定済み"} == {_vid(0), _vid(2), _vid(5)}
    assert [p["id"] for p in out["picks"]][:2] == [_vid(6), _vid(7)]  # 枠の 6 本は新しい本に回る


def test_growth_order_hides_old_gemini_judgements(tmp_path):
    ref.find(O, _deps(FakeYT(n=6)), tmp_path)  # 判定の記録が残る
    rc, out = ref.find(O, _deps(FakeYT(n=6), agy=False), tmp_path)
    judged = ref.load_judged(tmp_path, ref.load_prompt()[1])
    assert judged and all(p["_kind"] == "伸びの順" for p in out["picks"])
    assert "Gemini（" not in ref.render(out, judged, tmp_path).split("漏斗")[1]
