"""台本の主張の記録と、事実の出どころの検査（YMM4 版 P340〜P344、docs/段B-B3.5-聞き取り.md 7 章）。

使い方:
  python -m src.claims check <台本>   # 量産の台本（src.build。format で登録したフォーマットを指すもの）の主張を確かめる

主張の記録は台本の隣の <台本の名前>.claims.json（schemas/claims.schema.json）。チャンネルのパック（config.channel_pack）の
pack.json に profile（聞き取りの答え）があるときだけ確かめる。組み立て（src.build）は .aup2 を書く前に同じ検査を通す。
終了コード: 0 = 通った（profile の無い今までのパックは確かめずに 0）、1 = 直すことがある（書き出さない）、
2 = 出どころの無い事実がある（書き出さずに利用者に聞く）か、聞き取りがまだ。

確かめること: 親と違う字幕の行（行の id はフォーマットの lines の id。L01 など）がすべて記録にあるか、事実に登録済みの出どころ・場所・引用があるか、引用が出どころの写し
（作業フォルダの sources/<パック名>/<id>/、files は at の場所も）にあるか、裁定（profile.rulings）と違う値を言っていないか。
引用から主張が本当に言えるかは確かめない（下書きの表を利用者が見る）。
"""
from __future__ import annotations

import argparse
import dataclasses
import html
import re
import sys
import unicodedata
from pathlib import Path

from . import assets, brand, config, formats, profile, validate
from .errors import RyousanError
from .interview import copies_dir
from .config import load_json
from .console import utf8_console

SCHEMA = "claims"
SUFFIX = ".claims.json"
TYPES = {"fact": "事実", "reaction": "ツッコミ・相づち", "call": "呼びかけ"}
ANSWERS = ("資料を足す（python -m src.interview copy で写しを取り、profile.sources に登録して、出どころと引用を書く）",
           "利用者の言葉として記録する（kind user の出どころで、聞いた日を checked、言葉を quote に書く）",
           "その行を、出どころのある別の主張に書き直す")
COPY_RECORD = "写し.json"
SKIP_EXT = {".pdf"}
HTML_EXT = {".html", ".htm", ".xml"}
# AviUtl2 のテキストの制御文字（色 <#ff0000>・<#>、大きさ <s…>、位置 <p…>、速さ <r…>、待ち <w…>、消去 <c…>）
TEXT_TAG = re.compile(r"<(?:#[0-9a-fA-F,]*|[sprwc](?:[-+*\d.,][^<>]*)?)>")


class ClaimsPending(RyousanError):
    """出どころの無い事実があるので書き出さない（利用者に聞く）。"""

    def __init__(self, report: Report):
        super().__init__(f"出どころの無い事実が {len(report.asks)} 件あるので書き出しません（主張の記録 {report.path}）")
        self.report = report


@dataclasses.dataclass
class Said:
    """台本の、親と違う字幕の行。"""
    id: str
    text: str
    promo: bool = False  # 告知の中身（聞き取りで出どころを確かめた promo.lines）が埋めた行


@dataclasses.dataclass
class Report:
    state: str  # legacy = profile の無い今までのパック／none = 聞き取りがまだ／checked = 確かめた
    pack: str | None
    path: Path
    rows: list[dict] = dataclasses.field(default_factory=list)
    errors: list[str] = dataclasses.field(default_factory=list)
    asks: list[str] = dataclasses.field(default_factory=list)
    notes: list[str] = dataclasses.field(default_factory=list)

    @property
    def rc(self) -> int:
        if self.state == "none":
            return 2
        return 1 if self.errors else 2 if self.asks else 0

    def record(self) -> dict:
        return {"file": str(self.path), "pack": self.pack, "rows": self.rows, "notes": self.notes}


def path_of(script_path: Path) -> Path:
    return Path(script_path).with_name(Path(script_path).stem + SUFFIX)


def home_of(fmt: dict, pack: config.Pack | None) -> config.Pack | None:
    """動画のチャンネルのパック（決まらなければ None。そのときは ${PACK} も決まらず、量産は後で止まる）。"""
    try:
        return config.channel_pack(assets.pack_of_format(fmt, pack))
    except config.ConfigError:
        return None


def flat(s: str) -> str:
    """照らし合わせる形: 全角・半角を揃え、空白と改行を除く。"""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))


def _short(s: str, n: int = 24) -> str:
    s = s.replace("\r\n", "／").replace("\n", "／")
    return s if len(s) <= n else s[:n] + "…"


