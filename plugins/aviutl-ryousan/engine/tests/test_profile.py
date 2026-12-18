"""チャンネルの聞き取りの答え（pack.json の profile）と、告知の枠の無いフォーマットを通す印（formats_without_promo）。
YMM4 版 P274〜P276。"""
import json

import pytest

from channel_env import GOOD, channel_pack, edit, good
from mini_env import ENVS, Env
from src import config, profile


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENVS:
        monkeypatch.delenv(k, raising=False)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    e.add_format()
    return e


def _check(capsys, *argv) -> tuple[int, str]:
    rc = profile.main(["check", *argv])
    return rc, capsys.readouterr().out


# --- 無いパック ---

def test_pack_without_brand_domain_and_formats_of_needs_no_profile(env, capsys):
    rc, out = _check(capsys)
    assert rc == 0 and "minipack: profile がありません" in out and "今までどおり" in out
    assert profile.main(["show", "--format", "mini"]) == 0
    assert profile.NONE_LEGACY in capsys.readouterr().out
    assert profile.formats_without_promo(config.pack_named("minipack")) == set()


def test_new_channel_pack_without_profile_says_the_interview_is_not_done(env, capsys):
    channel_pack(env, promo=None)
    rc, out = _check(capsys)
    assert rc == 0 and "mych: profile がありません（聞き取りがまだです" in out
    assert "minipack: チャンネルの設定はパック mych から引きます" in out


# --- 確かめ ---

def test_valid_profile_is_shown(env, capsys):
    channel_pack(env, promo=None, profile=GOOD)
    rc, out = _check(capsys, "--pack", "mych")
    assert rc == 0 and "profile は合っています（目的 promote、出どころ 4 件、裁定 1 件、映さないもの 2 件" in out
    assert profile.main(["show", "--format", "mini"]) == 0
    out = capsys.readouterr().out
    assert "== チャンネルのパック mych" in out and "目的: promote（宣伝）" in out and "核: 駒を挟んで取る" in out
    assert "CPU の勝率: 言わない（台詞にしない）（rules: 6割、site: 7割）" in out
    assert "使ってよい読み取りのツール search_docs" in out and "告知の枠が無いと確かめたフォーマット: なし" in out


def test_profile_of_the_format_pack_is_not_used_when_another_pack_names_it(env, capsys):
    edit(env.pack / config.PACK_FILE, profile=GOOD)
    channel_pack(env, promo=None)
    rc, out = _check(capsys, "--pack", "minipack")
    assert rc == 0 and "このパックの profile は、このパックのフォーマットの動画には使いません" in out


@pytest.mark.parametrize("raw, want", [
    ({"version": 1, "purpose": "knowledge"}, ["'interviewed' is a required property", "'sources' is a required property"]),
    (good(purpose="sell"), ["purpose: 'sell' is not one of"]),
    (good(sources=[{"id": "site", "kind": "url", "at": "example.com", "covers": "x"}]), ["does not match '^https?://'"]),
    (good(sources=[{"id": "admin", "kind": "mcp", "at": "docs", "covers": "x"}]), ["'tools' is a required property"]),
    (good(sources=[{"id": "owner", "kind": "user", "at": "x", "covers": "x"}]), ["sources/0"]),
    (good(never_show=[]), ["never_show"]),
    (good(extra=1), ["Additional properties"]),
], ids=["partial", "purpose", "url", "mcp_tools", "user_at", "never_show_empty", "unknown_key"])
def test_broken_profile_fails_the_check(env, capsys, raw, want):
    channel_pack(env, promo=None, profile=raw)
    rc, out = _check(capsys, "--pack", "mych")
    assert rc == 1 and "スキーマ profile.schema.json に合いません" in out
    for w in want:
        assert w in out


