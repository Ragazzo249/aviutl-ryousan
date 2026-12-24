"""台本から、声を作って親の `.aup2` を組み直す（決定 P13〜P15）。

使い方: python -m src.build <台本.json> [-o <出力.aup2>] [--json]

台本:
  {
    "format": "<登録したフォーマットの名前か別名>",   （parent の代わりに。決定 P21）
    "parent": "<親の .aup2。台本からの相対でもよい>",
    "scene": "<シーンの名前（声のレイヤーのあるシーンが 1 つなら省く）>",
    "name": "<出力の名前（省けば台本のファイル名）>",
    "lines": [ {"text": "<字幕>", "read": "<読み（省けば字幕）>"}, ... ]
  }
lines は親の台詞（声）と同じ数・同じ順。字幕が 2 つ以上ある行は "captions": ["…", "…"] で書く。
フォーマットで固定（fixed）の行は、null か {} にすると親の文のまま使う（違う文を書くと止める）。

チャンネルのパックに聞き取りの答え（profile）があれば、声を作る前に台本の主張の記録（<台本>.claims.json）を確かめる
（src.claims。直すことがあれば終了コード 1、出どころの無い事実があれば 2 で、何も書かない）。

フォーマットの台本は、ほかに次を書ける（決定 P26）:
  "trivia": [{"topic": "T1", "subject": "<Wiki のページ名>", "title": "…", "known": …, "novelty": …, "novelty_type": …,
              "why_not_classic": …}],   小ネタの題材（フォーマットに trivia があるとき。src.trivia）
  "images": [{"slot": "S1", "file": "<画像>", "zoom": <拡大率。省けば親の画像の長い辺に合わせる>}],
  "topics": {"file": "<題材ファイル>", "use": {"T1": "<題材の id>"}}   題材ファイルで小ネタを埋める（src.topics）
題材ファイルと告知の中身（pack.json の promo と当て方。src.promo）が埋める行は、台本では null にする。

親の BGM を替えるなら "bgm": "<目録の id>"、外すなら "bgm": "none"（src.bgm。決定 P28。親に BGM が 2 曲以上なら
{"use": "…", "replace": "<替える曲のファイル名>"}。ほかに start_sec（曲の何秒目から）・volume（%・"auto"（声に合わせる）・"parent"）を書ける）。
手持ちの BGM のフォルダの曲は "<フォルダ名>:<ファイル名>" で、音量は既定で声に合わせる（src.bgm_level。決定 P29）。
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from . import assets, aup2, bgm, bgm_level, claims, config, contents, domain, formats, parent as parent_mod, promo, timewarp, topics, trivia
from .errors import RyousanError
from .voice import Voice, voices as resolve_voices
from .voice.synth import line_wav

VOICE_DIR = "voices"
OUT_DIR = "out"
# 字幕の行がシーンの幅のこの割合を超えるなら、字幕を縮める（決定 P15）
MAX_TEXT_RATIO = 0.9
HALF_WIDTH = 0.6


class BuildError(RyousanError):
    pass


@dataclass
class Result:
    out: Path
    mp4: Path
    rows: list[dict]
    notes: list[str]
    claims: dict | None
    extra: dict
    old_frames: int
    new_frames: int
    fps: float


@dataclass
class Prepared:
    """組み立ての前半（何も書かない）。主張の確かめ（src.claims check）も同じ前半を通す。"""
    script: dict
    fmt: formats.Format | None
    parent_path: Path
    doc: aup2.Document
    parent: parent_mod.Parent
    entries: list
    said: list
    dom: domain.Domain | None
    promo_plan: promo.Plan | None
    topics_rec: dict | None
    notes: list[str]


def load_script(path: Path) -> dict:
    s = config.load_json(path, "台本")
    if not isinstance(s.get("lines"), list) or not s["lines"]:
        raise BuildError(f"台本に lines（台詞の配列）がありません: {path}")
    if not isinstance(s.get("parent"), str) and not isinstance(s.get("format"), str):
        raise BuildError(f"台本に format（フォーマットの名前）か parent（親の .aup2）がありません: {path}")
    return s


def _fill_fixed(entries: list, fmt: formats.Format) -> list:
    specs = fmt.lines
    if specs and len(specs) != len(entries):
        return entries  # 数の違いは親の台詞の数と比べて止める
    out = []
    for i, (e, spec) in enumerate(zip(entries, specs or [None] * len(entries))):
        if spec and spec.get("fixed"):
            fixed = {"text": spec.get("parent_text") or "", "read": spec.get("parent_reading") or ""}
            if e in (None, {}):
                e = fixed
            elif isinstance(e, dict) and e.get("text") not in (None, fixed["text"]):
                raise BuildError(f"{i + 1} 行目はフォーマット {fmt.name} で固定の行です（{spec.get('note') or '変えない'}）。"
                                 f"親の文「{fixed['text']}」のままにするか、null にしてください")
            else:
                e = {**fixed, **{k: v for k, v in e.items() if k != "text"}}
        out.append(e)
    return out


def _captions_for(i: int, entry: dict, line: parent_mod.Line) -> list[str] | None:
    """字幕に入れる文。親の字幕の数に合わせる。None は字幕を変えない（親に字幕が無い行）。"""
    n = len(line.captions)
    if "captions" in entry:
        caps = entry["captions"]
        if not (isinstance(caps, list) and all(isinstance(c, str) for c in caps)) or len(caps) != n:
            raise BuildError(f"{i + 1} 行目の captions は、親の字幕の数（{n}）だけの文字列の配列にしてください")
        return caps
    if n == 0:
        return None
    if n > 1:
        raise BuildError(f"{i + 1} 行目は親に字幕が {n} つあります。captions で {n} つ書いてください")
    return [entry["text"]]


def _speech(entry: dict) -> str:
    read = entry.get("read")
    return read if isinstance(read, str) and read.strip() else entry["text"].replace("\n", " ")


def _zero_position(v: str) -> str:
    # 「0.000,0.000,再生範囲,0」のような形は形を保ち、数だけ 0 にする
    parts = v.split(",")
    if len(parts) >= 2:
        return ",".join(["0.000", "0.000"] + parts[2:])
    return "0.000"


def text_em(s: str) -> float:
    """一番長い行の幅を、全角 1・半角 0.6 の文字数で見積もる。s は .aup2 に書く形（改行が `\\n` の 2 文字）。
    <#RRGGBB> などの制御は数えない。"""
    s = re.sub(r"<[^<>]*>", "", s)
    return max((sum(1 if ord(ch) > 0x7F else HALF_WIDTH for ch in ln) for ln in s.split("\\n")), default=0)