# --- 出どころの写し ---

def _text_of(p: Path) -> str | None:
    if p.name == COPY_RECORD or p.suffix.lower() in SKIP_EXT:
        return None
    data = p.read_bytes()
    if b"\x00" in data:
        return None
    s = data.decode("utf-8", errors="ignore")
    if p.suffix.lower() in HTML_EXT:
        s = re.sub(r"<(script|style)\b.*?</\1\s*>", " ", s, flags=re.S | re.I)
        s = html.unescape(re.sub(r"<[^>]+>", " ", s))
    return s


def copy_places(src: dict, home: config.Pack) -> list[Path]:
    """出どころの写しを探す場所: 作業フォルダの sources/<パック名>/<id>/ と、files の at（パスの変数を展開した場所）。"""
    out = [copies_dir(home.name, src["id"])]
    if src["kind"] == "files":
        ctx = {"PACK": lambda: home.dir, "CHANNEL": lambda: home.dir, "WORKSPACE": config.workspace_dir}
        at = src["at"]
        out.append(Path(assets.expand(at, ctx, f"出どころ {src['id']} の at")) if assets.has_var(at) else home.dir / at)
    return out


def copy_texts(src: dict, home: config.Pack) -> tuple[list[str], list[Path]]:
    texts = []
    places = copy_places(src, home)
    for place in places:
        files = [place] if place.is_file() else sorted(x for x in place.rglob("*") if x.is_file()) if place.is_dir() else []
        texts += [t for t in map(_text_of, files) if t]
    return texts, places


# --- 検査 ---

def mentions(ruling: dict, text: str) -> bool:
    keys = ruling.get("keys") or []
    t = flat(text)
    return bool(keys) and all(any(flat(k) in t for k in group) for group in keys)


def ruling_problems(rulings: list[dict], units: list[tuple[list[str], str]]) -> list[str]:
    out = []
    for r in rulings:
        for ids, text in units:
            if not mentions(r, text):
                continue
            by = f"（{r['by']}、{r['date']}）" if r.get("by") and r.get("date") else ""
            head = f"行 {'・'.join(ids)}「{_short(text)}」"
            if r["say"] is None:
                out.append(f"{head}: 「{r['question']}」は言わないと裁定しています{by}。この論点を台詞から外してください")
            elif flat(r["say"]) not in flat(text):
                out.append(f"{head}: 「{r['question']}」は「{r['say']}」と言うと裁定しています{by}。台詞の値が違います")
    return list(dict.fromkeys(out))