@pytest.mark.parametrize("raw, want", [
    (good(sources=GOOD["sources"] + [{"id": "site", "kind": "user", "covers": "x"}]), "sources: id ['site'] が重なっています"),
    (good(rulings=[{**GOOD["rulings"][0], "values": [{"source": "nothere", "value": "1"}]}]),
     "values の source ['nothere'] が sources の id"),
    (good(sources=[{"id": "notes", "kind": "files", "at": "C:/Users/x/notes", "covers": "x"}]), "at は絶対パスで書けません"),
    (good(core=None), "目的に promote（宣伝）があるのに core"),
    (good(purpose="knowledge", core=None, kind_purposes={"trivia": "promote"}), "目的に promote（宣伝）があるのに core"),
    (good(purpose="other"), "purpose_note"),
    (good(never_show=[GOOD["never_show"][0]]), "never_show に reason ['private_info'] の行がありません"),
], ids=["dup_source", "ruling_source", "absolute_files", "promote_core", "kind_promote_core", "other_note", "always_rows"])
def test_profile_against_the_promises_fails_the_check(env, capsys, raw, want):
    channel_pack(env, promo=None, profile=raw)
    rc, out = _check(capsys, "--pack", "mych")
    assert rc == 1 and "約束に合いません" in out and want in out


def test_kind_purposes_must_be_kinds_of_the_domain(env, capsys):
    channel_pack(env, promo=None, profile=good(kind_purposes={"trivia": "knowledge", "food": "learn"}))
    rc, out = _check(capsys, "--pack", "mych")
    assert rc == 1 and "kind_purposes: 型 ['food'] が分野の型 ['trivia', 'server'] にありません" in out


# --- formats_without_promo ---

def test_formats_without_promo_names_a_registered_format(env, capsys):
    channel_pack(env, promo=None, profile=good(formats_without_promo=["mni"]))
    rc, out = _check(capsys, "--pack", "mych")
    assert rc == 1 and "formats_without_promo の mni: フォーマットが登録されていません" in out and "'mini'" in out


@pytest.mark.parametrize("formats_of", [[], ["nothere"]], ids=["empty", "missing_pack"])
def test_formats_without_promo_of_a_pack_not_named_has_no_effect(env, capsys, formats_of):
    """formats_of が空・名指し先が無いと、mini の動画のチャンネルのパックは minipack のまま。印は効かないので止める。"""
    channel_pack(env, promo=None, formats_of=formats_of, profile=good(formats_without_promo=["mini"]))
    rc, out = _check(capsys, "--pack", "mych")
    assert rc == 1 and "パック minipack から引くので、この印は効きません" in out


def test_formats_without_promo_with_a_promo_in_the_fill_is_a_contradiction(env, capsys):
    (env.pack / "formats" / "mini.fill.json").write_text(json.dumps(
        {"version": 1, "format": "mini", "promo": {"lines": {"L01": "name_lead"}, "items": []}}), encoding="utf-8")
    channel_pack(env, profile=good(formats_without_promo=["mini"]))
    rc, out = _check(capsys, "--pack", "mych")
    assert rc == 1 and "当て方 mini.fill.json に promo（告知の枠の行と部品）があります" in out


def test_formats_without_promo_of_the_named_format_passes(env, capsys):
    channel_pack(env, promo=None, profile=good(formats_without_promo=["mini"]))
    rc, out = _check(capsys, "--pack", "mych")
    assert rc == 0 and "告知の枠の無いフォーマット 1 件" in out
    assert profile.formats_without_promo(config.pack_named("mych")) == {"mini"}


# --- 点検 ---

def test_doctor_shows_the_interview_state_of_each_channel_pack(env):
    from src import doctor
    rows = {r.item: r for r in doctor.check_packs(env.packs)}
    assert rows["チャンネルの設定（minipack）"].result == doctor.OK and "聞き取りは要らない" in rows["チャンネルの設定（minipack）"].detail
    d = channel_pack(env, promo=None)
    rows = {r.item: r for r in doctor.check_packs(env.packs)}
    assert "チャンネルの設定（minipack）" not in rows  # 名指しされたパックはチャンネルのパックではない
    assert rows["チャンネルの設定（mych）"].result == doctor.WARN and "channel スキル" in rows["チャンネルの設定（mych）"].fix
    edit(d / config.PACK_FILE, profile=GOOD)
    rows = {r.item: r for r in doctor.check_packs(env.packs)}
    assert rows["チャンネルの設定（mych）"].result == doctor.OK and "聞き取り済み（2026-11-27、目的 promote）" in rows["チャンネルの設定（mych）"].detail
    edit(d / config.PACK_FILE, profile=good(core=None))
    rows = {r.item: r for r in doctor.check_packs(env.packs)}
    assert rows["チャンネルの設定（mych）"].result == doctor.NG and "core" in rows["チャンネルの設定（mych）"].detail
