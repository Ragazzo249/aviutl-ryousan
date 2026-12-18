"""チャンネルの分野（pack.json の domain）。YMM4 版 P253〜P256。"""
import copy
import json
from pathlib import Path

import pytest

from channel_env import FOOD
from mini_env import ENVS, Env
from src import analytics, config, domain, validate


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENVS:
        monkeypatch.delenv(k, raising=False)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def _food(**kw) -> dict:
    out = copy.deepcopy(FOOD)
    out.update(kw)
    return out


def _pack(dom: dict | None) -> config.Pack:
    return config.Pack("p", Path("."), {"name": "p", **({"domain": dom} if dom is not None else {})})


def _set(env, dom: dict | None) -> None:
    p = env.pack / config.PACK_FILE
    data = json.loads(p.read_text(encoding="utf-8"))
    data.pop("domain", None)
    if dom is not None:
        data["domain"] = dom
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_trial_domain_matches_the_schema():
    validate.check("試しの分野", FOOD, "domain")
    d = domain.of_pack(_pack(FOOD))
    assert d.defined and d.name == "食べ物の雑学" and list(d.kinds) == ["trivia", "promo"] and not d.minecraft


def test_pack_without_domain_keeps_the_default_values():
    d = domain.of_pack(_pack(None))
    assert d is domain.DEFAULT and analytics.KINDS == {"trivia": "小ネタ付き", "server": "鯖紹介単体"}
    assert d.uses("edition") and d.uses("wiki_image") and d.uses("mc_sounds")
    assert analytics.format_kind({"trivia": {"topics": []}}, d) == "trivia" and analytics.format_kind({}, d) == "server"


@pytest.mark.parametrize("change, want", [
    ({"kinds": {}}, "kinds"),                                              # 型の一覧が空
    ({"kinds": {"other": {"label": "x", "trivia": False}}}, "記録の値"),     # 記録の値と重なる名前
    ({"fallback_kind": "nothing"}, "fallback_kind"),                       # 一覧に無い型
    ({"minecraft": ["wiki"]}, "minecraft"),                                # 知らない機能
])
def test_broken_domain_stops_with_where_to_fix(change, want):
    with pytest.raises(Exception) as e:
        domain.of_pack(_pack(_food(**change)))
    assert want in str(e.value) and "domain" in str(e.value)


def test_domain_check_cli(env, capsys):
    assert domain.main(["check"]) == 0
    assert "domain がありません" in capsys.readouterr().out
    _set(env, FOOD)
    assert domain.main(["check"]) == 0 and "分野 食べ物の雑学" in capsys.readouterr().out
    _set(env, _food(kinds={}))
    assert domain.main(["check"]) == 1 and "エラー" in capsys.readouterr().out


def test_food_titles_get_the_defined_kinds():
    d = domain.of_pack(_pack(FOOD))
    got = {t: analytics.title_kind(t, 50, (), d) for t in
           ["冷蔵庫に入れたバナナの末路", "パイナップルでゼリーが固まらない理由", "バナナの保存", "おすすめチャンネル紹介",
            "バナナのレシピ", "マイクラの小ネタ", "今日の天気"]}
    assert got == {"冷蔵庫に入れたバナナの末路": "trivia", "パイナップルでゼリーが固まらない理由": "trivia",
                   "バナナの保存": "trivia",  # 型の語は無いが分野の語がある → fallback_kind
                   "おすすめチャンネル紹介": "promo", "バナナのレシピ": "other", "マイクラの小ネタ": "unrelated",
                   "今日の天気": "unrelated"}


def test_single_kind_without_trivia_format_has_no_kind():
    d = domain.of_pack(_pack(_food(kinds={"trivia": {"label": "小ネタ付き", "trivia": True}})))
    assert analytics.format_kind({"trivia": {"topics": []}}, d) == "trivia"
    assert analytics.format_kind({}, d) is None  # 小ネタの無い型が無い → 型を決めない（記録に残さない）
    assert d.extra_kind() is None


def test_domain_of_the_format_comes_from_its_channel_pack(env):
    env.add_format()
    _set(env, FOOD)
    fmt = json.loads((env.pack / "formats" / "mini.format.json").read_text(encoding="utf-8"))
    assert domain.for_format(fmt, config.pack_named("minipack")).name == "食べ物の雑学"
