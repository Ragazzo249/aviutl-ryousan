"""横の解説動画の台本と `.aup2` を、書き出す前に確かめる。概要欄の文も作る（決定 P51・P52）。

使い方:
  python -m src.explain_check facts <台本.json>              数字を言う文に出どころがあるか、一次の資料かを見る（声は要らない）
  python -m src.explain_check kana <台本.json> [--voice <キャラ>]   声のソフトが付けた読み（カナ）を全行並べる
  python -m src.explain_check stills <.aup2> [--scenes 3,19]  場面ごとの終わり際のコマを描き、番号つきの一覧画像にする
  python -m src.explain_check describe <.aup2>               概要欄の文（目次・クレジット・出典）を書く
stills と describe は、src.explain が `.aup2` の隣に書く `<名前>.scenes.json` を読む。
"""
from __future__ import annotations

import argparse
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw

from . import config, credits, export
from .errors import RyousanError
from .explain import ExplainError, scenes_path
from .export_log import sha256
from .voice import voices as resolve_voices
from .voice.engines import reading

PRIMARY = "一次"
CELL, COLS, PER_SHEET = (960, 540), 3, 9
BEFORE_END = 12                                   # 終わりの消える動き（0.25 秒）の手前
CHAPTER_MIN = 10                                  # YouTube の目次は 3 つ以上・10 秒以上で働く
DESC_MAX = 5000


def load(path: Path) -> dict:
    script = config.load_json(path, "台本 ")
    if script.get("kind") != "explain":
        raise ExplainError(f"解説動画の台本ではありません（\"kind\": \"explain\" が無い）: {path}")
    return script


def lines_of(script: dict):
    for n, s in enumerate(script.get("scenes") or [], 1):
        for ln in s.get("lines") or []:
            yield n, ln


def ids(v) -> list[str]:
    return [] if v in (None, False) else [v] if isinstance(v, str) else list(v)


def used_sources(script: dict) -> list[str]:
    """文と画面で使った sources の id（出てきた順）。"""
    out: dict[str, None] = {}
    for s in script.get("scenes") or []:
        for v in [*(ln.get("src") for ln in s.get("lines") or []), s.get("source") if isinstance(s.get("source"), list) else None]:
            out.update(dict.fromkeys(ids(v)))
    return list(out)


# ---- 数字の出どころ -----------------------------------------------------------

def facts(script: dict) -> dict:
    """missing: 数字があるのに src の無い文、silent: 数字は無いが src も false も無い文、unknown: sources に無い id、broken: 欄の足りない出どころ、weak: 一次でない出どころと使う場面。"""
    src = script.get("sources") or {}
    blank = [(n, ln.get("text", "")) for n, ln in lines_of(script) if "src" not in ln]
    missing = [x for x in blank if re.search(r"[0-9０-９]", x[1])]
    used = used_sources(script)
    unknown = [i for i in used if i not in src]
    broken = [(i, k) for i in used if i in src for k in ("text", "url", "kind", "quote", "checked") if not src[i].get(k)]
    weak = [(i, src[i].get("kind"), sorted({n for n, ln in lines_of(script) if i in ids(ln.get("src"))}))
            for i in used if i in src and src[i].get("kind") != PRIMARY]
    return {"missing": missing, "silent": [x for x in blank if x not in missing], "unknown": unknown, "broken": broken, "weak": weak, "used": used}


def cmd_facts(a) -> int:
    script = load(Path(a.script))
    r = facts(script)
    for n, t in r["missing"]:
        print(f"- 場面 {n}: 数字の出どころが無い: {t}")
    for i in r["unknown"]:
        print(f"- sources に {i} がありません")
    for i, k in r["broken"]:
        print(f"- sources の {i} に {k} がありません")
    bad = r["missing"] or r["unknown"] or r["broken"]
    print("直すところがあります" if bad else f"数字の文には、どれも出どころがあります（{len(r['used'])} 件）")
    if r["silent"]:
        print("\n数字は無いが、出どころも false も書いていない文（事実を言っていれば src を書く）:")
        for n, t in r["silent"]:
            print(f"- 場面 {n}: {t}")
    if r["weak"]:
        print("\n一次の資料まで確かめていないもの（利用者に伝える）:")
        for i, kind, where in r["weak"]:
            print(f"- {script['sources'][i].get('text')}（{kind}。場面 {'・'.join(map(str, where)) or '画面だけ'}）")
    return 1 if bad else 0