def examine(script_path: Path, said: list[Said], home: config.Pack | None) -> Report:
    path = path_of(script_path)
    prof = profile.of_pack(home)
    if prof is None:
        return Report("legacy" if brand.is_legacy(home) else "none", home.name if home else None, path)
    rep = Report("checked", home.name, path)
    by_id = {s.id: s for s in said}
    own = [s.id for s in said if not s.promo]
    if path.is_file():
        doc = load_json(path, "主張の記録")
        validate.check(f"主張の記録 {path}", doc, SCHEMA)
    else:
        doc = {"claims": []}
        rep.errors.append(f"主張の記録がありません: {path}（台本の親と違う台詞の行 {own} ごとに、事実・ツッコミ・呼びかけと事実の"
                          f"出どころを書く。schemas/claims.schema.json）")
    stem = Path(script_path).stem
    if doc.get("script") and doc["script"] != stem:
        rep.errors.append(f"主張の記録の script が {doc['script']!r} です（台本 {stem!r} の記録ではないかもしれません）")
    sources = {s["id"]: s for s in prof["sources"]}
    covered: set[str] = set()
    copies: dict[str, tuple[list[str], list[Path]]] = {}
    units: list[tuple[list[str], str]] = []
    for k, c in enumerate(doc["claims"]):
        ids = c["lines"]
        where = f"主張 {k + 1}（行 {'・'.join(ids)}）"
        bad = [i for i in ids if i not in by_id]
        if bad:
            rep.errors.append(f"{where}: 行 {bad} は、台本の親と違う台詞の行にありません（ある行: {own or 'なし'}）")
        hit = [by_id[i] for i in ids if i in by_id]
        covered |= {s.id for s in hit}
        text = "".join(s.text for s in hit)
        units.append(([s.id for s in hit], text))
        row = {"lines": ids, "type": c["type"], "claim": c.get("claim"), "source": c.get("source"),
               "where": c.get("where"), "quote": c.get("quote"), "kind": None}
        rep.rows.append(row)
        if c["type"] != "fact":
            continue
        if not c.get("claim"):
            rep.errors.append(f"{where}: 事実（fact）なのに claim（何を言っているか）がありません")
        sid = c.get("source")
        if sid is None:
            if c.get("ask"):
                rep.asks.append(f"行 {'・'.join(ids)}「{_short(text)}」: {c['ask']}（主張: {c.get('claim') or '—'}）")
            else:
                rep.errors.append(f"{where}: 出どころが null なのに ask（利用者に何を聞くか）がありません")
            continue
        src = sources.get(sid)
        if src is None:
            rep.errors.append(f"{where}: 出どころ {sid!r} が登録されていません（profile.sources の id: {sorted(sources)}）。"
                              f"資料なら channel スキルで出どころを足す（「出どころを足して」）")
            continue
        row["kind"] = src["kind"]
        lack = [f for f in ("where", "quote") if not c.get(f)]
        if src["kind"] == "user" and not c.get("checked"):
            lack.append("checked")
        if lack:
            rep.errors.append(f"{where}: 出どころ {sid}（{profile.SOURCE_KINDS[src['kind']]}）の {'・'.join(lack)} がありません")
            continue
        if src["kind"] == "mcp":
            rep.notes.append(f"{where}: 出どころ {sid}（MCP）は写しが残らないので、引用は形だけを確かめました")
            continue
        if src["kind"] == "user":
            continue
        if sid not in copies:
            copies[sid] = copy_texts(src, home)
        texts, places = copies[sid]
        if not texts:
            rep.errors.append(f"{where}: 出どころ {sid} の写しがありません（探した場所: {'・'.join(map(str, places))}）。"
                              f"python -m src.interview copy {home.name} {sid} <URL かファイル> で写しを取ってください")
        elif not any(flat(c["quote"]) in flat(t) for t in texts):
            rep.errors.append(f"{where}: 引用「{c['quote']}」が出どころ {sid} の写しにありません（空白と改行の違いは無視して探しました。"
                              f"写し: {'・'.join(map(str, places))}）。資料の文をそのまま写してください")
    lack = [i for i in own if i not in covered]
    if lack and path.is_file():
        rep.errors.append(f"親と違う台詞の行 {lack} が主張の記録にありません（fact・reaction・call のどれかで書く）")
    units += [([s.id], s.text) for s in said if s.id not in covered]
    rep.errors += ruling_problems(prof.get("rulings") or [], units)
    return rep


def enforce(rep: Report) -> Report | None:
    """組み立ての前: 確かめたなら破れで止める（1 = 直す、2 = 聞く）。確かめないパックは None。"""
    if rep.state != "checked":
        return None
    if rep.errors:
        msg = "台本の主張が出どころの約束に合いません（書き出していません。python -m src.claims check <台本> で表が出る）:\n"
        msg += "\n".join(f"  - {e}" for e in rep.errors)
        if rep.asks:
            msg += "\n出どころの無い事実（直した後に聞く）:\n" + "\n".join(f"  - {a}" for a in rep.asks)
        raise RyousanError(msg)
    if rep.asks:
        raise ClaimsPending(rep)
    return rep


# --- 出力 ---

def table(rep: Report) -> list[str]:
    L = ["| 行 | 種類 | 主張 | 出どころ | 引用 |", "|---|---|---|---|---|"]
    for r in rep.rows:
        if r["type"] != "fact":
            src = "—"
        elif r["source"] is None:
            src = "**無し（質問へ）**"
        else:
            src = f"{r['source']}（{'利用者の言葉' if r['kind'] == 'user' else r['where'] or ''}）"
        quote = f"「{r['quote']}」" if r["quote"] else "—"
        L.append(f"| {'・'.join(r['lines'])} | {TYPES[r['type']]} | {r['claim'] or '—'} | {src} | {quote} |")
    return L


def summary(rep: Report) -> str:
    facts = [r for r in rep.rows if r["type"] == "fact"]
    user = sum(1 for r in facts if r["kind"] == "user")
    return (f"主張 {len(rep.rows)} 件（事実 {len(facts)} 件。うち利用者の言葉 {user} 件・出どころ無し "
            f"{sum(1 for r in facts if r['source'] is None)} 件）")


