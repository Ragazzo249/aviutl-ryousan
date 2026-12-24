"""告知の枠（YMM4 版 P232）に、素材パックの pack.json の promo（告知の中身）を入れる（YMM4 版 P247〜P250。写した: 決定 P25・P26）。

使い方:
  python -m src.promo check [--pack <名前>] [--format <名前>]   # pack.json の promo のスキーマとファイル、当て方に足りる中身があるか

告知の中身はチャンネルごとに 1 つなので、チャンネルのパック（config.channel_pack）の pack.json の promo
（schemas/promo.schema.json）に置く。チャンネルの聞き取り（src.interview）が書く。
どの行・どの部品に入れるかは、フォーマットの隣の当て方（<名前>.fill.json の promo。schemas/fill.schema.json）が持つ。
部品は親のオブジェクトを frame・layer（.aup2 の値。0 始まり）と、ファイル名か文字で指す。台詞は台本の行に入れ
（台本ではその行を null にする）、部品は組み立ての前に親で替える（小ネタの画像と同じ運び。src.trivia.apply）。
pack.json に promo が無いパックでは何もしない（親の告知がそのまま残る）。ただしチャンネルのパックがフォーマットの
パックと別なら、当て方に promo が無いフォーマットは止める（よその告知が黙って残るため）。チャンネルのパックの
profile.formats_without_promo に名前のある（告知の枠が無いと利用者が確かめた）フォーマットだけは通す。
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from . import assets, config, formats, media, profile, validate
from .aup2 import Object
from .console import utf8_console
from .errors import RyousanError

KEY = "promo"
ITEM_KINDS = ("text", "image", "audio", "video")
LONGER_TOL_SEC = 0.05


@dataclass
class Plan:
    pack: config.Pack
    promo: dict
    fill_path: Path
    lines: dict[str, dict]  # 行の id → 台本の行（text・read）
    swaps: list[dict] = field(default_factory=list)  # {slot, kind, frame, layer, text か ref・abs}


def of_pack(pack: config.Pack) -> dict | None:
    """パックの promo（無ければ None）。あればスキーマで確かめる。"""
    raw = pack.data.get(KEY)
    if raw is None:
        return None
    validate.check(f"素材パック {pack.name} の {config.PACK_FILE} の {KEY}", raw, "promo")
    return raw


def slot_kind(slot: dict) -> str:
    return next(k for k in ITEM_KINDS if k in slot)


def slot_ref(value: str, where: str, var: str = "PACK") -> str:
    """pack.json からの相対パスは ${PACK}/…（チャンネルのパックが別なら ${CHANNEL}/…）に直す（別の PC でも開けるように）。"""
    if assets.has_var(value):
        return value
    p = value.replace("\\", "/")
    if PurePosixPath(p).is_absolute() or (len(p) > 1 and p[1] == ":"):
        raise RyousanError(f"{where}: ファイルは pack.json からの相対パスか、パスの変数（${{PACK}} など）で書いてください"
                           f"（別の PC で開けないので絶対パスは書けません）: {value}")
    return f"${{{var}}}/{p}"


def _flat(s: str) -> str:
    from .claims import plain
    return re.sub(r"\s+", "", plain(s or ""))


def find_items(objects: list[Object], entries: list[dict]) -> tuple[list[Object | None], list[str]]:
    """当て方の items を親のオブジェクトに。frame・layer で 1 つに決め、parent_file・parent_text があれば照合する。"""
    out, problems, seen = [], [], {}
    for k, e in enumerate(entries):
        where = f"当て方の promo.items[{k}]（{e['slot']}、frame {e['frame']}・layer {e['layer']}）"
        hit = [o for o in objects if o.start == e["frame"] and o.layer == e["layer"] and media.kind_of(o)]
        bad = None
        if len(hit) != 1:
            bad = "親のこの frame・layer に、テキスト・画像・音声・動画のオブジェクトがありません"
        elif "parent_file" in e and media.file_name(hit[0]) != e["parent_file"]:
            bad = f"親のオブジェクトのファイル名 {media.file_name(hit[0])!r} が parent_file {e['parent_file']!r} と違います"
        elif "parent_text" in e and _flat(media.text_of(hit[0])) != _flat(e["parent_text"]):
            bad = f"親のオブジェクトの文字 {media.text_of(hit[0])!r} が parent_text {e['parent_text']!r} と違います"
        if bad:
            problems.append(f"{where}: {bad}（親を直したら当て方を合わせてください）")
            out.append(None)
            continue
        if id(hit[0]) in seen:
            problems.append(f"{where}: 同じオブジェクトを promo.items[{seen[id(hit[0])]}] でも指しています")
        seen[id(hit[0])] = k
        out.append(hit[0])
    return out, problems


def check_fill(fill: dict, fmt: dict, objects: list[Object] | None = None) -> list[str]:
    """当て方の promo が、フォーマットの行と親のオブジェクトを指しているか（告知の中身は見ない）。"""
    fp = fill.get(KEY)
    if not fp:
        return []
    out = []
    ids = {ln["id"] for ln in fmt.get("lines") or []}
    tri = {lid for t in (fmt.get("trivia") or {}).get("topics", []) for lid in t["lines"]}
    others = {lid for ft in fill.get("topics", []) for lid in ft["lines"]} | set(fill.get("lines") or {})
    for lid in fp["lines"]:
        if lid not in ids:
            out.append(f"当て方の promo.lines: 行 {lid} がフォーマットにありません")
        elif lid in tri or lid in others:
            out.append(f"当て方の promo.lines: 行 {lid} は小ネタ（topics・lines）にも当てています。どちらか一方に書いてください")
    if objects is not None:
        out += find_items(objects, fp["items"])[1]
    return out


def plan(f: formats.Format, objects: list[Object]) -> tuple[Plan | None, list[str]]:
    """パックの promo と当て方から、入れる台詞と替える部品を決める。promo の無いパックでは (None, [])。
    当て方が無ければ注意だけ返す（親の告知が残る）。約束に合わなければまとめて止める。"""
    from . import topics
    fmt = f.data
    try:
        fpack = assets.pack_of_format(fmt, f.pack)
    except config.ConfigError:
        return None, []
    owner = config.channel_pack(fpack)
    var = "PACK" if owner.name == fpack.name else "CHANNEL"
    promo = of_pack(owner)
    fill_path = topics.find_fill(f.name, f.path, required=False)
    fill = topics.load_fill(fill_path) if fill_path else None
    if var == "CHANNEL":
        has_frame = bool(fill) and KEY in fill
        marked = f.name in profile.formats_without_promo(owner)
        if marked and has_frame:
            raise RyousanError(f"フォーマット {f.name} は、チャンネルのパック {owner.name} の {profile.KEY}.{profile.WITHOUT_PROMO} で"
                               f"告知の枠が無いことになっていますが、当て方 {fill_path.name} に promo（告知の枠の行と部品）があります。"
                               f"告知の枠があるなら {profile.WITHOUT_PROMO} から外し、無いなら当て方の promo を消してください")
        if marked:
            return None, [f"フォーマット {f.name}（パック {fpack.name} のもの）は、チャンネルのパック {owner.name} の"
                          f" {profile.KEY}.{profile.WITHOUT_PROMO} で告知の枠が無いと確かめてあるので、告知を入れずに使います"
                          f"（親に告知の枠が残っていれば、パック {fpack.name} の告知がそのまま出ます）"]
        if not has_frame:
            where = f"当て方 {fill_path.name} に promo が" if fill_path else f"当て方（{f.name}{topics.SUFFIX}）が"
            raise RyousanError(f"フォーマット {f.name}（パック {fpack.name} のもの）を、チャンネルのパック {owner.name}（{config.FORMATS_OF} で"
                               f"パック {fpack.name} を名指ししたパック）の動画に使いますが、{where}無いので、親の告知"
                               f"（パック {fpack.name} のもの）が残ります。止めました。直し方: 親に告知の枠があるなら、当て方"
                               f" {f.name}{topics.SUFFIX} に promo（告知の枠の行と部品。schemas/fill.schema.json）を書き、"
                               f"{owner.dir / config.PACK_FILE} に promo（告知の中身。schemas/promo.schema.json）を書いてください。"
                               f"親に告知の枠が無いと確かめたなら、{owner.name} の {config.PACK_FILE} の {profile.KEY}."
                               f"{profile.WITHOUT_PROMO} に \"{f.name}\" を書いてください（schemas/profile.schema.json）")
    if promo is None:
        if var == "CHANNEL":
            raise RyousanError(f"フォーマット {f.name} には告知の枠がありますが、チャンネルのパック {owner.name}（{config.FORMATS_OF} で"
                               f"パック {fpack.name} を名指ししたパック）の {config.PACK_FILE} に promo がありません。このままでは親の告知"
                               f"（パック {fpack.name} のもの）が残るので止めました。{owner.dir / config.PACK_FILE} に promo を書いてください"
                               f"（schemas/promo.schema.json）")
        return None, []
    if not fill or KEY not in fill:
        where = f"当て方 {fill_path.name} に promo が" if fill_path else f"当て方（{f.name}{topics.SUFFIX}）が"
        return None, [f"素材パック {owner.name} に告知の中身（promo: {promo['name']}）がありますが、フォーマット {f.name} には"
                      f"告知の枠の{where}無いので、告知の枠は親のままです（告知の枠のあるフォーマットなら、"
                      f"{f.name}{topics.SUFFIX} に promo を書いてください。schemas/fill.schema.json）"]
    fp = fill[KEY]
    problems = check_fill(fill, fmt)
    hits, more = find_items(objects, fp["items"])
    problems += more
    ids = {ln["id"] for ln in f.lines}
    lack = sorted({r for r in fp["lines"].values() if r not in promo["lines"]})
    if lack:
        problems.append(f"告知の中身（{owner.name} の pack.json の promo.lines）に台詞の役割 {lack} がありません"
                        f"（この当て方が使う役割: {sorted(set(fp['lines'].values()))}、ある役割: {sorted(promo['lines'])}）。"
                        f"足りない台詞は親の告知のまま残るので、promo.lines に書き足してください")
    lines = {lid: topics.line_entry(promo["lines"][role]) for lid, role in fp["lines"].items()
             if role in promo["lines"] and lid in ids}
    lack = sorted({e["slot"] for e in fp["items"] if e["slot"] not in promo["slots"]})
    if lack:
        problems.append(f"告知の中身（{owner.name} の pack.json の promo.slots）に部品 {lack} がありません。"
                        f"足りない部品は親のまま残るので、promo.slots に書き足してください")
    ctx = assets.context(lambda: fpack.dir)
    swaps = []
    for e, o in zip(fp["items"], hits):
        slot = promo["slots"].get(e["slot"])
        if slot is None or o is None:
            continue
        kind = slot_kind(slot)
        where = f"promo.slots.{e['slot']}"
        if media.kind_of(o) != kind:
            have = media.kind_of(o)
            problems.append(f"{where}: {kind} の中身を、親の{media.KINDS_JA[have]}のオブジェクト（frame {e['frame']}・layer {e['layer']}）"
                            f"には入れられません（{media.KINDS_JA[have]}には {have} で書く）")
            continue
        sw = {"slot": e["slot"], "kind": kind, "frame": e["frame"], "layer": e["layer"]}
        if kind == "text":
            sw["text"] = slot["text"].replace("\r\n", "\n")
        else:
            try:
                sw["ref"] = slot_ref(slot[kind], where, var)
                sw["abs"] = assets.expand(sw["ref"], ctx, where)
            except (RyousanError, config.ConfigError) as x:
                if str(x) not in problems:
                    problems.append(str(x))
                continue
            if not Path(sw["abs"]).is_file():
                msg = (f"{where}: ファイルがありません: {sw['abs']}（pack.json の promo.slots.{e['slot']}.{kind} を直すか、"
                       f"ファイルを置いてください）")
                if msg not in problems:
                    problems.append(msg)
                continue
            if kind == "video":
                sw["start_sec"] = slot.get("start_sec", 0)
        swaps.append(sw)
    if problems:
        raise RyousanError("告知の中身を告知の枠に入れられません:\n" + "\n".join(f"  - {p}" for p in problems))
    return Plan(owner, promo, fill_path, lines, swaps), []


def expand(script: dict, f: formats.Format, p: Plan | None) -> dict:
    """台本の lines（親と同じ数・同じ順）の告知の行を、告知の中身で埋めた写し。台本ではその行を null にしておく。"""
    if p is None or not p.lines:
        return script
    order = {ln["id"]: k for k, ln in enumerate(f.lines)}
    entries = script.get("lines") or []
    if len(entries) != len(f.lines):
        return script  # 数の違いは組み立てが親の台詞の数と比べて止める
    clash = [lid for lid in p.lines if entries[order[lid]] not in (None, {})]
    if clash:
        raise RyousanError(f"台本の lines の {sorted(clash, key=order.get)} は告知の中身（pack.json の promo）が埋める行です。"
                           f"null にしてください")
    out = copy.deepcopy(script)
    for lid, e in p.lines.items():
        out["lines"][order[lid]] = dict(e)
    return out


def filled_lines(p: Plan | None) -> set[str]:
    return set(p.lines) if p else set()


def apply(objects: list[Object], p: Plan | None, fps: float, scene_width: float,
          scene_height: float) -> tuple[list[dict], list[str]]:
    """親の告知の部品を替える（objects をその場で書き換える）。返すのは (部品ごとの記録, 注意)。画像・動画の拡大率は、
    親の素材の長い辺に合わせる。"""
    if p is None or not p.swaps:
        return [], []
    from .build import fit_caption
    by_key = {(o.start, o.layer): o for o in objects}
    recs, notes = [], []
    next_sec: dict[str, float] = {}
    for w in sorted(p.swaps, key=lambda w: (w["frame"], w["layer"])):
        o = by_key[(w["frame"], w["layer"])]
        rec = {"slot": w["slot"], "kind": w["kind"], "frame": w["frame"], "layer": w["layer"]}
        if w["kind"] == "text":
            rec.update(**{"from": media.text_of(o), "to": w["text"]})
            before = o.effects[0].get("テキスト") or ""
            media.set_text(o, w["text"])
            note = fit_caption(o, o.effects[0].get("テキスト"), scene_width, scene_height, before)
            if note:
                notes.append(f"告知の {w['slot']}（frame {w['frame']}）の{note}")
            recs.append(rec)
            continue
        old = media.file_of(o)
        rec.update(**{"from": media.file_name(o), "to": PurePosixPath(w["abs"].replace("\\", "/")).name, "path": w["ref"]})
        sec = (o.end - o.start + 1) / fps
        if w["kind"] in ("image", "video"):
            ps, ns = media.media_size(old), media.media_size(w["abs"])
            before = media.zoom_of(o)
            if not (ps and ns and media.scale_zoom(o, max(ps) / max(ns))):
                notes.append(f"告知の {w['slot']}（frame {w['frame']}）: 親か告知の{media.KINDS_JA[w['kind']]}の大きさを読めなかったので、"
                             f"拡大率は親のまま {before}")
            rec["zoom"] = [before, media.zoom_of(o)]
        if w["kind"] == "audio":
            dur = media.media_duration(w["abs"])
            rec["file_sec"] = dur
            if dur is not None and dur > sec + LONGER_TOL_SEC:
                notes.append(f"告知の {w['slot']}（frame {w['frame']}）: 音（{dur:.2f} 秒）が親のオブジェクトの長さ（{sec:.2f} 秒）より長いので、"
                             f"終わりが切れます。音を {sec:.2f} 秒までに収めてください")
        elif w["kind"] == "video":
            eff = o.effects[0]
            rate = float(eff.get("再生速度") or 100.0) / 100.0
            start = next_sec.get(w["slot"], float(w["start_sec"]))
            rec.update(offset_from=eff.get("再生位置"), offset_sec=round(start, 3))
            eff.set("再生位置", f"{start:.3f}")
            next_sec[w["slot"]] = start + sec * rate
        media.set_file(o, w["abs"])
        recs.append(rec)
    for slot, need in next_sec.items():
        w = next(w for w in p.swaps if w["slot"] == slot)
        dur = media.media_duration(w["abs"])
        if dur is not None and need > dur + LONGER_TOL_SEC:
            n = sum(1 for x in p.swaps if x["slot"] == slot)
            notes.append(f"告知の {slot}: 動画（{dur:.2f} 秒）が、当てた {n} か所の合計（{w['start_sec']:g} 秒から {need:.2f} 秒まで）より短いので、"
                         f"後ろのほうは動画の終わりを過ぎます。{need:.2f} 秒より長い動画にするか、当てる所を減らしてください")
    return recs, notes


def record(p: Plan | None, recs: list[dict]) -> dict | None:
    if p is None:
        return None
    return {"name": p.promo["name"], "kind": p.promo.get("kind"), "pack": p.pack.name, "fill": str(p.fill_path),
            "lines": sorted(p.lines), "items": recs}


def describe_record(pr: dict | None) -> list[str]:
    if not pr:
        return []
    out = [f"告知: {pr['name']}（パック {pr['pack']} の promo）を当て方 {Path(pr['fill']).name} で告知の枠に入れた: "
           f"台詞 {'・'.join(pr['lines']) or 'なし'}"]
    for w in pr["items"]:
        to = str(w["to"]).replace("\n", "／")
        frm = str(w["from"]).replace("\n", "／")
        more = f"、動画の {w['offset_sec']:g} 秒から" if w["kind"] == "video" else ""
        out.append(f"告知の部品: {w['slot']}（{w['kind']}、frame {w['frame']}・layer {w['layer']}）{frm[:20]} → {to[:20]}{more}")
    return out


def check_pack(pack: config.Pack, fmt_name: str | None = None) -> dict:
    promo = of_pack(pack)
    if promo is None and fmt_name is None:
        return {"ok": True, "pack": pack.name, "promo": None,
                "note": f"{config.PACK_FILE} に promo がありません（告知の枠は親のまま）"}
    ctx = assets.context(lambda: pack.dir)
    errors = []
    for name, slot in promo.get("slots", {}).items():
        kind = slot_kind(slot)
        if kind == "text":
            continue
        where = f"promo.slots.{name}"
        try:
            path = assets.expand(slot_ref(slot[kind], where), ctx, where)
        except (RyousanError, config.ConfigError) as x:
            errors.append(str(x))
            continue
        if not Path(path).is_file():
            errors.append(f"{where}: ファイルがありません: {path}")
    res = {"ok": not errors, "pack": pack.name, "promo": promo["name"] if promo else None,
           "lines": sorted(promo["lines"]) if promo else [],
           "slots": {k: slot_kind(v) for k, v in promo["slots"].items()} if promo else {}, "errors": errors}
    if fmt_name is None:
        return res
    from . import parent as parent_mod, topics
    f = formats.find(fmt_name)
    doc = formats.load_parent(f)
    scene = parent_mod.read(doc, f.data.get("scene"), where=f"親 {f.parent.name}").scene
    try:
        _, notes = plan(f, doc.objects(scene))
        res["warnings"] = notes
    except RyousanError as x:
        errors.append(str(x))
    res.update(format=f.name, fill=str(topics.find_fill(f.name, f.path, required=False) or ""), errors=errors, ok=not errors)
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m src.promo", description="素材パックの pack.json の promo（告知の中身）を確かめて JSON で出す")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--pack", help="このパック（既定: promo を持つパックすべて）")
    c.add_argument("--format", help="このフォーマットの当て方に足りる中身があるかも見る（そのフォーマットのチャンネルのパックの promo を見る）")
    a = ap.parse_args(argv)
    utf8_console()
    try:
        if a.format and not a.pack:
            f = formats.find(a.format)
            packs = [config.channel_pack(assets.pack_of_format(f.data, f.pack))]
        else:
            packs = [config.pack_named(a.pack)] if a.pack else [p for p in config.packs() if KEY in p.data]
        rs = [check_pack(p, a.format) for p in packs]
        r = {"ok": all(x["ok"] for x in rs), "packs": rs}
    except (RyousanError, config.ConfigError) as e:
        r = {"error": str(e)}
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 1 if "error" in r or not r["ok"] else 0


if __name__ == "__main__":
    sys.exit(main())
