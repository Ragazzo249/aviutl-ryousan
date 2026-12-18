"""チャンネルの聞き取り（src.interview。YMM4 版 P333〜P339）。下書き → 続き → 目的で変わる質問 → パックに書く → 量産の前の確かめ。"""
import copy
import json
import re

import pytest

from mini_env import ENVS, Env
from src import brand, config, domain, interview, profile, promo

TODAY = "2026-11-27"
SOURCES = [{"id": "rules", "kind": "files", "at": "${WORKSPACE}/sources/mych/rules", "covers": "ルール", "rank": 1},
           {"id": "site", "kind": "url", "at": "https://example.com/", "covers": "遊べる場所", "rank": 2},
           {"id": "owner", "kind": "user", "covers": "利用者が決めたこと"}]
OWNER = [{"source": "owner", "where": f"聞き取り {TODAY}"}]
RULES = [{"source": "rules", "where": "1 節", "quote": "挟んだ駒の数字がダメージ"}]
FULL = {
    "version": 1, "pack": "mych", "title": "ミニゲーム",
    "steps": {k: TODAY for k, _ in interview.STEPS},
    "purpose": {"purpose": "promote"},
    "formats_of": ["minipack"],
    "sources": SOURCES,
    "audience": {"who": "outside", "note": "ボードゲームが好きな人"},
    "core": {"loop": "駒を選ぶ → 挟めるマスに置く → 返した数字の分だけ相手の体力が減る", "difference": "体力の削り合い"},
    "rulings": [{"id": "cpu_rate", "question": "CPU の勝率", "keys": [["勝率"]],
                 "values": [{"source": "rules", "value": "87.5%"}, {"source": "site", "value": "47.0%"}],
                 "say": None, "by": "利用者", "date": TODAY}],
    "never_show": [{"what": "ランキング（他人の名前）", "reason": "personal_info"},
                   {"what": "合言葉・?room= のリンク", "reason": "private_info"}],
    "brand": {"version": 1, "name": "ミニゲーム", "policy": [{"pattern": "勝率", "reason": "勝率の数字は使わない"}],
              "facts": ["資料の写しと利用者の言葉で確かめたものだけを書く"]},
    "domain": {"version": 1, "name": "ボードゲーム", "words": ["ボードゲーム"],
               "kinds": {"intro": {"label": "紹介", "trivia": False}}},
    "promo": {"version": 1, "name": "ミニゲーム", "kind": "product",
              "lines": {"call_to_action": {"text": "ブラウザですぐ遊べるよ", "reading": "ぶらうざで/すぐ/あそべるよ"}},
              "slots": {"name_board": {"text": "ミニゲーム"}}},
    "channel": {"youtube_channel_id": "", "min_views": 1000},
    "policy": {"file": "ミニゲームの宣伝.md", "title": "ミニゲームの宣伝", "about": "ミニゲームの宣伝ショート",
               "sections": [{"heading": "核", "points": [{"text": "駒を選んで挟む", "from": RULES}]},
                            {"heading": "言ってよいこと", "points": [{"text": "「すぐ遊べる」と言ってよい", "from": OWNER}]}]},
    "title_policy": [{"text": "大きな文字にオセロを使わない", "from": OWNER}],
    "from": {"brand.name": RULES, "core.loop": RULES, "core.difference": RULES,
             "promo.lines.call_to_action": OWNER, "promo.slots.name_board": RULES},
    "asks": [],
}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENVS:
        monkeypatch.delenv(k, raising=False)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    e.add_format()
    return e


def _draft(env, doc: dict) -> None:
    p = env.ws / "interview" / doc["pack"] / interview.DRAFT
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def _full(**kw) -> dict:
    out = copy.deepcopy(FULL)
    for k, v in kw.items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = v
    return out


def _run(capsys, *argv) -> tuple[int, str]:
    rc = interview.main(list(argv))
    c = capsys.readouterr()
    return rc, c.out + c.err


def _pack(env) -> dict:
    return json.loads((env.packs / "mych" / config.PACK_FILE).read_text(encoding="utf-8"))


# --- 段の進みと続き ---

def test_status_without_draft_starts_from_purpose(env, capsys):
    rc, out = _run(capsys, "status", "mych")
    assert rc == 0 and "下書きはまだありません" in out and "次: 1 目的を聞く" in out


