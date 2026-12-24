"""台本から、横の解説動画の `.aup2` を組む（声に合わせて図解を足していく。決定 P40・P41）。

使い方: python -m src.explain <台本.json> [-o <出力.aup2>] [--voice <キャラ>]

ショートの組み立て（src.build。親の台詞を差し替える）とは別の作り方で、親の `.aup2` は要らない。台本の場面ごとに型を選び、
行ごとの声を先に作って、その長さに合わせて文字・線・図を出す。

台本:
  {"kind": "explain", "name": "…", "speaker": "<キャラ>", "size": [1920, 1080], "fps": 30, "style": {…省ける},
   "scenes": [{"type": "<場面の型>", "lines": [{"text": "<話す文>", "read": "<読み。省けば text>"}], …型ごとの項目…}]}

場面の型: question（問いかけ）・term（用語の説明）・relation（関係図）・graph（線のグラフ）。
出す時刻（at）は場面の中の行で書く。1 = 2 行目の頭（0 から数える）、1.5 = 2 行目の声の半ば。
どの型にも notes（好きな所の文字）・views（視点の寄り引き。中心にする x・y と拡大率 zoom）を書ける。
"""
from __future__ import annotations

import argparse
import math
import sys
from dataclasses import dataclass
from pathlib import Path

from . import aup2, config
from . import figure as F
from .errors import RyousanError
from .voice import voices as resolve_voices
from .voice.synth import line_wav

LINE_GAP, SCENE_GAP, LEAD, TAIL = 0.35, 0.7, 0.4, 1.2   # 行の間・場面の間・場面の頭の前置き・動画の終わりの余り（秒）
VIEW_LAYER, FIRST_LAYER, VOICE_LAYER = 1, 2, 80         # 地は 0。視点（グループ制御）は、その下の図のレイヤーだけに効く
VIEW_SEC = 1.2


class ExplainError(RyousanError):
    pass


@dataclass
class Beat:
    """場面の中の行の時刻（コマ）。"""
    lines: list[tuple[int, int]]
    start: int
    end: int
    fps: float

    def at(self, v: float | None) -> int:
        v = float(v or 0)
        i = int(v)
        if not 0 <= i < len(self.lines):
            raise ExplainError(f"at の {v:g} に当たる行がありません（この場面は 0〜{len(self.lines) - 1}）")
        a, b = self.lines[i]
        return round(a + (b - a) * (v - i))


def _need(s: dict, key: str, where: str):
    if s.get(key) in (None, "", []):
        raise ExplainError(f"{where} に {key} がありません")
    return s[key]


def question(s: dict, b: Beat, st: F.Style, where: str) -> list[F.Item]:
    """問いかけ: 丸に入った「？」と 1 文。"""
    t = b.at(s.get("at"))
    r = 34
    ring = [(r * math.cos(k * math.pi / 24 - math.pi / 2), -90 + r * math.sin(k * math.pi / 24 - math.pi / 2)) for k in range(49)]
    return [F.lines(st, [ring], t, b.end, "", 3, 0.7), F.text(st, "?", 0, -92, 44, t + round(0.3 * b.fps), b.end),
            F.text(st, _need(s, "title", where), 0, 20, s.get("size", 72), t + round(0.2 * b.fps), b.end, fade=0.5)]


def term(s: dict, b: Beat, st: F.Style, where: str) -> list[F.Item]:
    """用語の説明: 大きな赤い用語、読み替え、説明の 1 文、青い補い。"""
    out = [F.text(st, _need(s, "term", where), 0, -150, 110, b.at(s.get("at")), b.end, "赤")]
    if s.get("sub"):
        out.append(F.text(st, s["sub"], 0, -60, 40, b.at(s.get("sub_at")), b.end, "薄"))
    t = b.at(s.get("def_at", 1))
    out.append(F.text(st, _need(s, "def", where), 0, 50, 58, t, b.end))
    if s.get("aside"):
        t = b.at(s.get("aside_at", 2))
        out += [F.lines(st, [[(210, 96), (180, 142)]], t, b.end, "青", 2, 0.3), F.text(st, s["aside"], 120, 176, 38, t, b.end, "青")]
    return out


def _edge(p, q, w: float, h: float, gap: float = 14):
    """枠 p の縁から枠 q の縁まで（枠の大きさは w × h）。"""
    a = F.angle(p, q)
    c, s = math.cos(a), math.sin(a)
    r = min(w / 2 / abs(c) if abs(c) > 1e-6 else 1e9, h / 2 / abs(s) if abs(s) > 1e-6 else 1e9) + gap
    return (p[0] + c * r, p[1] + s * r), (q[0] - c * r, q[1] - s * r)