def _number(v: str | None) -> float | None:
    """数か、動く値（開始,終了,直線移動,…）なら大きいほう。読めなければ None。"""
    if v is None:
        return None
    try:
        parts = v.split(",")
        return max(float(x) for x in parts[:2]) if len(parts) > 1 else float(v)
    except ValueError:
        return None


def fit_caption(cap, text: str, scene_width: float, scene_height: float, parent_text: str = "") -> str | None:
    """字幕が幅（縦書きなら高さ）に収まるよう サイズ を縮める。縮めたら注意の文を返す。
    幅は見積もりなので、手で仕上げた親の字幕（parent_text）と同じ幅までは収まるとみなす。"""
    eff = cap.effects[0]
    size = eff.get("サイズ")
    try:
        size_v = float(size)
    except (TypeError, ValueError):
        return None  # サイズが動く値なら触らない
    scale = 1.0
    for e in cap.effects[1:]:
        if e.get("effect.name") == "標準描画":
            scale = (_number(e.get("拡大率")) or 100.0) / 100.0
    em = text_em(text)
    if em <= 0:
        return None
    vertical = (eff.get("文字揃え") or "").startswith("縦書")
    room = max((scene_height if vertical else scene_width) * MAX_TEXT_RATIO, text_em(parent_text) * size_v * scale)
    fit = room / (em * scale)
    if fit >= size_v:
        return None
    eff.set("サイズ", f"{fit:.2f}")
    return f"字幕「{text.replace(chr(92) + 'n', '／')}」が{'高さ' if vertical else '幅'}に収まらないので、サイズを {size_v:g} から {fit:.1f} に縮めた"