def test_status_resumes_from_the_first_step_not_done(env, capsys):
    steps = {"purpose": TODAY, "materials": TODAY, "draft": TODAY, "rulings": None}
    _draft(env, _full(steps=steps, rulings=None, never_show=None, asks=[{"key": "promo", "ask": "最後に何をしてほしいか"}]))
    rc, out = _run(capsys, "status", "mych")
    assert rc == 0
    assert "1 目的を聞く: 済み（2026-11-27） promote（宣伝）" in out
    assert "2 資料を集める: 済み（2026-11-27） 出どころ 3 件" in out
    assert "4 食い違いを選んでもらう: まだ" in out and "6 映さないものを決める: まだ" in out
    assert "promo: 最後に何をしてほしいか" in out
    assert out.rstrip().endswith("次: 4 食い違いを選んでもらう")


def test_step_marked_done_but_incomplete_is_the_next_step(env, capsys):
    _draft(env, _full(never_show=[{"what": "名札", "reason": "personal_info"}]))
    rc, out = _run(capsys, "status", "mych")
    assert rc == 0 and "private_info" in out and out.rstrip().endswith("次: 6 映さないものを決める")
    rc, out = _run(capsys, "write", "mych")
    assert rc == 1 and "何も書いていません" in out and not (env.packs / "mych").exists()


def test_confirm_needs_no_open_asks_and_core_and_promo_for_promote(env, capsys):
    _draft(env, _full(core=None, promo=None, asks=[{"key": "audience", "ask": "誰に向けるか"}],
                      **{"from": {"brand.name": RULES}}))
    rc, out = _run(capsys, "status", "mych")
    assert "聞くことが 1 件残っています: audience" in out
    assert "核（毎日くり返すこと）とほかとの違いがありません（目的 promote で聞くこと）" in out
    assert "最後にしてほしい行動とその情報（告知の中身）がありません" in out and out.rstrip().endswith("次: 5 下書きを見せて直してもらう")


def test_broken_draft_stops(env, capsys):
    _draft(env, _full(purpose={"purpose": "sell"}))
    rc, out = _run(capsys, "status", "mych")
    assert rc == 1 and "interview.schema.json" in out


# --- 出どころ ---

def test_fact_without_source_is_not_written(env, capsys):
    fr = dict(FULL["from"])
    fr.pop("core.difference")
    pol = copy.deepcopy(FULL["policy"])
    pol["sections"][0]["points"].append({"text": "CPU は強い"})
    _draft(env, _full(policy=pol, **{"from": fr}))
    rc, out = _run(capsys, "status", "mych")
    assert "出どころの無い事実: core.difference" in out and "出どころの無い事実: 方針の文書の「核」の「CPU は強い」" in out
    rc, out = _run(capsys, "write", "mych")
    assert rc == 1 and "出どころの無い事実" in out and not (env.packs / "mych").exists()


def test_source_id_must_be_registered_and_from_must_point_at_a_fact(env, capsys):
    fr = dict(FULL["from"], **{"core.loop": [{"source": "wiki", "where": "1 節"}], "promo.lines.join": OWNER})
    _draft(env, _full(**{"from": fr}))
    rc, out = _run(capsys, "status", "mych")
    assert "core.loop の出どころ ['wiki'] が sources の id" in out
    assert "from の promo.lines.join に当たる事実が下書きにありません" in out
    assert _run(capsys, "write", "mych")[0] == 1


# --- パックに書く ---

def test_write_makes_a_pack_that_passes_every_check(env, capsys):
    _draft(env, FULL)
    rc, out = _run(capsys, "write", "mych")
    assert rc == 0, out
    assert "pack.json" in out and "ミニゲームの宣伝.md" in out and "タイトルの決まり.md" in out
    data = _pack(env)
    assert data["formats_of"] == ["minipack"] and data["formats"] == [] and data["title"] == "ミニゲーム"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", data["profile"]["interviewed"])
    assert data["profile"]["purpose"] == "promote" and data["profile"]["rulings"][0]["say"] is None
    assert data["policies"] == [{"path": "ミニゲームの宣伝.md", "about": "ミニゲームの宣伝ショート"}]
    assert data["channel"] == {"youtube_channel_id": "", "min_views": 1000, "title_guide": "タイトルの決まり.md"}
    md = (env.packs / "mych" / "ミニゲームの宣伝.md").read_bytes().decode("utf-8")
    assert "\r" not in md and "- 駒を選んで挟む（出どころ: rules の 1 節）" in md
    guide = (env.packs / "mych" / "タイトルの決まり.md").read_text(encoding="utf-8")
    assert "# タイトルの決まり（ミニゲーム）" in guide and "- 大きな文字にオセロを使わない（出どころ: owner の 聞き取り" in guide
    assert "<!-- ymm4-ryousan:trend -->" in guide and "<!-- ymm4-ryousan:trial -->" in guide
    for mod in (profile, brand, domain):
        assert mod.main(["check", "--pack", "mych"]) == 0, capsys.readouterr().out
    assert promo.main(["check", "--pack", "mych"]) == 0
    capsys.readouterr()
    assert profile.main(["show"]) == 0
    shown = capsys.readouterr().out
    assert "目的: promote（宣伝）" in shown and "CPU の勝率: 言わない（台詞にしない）" in shown
    assert "ランキング（他人の名前）（personal_info" in shown
    rc, out = _run(capsys, "status", "mych")
    assert "7 パックに書く（python -m src.interview write）: 済み" in out and "次: なし" in out


