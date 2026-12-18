"""題材ファイル（小ネタの題材）を、フォーマットの当て方に従って台本の lines・trivia・images に直す（YMM4 版 P243〜P246）。

使い方:
  python -m src.topics check <題材ファイル> [--format <名前>]   # 題材ファイルのスキーマと、当て方に足りる役割があるか
  python -m src.topics fill <台本.json>                       # 台本を題材ファイルで埋めた結果（src.build が流す中身）を JSON で出す

題材ファイル（schemas/topics.schema.json）は行の id を持たず、台詞と絵を役割の名前（setup・fact・subject など）で持つ。
どの役割をどの行・どの枠に当てるかは、フォーマットの隣の <名前>.fill.json（schemas/fill.schema.json）が持つ。
台本に topics を書いたときだけ働く。台本の lines は親と同じ数・同じ順のまま書き、題材ファイルが埋める行は null にする
（埋めた行は字幕 1 つの行として当てる）。題材の読みの区切り（/）は、声のソフトに渡すときに「、」にする。
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from pathlib import Path

from . import config, formats, trivia, validate
from .config import load_json
from .console import utf8_console
from .errors import RyousanError

SUFFIX = ".fill.json"


def find_fill(name: str, fmt_path: Path, required: bool = True) -> Path | None:
    """フォーマットと同じフォルダ、無ければ作業フォルダの formats/ の <名前>.fill.json。required=False なら無ければ None。"""
    cands = [Path(fmt_path).parent / f"{name}{SUFFIX}"]
    try:
        cands.append(formats.formats_dir() / f"{name}{SUFFIX}")
    except config.ConfigError:
        pass
    for p in cands:
        if p.is_file():
            return p
    if not required:
        return None
    raise RyousanError(f"フォーマット {name!r} には題材の当て方（{name}{SUFFIX}）がありません。題材ファイルを流すには、"
                         f"どの文をどの行に、どの絵をどの枠に当てるかを {cands[0]} に書いてください（schemas/fill.schema.json）")


def load_fill(path: Path) -> dict:
    doc = load_json(path, "題材の当て方")
    validate.check(f"題材の当て方 {path}", doc, "fill")
    return doc


def load_topics(path: Path) -> dict:
    doc = load_json(path, "題材ファイル")
    validate.check(f"題材ファイル {path}", doc, "topics")
    ids = [t["id"] for t in doc["topics"]]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        raise RyousanError(f"題材ファイル {path} に同じ id の題材が 2 つ以上あります: {dup}")
    return doc


def check_fill(fill: dict, fmt: dict) -> list[str]:
    """当て方がフォーマットの小ネタの行・枠をすべて、重ならずに指しているか（告知の枠の promo は src.promo が見る）。"""
    out = []
    if fill["format"] != fmt["name"]:
        out.append(f"当て方の format {fill['format']!r} がフォーマットの名前 {fmt['name']!r} と違います")
    if "topics" not in fill:
        return out
    tri = fmt.get("trivia")
    if not tri:
        return out + [f"このフォーマット（{fmt['name']}）には小ネタの区間（trivia）が無いので、題材ファイルは流せません"]
    by_topic = {t["id"]: t for t in tri["topics"]}
    slots = {s["slot"]: s for s in tri["images"]}
    ids = {ln["id"] for ln in fmt.get("lines") or []}
    in_topics = {lid for t in tri["topics"] for lid in t["lines"]}
    seen = set()
    for k, ft in enumerate(fill["topics"]):
        where = f"当て方の topics[{k}]（{ft['topic']}）"
        t = by_topic.get(ft["topic"])
        if t is None:
            out.append(f"{where}: フォーマットに無い小ネタです（ある: {', '.join(by_topic)}）")
            continue
        if ft["topic"] in seen:
            out.append(f"{where}: 同じ小ネタを 2 回書いています")
        seen.add(ft["topic"])
        extra = [lid for lid in ft["lines"] if lid not in t["lines"]]
        if extra:
            out.append(f"{where}: 行 {extra} はこの小ネタの行ではありません（この小ネタの行: {t['lines']}）")
        lack = [lid for lid in t["lines"] if lid not in ft["lines"]]
        if lack:
            out.append(f"{where}: 小ネタの行 {lack} の当て先がありません（親の台詞が残るので、すべての行に役割を書く）")
        mine = [sid for sid, s in slots.items() if s["topic"] == ft["topic"]]
        extra = [sid for sid in ft["images"] if sid not in mine]
        if extra:
            out.append(f"{where}: 画像の枠 {extra} はこの小ネタの枠ではありません（この小ネタの枠: {mine}）")
        lack = [sid for sid in mine if sid not in ft["images"]]
        if lack:
            out.append(f"{where}: 画像の枠 {lack} の当て先がありません（親の絵が残るので、すべての枠に役割を書く）")
    for lid in fill.get("lines", {}):
        if lid not in ids:
            out.append(f"当て方の lines: 行 {lid} がフォーマットにありません")
        elif lid in in_topics:
            out.append(f"当て方の lines: 行 {lid} は小ネタの行です（topics の lines に書く）")
    return out


def read_of(reading: str) -> str:
    """YMM4 版の読みの区切り（/）を、声のソフトが間として読む「、」にする。"""
    return re.sub(r"\s*/\s*", "、", reading).strip("、")


def line_entry(ln: dict) -> dict:
    return {"text": ln["text"].replace("\r\n", "\n"), "read": read_of(ln["reading"])}


def _pick(fill: dict, topics: dict, use: dict | None) -> tuple[list[tuple[dict, dict]], list[str]]:
    """(当て方の小ネタ, 題材) の組。use が無ければ題材ファイルの先頭から当て方の小ネタの順に当てる。"""
    by_id = {t["id"]: t for t in topics["topics"]}
    fills = {ft["topic"]: ft for ft in fill["topics"]}
    if use is None:
        if len(topics["topics"]) < len(fill["topics"]):
            return [], [f"題材ファイルの題材が {len(topics['topics'])} 本で、このフォーマットの小ネタ（{len(fill['topics'])} 本）に"
                        f"足りません。替える小ネタだけを台本の topics.use に書いてください（例: {{\"{fill['topics'][0]['topic']}\": "
                        f"\"{topics['topics'][0]['id']}\"}}）"]
        return list(zip(fill["topics"], topics["topics"])), []
    pairs, problems, seen = [], [], {}
    for ftid, tid in use.items():
        if ftid not in fills:
            problems.append(f"topics.use: {ftid!r} は当て方に無い小ネタです（ある: {', '.join(fills)}）")
            continue
        if tid not in by_id:
            problems.append(f"topics.use: 題材 {tid!r} は題材ファイルにありません（ある: {', '.join(by_id)}）")
            continue
        if tid in seen:
            problems.append(f"topics.use: 題材 {tid!r} を {seen[tid]} と {ftid} の両方に当てています")
            continue
        seen[tid] = ftid
        pairs.append((fills[ftid], by_id[tid]))
    order = [ft["topic"] for ft in fill["topics"]]
    pairs.sort(key=lambda p: order.index(p[0]["topic"]))
    return pairs, problems


def expand(script: dict, script_path: Path, fmt: formats.Format) -> tuple[dict, dict | None, list[str]]:
    """台本の topics を、題材ファイルと当て方で lines・trivia・images に直した台本を返す（元の台本は変えない）。
    topics の無い台本はそのまま返す。返すのは (台本, 記録, 注意)。約束に合わなければまとめて止める。"""
    spec = script.get("topics")
    if spec is None:
        return script, None, []
    if not isinstance(spec, dict) or not isinstance(spec.get("file"), str):
        raise RyousanError('台本の topics は {"file": "<題材ファイル>", "use": {…}（省いてよい）} で書いてください')
    problems = []
    both = [k for k in ("trivia", "images") if k in script]
    if both:
        problems.append(f"台本に topics（題材ファイル）と {'・'.join(both)} の両方があります。小ネタの題材はどちらか一方に書いてください"
                        f"（題材ファイルを使うなら、台本の {'・'.join(both)} を消す）")
    topics_path = (script_path.parent / spec["file"]).resolve() if not Path(spec["file"]).is_absolute() else Path(spec["file"])
    topics = load_topics(topics_path)
    fill_path = find_fill(fmt.name, fmt.path)
    fill = load_fill(fill_path)
    bad = check_fill(fill, fmt.data) if "topics" in fill else [
        "当て方に小ネタの topics がありません（告知の promo だけの当て方です）。題材ファイルを流すなら topics を書いてください"]
    if bad:
        raise RyousanError(f"題材の当て方 {fill_path} がフォーマットと合いません:\n" + "\n".join(f"  - {p}" for p in bad))
    pairs, more = _pick(fill, topics, spec.get("use"))
    problems += more
    order = {ln["id"]: k for k, ln in enumerate(fmt.lines)}
    new_lines: dict[str, dict] = {}
    tri, images, used, warnings = [], [], {}, []
    for ft, t in pairs:
        where = f"題材 {t['id']}（小ネタ {ft['topic']} に当てる）"
        lack = sorted({r for r in ft["lines"].values() if r not in t["lines"]})
        if lack:
            problems.append(f"{where}: 台詞の役割 {lack} がありません（このフォーマットの当て方が使う役割: "
                            f"{sorted(set(ft['lines'].values()))}、題材にある役割: {sorted(t['lines'])}）")
        lack = sorted({r for r in ft["images"].values() if r not in t["images"]})
        if lack:
            problems.append(f"{where}: 絵の役割 {lack} がありません（このフォーマットの当て方が使う役割: "
                            f"{sorted(set(ft['images'].values()))}、題材にある役割: {sorted(t['images'])}）")
        for lid, role in ft["lines"].items():
            if role in t["lines"]:
                new_lines[lid] = line_entry(t["lines"][role])
        tri.append({"topic": ft["topic"], **{k: t[k] for k in ("subject", "title", *trivia.REASON_FIELDS)}})
        for sid, role in ft["images"].items():
            if role in t["images"]:
                images.append({"slot": sid, "file": t["images"][role]["file"]})
        used[ft["topic"]] = t["id"]
    for lid, role in (fill.get("lines") or {}).items():
        if role in (topics.get("lines") or {}):
            new_lines[lid] = line_entry(topics["lines"][role])
        else:
            warnings.append(f"題材ファイルに {role}（行 {lid}）が無いので、{lid} は台本の行のままです")
    entries = list(script.get("lines") or [])
    if len(entries) != len(fmt.lines):
        problems.append(f"台本の lines の数（{len(entries)}）がフォーマットの行の数（{len(fmt.lines)}）と違います。"
                        f"題材ファイルが埋める行 {sorted(new_lines, key=order.get)} も null で書いてください")
    else:
        clash = [lid for lid in new_lines if entries[order[lid]] not in (None, {})]
        if clash:
            problems.append(f"台本の lines の {sorted(clash, key=order.get)} は題材ファイルが埋める行です。null にしてください")
    if problems:
        raise RyousanError("題材ファイルを台本に当てられません:\n" + "\n".join(f"  - {p}" for p in problems))
    out = copy.deepcopy(script)
    for lid, e in new_lines.items():
        out["lines"][order[lid]] = e
    out["trivia"] = tri
    out["images"] = sorted(images, key=lambda im: [s["slot"] for s in fmt.data["trivia"]["images"]].index(im["slot"]))
    if topics.get("kind") and not out.get("kind"):
        out["kind"] = topics["kind"]  # 動画の型: 台本の kind が先（YMM4 版 P255）
    rec = {"file": str(topics_path), "name": topics["name"], "fill": str(fill_path), "use": used,
           "lines": sorted(new_lines, key=lambda lid: order.get(lid, len(order)))}
    return out, rec, warnings


def check_topics(path: Path, fmt_name: str | None = None) -> dict:
    topics = load_topics(path)
    res = {"ok": True, "name": topics["name"], "topics": [t["id"] for t in topics["topics"]], "errors": []}
    if fmt_name is None:
        return res
    f = formats.find(fmt_name)
    fmt = f.data
    fill_path = find_fill(f.name, f.path)
    fill = load_fill(fill_path)
    errors = check_fill(fill, fmt)
    if "topics" not in fill:
        errors.append("当て方に小ネタの topics がありません（告知の promo だけの当て方です）")
    for ft in fill.get("topics", []):
        need_l, need_i = set(ft["lines"].values()), set(ft["images"].values())
        ok = [t["id"] for t in topics["topics"] if need_l <= set(t["lines"]) and need_i <= set(t["images"])]
        res.setdefault("fits", {})[ft["topic"]] = ok
        if not ok:
            errors.append(f"小ネタ {ft['topic']} に当てられる題材がありません（要る役割: 台詞 {sorted(need_l)}・絵 {sorted(need_i)}）")
    res.update(format=fmt["name"], fill=str(fill_path), errors=errors, ok=not errors)
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="題材ファイルの確かめと、台本に当てた結果を JSON で出す")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("topics")
    c.add_argument("--format", help="このフォーマットの当て方に足りる役割があるかも見る")
    f = sub.add_parser("fill")
    f.add_argument("script")
    a = ap.parse_args(argv)
    utf8_console()
    try:
        if a.cmd == "check":
            r = check_topics(Path(a.topics), a.format)
        else:
            from .build import load_script
            sp = Path(a.script).resolve()
            script = load_script(sp)
            if not isinstance(script.get("format"), str):
                raise RyousanError("題材ファイルを当てるのは、format でフォーマットを指す台本だけです")
            filled, rec, warnings = expand(script, sp, formats.find(script["format"]))
            r = {"script": filled, "topics": rec, "warnings": warnings}
    except RyousanError as e:
        r = {"error": str(e)}
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 1 if "error" in r or r.get("ok") is False else 0


if __name__ == "__main__":
    sys.exit(main())