def prepare(script_path: Path) -> Prepared:
    script = load_script(script_path)
    lack = trivia.missing_reason_fields(script)
    if lack:
        raise BuildError(trivia.missing_fields_message(lack))
    fmt, topics_rec, notes = None, None, []
    if isinstance(script.get("parent"), str):
        extra = [k for k in ("trivia", "images", "topics") if k in script]
        if extra:
            raise BuildError(f"台本の {'・'.join(extra)} は、format でフォーマットを指す台本だけに書けます（親を直接指す台本には書けない）")
        parent_path = Path(script["parent"])
        if not parent_path.is_absolute():
            parent_path = (script_path.parent / parent_path).resolve()
        doc = aup2.load(parent_path)
        formats.expand_doc(doc, None)
    else:
        fmt = formats.find(script["format"])
        script, topics_rec, notes = topics.expand(script, script_path, fmt)
        parent_path = fmt.parent
        doc = formats.load_parent(fmt)
    p = parent_mod.read(doc, script.get("scene") or (fmt.data.get("scene") if fmt else None),
                        where=f"親 {parent_path.name}")
    dom = promo_plan = None
    if fmt:
        bad = trivia.check_format(fmt.data)
        if bad:
            raise BuildError(f"フォーマット {fmt.name} の trivia が壊れています:\n" + "\n".join(f"  - {x}" for x in bad))
        dom = domain.for_format(fmt.data, fmt.pack)
        if script.get("kind"):
            dom.require_kind(script["kind"], "台本（か題材ファイル）の kind")
        promo_plan, more = promo.plan(fmt, doc.objects(p.scene))
        notes += more
        script = promo.expand(script, fmt, promo_plan)
    entries = _fill_fixed(script["lines"], fmt) if fmt else script["lines"]
    if len(entries) != len(p.lines):
        raise BuildError(f"台本の行の数（{len(entries)}）が親の台詞の数（{len(p.lines)}）と違います。"
                         "`python -m src.lines <親>` で親の台詞を確かめてください")
    for i, e in enumerate(entries):
        if not isinstance(e, dict) or not isinstance(e.get("text"), str):
            raise BuildError(f"台本の {i + 1} 行目に text（字幕の文）がありません")
    said = claims.said_lines(fmt, entries, promo.filled_lines(promo_plan)) if fmt else []
    return Prepared(script, fmt, parent_path, doc, p, entries, said, dom, promo_plan, topics_rec, notes)