def describe_record(rec: dict | None) -> list[str]:
    """組み立ての報告に出す行（確かめなかったら無し）。"""
    if not rec:
        return []
    rep = Report("checked", rec["pack"], Path(rec["file"]), rows=rec["rows"], notes=rec["notes"])
    L = [f"  主張の検査: 通った。{summary(rep)}（{rep.path.name}）"]
    L += [f"    利用者の言葉: 行 {'・'.join(r['lines'])}「{r['claim']}」（{r['where']}）" for r in rep.rows
          if r["type"] == "fact" and r["kind"] == "user"]
    return L + [f"  注意: {n}" for n in rep.notes]


def report_lines(rep: Report, script_path: Path) -> list[str]:
    if rep.state == "legacy":
        return [f"検査しません: チャンネルのパック {rep.pack or '（決まらない）'} は profile（聞き取りの答え）の無い今までのパックです"
                f"（事実の出どころの登録が無い）"]
    if rep.state == "none":
        return [f"検査できません: チャンネルのパック {rep.pack} は聞き取りがまだです（事実の出どころが決まっていない）。"
                f"channel スキル（「聞き取りをして」）で済ませてください（python -m src.interview ready）"]
    L = [f"主張の検査: {script_path}（主張の記録 {rep.path}、チャンネルのパック {rep.pack}）"]
    if rep.rows:
        L += table(rep)
    L.append(summary(rep))
    L += [f"注意: {n}" for n in rep.notes]
    if rep.errors:
        L.append(f"直すこと（{len(rep.errors)} 件。書き出しません）:")
        L += [f"  - {e}" for e in rep.errors]
    if rep.asks:
        L.append(f"出どころの無い事実（{len(rep.asks)} 件。書き出さずに利用者に聞く）:")
        L += [f"  - {a}" for a in rep.asks]
        L.append("答え方: " + " ／ ".join(f"{k + 1}. {a}" for k, a in enumerate(ANSWERS)))
    if rep.rc == 0:
        L.append("通りました")
    return L


def plain(s: str) -> str:
    """字幕の文から AviUtl2 の制御文字を除く（色を付けただけの行を、親と違う行にしない）。"""
    return TEXT_TAG.sub("", s or "")


def _caption(e: dict) -> str:
    caps = e.get("captions")
    return plain("\n".join(caps) if isinstance(caps, list) and caps else e.get("text") or "")


def said_lines(fmt: formats.Format, entries: list, promo_ids: set[str] = frozenset()) -> list[Said]:
    """フォーマットの行と台本の行（固定の行を埋めた後）を順に組み、字幕が親と違う行を返す（読みだけの違いは主張を変えない）。
    promo_ids は告知の中身が埋めた行（聞き取りで出どころを確かめたので、主張の記録は要らない。裁定は当てる）。"""
    out = []
    for i, e in enumerate(entries):
        spec = fmt.lines[i] if i < len(fmt.lines) else {}
        if not isinstance(e, dict):
            continue
        text = _caption(e)
        if flat(text) != flat(plain(spec.get("parent_text") or "")):
            lid = spec.get("id") or f"L{i + 1:02d}"
            out.append(Said(lid, text, lid in promo_ids))
    return out


def home_of_format(fmt: formats.Format) -> config.Pack | None:
    return home_of(fmt.data, fmt.pack)


def check(script_path: Path) -> Report:
    from .build import load_script, prepare
    script_path = Path(script_path).resolve()
    if isinstance(load_script(script_path).get("parent"), str):
        # 親を直接指す台本はチャンネルが決まらないので、確かめない（組み立ても parent を先に使う）
        return examine(script_path, [], None)
    pr = prepare(script_path)  # 組み立ての前半（題材ファイル・告知の中身で埋めた後の行）をそのまま使う
    return examine(script_path, pr.said, home_of_format(pr.fmt))


def main(argv=None) -> int:
    utf8_console()
    ap = argparse.ArgumentParser(prog="python -m src.claims", description="台本の主張の記録と、事実の出どころの検査")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("script", help="量産の台本（.json）。主張の記録は隣の <台本の名前>.claims.json")
    a = ap.parse_args(argv)
    try:
        p = Path(a.script)
        if not p.is_file():
            raise RyousanError(f"台本がありません: {p}")
        rep = check(p)
    except (RyousanError, config.ConfigError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    print("\n".join(report_lines(rep, p.resolve())))
    return rep.rc


if __name__ == "__main__":
    sys.exit(main())
