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
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from . import aup2, claims, config, formats, parent as parent_mod, timewarp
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
    old_frames: int
    new_frames: int
    fps: float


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


def fit_caption(cap, text: str, scene_width: float) -> str | None:
    """字幕が幅に収まるよう サイズ を縮める。縮めたら注意の文を返す。"""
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
    fit = scene_width * MAX_TEXT_RATIO / (em * scale)
    if fit >= size_v:
        return None
    eff.set("サイズ", f"{fit:.2f}")
    return f"字幕「{text.replace(chr(92) + 'n', '／')}」が幅に収まらないので、サイズを {size_v:g} から {fit:.1f} に縮めた"


def build(script_path: Path, out: Path | None = None) -> Result:
    script = load_script(script_path)
    fmt = None
    if isinstance(script.get("parent"), str):
        parent_path = Path(script["parent"])
        if not parent_path.is_absolute():
            parent_path = (script_path.parent / parent_path).resolve()
        doc = aup2.load(parent_path)
        formats.expand_doc(doc, None)
    else:
        fmt = formats.find(script["format"])
        parent_path = fmt.parent
        doc = formats.load_parent(fmt)
    p = parent_mod.read(doc, script.get("scene") or (fmt.data.get("scene") if fmt else None),
                        where=f"親 {parent_path.name}")
    entries = _fill_fixed(script["lines"], fmt) if fmt else script["lines"]
    if len(entries) != len(p.lines):
        raise BuildError(f"台本の行の数（{len(entries)}）が親の台詞の数（{len(p.lines)}）と違います。"
                         "`python -m src.lines <親>` で親の台詞を確かめてください")
    for i, e in enumerate(entries):
        if not isinstance(e, dict) or not isinstance(e.get("text"), str):
            raise BuildError(f"台本の {i + 1} 行目に text（字幕の文）がありません")
    checked = None
    if fmt:
        rep = claims.enforce(claims.examine(script_path.resolve(), claims.said_lines(fmt, entries), claims.home_of_format(fmt)))
        checked = rep.record() if rep else None

    ws = config.workspace_dir()
    vs: dict[str, Voice] = resolve_voices(config.packs(), config.local_voices(ws))
    missing = sorted({ln.character for ln in p.lines} - set(vs))
    if missing:
        raise BuildError(f"親の声のレイヤーのキャラ {', '.join(missing)} の声が決まっていません"
                         "（pack.json か作業フォルダの voices.json の characters に書く）")

    scene_width = float(doc.scenes()[p.scene].get("video.width") or 1920)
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
                c.effects[0].set("テキスト", encoded)
                note = fit_caption(c, encoded, scene_width)
                if note:
                    fit_notes.append(f"{ln.index + 1} 行目の{note}")
        rows.append({"line": ln.index + 1, "character": ln.character, "text": e["text"], "seconds": round(sec, 3),
                     "old_frames": ln.end - ln.start + 1, "new_frames": frames, "made": made})

    objects = doc.objects(p.scene)
    old_end = max(o.end for o in objects)
    warp = timewarp.Warp.build([(ln.start, ln.end) for ln in p.lines], new_lengths)
    notes = fit_notes + timewarp.apply(objects, warp, {ln.voice.id: ln.index for ln in p.lines}, parent_mod.VOICE_KIND)
    bad = [o for o in objects if o.end < o.start]
    if bad:
        raise BuildError(f"組み直すと長さが 0 になるオブジェクトがあります（レイヤー {bad[0].layer + 1}、{bad[0].kind}）")
    notes += [f"台詞と組にならない字幕（レイヤー {c.layer + 1}、親の {c.start + 1} フレーム目）は文を変えていない"
              for c in p.loose_captions]

    name = script.get("name") or script_path.stem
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
    _work_record(name, out, parent_path, script_path, fmt.name if fmt else script.get("format"), new_frames,
                 script.get("kind"), checked)
    return Result(out, mp4, rows, notes, checked, old_end + 1, new_frames, p.fps)


def _work_record(name: str, out: Path, parent_path: Path, script_path: Path, fmt, length: int, kind,
                 checked: dict | None = None) -> None:
    """作業の記録（_out/<名前>/<名前>.build.json）。書き出しの記録の made_by と、投稿のフォーマットの名前が引く（決定 P19）。"""
    from .export_log import MAKERS
    p = config.out_dir() / name / f"{name}.{MAKERS[0]}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    rec = {"out": str(out.resolve()), "parent": str(parent_path), "script": str(script_path.resolve()),
           "format": fmt if isinstance(fmt, str) and fmt.strip() else None, "length": length,
           "kind": kind if isinstance(kind, str) and kind.strip() else None, "claims": checked}
    p.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")


def render(r: Result) -> str:
    out = ["| 行 | キャラ | 字幕 | 声の秒 | 親のフレーム | 新しいフレーム |", "|---|---|---|---|---|---|"]
    for x in r.rows:
        t = x["text"].replace("\n", "／").replace("|", "／")
        out.append(f"| {x['line']} | {x['character']} | {t} | {x['seconds']:.2f} | {x['old_frames']} | {x['new_frames']} |")
    out.append(f"\n書いた: {r.out}")
    out.append(f"長さ: {r.old_frames / r.fps:.2f} 秒 → {r.new_frames / r.fps:.2f} 秒（{r.new_frames} フレーム）")
    out += [x.strip() for x in claims.describe_record(r.claims)]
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
        print(json.dumps({"out": str(r.out), "mp4": str(r.mp4), "rows": r.rows, "notes": r.notes, "claims": r.claims,
                          "seconds": r.new_frames / r.fps}, ensure_ascii=False, indent=2))
    else:
        print(render(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