def relation(s: dict, b: Beat, st: F.Style, where: str) -> list[F.Item]:
    """関係図: 枠に入った言葉と、その間の矢印。"""
    out, pos = [], {}
    w, h = s.get("box", [300, 110])
    for n in _need(s, "nodes", where):
        pos[n["id"]] = (n["x"], n["y"])
        t = b.at(n.get("at"))
        out += [F.box(st, n["x"], n["y"], w, h, t, b.end), F.text(st, n["text"], n["x"], n["y"], n.get("size", 52), t + 4, b.end)]
    for e in s.get("edges", []):
        if e["from"] not in pos or e["to"] not in pos:
            raise ExplainError(f"{where} の edges の {e['from']} → {e['to']} に当たる nodes がありません")
        p, q = _edge(pos[e["from"]], pos[e["to"]], w, h)
        t = b.at(e.get("at"))
        out.append(F.lines(st, [[p, q]], t, b.end, e.get("color"), 4, 0.6, head=24))
        if e.get("text"):
            out.append(F.text(st, e["text"], (p[0] + q[0]) / 2, (p[1] + q[1]) / 2 - 44, 36, t + 8, b.end, e.get("color")))
    return out


def graph(s: dict, b: Beat, st: F.Style, where: str) -> list[F.Item]:
    """線のグラフ: 軸を引き、線を頭から伸ばす。点は 0〜1（左下が 0,0）。"""
    x0, y0, w, h = s.get("area", [-520, 300, 1040, 600])   # 左下の角と、幅・高さ
    t = b.at(s.get("at"))
    out = [F.lines(st, [[(x0, y0 - h), (x0, y0), (x0 + w, y0)]], t, b.end, "薄", 3, 0.9)]
    if s.get("y_label"):
        out.append(F.text(st, s["y_label"], x0, y0 - h - 40, 40, t, b.end))
    if s.get("x_label"):
        out.append(F.text(st, s["x_label"], x0 + w + 50, y0, 36, t + 10, b.end))
    for c in _need(s, "curves", where):
        pts = [(x0 + w * x, y0 - h * y) for x, y in c["points"]]
        t = b.at(c.get("at"))
        sec = c.get("sec", 1.2)
        out.append(F.lines(st, [F.curve(pts)], t, b.end, c.get("color"), 5, sec, dash=c.get("dash", 0)))
        if c.get("dot"):
            out.append(F.dot(st, *pts[0], 9, t, b.end))
        if c.get("label"):
            dx, dy = c.get("label_by", [70, 0])
            out.append(F.text(st, c["label"], pts[-1][0] + dx, pts[-1][1] + dy, 44, t + round(sec * 0.6 * b.fps), b.end, c.get("color")))
    return out


TYPES = {"question": question, "term": term, "relation": relation, "graph": graph}


def _common(s: dict, b: Beat, st: F.Style) -> list[F.Item]:
    out = [F.text(st, n["text"], n["x"], n["y"], n.get("size", 44), b.at(n.get("at")), b.end, n.get("color")) for n in s.get("notes", [])]
    for r in s.get("rules", []):   # 好きな所の線
        out.append(F.lines(st, [[tuple(p) for p in r["points"]]], b.at(r.get("at")), b.end, r.get("color"), r.get("width", 4), 0.5,
                           head=r.get("head", 0), dash=r.get("dash", 0)))
    moves = []
    for v in s.get("views", []):
        a = b.at(v.get("at"))
        moves.append((a, min(b.end, a + round(v.get("sec", VIEW_SEC) * b.fps)), v.get("x", 0), v.get("y", 0), v.get("zoom", 100)))
    if moves:
        out.append(F.view(moves, b.start, b.end, VOICE_LAYER - FIRST_LAYER))
        out[-1].layer = VIEW_LAYER
    return out


def _assign_layers(items: list[F.Item]) -> None:
    """重ならないように、上から空いているレイヤーに置く。"""
    free: list[int] = []
    for it in items:
        if it.layer is not None:
            continue
        for k, until in enumerate(free):
            if until < it.start:
                break
        else:
            k = len(free)
            free.append(0)
        free[k] = it.end
        it.layer = FIRST_LAYER + k
    if len(free) > VOICE_LAYER - FIRST_LAYER:
        raise ExplainError(f"同じ時に出る部品が多すぎます（{len(free)}。{VOICE_LAYER - FIRST_LAYER} まで）")


