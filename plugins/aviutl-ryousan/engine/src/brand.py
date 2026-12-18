"""チャンネルのブランドとフォーマットの呼び名（pack.json の brand・format_guide 節。YMM4 版 P257〜P259）。

使い方:
  python -m src.brand check [--pack <名前>]      # brand・format_guide・formats_of を確かめる
  python -m src.brand show [--format <名前>]     # 使われるブランド（名前・方針・事実の確かめ方）とフォーマットの呼び名・注意

brand（チャンネルの名前・決まりの自己修正で入れない言い方・事実の確かめ方）はチャンネルごとに 1 つなので、チャンネルのパック
（config.channel_pack）の pack.json に置く。format_guide（呼び名・アドリブの注意）はフォーマットごとなので、フォーマットの
パックに置く。brand・domain・formats_of のどれも無いパック（B3 より前からあるパック）は legacy_brand.json の値で動く。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from . import config, formats, validate
from .errors import RyousanError
from .console import utf8_console

KEY = "brand"
GUIDE_KEY = "format_guide"
LEGACY_FILE = Path(__file__).resolve().parent / "legacy_brand.json"


@dataclass(frozen=True)
class Brand:
    name: str | None
    pack: str | None            # brand を読んだパック（互換の既定なら None）
    policy: tuple[tuple[str, str], ...]
    facts: tuple[str, ...]
    legacy: bool = False


def _legacy_raw() -> dict:
    return json.loads(LEGACY_FILE.read_text(encoding="utf-8"))


def build(raw: dict, pack: str | None, legacy: bool = False) -> Brand:
    return Brand(raw.get("name"), pack, tuple((x["pattern"], x["reason"]) for x in raw.get("policy") or ()),
                 tuple(raw.get("facts") or ()), legacy)


LEGACY = build(_legacy_raw()[KEY], None, legacy=True)
NONE = Brand(None, None, (), ())


def is_legacy(pack: config.Pack | None) -> bool:
    """今までの値で動くパック: brand・domain・formats_of のどれも書いていない。"""
    return pack is None or not any(k in pack.data for k in (KEY, "domain", config.FORMATS_OF))


def problems_of(raw: dict) -> list[str]:
    out = []
    for i, x in enumerate(raw.get("policy") or []):
        try:
            re.compile(x["pattern"])
        except re.error as e:
            out.append(f"policy[{i}] の pattern が正規表現として読めません: {x['pattern']!r}（{e}）")
    return out


def of_pack(pack: config.Pack | None) -> Brand:
    """チャンネルのパックのブランド。brand があれば確かめて使う。無ければ互換の既定か、何も無いブランド。"""
    if pack is not None and pack.data.get(KEY) is not None:
        raw = pack.data[KEY]
        where = f"素材パック {pack.name} の {config.PACK_FILE} の {KEY}"
        validate.check(where, raw, KEY)
        bad = problems_of(raw)
        if bad:
            raise RyousanError(f"{where} が約束に合いません:\n" + "\n".join(f"  - {p}" for p in bad))
        return build(raw, pack.name)
    return LEGACY if is_legacy(pack) else NONE


def for_format_pack(pack: config.Pack | None) -> Brand:
    """フォーマットのパックで作る動画のブランド（チャンネルのパックの brand）。"""
    if pack is None:
        return LEGACY
    return of_pack(config.channel_pack(pack))


def for_channel(key: str | None) -> Brand:
    """投稿先チャンネルのブランド。そのチャンネルを channel に書いたパック、無ければ分析の設定と同じパック
    （analytics.settings_pack）から読む。"""
    from . import analytics
    try:
        ps = config.channel_packs()
        hit = [x for x in ps if key and analytics._pack_channel_key(x) == key]
        # settings_pack は analytics を持つ唯一のパックに倒れるので、別のチャンネルのパックのブランドを先に見る
        p = hit[0] if len(hit) == 1 else analytics.settings_pack(key)
    except config.ConfigError:
        return LEGACY
    if p is None and not all(is_legacy(x) for x in ps):
        return NONE
    return of_pack(p)


def guide_of(pack: config.Pack) -> dict:
    """フォーマットのパックの format_guide（無ければ互換の既定か空）。"""
    raw = pack.data.get(GUIDE_KEY)
    if raw is not None:
        validate.check(f"素材パック {pack.name} の {config.PACK_FILE} の {GUIDE_KEY}", raw, GUIDE_KEY)
        return raw
    if is_legacy(pack):
        names = {p.name.removesuffix(".format.json") for p in pack.format_paths}
        return {k: v for k, v in _legacy_raw()[GUIDE_KEY].items() if k in names}
    return {}


# --- 出力 ---

def describe_brand(b: Brand, channel: config.Pack | None) -> list[str]:
    if b.pack:
        src = f"素材パック {b.pack} の brand"
    elif b.legacy:
        src = "既定（brand・domain・formats_of の無いパック。今までの値。engine/src/legacy_brand.json）"
    else:
        src = f"素材パック {channel.name if channel else '?'} に brand がありません"
    L = [f"ブランド: {b.name or '名前なし'}（{src}）",
         f"方針（決まりの自己修正で入れない言い方）: {len(b.policy)} 件" + ("" if b.policy else "（なし）")]
    L += [f"  - {r}" for _, r in b.policy]
    L.append("事実の確かめ方:" + ("" if b.facts else " 書かれていない（パックの資料と利用者の言葉で確かめたものだけを書く）"))
    L += [f"  - {f}" for f in b.facts]
    return L


def describe_guide(guide: dict, only: str | None = None, have: set[str] | None = None) -> list[str]:
    L = []
    for name, g in guide.items():
        if only and name != only:
            continue
        al = "・".join(g.get("aliases") or []) or "なし"
        ad = g.get("adlib") or {}
        L.append(f"  {name}{'（このパックの formats に無い）' if have is not None and name not in have else ''}: 呼び名 {al}" + (f"／アドリブの呼び名 {'・'.join(ad['aliases'])}" if ad.get("aliases") else ""))
        if ad.get("notes"):
            L.append("    アドリブの注意:")
            L += [f"      - {n}" for n in ad["notes"]]
    return L


def _format_pack(name: str) -> config.Pack:
    p, pack = formats.find_format(name)
    fmt = json.loads(p.read_text(encoding="utf-8-sig"))
    return formats.pack_of_format(fmt, pack)


def show(fmt_name: str | None = None) -> list[str]:
    ps = config.packs()
    fpacks = [_format_pack(fmt_name)] if fmt_name else [p for p in ps if p.format_paths]
    L = []
    for ch in ([config.channel_pack(fpacks[0], ps)] if fmt_name else config.channel_packs(ps)):
        mine = [p.name for p in fpacks if config.channel_pack(p, ps).name == ch.name]
        L.append(f"== チャンネルのパック {ch.name}" + (f"（フォーマットのパック {'・'.join(mine)}）" if mine and mine != [ch.name] else ""))
        L += ["  " + x for x in describe_brand(of_pack(ch), ch)]
    for fp in fpacks:
        g = guide_of(fp)
        L.append(f"== フォーマットの呼び名と注意（素材パック {fp.name}" + ("" if fp.data.get(GUIDE_KEY) is not None or not g
                                                                  else "。既定") + "）")
        have = {p.name.removesuffix(".format.json") for p in fp.format_paths}
        L += describe_guide(g, fmt_name, have) or ["  なし（フォーマットの名前と title で選ぶ）"]
    return L


def check(pack: config.Pack, ps: list[config.Pack]) -> list[str]:
    errs = []
    try:
        of_pack(pack)
    except RyousanError as e:
        errs.append(str(e))
    try:
        guide_of(pack)
    except RyousanError as e:
        errs.append(str(e))
    errs += [x for x in config.formats_of_problems(ps) if f"素材パック {pack.name} " in x]
    return errs


def main(argv=None) -> int:
    utf8_console()
    ap = argparse.ArgumentParser(prog="python -m src.brand", description="pack.json の brand・format_guide・formats_of")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--pack", help="素材パックの名前（省けばすべてのパック）")
    s = sub.add_parser("show")
    s.add_argument("--format", help="このフォーマットのブランド・呼び名・注意だけ")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "show":
            print("\n".join(show(a.format)))
            return 0
        ps = config.packs()
        rc = 0
        for p in ([config.pack_named(a.pack)] if a.pack else ps):
            errs = check(p, ps)
            if errs:
                rc = 1
                print(f"{p.name}: エラー:\n" + "\n".join(f"  - {e}" for e in errs))
                continue
            ch = config.channel_pack(p, ps)
            if ch.name != p.name:
                print(f"{p.name}: チャンネルの設定はパック {ch.name} から引きます")
                continue
            b = of_pack(p)
            print(f"{p.name}: " + (f"brand は合っています（{b.name or '名前なし'}、方針 {len(b.policy)} 件）" if b.pack
                                   else "brand がありません（" + ("今までの値で動きます" if b.legacy else "方針・事実の確かめ方は使いません") + "）"))
        return rc
    except (RyousanError, config.ConfigError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