# ---- 読み ---------------------------------------------------------------------

def cmd_kana(a) -> int:
    script = load(Path(a.script))
    who = a.voice or script.get("speaker")
    vs = resolve_voices(config.packs(), config.local_voices())
    if who not in vs:
        raise ExplainError(f"{who} の声が決まっていません（pack.json か作業フォルダの voices.json の characters に書く）")
    rows = [(n, ln.get("text", ""), ln.get("read") or ln.get("text", "")) for n, ln in lines_of(script)]
    with ThreadPoolExecutor(4) as ex:
        kana = list(ex.map(lambda r: reading(vs[who], r[2]), rows))
    if rows and kana[0] is None:
        print(f"{who} の声のソフトは読みを返しません。台本の読みを並べます")
    for (n, text, read), k in zip(rows, kana):
        print(f"{n} {text}\n    {read if k is None else re.sub(r'[/_]', '', k).replace(chr(39), '')}")
    return 0


# ---- 絵 -----------------------------------------------------------------------

def timing(aup2_path: Path) -> dict:
    return config.load_json(scenes_path(aup2_path), "場面の時刻（src.explain で組み直すとできる） ")


def pick(scenes: list[dict], only: str | None) -> list[dict]:
    if not only:
        return scenes
    try:
        want = [int(v) for v in only.split(",")]
    except ValueError:
        raise ExplainError(f"--scenes は場面の番号を , でつないで書いてください: {only}") from None
    by = {s["no"]: s for s in scenes}
    if gone := [n for n in want if n not in by]:
        raise ExplainError(f"場面 {'・'.join(map(str, gone))} はありません（1〜{len(scenes)}）")
    return [by[n] for n in want]


