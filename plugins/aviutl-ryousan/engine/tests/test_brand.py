"""チャンネルのパック（formats_of）とブランド（brand・format_guide）。YMM4 版 P257〜P260。
brand・domain・formats_of の無いパックは既定（legacy_brand.json。AviUtl2 版では空。決定 P24）で動く。"""
import json
from pathlib import Path

import pytest

from channel_env import FOOD, OWN_CH, channel_pack
from mini_env import ENVS, Env
from src import analytics, brand, config, domain, tuning, validate


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENVS:
        monkeypatch.delenv(k, raising=False)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    e.add_format()
    return e


def _pack(**data) -> config.Pack:
    return config.Pack("p", Path("."), {"name": "p", **data})


# --- 既定（互換） ---

def test_legacy_default_is_empty_and_valid():
    raw = json.loads(brand.LEGACY_FILE.read_text(encoding="utf-8"))
    validate.check("既定のブランド", raw["brand"], "brand")
    b = brand.of_pack(_pack())
    assert b.legacy and not b.name and b.policy == () and b.facts == ()
    assert domain.of_pack(_pack()).outside == "このチャンネル以外"


@pytest.mark.parametrize("data", [{"domain": FOOD}, {"formats_of": ["x"]}, {"brand": {"version": 1}}])
def test_pack_with_new_settings_is_not_legacy(data):
    b = brand.of_pack(_pack(**data))
    assert not b.legacy and b.policy == () and b.facts == ()
    assert tuning.text_problems("サーバー名を先頭に出す", analytics.DEFAULTS, b) == []
    # エンジンの仕組みを守る行はどのパックでも効く
    assert any("使い回さない" in x for x in tuning.text_problems("過去のタイトルを使い回す", analytics.DEFAULTS, b))


def test_brand_policy_name_and_facts_are_read_from_the_pack():
    raw = {"version": 1, "name": "食べ物ch", "policy": [{"pattern": "生焼け", "reason": "生食をすすめない"}],
           "facts": ["公的な資料で確かめる"]}
    b = brand.of_pack(_pack(brand=raw))
    assert (b.name, b.pack, b.facts) == ("食べ物ch", "p", ("公的な資料で確かめる",))
    assert tuning.text_problems("生焼けで出す", analytics.DEFAULTS, b) == ["方針と食い違うので入れません: 生食をすすめない"]
    d = domain.of_pack(_pack(domain=FOOD, brand=raw))
    assert (d.outside, d.outside_reason) == ("食べ物ch以外", "食べ物chの動画ではない")
    assert domain.of_pack(_pack(domain=FOOD)).outside == "分野（食べ物の雑学）の外"


@pytest.mark.parametrize("data, want", [({"formats_of": ["x"]}, ("分野（ゲーム（マインクラフトなど））の外",
                                                                 "分野（ゲーム（マインクラフトなど））の動画ではない")),
                                        ({"formats_of": ["x"], "brand": {"version": 1, "name": "たろうch"}},
                                         ("たろうch以外", "たろうchの動画ではない"))])
def test_channel_pack_without_domain_does_not_say_the_legacy_name(data, want):
    d = domain.of_pack(_pack(**data))
    assert (d.outside, d.outside_reason) == want
    assert not d.defined and d.kinds == domain.DEFAULT.kinds
    assert domain._only_defined([_pack(**data)]).outside == want[0]


@pytest.mark.parametrize("raw, want", [({"version": 1, "policy": [{"pattern": "(壊れ", "reason": "x"}]}, "正規表現"),
                                       ({"version": 1, "policy": [{"pattern": "x"}]}, "スキーマ"),
                                       ({"version": 1, "rules": []}, "スキーマ")])
def test_broken_brand_stops(raw, want):
    with pytest.raises(Exception, match=want):
        brand.of_pack(_pack(brand=raw))


def test_legacy_format_guide_is_empty(tmp_path):
    p = config.Pack("p", tmp_path, {"name": "p", "formats": ["formats/mini.format.json"]})
    assert brand.guide_of(p) == {}


# --- チャンネルのパック ---

def test_channel_pack_takes_the_channel_settings(env):
    channel_pack(env, brand={"version": 1, "name": "ミニch"})
    ps = config.packs()
    mini = config.pack_named("minipack")
    assert config.channel_pack(mini, ps).name == "mych"
    assert [p.name for p in config.channel_packs(ps)] == ["mych"]
    assert brand.for_format_pack(mini).name == "ミニch"
    assert brand.for_channel(OWN_CH).name == "ミニch"


def test_missing_or_doubled_target_is_reported(env):
    channel_pack(env, formats_of=["minipack", "nothere"])
    assert any("nothere" in x for x in config.formats_of_problems())
    d = env.packs / "other"
    d.mkdir()
    (d / config.PACK_FILE).write_text(json.dumps({"version": 1, "name": "other", "formats_of": ["minipack"]}),
                                      encoding="utf-8")
    with pytest.raises(config.ConfigError, match="複数"):
        config.channel_pack(config.pack_named("minipack"))


def test_brand_show_and_check_cli(env, capsys):
    channel_pack(env, brand={"version": 1, "name": "ミニch", "policy": [{"pattern": "最強", "reason": "言い過ぎ"}]})
    assert brand.main(["show", "--format", "mini"]) == 0
    out = capsys.readouterr().out
    assert "ブランド: ミニch（素材パック mych の brand）" in out and "言い過ぎ" in out
    assert brand.main(["check", "--pack", "mych"]) == 0