def test_write_refuses_unfinished_steps(env, capsys):
    _draft(env, _full(steps={"purpose": TODAY}))
    rc, out = _run(capsys, "write", "mych")
    assert rc == 1 and "まだ済んでいない段があります（次: 2 資料を集める）" in out


def test_write_runs_the_pack_checks_before_writing(env, capsys):
    _draft(env, _full(formats_of=["nopack"]))
    rc, out = _run(capsys, "write", "mych")
    assert rc == 1 and "nopack" in out and not (env.packs / "mych").exists()


def test_write_does_not_redo_without_being_asked(env, capsys):
    _draft(env, FULL)
    assert _run(capsys, "write", "mych")[0] == 0
    rc, out = _run(capsys, "write", "mych")
    assert rc == 1 and "聞き取りは済んでいます" in out
    redo = _full(redo=True, title="ミニゲーム2")
    _draft(env, redo)
    rc, out = _run(capsys, "write", "mych")
    assert rc == 0 and _pack(env)["title"] == "ミニゲーム2"


def test_write_into_an_existing_pack_keeps_its_other_settings(env, capsys):
    d = env.packs / "mych"
    d.mkdir()
    (d / config.PACK_FILE).write_text(json.dumps({"version": 1, "name": "mych", "formats": [], "analytics": {"min_n": 3},
                                                  "channel": {"youtube_channel_id": "UCcccccccccccccccccccccc"}},
                                                 ensure_ascii=False), encoding="utf-8")
    _draft(env, _full(channel=None, title_policy=None))
    assert _run(capsys, "write", "mych")[0] == 0
    data = _pack(env)
    assert data["analytics"] == {"min_n": 3} and data["channel"] == {"youtube_channel_id": "UCcccccccccccccccccccccc"}
    assert not (d / "タイトルの決まり.md").exists()


def test_materials_none_leaves_only_the_owner_source(env, capsys):
    owner_only = [{"id": "owner", "kind": "user", "covers": "すべて（資料が無い）"}]
    fr = {k: OWNER for k in FULL["from"]}
    pol = {"file": "宣伝.md", "title": "宣伝", "about": "宣伝", "sections": [{"heading": "核", "points": [{"text": "挟む", "from": OWNER}]}]}
    _draft(env, _full(sources=owner_only, rulings=[], policy=pol, title_policy=None, **{"from": fr}))
    rc, out = _run(capsys, "write", "mych")
    assert rc == 0 and "出どころが利用者の言葉だけです" in out
    assert "rulings" not in _pack(env)["profile"]


# --- 量産・タイトル案の前 ---

def test_ready_legacy_pack_needs_no_interview(env, capsys):
    rc, out = _run(capsys, "ready", "--format", "mini")
    assert rc == 0 and "minipack: 聞き取りは要りません" in out


def test_ready_stops_a_new_pack_until_the_interview_is_written(env, capsys):
    d = env.packs / "mych"
    d.mkdir()
    (d / config.PACK_FILE).write_text(json.dumps({"version": 1, "name": "mych", "formats": [], "formats_of": ["minipack"]}),
                                      encoding="utf-8")
    rc, out = _run(capsys, "ready", "--format", "mini")
    assert rc == 2 and "mych: 聞き取りがまだです（下書きがありません。残り: 1〜7 のすべて）" in out
    _draft(env, _full(steps={"purpose": TODAY, "materials": TODAY}))
    rc, out = _run(capsys, "ready")
    assert rc == 2 and "から続き。次: 3 下書きを作る。残り: 下書きを作る・食い違いを選んでもらう" in out
    _draft(env, FULL)
    assert _run(capsys, "write", "mych")[0] == 0
    for argv in (["ready", "--format", "mini"], ["ready", "--pack", "minipack"], ["ready"]):
        rc, out = _run(capsys, *argv)
        assert rc == 0 and "mych: 聞き取りは済んでいます" in out and "聞き取りの質問はしません" in out


