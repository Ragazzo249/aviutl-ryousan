"""台本の主張の記録と、事実の出どころの検査（src.claims。YMM4 版 P340〜P344）。組み立て（src.build）は .aup2 を書く前に同じ検査を通す。"""
import copy
import json

import pytest

from channel_env import GOOD, channel_pack
from mini_env import ENVS, Env
from src import build, claims, config, interview

RULES = "# ルール\n\n盤は 8×8 マス。\nコースは全部で\n15 コースある。\n"
SITE = "<html><head><script>var x = 'CPU は最強';</script></head><body><p>CPU の<b>強さ</b>は 3 段階&amp;無料</p></body></html>"
SOURCES = [{"id": "rules", "kind": "files", "at": "${CHANNEL}/sources/rules", "covers": "ルール", "rank": 1},
           {"id": "site", "kind": "url", "at": "https://example.com/", "covers": "遊び方", "rank": 2},
           {"id": "admin", "kind": "mcp", "at": "docs-server", "tools": ["search_docs"], "covers": "機能"},
           {"id": "owner", "kind": "user", "covers": "資料に無いこと"}]
RULINGS = [{"id": "cpu_rate", "question": "CPU の勝率", "keys": [["CPU"], ["勝率", "勝つ割合"]],
            "values": [{"source": "rules", "value": "6割"}, {"source": "site", "value": "7割"}],
            "say": None, "by": "利用者", "date": "2026-11-27"},
           {"id": "courses", "question": "コースの数", "keys": [["コース"]],
            "values": [{"source": "rules", "value": "15"}, {"source": "site", "value": "12"}], "say": "15"}]
FACT = {"lines": ["L02"], "type": "fact", "claim": "コースは 15 ある", "source": "rules", "where": "RULES.md の冒頭",
        "quote": "コースは全部で15コースある", "checked": "2026-12-03"}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENVS:
        monkeypatch.delenv(k, raising=False)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    e.add_format()
    return e


def _profile(**kw) -> dict:
    # mini には告知の枠が無いと確かめた印（mych は minipack を名指しするので、印か当て方の promo が要る）
    return {**copy.deepcopy(GOOD), "sources": SOURCES, "rulings": RULINGS, "formats_without_promo": ["mini"], **kw}


FILL = {"version": 1, "format": "mini",
        "promo": {"lines": {"L01": "name_lead"}, "items": [{"slot": "name_voice", "frame": 45, "layer": 3, "parent_file": "pon.wav"}]}}


def _setup(env, rules: bool = True, **kw):
    d = channel_pack(env, profile=_profile(**kw))
    if rules:
        (d / "sources" / "rules").mkdir(parents=True)
        (d / "sources" / "rules" / "RULES.md").write_text(RULES, encoding="utf-8")
    return d


def _script(env, text: str = "全部で15コースあるよ", name: str = "p_01"):
    p = env.ws / f"{name}.json"
    p.write_text(json.dumps({"format": "mini", "name": name, "lines": [{"text": "いち"}, {"text": text}]},
                            ensure_ascii=False), encoding="utf-8")
    return p


def _claims(script_path, *rows, **kw):
    claims.path_of(script_path).write_text(json.dumps({"version": 1, "claims": list(rows), **kw}, ensure_ascii=False),
                                           encoding="utf-8")


def _check(capsys, script) -> tuple[int, str]:
    rc = claims.main(["check", str(script)])
    c = capsys.readouterr()
    return rc, c.out + c.err


def _build(capsys, script) -> tuple[int, str]:
    rc = build.main([str(script)])
    c = capsys.readouterr()
    return rc, c.out + c.err


def _out(env, name: str = "p_01"):
    return env.ws / "out" / f"{name}.aup2"


# --- 確かめないパック ---

def test_pack_without_profile_is_not_checked(env, capsys):
    """profile の無い今までのパックは、主張の記録が無くても今までどおり組み立てる。"""
    s = _script(env)
    rc, out = _check(capsys, s)
    assert rc == 0 and "検査しません: チャンネルのパック minipack は profile" in out
    rc, out = _build(capsys, s)
    assert rc == 0 and _out(env).exists() and "主張の検査" not in out


def test_script_with_a_parent_is_not_checked(env, capsys):
    rc, out = _check(capsys, env.script)
    assert rc == 0 and "検査しません" in out


def test_new_pack_before_the_interview_says_so_but_the_engine_does_not_stop(env, capsys):
    """聞き取りの前の新しいパックは、check が 2（聞き取りがまだ）。組み立てを止めるのはスキルの interview ready（YMM4 版 P339）。"""
    channel_pack(env)
    (env.pack / "formats" / "mini.fill.json").write_text(json.dumps(FILL), encoding="utf-8")
    s = _script(env)
    data = json.loads(s.read_text(encoding="utf-8"))
    data["lines"][0] = None  # 告知の中身が埋める行
    s.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    rc, out = _check(capsys, s)
    assert rc == 2 and "検査できません: チャンネルのパック mych は聞き取りがまだです" in out
    rc, out = _build(capsys, s)
    assert rc == 0 and _out(env).exists() and "告知: ミニちゃんねる" in out


