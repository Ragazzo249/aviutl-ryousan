"""チャンネルの分野（pack.json の domain 節。YMM4 版 P253〜P256）。

使い方:
  python -m src.domain check [--pack <名前>]   # domain をスキーマと約束で確かめる（無いパックは既定と出す）
  python -m src.domain show [--pack <名前>]    # 使われる分野（型・語・検索語・出典・マイクラの機能）を出す

分析の型（カテゴリ）とタイトルからの推定語、参考探しの足切りの語と判定プロンプトの分野名、小ネタの出典、
マイクラの機能（版の違い・minecraft.wiki の画像・ゲームの効果音）を使うかは、チャンネルごとに 1 つなので
素材パックの pack.json の domain（schemas/domain.schema.json）に置く。domain の無いパックは DEFAULT
（今までの決め打ちの値。マイクラの分野、型は trivia・server、マイクラの機能はすべて使う）で動く。
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, replace

from . import config, formats, validate
from .brand import LEGACY as LEGACY_BRAND
from .brand import is_legacy
from .errors import RyousanError
from .console import utf8_console

KEY = "domain"
FEATURES = ("edition", "wiki_image", "mc_sounds")
# 記録の中で型の名前と並ぶ値（分類.json の kind・--set の値）。型の名前には使えない
RESERVED = {"other", "exclude", "unknown", "long", "unrelated"}


@dataclass(frozen=True)
class Kind:
    key: str
    label: str
    short: str
    trivia: bool
    title_re: re.Pattern | None
    short_sec: int | None


@dataclass(frozen=True)
class Domain:
    name: str
    pack: str | None            # domain を書いたパックの名前（既定なら None）
    words_re: re.Pattern | None
    kinds: dict[str, Kind]
    fallback_kind: str | None
    other_re: re.Pattern | None
    outside: str                # 分析の「<outside> 3」
    outside_reason: str         # 分類.json の exclude の理由
    queries: tuple[str, ...] | None
    hashtags: tuple[str, ...] | None
    sources: tuple[str, ...]
    minecraft: frozenset[str]

    @property
    def defined(self) -> bool:
        return self.pack is not None

    def uses(self, feature: str) -> bool:
        return feature in self.minecraft

    @property
    def labels(self) -> dict[str, str]:
        return {k: v.label for k, v in self.kinds.items()}

    def label(self, kind: str | None) -> str:
        k = self.kinds.get(kind or "")
        return k.label if k else str(kind)

    def targets(self, kind: str) -> tuple[str, ...]:
        return ("title", "trivia") if self.kinds[kind].trivia else ("title",)

    def kind_for_trivia(self, has_trivia: bool) -> str | None:
        """trivia の欄があるフォーマットは最初の trivia: true の型、無ければ最初の false の型。"""
        return next((k for k, v in self.kinds.items() if v.trivia == has_trivia), None)

    def extra_kind(self) -> str | None:
        """analytics の title_server_words（パック固有の語）を当てる型: 小ネタの無い最初の型（domain の無いパックは server）。"""
        return self.kind_for_trivia(False)

    def require_kind(self, kind: str, where: str) -> None:
        if kind not in self.kinds:
            raise RyousanError(f"{where}: 型 {kind!r} が分野（{self.name}）の型の一覧 {list(self.kinds)} にありません"
                                 + (f"（素材パック {self.pack} の {config.PACK_FILE} の domain.kinds に足すか、一覧の型を書いてください）"
                                    if self.pack else "（domain の無いパックの型は trivia・server）"))


def words_re(words) -> re.Pattern | None:
    ws = [w for w in words or [] if w]
    return re.compile("|".join(map(re.escape, ws)), re.I) if ws else None


DEFAULT = Domain(
    name="ゲーム（マインクラフトなど）", pack=None,
    words_re=words_re(["マイクラ", "マインクラフト", "minecraft", "統合版", "鯖", "サーバー", "まいくら"]),
    kinds={"trivia": Kind("trivia", "小ネタ付き", "小ネタ付き", True,
                          words_re(["小ネタ", "雑学", "豆知識", "事実", "真実", "裏仕様", "仕様", "知らない", "知らなきゃ"]), 40),
           "server": Kind("server", "鯖紹介単体", "鯖紹介", False, words_re(["サーバー", "鯖"]), None)},
    fallback_kind=None,
    other_re=words_re(["レンタルサーバー", "作り方", "導入", "ルール", "入り方", "キル集", "通話記録", "クイズ", "合否"]),
    # 既定のブランドは名前を持たない（決定 P24）ので、名前が無ければ「このチャンネル」と言う
    outside=f"{LEGACY_BRAND.name or 'このチャンネル'}以外", outside_reason=f"{LEGACY_BRAND.name or 'このチャンネル'}の動画ではない",
    queries=None, hashtags=None,
    sources=("Minecraft Wiki（英語版）の本文（Notes・Trivia の節、Drops・Spawning・Behavior の表）",
             "Mojang/bedrock-samples の behavior_pack の raw（統合版の数値）"),
    minecraft=frozenset(FEATURES))


def problems_of(raw: dict) -> list[str]:
    """スキーマの後に見る約束。"""
    out = []
    bad = sorted(set(raw.get("kinds") or {}) & RESERVED)
    if bad:
        out.append(f"kinds: {bad} は記録の値（{sorted(RESERVED)}）と重なるので、型の名前に使えません")
    fb = raw.get("fallback_kind")
    if fb is not None and fb not in (raw.get("kinds") or {}):
        out.append(f"fallback_kind {fb!r} が kinds {list(raw.get('kinds') or {})} にありません")
    return out


def _outside(name: str, brand_name: str | None) -> tuple[str, str]:
    """brand_name（brand.name）があれば、分野の外を「<brand_name>以外」と言う（YMM4 版 P258）。"""
    if brand_name:
        return f"{brand_name}以外", f"{brand_name}の動画ではない"
    return f"分野（{name}）の外", f"分野（{name}）の動画ではない"


def build(raw: dict, pack: str, brand_name: str | None = None) -> Domain:
    kinds = {k: Kind(k, v["label"], v.get("short") or v["label"], v["trivia"], words_re(v.get("title_words")),
                     v.get("short_sec")) for k, v in raw["kinds"].items()}
    s = raw.get("search") or {}
    outside, outside_reason = _outside(raw["name"], brand_name)
    return Domain(name=raw["name"], pack=pack, words_re=words_re(raw["words"]), kinds=kinds,
                  fallback_kind=raw.get("fallback_kind"), other_re=words_re(raw.get("other_words")),
                  outside=outside, outside_reason=outside_reason,
                  queries=tuple(s["queries"]) if s.get("queries") else None,
                  hashtags=tuple(s.get("hashtags") or ()) if s.get("queries") else None,
                  sources=tuple(raw.get("sources") or ()), minecraft=frozenset(raw.get("minecraft") or ()))


def _brand_name(pack: config.Pack) -> str | None:
    b = pack.data.get("brand")
    return b.get("name") if isinstance(b, dict) and isinstance(b.get("name"), str) else None


def _default_for_new(brand_name: str | None) -> Domain:
    """brand か formats_of を書いた（今までの値で動かない）チャンネルの、domain の無いときの分野。
    DEFAULT.outside は互換のブランド名なので出さない。"""
    outside, outside_reason = _outside(DEFAULT.name, brand_name)
    return replace(DEFAULT, outside=outside, outside_reason=outside_reason)


def of_pack(pack: config.Pack | None) -> Domain:
    """パックの分野。domain が無ければ DEFAULT。あればスキーマと約束で確かめ、合わなければ止める。"""
    if pack is None or pack.data.get(KEY) is None:
        return DEFAULT if pack is None or is_legacy(pack) else _default_for_new(_brand_name(pack))
    raw = pack.data[KEY]
    where = f"素材パック {pack.name} の {config.PACK_FILE} の {KEY}"
    validate.check(where, raw, "domain")
    bad = problems_of(raw)
    if bad:
        raise RyousanError(f"{where} が約束に合いません:\n" + "\n".join(f"  - {p}" for p in bad))
    return build(raw, pack.name, _brand_name(pack))


def _only_defined(ps: list[config.Pack]) -> Domain:
    with_d = [p for p in ps if p.data.get(KEY) is not None]
    if len(with_d) > 1:
        raise config.ConfigError(f"domain を持つ素材パックが複数あり、分野が決まりません（{[p.name for p in with_d]}）。"
                                 "--pack でどれか選んでください")
    if with_d:
        return of_pack(with_d[0])
    new = [p for p in ps if not is_legacy(p)]
    if len(new) == 1:
        return of_pack(new[0])
    return _default_for_new(None) if new else DEFAULT


def for_name(pack_name: str | None = None) -> Domain:
    """--pack の分野。省けば domain を持つパックが 1 つならそれ、無ければ DEFAULT、複数なら止める（参考探しなど）。"""
    if pack_name:
        return of_pack(config.pack_named(pack_name))
    try:
        ps = config.channel_packs()
    except config.ConfigError:
        return DEFAULT
    return _only_defined(ps)


def for_channel(key: str | None) -> Domain:
    """投稿先チャンネルの分野: channel がそのチャンネルのパック → domain を持つパックが 1 つならそれ → DEFAULT。"""
    from . import titles
    try:
        ps = config.channel_packs()
    except config.ConfigError:
        return DEFAULT
    if key:
        for p in ps:
            try:
                c = titles._pack_channel(p)
            except RyousanError:
                continue
            if c and c.key == key:
                return of_pack(p)
    try:
        return _only_defined(ps)
    except config.ConfigError:
        return DEFAULT


def for_format(fmt: dict, pack: config.Pack | None = None) -> Domain:
    """フォーマットのパック（${PACK} のパック）のチャンネルのパック（config.channel_pack）の分野。決まらなければ DEFAULT。"""
    try:
        return of_pack(config.channel_pack(formats.pack_of_format(fmt, pack)))
    except config.ConfigError:
        return DEFAULT


def describe(d: Domain) -> list[str]:
    src = f"素材パック {d.pack} の domain" if d.defined else "既定（domain の無いパック。今までの値）"
    L = [f"分野: {d.name}（{src}）",
         "型: " + "、".join(f"{k}（{v.label}{'・小ネタあり' if v.trivia else ''}）" for k, v in d.kinds.items()),
         f"型の語が無く分野の語があるタイトル: {d.fallback_kind or '分野の外'}",
         f"分野の語（参考探しの足切り）: {d.words_re.pattern.replace(chr(92), '') if d.words_re else 'なし'}",
         "参考探しの検索語: " + ("、".join(d.queries) if d.queries else ("src/reference_search.json" if not d.defined
                                                                   else "なし（references/search.json か domain.search に書く）")),
         "小ネタの出典: " + ("、".join(d.sources) or "書かれていない（題材ファイルの source_kind に書く）"),
         "マイクラの機能: " + ("、".join(f for f in FEATURES if d.uses(f)) or "使わない")]
    return L


def main(argv=None) -> int:
    utf8_console()
    ap = argparse.ArgumentParser(prog="python -m src.domain", description="pack.json の domain（チャンネルの分野）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for n in ("check", "show"):
        s = sub.add_parser(n)
        s.add_argument("--pack", help="素材パックの名前（省けばすべてのパック）")
    a = ap.parse_args(argv)
    try:
        ps = [config.pack_named(a.pack)] if a.pack else config.packs()
        rc = 0
        for p in ps:
            try:
                d = of_pack(p)
            except RyousanError as e:
                print(f"{p.name}: エラー: {e}")
                rc = 1
                continue
            if a.cmd == "check":
                print(f"{p.name}: " + (f"domain は合っています（分野 {d.name}、型 {list(d.kinds)}）" if d.defined
                                       else "domain がありません（既定のマイクラの分野で動きます）"))
            else:
                print(f"== {p.name}")
                print("\n".join("  " + x for x in describe(d)))
        return rc
    except (RyousanError, config.ConfigError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