def test_ready_stops_on_a_broken_profile(env, capsys):
    d = env.packs / "mych"
    d.mkdir()
    (d / config.PACK_FILE).write_text(json.dumps({"version": 1, "name": "mych", "formats": [], "formats_of": ["minipack"],
                                                  "profile": {"version": 1}}), encoding="utf-8")
    rc, out = _run(capsys, "ready", "--format", "mini")
    assert rc == 1 and "profile.schema.json" in out


# --- 資料の写し ---

def test_copy_keeps_the_files_and_a_record(env, capsys, tmp_path):
    src = tmp_path / "README.md"
    src.write_text("# 挟んで返す\n", encoding="utf-8")
    rc, out = _run(capsys, "copy", "mych", "rules", str(src))
    assert rc == 0 and "files の出どころの at: ${CHANNEL}/sources/rules" in out
    root = env.ws / "sources" / "mych" / "rules"
    assert (root / "README.md").read_text(encoding="utf-8") == "# 挟んで返す\n"
    rec = json.loads((root / interview.COPY_RECORD).read_text(encoding="utf-8"))
    assert [f["name"] for f in rec["files"]] == ["README.md"] and len(rec["files"][0]["sha1"]) == 40
    assert _run(capsys, "copy", "mych", "rules", str(src))[0] == 0
    assert len(json.loads((root / interview.COPY_RECORD).read_text(encoding="utf-8"))["files"]) == 1


def test_copy_refuses_empty_or_missing_materials(env, capsys, tmp_path):
    empty = tmp_path / "empty.md"
    empty.write_text("  \n", encoding="utf-8")
    rc, out = _run(capsys, "copy", "mych", "rules", str(empty))
    assert rc == 1 and "資料が空です" in out
    rc, out = _run(capsys, "copy", "mych", "rules", str(tmp_path / "none.md"))
    assert rc == 1 and "ファイルがありません" in out
    rc, out = _run(capsys, "copy", "mych", "ru les", str(tmp_path))
    assert rc == 1 and "id は英数字" in out
    assert not (env.ws / "sources").exists()


def test_copy_names_a_page_by_its_url(env, capsys, monkeypatch):
    monkeypatch.setattr(interview, "_fetch", lambda url: b"<html>game</html>")
    rc, out = _run(capsys, "copy", "mych", "site", "https://game.example.com/")
    assert rc == 0 and "url の出どころの at は頁の URL のまま" in out and "files の出どころ" not in out
    assert (env.ws / "sources" / "mych" / "site" / "game.example.com.html").read_bytes() == b"<html>game</html>"
    assert interview._url_name("https://example.com/docs/rules.md") == "example.com_docs_rules.md"


# --- 目的で変わる質問（設計 3.2 節） ---

KNOW = {"version": 1, "pack": "mych", "steps": {k: TODAY for k, _ in interview.STEPS},
        "purpose": {"purpose": "knowledge"}, "sources": [SOURCES[2]], "rulings": [],
        "audience": {"who": "outside"}, "ending": {"kind": "none"},
        "never_show": FULL["never_show"], "brand": {"version": 1, "name": "食べ物の雑学"},
        "domain": {"version": 1, "name": "食べ物の雑学", "words": ["食べ物"],
                   "kinds": {"trivia": {"label": "小ネタ付き", "trivia": True}}},
        "from": {"brand.name": OWNER}, "asks": []}


def _lines(out: str, head: str) -> str:
    return next(x for x in out.splitlines() if x.startswith(head))


def test_promote_and_knowledge_ask_different_things(env, capsys):
    _draft(env, _full(steps={"purpose": TODAY}))
    asked_p = _lines(_run(capsys, "status", "mych")[1], "目的で聞くこと: ")
    _draft(env, dict(KNOW, steps={"purpose": TODAY}))
    out = _run(capsys, "status", "mych")[1]
    asked_k, skipped_k = _lines(out, "目的で聞くこと: "), _lines(out, "目的で聞かないこと: ")
    assert "核（毎日くり返すこと）とほかとの違い" in asked_p and "最後にしてほしい行動とその情報" in asked_p
    assert "終わり方" not in asked_p
    assert "核（" not in asked_k and "最後にしてほしい行動" not in asked_k and "終わり方" in asked_k and "見る人" in asked_k
    assert "核（毎日くり返すこと）とほかとの違い" in skipped_k and "最後にしてほしい行動とその情報" in skipped_k