# --- 受け入れ条件 ---

def test_fact_without_source_asks_and_writes_nothing_then_passes_with_a_source(env, capsys):
    _setup(env)
    s = _script(env)
    _claims(s, {"lines": ["L02"], "type": "fact", "claim": "コースは 15 ある", "source": None,
                "ask": "コースの数はどの資料にありますか"})
    rc, out = _check(capsys, s)
    assert rc == 2 and "出どころの無い事実（1 件。書き出さずに利用者に聞く）" in out
    assert "行 L02「全部で15コースあるよ」: コースの数はどの資料にありますか" in out and "答え方: 1. 資料を足す" in out
    assert "| L02 | 事実 | コースは 15 ある | **無し（質問へ）** | — |" in out
    rc, out = _build(capsys, s)
    assert rc == 2 and "コースの数はどの資料にありますか" in out
    assert not _out(env).exists() and not (env.ws / "voices").exists()  # 声も作らない

    _claims(s, FACT)
    rc, out = _check(capsys, s)
    assert rc == 0 and "通りました" in out and "| L02 | 事実 | コースは 15 ある | rules（RULES.md の冒頭） |" in out
    rc, out = _build(capsys, s)
    assert rc == 0 and _out(env).exists()
    assert "主張の検査: 通った。主張 1 件（事実 1 件。うち利用者の言葉 0 件・出どころ無し 0 件）（p_01.claims.json）" in out
    r = json.loads((env.ws / "_out" / "p_01" / "p_01.build.json").read_text(encoding="utf-8"))
    assert r["claims"]["pack"] == "mych" and r["claims"]["rows"][0]["source"] == "rules"


def test_quote_not_in_the_copy_fails(env, capsys):
    _setup(env)
    s = _script(env)
    _claims(s, {**FACT, "quote": "コースは全部で20コースある"})
    rc, out = _check(capsys, s)
    assert rc == 1 and "引用「コースは全部で20コースある」が出どころ rules の写しにありません" in out
    assert _build(capsys, s)[0] == 1 and not _out(env).exists()


@pytest.mark.parametrize("text, want", [("CPU の勝率は6割だよ", "「CPU の勝率」は言わないと裁定しています（利用者、2026-11-27）"),
                                        ("全部で12コースあるよ", "「コースの数」は「15」と言うと裁定しています")],
                         ids=["said_what_not_to_say", "other_value"])
def test_line_against_a_ruling_fails(env, capsys, text, want):
    _setup(env)
    s = _script(env, text)
    _claims(s, {"lines": ["L02"], "type": "reaction"})
    rc, out = _check(capsys, s)
    assert rc == 1 and want in out
    assert _build(capsys, s)[0] == 1 and not _out(env).exists()


def test_ruling_spanning_two_lines_of_one_claim_is_found(env):
    _setup(env)
    s = _script(env)
    said = [claims.Said("L01", "CPUはね"), claims.Said("L02", "勝つ割合7割")]
    _claims(s, {"lines": ["L01"], "type": "reaction"}, {"lines": ["L02"], "type": "reaction"})
    assert claims.examine(s, said, config.pack_named("mych")).rc == 0  # 別の主張の行どうしは合わせない
    _claims(s, {"lines": ["L01", "L02"], "type": "reaction"})
    rep = claims.examine(s, said, config.pack_named("mych"))
    assert rep.rc == 1 and "行 L01・L02「CPUはね勝つ割合7割」: 「CPU の勝率」は言わないと裁定しています" in rep.errors[0]


# --- 端の場合 ---

def test_only_lines_whose_caption_changed_are_said(env):
    fmt_lines = [{"id": "L01", "parent_text": "いち"}, {"id": "L02", "parent_text": "に"}]
    f = type("F", (), {"lines": fmt_lines})()
    said = claims.said_lines(f, [{"text": "いち", "read": "べつのよみ"}, {"text": "x", "captions": ["上", "下"]}])
    assert [(s.id, s.text) for s in said] == [("L02", "上\n下")]


def test_text_tags_of_the_parent_do_not_make_a_line_different():
    f = type("F", (), {"lines": [{"id": "L01", "parent_text": "<#ff2a2a>例<#ff9a00>外<#>です"},
                                 {"id": "L02", "parent_text": "<s80,,B>大きく<s>\n<p+10,0>ずらす"}]})()
    assert claims.said_lines(f, [{"text": "例外です"}, {"text": "大きく\nずらす"}]) == []
    said = claims.said_lines(f, [{"text": "<#00ff00>例外だよ<#>"}, {"text": "大きく\nずらす"}])
    assert [(s.id, s.text) for s in said] == [("L01", "例外だよ")]


def test_no_fact_lines_pass(env, capsys):
    _setup(env)
    s = _script(env, "すごいね")
    _claims(s, {"lines": ["L02"], "type": "reaction"})
    rc, out = _check(capsys, s)
    assert rc == 0 and "主張 1 件（事実 0 件" in out