def build(script_path: Path, out: Path | None = None) -> Result:
    pr = prepare(script_path)
    script, fmt, parent_path, doc, p, entries = pr.script, pr.fmt, pr.parent_path, pr.doc, pr.parent, pr.entries
    name = script.get("name") or script_path.stem
    checked, extra, pre_notes = None, {}, list(pr.notes)
    objects = doc.objects(p.scene)
    tri_topics = []
    if fmt:
        rep = claims.enforce(claims.examine(script_path.resolve(), pr.said, claims.home_of_format(fmt)))
        checked = rep.record() if rep else None
        all_packs = config.packs() if script.get("trivia") else []
        tri_topics, problems, swaps = trivia.plan(fmt.data, script, {x.id: x.text for x in pr.said if not x.promo}, name,
                                                  trivia.used_topics(all_packs), trivia.rejected_topics(all_packs),
                                                  pr.dom.uses("edition"))
        if problems:
            raise BuildError("台本の小ネタが約束に合いません:\n" + "\n".join(f"  - {x}" for x in problems))
        # パックが決まらない作業フォルダのフォーマットでも、差し替えが無ければ今までどおり組み立てる
        ctx = assets.context(lambda: assets.pack_of_format(fmt.data, fmt.pack).dir)
        blocked = contents.load().blocked if swaps else None
        swapped, more = trivia.apply(objects, fmt.data, swaps, ctx, pr.dom.uses("wiki_image"), blocked)
        pre_notes += more
        scene_width = float(doc.scenes()[p.scene].get("video.width") or 1920)
        promo_recs, more = promo.apply(objects, pr.promo_plan, p.fps, scene_width)
        pre_notes += more
        if tri_topics or swapped:
            extra["trivia"] = {"topics": tri_topics, "images": swapped}
        if pr.promo_plan:
            extra["promo"] = promo.record(pr.promo_plan, promo_recs)
        if pr.topics_rec:
            extra["topic_file"] = pr.topics_rec
    voice_ids = {ln.voice.id: ln.index for ln in p.lines}
    swap = bgm.plan(objects, set(voice_ids), p.fps, script["bgm"]) if script.get("bgm") is not None else None

    ws = config.workspace_dir()
    vs: dict[str, Voice] = resolve_voices(config.packs(), config.local_voices(ws))
    missing = sorted({ln.character for ln in p.lines} - set(vs))
    if missing:
        raise BuildError(f"親の声のレイヤーのキャラ {', '.join(missing)} の声が決まっていません"
                         "（pack.json か作業フォルダの voices.json の characters に書く）")

    scene_width = float(doc.scenes()[p.scene].get("video.width") or 1920)
    scene_height = float(doc.scenes()[p.scene].get("video.height") or 1080)
    rows, new_lengths, fit_notes = [], [], []
    for ln, e in zip(p.lines, entries):
        caps = _captions_for(ln.index, e, ln)
        wav, sec, made = line_wav(vs[ln.character], _speech(e), ws / VOICE_DIR)
        frames = max(1, math.ceil(sec * p.fps))
        new_lengths.append(frames)
        eff = ln.voice.effects[0]
        eff.set("ファイル", str(wav.resolve()))
        eff.set("再生位置", _zero_position(eff.get("再生位置") or "0.000"))
        if caps is not None:
            for c, text in zip(ln.captions, caps):
                encoded = aup2.encode_text(text)
                before = c.effects[0].get("テキスト") or ""
                c.effects[0].set("テキスト", encoded)
                note = fit_caption(c, encoded, scene_width, scene_height, before)
                if note:
                    fit_notes.append(f"{ln.index + 1} 行目の{note}")
        rows.append({"line": ln.index + 1, "character": ln.character, "text": e["text"], "seconds": round(sec, 3),
                     "old_frames": ln.end - ln.start + 1, "new_frames": frames, "made": made})

    old_end = max(o.end for o in objects)
    warp = timewarp.Warp.build([(ln.start, ln.end) for ln in p.lines], new_lengths)
    notes = pre_notes + fit_notes + timewarp.apply(objects, warp, voice_ids, parent_mod.VOICE_KIND)
    bad = [o for o in objects if o.end < o.start]
    if bad:
        raise BuildError(f"組み直すと長さが 0 になるオブジェクトがあります（レイヤー {bad[0].layer + 1}、{bad[0].kind}）")
    if swap:
        extra["bgm"], more = bgm.apply(swap, p.fps)
        notes += more
        if swap.volume == "auto":
            extra["bgm"]["level"], more = bgm_level.level(doc, p.scene, p.fps, swap.targets, set(voice_ids))
            notes += more
            objects = doc.objects(p.scene)
        if swap.path is None:
            doc.remove(swap.targets)
            before, objects = max(o.end for o in objects), doc.objects(p.scene)
            cut = before - max(o.end for o in objects)
            if cut:
                notes.append(f"BGM だけが鳴っていた終わりの {cut / p.fps:.2f} 秒が無くなり、動画が短くなった")
    notes += [f"台詞と組にならない字幕（レイヤー {c.layer + 1}、親の {c.start + 1} フレーム目）は文を変えていない"
              for c in p.loose_captions]

    out = out or ws / OUT_DIR / f"{name}.aup2"
    if out.resolve() == parent_path.resolve():
        raise BuildError(f"出力が親と同じファイルです（親を上書きしてしまう）: {out}")
    mp4 = out.with_suffix(".mp4")
    doc.scenes()[p.scene].set("output.file", str(mp4.resolve()))
    # 開いたときに、組み直したシーンが表に出るように（書き出しはこのシーンを描く）
    doc.section("project").set("display.scene", str(p.scene))
    aup2.save(doc, out)
    new_frames = max(o.end for o in objects) + 1
    limit = fmt.data.get("max_sec") if fmt else None
    if isinstance(limit, (int, float)) and new_frames / p.fps > limit:
        notes.append(f"長さが {new_frames / p.fps:.1f} 秒で、フォーマット {fmt.name} の上限 {limit:g} 秒を超えています。台詞を短くしてください")
    if tri_topics:
        # 小ネタの記録はチャンネルのパックに付く（YMM4 版 P257）
        home = config.channel_pack(assets.pack_of_format(fmt.data, fmt.pack))
        extra["trivia"]["log"] = str(trivia.record(home, fmt.name, name, tri_topics))
        extra["trivia"]["reasons"] = str(trivia.write_reasons(config.out_dir() / name, name, tri_topics))
    _work_record(name, out, parent_path, script_path, fmt.name if fmt else script.get("format"), new_frames,
                 script.get("kind"), checked, extra)
    return Result(out, mp4, rows, notes, checked, extra, old_end + 1, new_frames, p.fps)