def test_knowledge_pack_needs_no_core_and_no_promo(env, capsys):
    _draft(env, KNOW)
    rc, out = _run(capsys, "write", "mych")
    assert rc == 0, out
    data = _pack(env)
    assert data["profile"]["purpose"] == "knowledge" and "core" not in data["profile"] and "promo" not in data
    for mod in (profile, brand, domain, promo):
        assert mod.main(["check", "--pack", "mych"]) == 0, capsys.readouterr().out


def test_knowledge_needs_an_ending_and_its_closing_line(env, capsys):
    _draft(env, _full(**{k: v for k, v in KNOW.items() if k != "ending"}, ending=None))
    out = _run(capsys, "status", "mych")[1]
    assert "終わり方（登録のお願い・次の動画の案内・何も言わない）がありません（目的 knowledge で聞くこと）" in out
    _draft(env, dict(KNOW, ending={"kind": "subscribe"}))
    rc, out = _run(capsys, "write", "mych")
    assert rc == 1 and "終わり方が「チャンネル登録のお願い」なのに、締めの台詞を書く告知の中身（promo）がありません" in out


def test_notice_does_not_ask_the_audience_and_writes_inside(env, capsys):
    pr = {"version": 1, "name": "お知らせ", "lines": {"read_more": {"text": "くわしくはサイトで", "reading": "くわしくわ/さいとで"}},
          "slots": {"url": {"text": "example.com"}}}
    d = dict(KNOW, purpose={"purpose": "notice"}, promo=pr, ending=None,
             **{"from": {"brand.name": OWNER, "promo.lines.read_more": OWNER, "promo.slots.url": OWNER}})
    d.pop("audience"), d.pop("ending")
    _draft(env, d)
    out = _run(capsys, "status", "mych")[1]
    assert "見る人" in _lines(out, "目的で聞かないこと: ") and "どこで詳しく読めるか" in _lines(out, "目的で聞くこと: ")
    assert _run(capsys, "write", "mych")[0] == 0
    assert _pack(env)["profile"]["audience"] == {"who": "inside"}


def test_changing_the_purpose_midway_reopens_the_confirm_step_and_drops_the_core(env, capsys):
    _draft(env, _full(purpose={"purpose": "knowledge"}))
    out = _run(capsys, "status", "mych")[1]
    assert "核（core）: 目的に宣伝が無いので、パックに書きません" in out
    assert "終わり方（登録のお願い・次の動画の案内・何も言わない）がありません" in out
    assert out.rstrip().endswith("次: 5 下書きを見せて直してもらう")
    _draft(env, _full(purpose={"purpose": "knowledge"}, ending={"kind": "subscribe"}))
    rc, out = _run(capsys, "write", "mych")
    assert rc == 0 and "目的で使わない答えは書いていません: 核（core）" in out
    assert "core" not in _pack(env)["profile"] and _pack(env)["profile"]["purpose"] == "knowledge"


# --- 始める・続ける・やり直す ---

def test_start_makes_a_draft_once_and_then_shows_where_to_resume(env, capsys):
    rc, out = _run(capsys, "start", "mych")
    assert rc == 0 and "聞き取りの下書きを始めました" in out and out.rstrip().endswith("次: 1 目的を聞く")
    p = env.ws / "interview" / "mych" / interview.DRAFT
    assert json.loads(p.read_text(encoding="utf-8")) == {"version": 1, "pack": "mych", "steps": {}}
    _draft(env, _full(steps={"purpose": TODAY, "materials": TODAY}))
    rc, out = _run(capsys, "start", "mych")
    assert rc == 0 and "始めました" not in out and out.rstrip().endswith("次: 3 下書きを作る")
    assert json.loads(p.read_text(encoding="utf-8"))["purpose"] == {"purpose": "promote"}
    assert _run(capsys, "start", "My Pack")[0] == 1


