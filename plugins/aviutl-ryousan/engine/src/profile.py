"""チャンネルの聞き取りの答え（pack.json の profile 節。YMM4 版 P274〜P276、docs/段B-B3.5-聞き取り.md 4 章）。

使い方:
  python -m src.profile check [--pack <名前>]     # profile をスキーマと約束で確かめる（無いパックは今までどおりか、聞き取りがまだと出す）
  python -m src.profile show [--format <名前>]    # 使われる profile（目的・見る人・核・出どころ・裁定・映さないもの・告知の枠の無いフォーマット）

profile はチャンネルごとに 1 つなので、チャンネルのパック（config.channel_pack）の pack.json に置く。brand・domain・formats_of の
どれも無いパック（brand.is_legacy）は、profile が無くても今までどおり動く。エンジンが profile から読むのは、
formats_without_promo（告知の枠が無いと確かめたフォーマットを、当て方に promo が無くても通す。src.promo.plan）と、
事実の出どころ・裁定（src.claims）と、目的（purpose・kind_purposes。再生数の分析の表の並びと、notice の型で自動の修正を
止める。src.analytics・src.tuning）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import PurePosixPath

from . import brand, config, contents, domain, formats, validate
from .errors import RyousanError
from .console import utf8_console

KEY = "profile"
PURPOSES = {"promote": "宣伝", "knowledge": "知識・雑学", "explain": "解説・入門", "learn": "学習",
            "notice": "内向けのお知らせ", "other": "どれでもない"}
AUDIENCES = {"outside": "まだ知らない外の人", "inside": "今の参加者・登録者"}
SOURCE_KINDS = {"url": "サイト", "files": "資料のファイル", "mcp": "MCP", "user": "利用者の言葉"}
ALWAYS_NEVER_SHOW = ("personal_info", "private_info")
WITHOUT_PROMO = "formats_without_promo"
NONE_LEGACY = "profile がありません（brand・domain・formats_of の無いパックなので、今までどおり動きます。聞き取りは要りません）"
NONE_NEW = "profile がありません（聞き取りがまだです。目的と事実の出どころが決まっていません）"


def _where(pack: config.Pack) -> str:
    return f"素材パック {pack.name} の {config.PACK_FILE} の {KEY}"


def _absolute(p: str) -> bool:
    q = p.replace("\\", "/")
    return PurePosixPath(q).is_absolute() or (len(q) > 1 and q[1] == ":")


def problems_of(raw: dict) -> list[str]:
    """スキーマの後に見る約束（パックの外を見ないもの）。"""
    out = []
    ids = [s["id"] for s in raw["sources"]]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        out.append(f"sources: id {dup} が重なっています")
    rids = [r["id"] for r in raw.get("rulings") or []]
    dup = sorted({i for i in rids if rids.count(i) > 1})
    if dup:
        out.append(f"rulings: id {dup} が重なっています")
    for r in raw.get("rulings") or []:
        bad = sorted({v["source"] for v in r.get("values") or []} - set(ids))
        if bad:
            out.append(f"rulings の {r['id']}: values の source {bad} が sources の id {ids} にありません")
    for s in raw["sources"]:
        if s["kind"] == "files" and "${" not in s["at"] and _absolute(s["at"]):
            out.append(f"sources の {s['id']}: at は絶対パスで書けません（別の PC で読めない）。パスの変数（${{CHANNEL}} など）で"
                       f"書いてください: {s['at']}")
    purposes = {raw["purpose"], *(raw.get("kind_purposes") or {}).values()}
    if "promote" in purposes and not raw.get("core"):
        out.append("目的に promote（宣伝）があるのに core（核: 毎日くり返すこと）がありません")
    if "other" in purposes and not raw.get("purpose_note"):
        out.append("目的に other があるのに purpose_note（何のために出すか）がありません")
    lack = [r for r in ALWAYS_NEVER_SHOW if r not in {x["reason"] for x in raw["never_show"]}]
    if lack:
        out.append(f"never_show に reason {lack} の行がありません（{'・'.join(contents.REASONS[r] for r in lack)}は聞かなくても"
                   f"必ず入れる）")
    return out


def of_pack(pack: config.Pack | None) -> dict | None:
    """パックの profile（無ければ None）。あればスキーマと約束で確かめ、合わなければ止める。"""
    if pack is None or pack.data.get(KEY) is None:
        return None
    raw = pack.data[KEY]
    validate.check(_where(pack), raw, KEY)
    bad = problems_of(raw)
    if bad:
        raise RyousanError(f"{_where(pack)} が約束に合いません:\n" + "\n".join(f"  - {p}" for p in bad))
    return raw


def for_channel(key: str | None) -> dict | None:
    """再生数の分析のチャンネルの profile（無ければ None）。kind_purposes の型を domain.for_channel の型と食い違わせないよう、
    パックは domain.for_channel と同じ順で選ぶ: channel がそのチャンネルのパック → domain を持つパックが 1 つならそれ →
    今までのパックでないパックが 1 つならそれ。"""
    from . import titles
    try:
        ps = config.channel_packs()
    except config.ConfigError:
        return None
    if key:
        for p in ps:
            try:
                c = titles._pack_channel(p)
            except RyousanError:
                continue
            if c and c.key == key:
                return of_pack(p)
    with_d = [p for p in ps if p.data.get(domain.KEY) is not None]
    if with_d:
        return of_pack(with_d[0]) if len(with_d) == 1 else None
    new = [p for p in ps if not brand.is_legacy(p)]
    return of_pack(new[0]) if len(new) == 1 else None


def formats_without_promo(pack: config.Pack) -> set[str]:
    p = of_pack(pack)
    return set(p.get(WITHOUT_PROMO) or []) if p else set()


def _format_problems(pack: config.Pack, names: list[str], ps: list[config.Pack]) -> list[str]:
    """formats_without_promo の名前が、このパックの動画に使うフォーマットか・当て方に promo が無いか。"""
    out = []
    if not names:
        return out
    try:
        cands = formats.format_candidates()
    except config.ConfigError as e:
        return [f"{WITHOUT_PROMO} のフォーマットを探せません: {e}"]
    for name in names:
        hit = [(p, fp) for p, fp in cands if formats.format_name(p) == name]
        where = f"{WITHOUT_PROMO} の {name}"
        if not hit:
            have = sorted({formats.format_name(p) for p, _ in cands})
            out.append(f"{where}: フォーマットが登録されていません（作業フォルダの formats/ と素材パックの formats を探しました。"
                       f"登録済み: {have}）")
            continue
        p, fp = hit[0]
        try:
            fmt = json.loads(p.read_text(encoding="utf-8-sig"))
            owner = formats.pack_of_format(fmt, fp)
            ch = config.channel_pack(owner, ps)
        except (OSError, json.JSONDecodeError, config.ConfigError) as e:
            out.append(f"{where}: フォーマットを読めません: {e}")
            continue
        if ch.name != pack.name:
            out.append(f"{where}: パック {owner.name} のフォーマットで、その動画のチャンネルの設定はパック {ch.name} から引くので、"
                       f"この印は効きません（{config.FORMATS_OF} に {owner.name} を書いたパックの profile に書いてください）")
            continue
        try:
            from . import topics  # 小ネタの題材（段 C6c）
        except ImportError:
            continue
        fill_path = topics.find_fill(name, p, required=False)
        try:
            fill = topics.load_fill(fill_path) if fill_path else None
        except RyousanError as e:
            out.append(f"{where}: {e}")
            continue
        if fill and "promo" in fill:
            out.append(f"{where}: 当て方 {fill_path.name} に promo（告知の枠の行と部品）があります。告知の枠があるなら"
                       f" {WITHOUT_PROMO} から外し、無いなら当て方の promo を消してください")
    return out


def check(pack: config.Pack, ps: list[config.Pack]) -> list[str]:
    try:
        raw = of_pack(pack)
    except RyousanError as e:
        return [str(e)]
    if raw is None:
        return []
    errs = []
    kinds = raw.get("kind_purposes") or {}
    if kinds:
        try:
            have = domain.of_pack(pack).kinds
            bad = sorted(set(kinds) - set(have))
            if bad:
                errs.append(f"{_where(pack)} の kind_purposes: 型 {bad} が分野の型 {list(have)} にありません")
        except RyousanError as e:
            errs.append(str(e))
    return errs + [f"{_where(pack)} の {p}" for p in _format_problems(pack, raw.get(WITHOUT_PROMO) or [], ps)]


# --- 出力 ---

def _purpose(key: str, note: str | None = None) -> str:
    return f"{key}（{PURPOSES[key]}{'。' + note if note else ''}）"


def describe(raw: dict | None, pack: config.Pack) -> list[str]:
    if raw is None:
        return [NONE_LEGACY if brand.is_legacy(pack) else NONE_NEW]
    L = [f"聞き取り: {raw['interviewed']}（素材パック {pack.name} の profile）",
         f"目的: {_purpose(raw['purpose'], raw.get('purpose_note'))}"]
    for k, v in (raw.get("kind_purposes") or {}).items():
        L.append(f"  型 {k}: {_purpose(v)}")
    a = raw.get("audience")
    L.append("見る人: " + (f"{a['who']}（{AUDIENCES[a['who']]}）" + (f"。{a['note']}" if a.get("note") else "")
                         if a else "書かれていない（既定は outside = まだ知らない外の人）"))
    if raw.get("core"):
        L.append(f"核: {raw['core']['loop']}")
        if raw["core"].get("difference"):
            L.append(f"  ほかとの違い: {raw['core']['difference']}")
    L.append(f"事実の出どころ: {len(raw['sources'])} 件（食い違ったら rank の小さいほうを先に信じる）")
    for s in sorted(raw["sources"], key=lambda s: (s.get("rank") or 99, s["id"])):
        bits = [SOURCE_KINDS[s["kind"]]] + ([s["at"]] if s.get("at") else []) \
            + ([f"使ってよい読み取りのツール {'・'.join(s['tools'])}"] if s.get("tools") else []) \
            + ([f"rank {s['rank']}"] if s.get("rank") else []) + ([f"確かめた日 {s['checked']}"] if s.get("checked") else [])
        L.append(f"  - {s['id']}（{'、'.join(bits)}）: {s['covers']}")
    rulings = raw.get("rulings") or []
    L.append(f"食い違いの裁定: {len(rulings)} 件" + ("" if rulings else "（なし）"))
    for r in rulings:
        vals = "、".join(f"{v['source']}: {v['value']}" for v in r.get("values") or [])
        say = f"「{r['say']}」と言う" if r["say"] is not None else "言わない（台詞にしない）"
        L.append(f"  - {r['question']}: {say}" + (f"（{vals}）" if vals else "")
                 + (f"。{r['by']}、{r['date']}" if r.get("by") and r.get("date") else ""))
    L.append(f"映さないもの: {len(raw['never_show'])} 件（素材ごと・区間ごとの印は contents.json）")
    for x in raw["never_show"]:
        L.append(f"  - {x['what']}（{x['reason']}: {contents.REASONS[x['reason']]}" + (f"。{x['where']}" if x.get("where") else "") + "）")
    wp = raw.get(WITHOUT_PROMO) or []
    L.append("告知の枠が無いと確かめたフォーマット: " + ("・".join(wp) if wp else "なし"))
    return L


def show(fmt_name: str | None = None) -> list[str]:
    ps = config.packs()
    chs = [config.channel_pack(brand._format_pack(fmt_name), ps)] if fmt_name else config.channel_packs(ps)
    L = []
    for ch in chs:
        L.append(f"== チャンネルのパック {ch.name}")
        L += ["  " + x for x in describe(of_pack(ch), ch)]
    return L


def summary(raw: dict) -> str:
    return (f"profile は合っています（目的 {raw['purpose']}、出どころ {len(raw['sources'])} 件、裁定 {len(raw.get('rulings') or [])} 件、"
            f"映さないもの {len(raw['never_show'])} 件、告知の枠の無いフォーマット {len(raw.get(WITHOUT_PROMO) or [])} 件、"
            f"聞き取り {raw['interviewed']}）")


def main(argv=None) -> int:
    utf8_console()
    ap = argparse.ArgumentParser(prog="python -m src.profile", description="pack.json の profile（チャンネルの聞き取りの答え）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--pack", help="素材パックの名前（省けばすべてのパック）")
    s = sub.add_parser("show")
    s.add_argument("--format", help="このフォーマットで作る動画のチャンネルの profile だけ")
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
            raw = of_pack(p)
            if ch.name != p.name:
                print(f"{p.name}: チャンネルの設定はパック {ch.name} から引きます"
                      + ("（このパックの profile は、このパックのフォーマットの動画には使いません）" if raw else ""))
                continue
            print(f"{p.name}: " + (summary(raw) if raw else describe(None, p)[0]))
        return rc
    except (RyousanError, config.ConfigError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