def test_unknown_source_id_fails(env, capsys):
    _setup(env)
    s = _script(env)
    _claims(s, {**FACT, "source": "wiki"})
    rc, out = _check(capsys, s)
    assert rc == 1 and "出どころ 'wiki' が登録されていません（profile.sources の id: ['admin', 'owner', 'rules', 'site']）" in out


def test_missing_record_and_uncovered_and_unknown_lines_fail(env, capsys):
    _setup(env)
    s = _script(env)
    rc, out = _check(capsys, s)
    assert rc == 1 and "主張の記録がありません" in out
    _claims(s, {**FACT, "lines": ["L04"]})
    rc, out = _check(capsys, s)
    assert rc == 1 and "行 ['L04'] は、台本の親と違う台詞の行にありません（ある行: ['L02']）" in out
    assert "親と違う台詞の行 ['L02'] が主張の記録にありません" in out


def test_fact_needs_where_quote_and_an_ask_when_without_source(env, capsys):
    _setup(env)
    s = _script(env)
    _claims(s, {"lines": ["L02"], "type": "fact", "source": "rules"}, {"lines": ["L02"], "type": "fact", "claim": "x",
                                                                       "source": None}, script="p_02")
    rc, out = _check(capsys, s)
    assert rc == 1 and "事実（fact）なのに claim" in out and "出どころ rules（資料のファイル）の where・quote がありません" in out
    assert "出どころが null なのに ask" in out and "主張の記録の script が 'p_02' です" in out


def test_url_copy_in_the_workspace_matches_without_tags_and_spaces(env, capsys):
    _setup(env)
    s = _script(env, "CPUの強さは3段階だよ")
    row = {"lines": ["L02"], "type": "fact", "claim": "CPU は 3 段階", "source": "site", "where": "トップの頁",
           "quote": "CPUの強さは3段階&無料"}
    _claims(s, row)
    rc, out = _check(capsys, s)
    assert rc == 1 and "出どころ site の写しがありません" in out and "python -m src.interview copy mych site" in out
    page = interview.copies_dir("mych", "site")
    page.mkdir(parents=True)
    (page / "example.com.html").write_text(SITE, encoding="utf-8")
    assert _check(capsys, s)[0] == 0
    _claims(s, {**row, "quote": "CPUは最強"})  # script の中の文は本文ではない
    assert _check(capsys, s)[0] == 1


def test_files_copy_only_in_the_workspace_is_also_read(env, capsys):
    _setup(env, rules=False)
    s = _script(env)
    _claims(s, FACT)
    assert _check(capsys, s)[0] == 1
    src = env.ws / "RULES.md"
    src.write_text(RULES, encoding="utf-8")
    interview.copy_sources("mych", "rules", [str(src)])
    assert _check(capsys, s)[0] == 0


def test_user_words_need_the_date_and_are_shown(env, capsys):
    _setup(env)
    s = _script(env)
    row = {"lines": ["L02"], "type": "fact", "claim": "コースは 15 ある", "source": "owner", "where": "量産の質問 2026-12-03",
           "quote": "15コースです"}
    _claims(s, row)
    rc, out = _check(capsys, s)
    assert rc == 1 and "出どころ owner（利用者の言葉）の checked がありません" in out
    _claims(s, {**row, "checked": "2026-12-03"})
    rc, out = _check(capsys, s)
    assert rc == 0 and "| L02 | 事実 | コースは 15 ある | owner（利用者の言葉） |" in out
    rc, out = _build(capsys, s)
    assert rc == 0 and "利用者の言葉: 行 L02「コースは 15 ある」（量産の質問 2026-12-03）" in out


def test_promo_lines_need_no_record_but_are_held_to_the_rulings(env, capsys):
    """告知の中身が埋めた行（L01）は聞き取りで出どころを確かめたので記録は要らない。裁定は当てる。"""
    d = _setup(env, formats_without_promo=[])
    (env.pack / "formats" / "mini.fill.json").write_text(json.dumps(FILL), encoding="utf-8")
    s = _script(env)
    data = json.loads(s.read_text(encoding="utf-8"))
    data["lines"][0] = None
    s.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    _claims(s, FACT)
    assert _check(capsys, s)[0] == 0
    pk = json.loads((d / config.PACK_FILE).read_text(encoding="utf-8"))
    pk["promo"]["lines"]["name_lead"]["text"] = "CPUの勝率は7割"
    (d / config.PACK_FILE).write_text(json.dumps(pk, ensure_ascii=False), encoding="utf-8")
    rc, out = _check(capsys, s)
    assert rc == 1 and "行 L01「CPUの勝率は7割」: 「CPU の勝率」は言わないと裁定しています" in out


def test_mcp_source_checks_only_the_shape(env, capsys):
    _setup(env)
    s = _script(env)
    _claims(s, {**FACT, "source": "admin", "quote": "どこにも無い文"})
    rc, out = _check(capsys, s)
    assert rc == 0 and "出どころ admin（MCP）は写しが残らないので、引用は形だけを確かめました" in out