def compose(script: dict, wavs: list[list[tuple[Path, float]]]) -> tuple[aup2.Document, list[dict]]:
    """wavs は場面ごと・行ごとの (wav, 秒)。戻り値は (ドキュメント, 行の時刻の表)。"""
    fps = float(script.get("fps", 30))
    width, height = script.get("size", [1920, 1080])
    st = F.Style(**(script.get("style") or {}))
    items, rows, now = [], [], 0
    for n, (s, ws) in enumerate(zip(script["scenes"], wavs), 1):
        where = f"{n} つ目の場面"
        if s.get("type") not in TYPES:
            raise ExplainError(f"{where} の type {s.get('type')!r} を知りません（{'・'.join(TYPES)}）")
        start, t = now, now + round(LEAD * fps)
        spans = []
        for (wav, sec), ln in zip(ws, s["lines"]):
            f = max(1, math.ceil(sec * fps))
            spans.append((t, t + f))
            items.append(F.Item(t, t + f - 1, [
                ("音声ファイル", {"再生位置": "0.000", "再生速度": "100.00", "ファイル": str(wav.resolve()), "トラック": "0", "ループ再生": "0"}),
                ("音声再生", {"音量": "100.00", "左右": "0.00"})], layer=VOICE_LAYER))
            rows.append({"scene": n, "start": t / fps, "sec": sec, "text": ln["text"]})
            t += f + round(LINE_GAP * fps)
        last = n == len(wavs)
        now = t + round(((TAIL if last else SCENE_GAP) - LINE_GAP) * fps)
        beat = Beat(spans, start, now - 1, fps)
        items += TYPES[s["type"]](s, beat, st, where) + _common(s, beat, st)
    items.insert(0, F.Item(0, now - 1, [
        ("図形", {"図形の種類": "背景", "サイズ": "100", "縦横比": "0.00", "ライン幅": "4000", "色": st.back, "角を丸くする": "0"}),
        ("標準描画", dict(F.DRAW))], layer=0, name="地"))
    _assign_layers(items)
    items.sort(key=lambda i: (i.layer, i.start))

    head = [("project", {"version": "2011801", "file": "", "display.scene": "0"}),
            ("scene.0", {"scene": "0", "name": script.get("name") or "解説", "video.width": str(width), "video.height": str(height),
                         "video.rate": f"{fps:g}", "video.scale": "1", "audio.rate": "44100"}),
            ("layer.0", {"layer": str(VOICE_LAYER), "scene": "0", "name": f"声:{script['speaker']}"}),
            ("layer.1", {"layer": str(VIEW_LAYER), "scene": "0", "name": "視点"}),
            ("layer.2", {"layer": "0", "scene": "0", "name": "地"})]
    sections = [aup2.Section(k, [[a, b] for a, b in v.items()]) for k, v in head]
    for i, it in enumerate(items):
        o = {"layer": str(it.layer), "scene": "0", "frame": ",".join(str(f) for f in [it.start, *it.keys, max(it.start, it.end)])}
        if it.name:
            o["name"] = it.name
        sections.append(aup2.Section(str(i), [[a, b] for a, b in o.items()]))
        for k, (name, v) in enumerate(it.effects):
            sections.append(aup2.Section(f"{i}.{k}", [["effect.name", name], *([a, b] for a, b in v.items())]))
    return aup2.Document(sections), rows


def build(path: Path, out: Path | None = None, speaker: str | None = None) -> tuple[Path, list[dict], float]:
    script = config.load_json(path, "台本 ")
    if script.get("kind") != "explain":
        raise ExplainError(f"解説動画の台本ではありません（\"kind\": \"explain\" が無い）: {path}")
    script["speaker"] = speaker or _need(script, "speaker", "台本")
    ws = config.workspace_dir()
    vs = resolve_voices(config.packs(), config.local_voices(ws))
    if script["speaker"] not in vs:
        raise ExplainError(f"{script['speaker']} の声が決まっていません（pack.json か作業フォルダの voices.json の characters に書く）")
    wavs = []
    for n, s in enumerate(_need(script, "scenes", "台本"), 1):
        wavs.append([line_wav(vs[script["speaker"]], ln.get("read") or _need(ln, "text", f"{n} つ目の場面の行"), ws / "voices")[:2]
                     for ln in _need(s, "lines", f"{n} つ目の場面")])
    doc, rows = compose(script, wavs)
    out = out or ws / "out" / f"{script.get('name') or path.stem}.aup2"
    aup2.save(doc, out)
    return out, rows, (max(o.end for o in doc.objects()) + 1) / float(script.get("fps", 30))


def main(argv=None) -> int:
    from .console import utf8_console
    ap = argparse.ArgumentParser(description="台本から、横の解説動画の .aup2 を組む")
    ap.add_argument("script")
    ap.add_argument("-o", "--out")
    ap.add_argument("--voice", help="話すキャラ（省けば台本の speaker）")
    a = ap.parse_args(argv)
    utf8_console()
    try:
        out, rows, sec = build(Path(a.script), Path(a.out) if a.out else None, a.voice)
    except RyousanError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    for r in rows:
        print(f"{r['scene']} {r['start']:6.2f} +{r['sec']:.2f} {r['text']}")
    print(f"\n書いた: {out}（{sec:.1f} 秒）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