def _work_record(name: str, out: Path, parent_path: Path, script_path: Path, fmt, length: int, kind,
                 checked: dict | None = None, extra: dict | None = None) -> None:
    """作業の記録（_out/<名前>/<名前>.build.json）。書き出しの記録の made_by と、投稿のフォーマットの名前が引く（決定 P19）。"""
    from .export_log import MAKERS
    p = config.out_dir() / name / f"{name}.{MAKERS[0]}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    rec = {"out": str(out.resolve()), "parent": str(parent_path), "script": str(script_path.resolve()),
           "format": fmt if isinstance(fmt, str) and fmt.strip() else None, "length": length,
           "kind": kind if isinstance(kind, str) and kind.strip() else None, "claims": checked, **(extra or {})}
    p.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")


def render(r: Result) -> str:
    out = ["| 行 | キャラ | 字幕 | 声の秒 | 親のフレーム | 新しいフレーム |", "|---|---|---|---|---|---|"]
    for x in r.rows:
        t = x["text"].replace("\n", "／").replace("|", "／")
        out.append(f"| {x['line']} | {x['character']} | {t} | {x['seconds']:.2f} | {x['old_frames']} | {x['new_frames']} |")
    out.append(f"\n書いた: {r.out}")
    out.append(f"長さ: {r.old_frames / r.fps:.2f} 秒 → {r.new_frames / r.fps:.2f} 秒（{r.new_frames} フレーム）")
    out += [x.strip() for x in claims.describe_record(r.claims)]
    out += promo.describe_record(r.extra.get("promo"))
    out += bgm.describe_record(r.extra.get("bgm"))
    tri = r.extra.get("trivia")
    if tri:
        for w in tri["images"]:
            out.append(f"小ネタの画像: {w['slot']}（{w['topic']}）{w['from']} → {w['to']}（{w['zoom_how']}）")
        if tri["topics"]:
            out.append(f"小ネタの題材を記録した: {tri['log']}（理由の表: {tri['reasons']}）")
            out += trivia.reasons_table(tri["topics"])
    out += [f"注意: {n}" for n in r.notes]
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="台本から .aup2 を組み直す")
    ap.add_argument("script")
    ap.add_argument("-o", "--out")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        r = build(Path(a.script), Path(a.out) if a.out else None)
    except claims.ClaimsPending as e:
        print("\n".join(claims.report_lines(e.report, Path(a.script).resolve())))
        return 2
    except RyousanError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    if a.json:
        print(json.dumps({"out": str(r.out), "mp4": str(r.mp4), "rows": r.rows, "notes": r.notes, "claims": r.claims, **r.extra,
                          "seconds": r.new_frames / r.fps}, ensure_ascii=False, indent=2))
    else:
        print(render(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