def sheets(shots: list[tuple[int, Image.Image]], head: Path) -> list[Path]:
    out = []
    for k in range(0, len(shots), PER_SHEET):
        part = shots[k:k + PER_SHEET]
        rows = -(-len(part) // COLS)
        sheet = Image.new("RGB", (CELL[0] * min(COLS, len(part)), CELL[1] * rows))
        for j, (no, im) in enumerate(part):
            im = im.convert("RGB").resize(CELL, Image.LANCZOS)
            ImageDraw.Draw(im).text((8, 4), str(no), fill=(255, 0, 255), font_size=34, stroke_width=2, stroke_fill=(255, 255, 255))
            sheet.paste(im, (j % COLS * CELL[0], j // COLS * CELL[1]))
        out.append(head.with_name(f"{head.name}_{k // PER_SHEET + 1}.jpg"))
        sheet.save(out[-1], quality=88)
    return out


def stills(aup2_path: Path, only: str | None = None, launcher=None, client_factory=None) -> list[Path]:
    scenes = pick(timing(aup2_path)["scenes"], only)
    t = export.target(aup2_path)
    if launcher is None:
        launcher, client_factory = export.tools(t)
    head = config.out_dir() / "explain" / aup2_path.stem / ("絵" if not only else "絵_選んだ場面")
    head.parent.mkdir(parents=True, exist_ok=True)
    for old in head.parent.glob(f"{head.name}_[0-9]*.jpg"):
        old.unlink()
    with export.session(t, launcher, client_factory) as (client, inst):
        shots = [(s["no"], Image.open(BytesIO(export.render_frame(client, inst, t, max(s["start"], s["end"] - BEFORE_END))))) for s in scenes]
    return sheets(shots, head)


def cmd_stills(a) -> int:
    for p in stills(Path(a.aup2), a.scenes):
        print(p)
    return 0


# ---- 概要欄 -------------------------------------------------------------------

def plain(s: str) -> str:
    """画面の印（*赤*・_青_）と改行を外す。山かっこは YouTube の説明に書けない。"""
    return re.sub(r"\s*\n\s*", " ", re.sub(r"[*_]", "", s)).replace("<", "〈").replace(">", "〉").strip()


def clock(sec: float) -> str:
    m, s = divmod(int(sec), 60)
    return f"{m // 60}:{m % 60:02d}:{s:02d}" if m >= 60 else f"{m}:{s:02d}"


def chapters(times: dict, name: str) -> tuple[list[str], str | None]:
    """(目次の行, 注意)。頭は 0:00 にする。"""
    fps = times["fps"]
    marks = [(s["start"] / fps, plain(s["title"] or "")) for s in times["scenes"] if s["type"] == "chapter"]
    if not marks or marks[0][0] >= CHAPTER_MIN:
        marks.insert(0, (0.0, plain(name)))
    marks[0] = (0.0, marks[0][1])
    ends = [m[0] for m in marks[1:]] + [(times["scenes"][-1]["end"] + 1) / fps]
    short = [w for (a, w), b in zip(marks, ends) if b - a < CHAPTER_MIN]
    note = "章が 3 つに足りないので" if len(marks) < 3 else f"{CHAPTER_MIN} 秒より短い章（{'・'.join(short)}）があるので" if short else None
    return [f"{clock(a)} {w}" for a, w in marks], note and f"{note}、YouTube の目次にはなりません"


def describe(aup2_path: Path) -> tuple[str, list[str]]:
    times = timing(aup2_path)
    path = Path(times["script"])
    script = load(path)
    notes = []
    if sha256(path) != times["script_sha256"]:
        notes.append("台本が、組み立てたあとに変わっています。src.explain で組み直してください（時刻がずれます）")
    toc, warn = chapters(times, script.get("name") or path.stem)
    notes += [warn] if warn else []
    c = credits.credits(aup2_path)
    notes += [f"出典の記録が無い素材: {f}" for f in c["not_in_manifest"]]
    src = script.get("sources") or {}
    used = [src[i] for i in used_sources(script) if i in src]
    seen = [plain(re.sub(r"^出典[:：]\s*", "", s["source"])) for s in script["scenes"] if isinstance(s.get("source"), str) and s["source"]]
    refs = [f"・{plain(x['text'])}" + (f"\n  {x['url']}" if x.get("url") else "") for x in used] + [f"・{t}" for t in dict.fromkeys(seen)]
    links = [ln for x in c["credits"] for ln in [x, *(f"  {u}" for u in c["credit_links"].get(x, []))]]
    parts = [str(script.get("description") or "").strip()]
    parts += ["\n".join([f"【{h}】", *body]) for h, body in (("目次", toc if not warn else []), ("素材と声", links), ("出典", refs)) if body]
    text = "\n\n".join(p for p in parts if p) + "\n"
    if not script.get("description"):
        notes.append("台本に description（概要欄の頭の文）がありません")
    if len(text) > DESC_MAX:
        notes.append(f"{len(text)} 字あり、YouTube の上限 {DESC_MAX} 字を超えています")
    return text, notes


def cmd_describe(a) -> int:
    p = Path(a.aup2)
    text, notes = describe(p)
    out = Path(a.out) if a.out else p.with_name(p.stem + "_概要欄.txt")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(text)
    print(f"書いた: {out}")
    for n in notes:
        print(f"注意: {n}")
    return 0


def main(argv=None) -> int:
    from .console import utf8_console
    ap = argparse.ArgumentParser(description="横の解説動画の台本と .aup2 を確かめる")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("facts")
    f.add_argument("script")
    f.set_defaults(run=cmd_facts)
    k = sub.add_parser("kana")
    k.add_argument("script")
    k.add_argument("--voice")
    k.set_defaults(run=cmd_kana)
    s = sub.add_parser("stills")
    s.add_argument("aup2")
    s.add_argument("--scenes")
    s.set_defaults(run=cmd_stills)
    d = sub.add_parser("describe")
    d.add_argument("aup2")
    d.add_argument("-o", "--out")
    d.set_defaults(run=cmd_describe)
    a = ap.parse_args(argv)
    utf8_console()
    try:
        return a.run(a)
    except RyousanError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