def test_start_on_an_interviewed_pack_does_not_ask_again_unless_redo(env, capsys):
    _draft(env, FULL)
    assert _run(capsys, "write", "mych")[0] == 0
    rc, out = _run(capsys, "start", "mych")
    assert rc == 0 and "聞き取りは済んでいます" in out and "次: なし" in out
    assert "redo" not in json.loads((env.ws / "interview" / "mych" / interview.DRAFT).read_text(encoding="utf-8"))
    rc, out = _run(capsys, "write", "mych")
    assert rc == 1 and "聞き取りは済んでいます" in out and "もう書きました" not in out
    rc, out = _run(capsys, "start", "mych", "--redo")
    assert rc == 0 and "やり直しに使います" in out and out.rstrip().endswith("次: " + interview.WRITE_STEP)
    assert _run(capsys, "write", "mych")[0] == 0


def test_redo_without_the_draft_seeds_it_from_the_pack(env, capsys):
    _draft(env, FULL)
    assert _run(capsys, "write", "mych")[0] == 0
    (env.ws / "interview" / "mych" / interview.DRAFT).unlink()
    rc, out = _run(capsys, "start", "mych", "--redo")
    assert rc == 0 and "素材パックの今の値から下書きを作りました" in out
    assert "出どころの無い事実: core.loop" in out and out.rstrip().endswith("次: 5 下書きを見せて直してもらう")
    d = json.loads((env.ws / "interview" / "mych" / interview.DRAFT).read_text(encoding="utf-8"))
    assert d["redo"] is True and d["purpose"] == {"purpose": "promote"} and d["formats_of"] == ["minipack"]
    assert d["promo"] == FULL["promo"] and d["sources"] == SOURCES


# --- 資料の写しをパックに置く ---

def test_write_puts_file_copies_into_the_pack(env, capsys, tmp_path):
    src = tmp_path / "RULES.md"
    src.write_text("挟んだ駒の数字がダメージ\n", encoding="utf-8")
    srcs = [dict(SOURCES[0], at=interview.pack_copy_at("rules"))] + SOURCES[1:]
    _draft(env, _full(sources=srcs))
    rc, out = _run(capsys, "write", "mych")
    assert rc == 1 and "出どころ rules の資料の写しがありません" in out
    assert _run(capsys, "copy", "mych", "rules", str(src))[0] == 0
    rc, out = _run(capsys, "write", "mych")
    assert rc == 0 and "sources/rules/" in out
    got = env.packs / "mych" / "sources" / "rules"
    assert (got / "RULES.md").read_text(encoding="utf-8") == "挟んだ駒の数字がダメージ\n" and (got / interview.COPY_RECORD).is_file()
    assert profile.main(["check", "--pack", "mych"]) == 0


# --- formats_of の名指し先が自分のチャンネルに使われているとき ---

def test_formats_of_a_pack_in_use_for_its_own_channel_needs_confirmation(env, capsys):
    p = env.pack / config.PACK_FILE
    data = json.loads(p.read_text(encoding="utf-8"))
    data["channel"] = {"youtube_channel_id": "UCaaaaaaaaaaaaaaaaaaaaaa"}
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    _draft(env, FULL)
    rc, out = _run(capsys, "write", "mych")
    assert rc == 1 and "formats_of のパック minipack は今、自分のチャンネル" in out and not (env.packs / "mych").exists()
    _draft(env, _full(formats_of_confirmed=True))
    assert _run(capsys, "write", "mych")[0] == 0


# --- まっさらな素材パックのフォルダ ---

def test_write_into_an_empty_packs_folder(tmp_path, monkeypatch, capsys):
    ws, packs = tmp_path / "ws", tmp_path / "packs"
    ws.mkdir(), packs.mkdir()
    monkeypatch.setenv(config.env_name("workspace_dir"), str(ws))
    monkeypatch.setenv(config.env_name("packs_dir"), str(packs))
    assert _run(capsys, "start", "food")[0] == 0
    d = dict(KNOW, pack="food")
    p = ws / "interview" / "food" / interview.DRAFT
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    rc, out = _run(capsys, "write", "food")
    assert rc == 0, out
    for mod in (profile, brand, domain, promo):
        assert mod.main(["check", "--pack", "food"]) == 0, capsys.readouterr().out
    capsys.readouterr()
    assert _run(capsys, "ready", "--pack", "food") == (0, "food: 聞き取りは済んでいます（" + _pack_at(packs / "food") + "）。聞き取りの質問はしません\n")


def _pack_at(d) -> str:
    return json.loads((d / config.PACK_FILE).read_text(encoding="utf-8"))["profile"]["interviewed"]
