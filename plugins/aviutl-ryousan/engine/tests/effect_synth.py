"""演出の検出器（src/effect_detect.py）を試す、合成の正解つき動画を作って採点する（YMM4 版の写し）。

土台（模様が流れる絵・手元の録画・静止画）に、ffmpeg のフィルタでフラッシュ・揺れ・寄り・ぼかし・色の変化・グリッチ・
切り替え・重ね物のはね／揺れを、分かっている時刻に足す。演出は「画面全体（帯・字幕ごと）」か「背景だけ」にかける。
"""
from __future__ import annotations

import json
import math
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

W, H, FPS = 540, 960, 60
BG_H = 304                      # 16:9 の録画を幅 540 に置いた高さ（上下は黒帯）


def _ff(args: list[str]) -> None:
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", *args], capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg が失敗: {r.stderr.decode('utf-8', 'replace')[-800:]}")


# ---------- 土台 ----------

def pattern_bg(out: Path, dur: float, size=(W, BG_H), seed: int = 0, speed=(3.0, 0.8)) -> Path:
    """模様（ぼかした乱数＋四角）が一定の速さで流れる録画の代わり。"""
    rng = np.random.default_rng(seed)
    w, h = size
    n = int(round(dur * FPS))
    # 流れても端で折り返さない大きさ（折り返すとカットに見える）
    cw = w + int(abs(speed[0]) * n) + 40
    ch = h + int(abs(speed[1]) * n) + 40
    big = rng.random((ch // 8 + 8, cw // 8 + 8)).astype(np.float32)
    img = np.array(Image.fromarray((big * 255).astype(np.uint8)).resize((cw, ch), Image.BICUBIC), np.float32)
    canvas = Image.fromarray(img.astype(np.uint8)).convert("RGB")
    d = ImageDraw.Draw(canvas)
    for _ in range(cw * ch // 1500):
        x, y = rng.integers(0, cw), rng.integers(0, ch)
        s = int(rng.integers(8, 50))
        d.rectangle([x, y, x + s, y + s], fill=tuple(int(v) for v in rng.integers(0, 255, 3)))
    base = np.array(canvas)
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
                          "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", str(out)],
                         stdin=subprocess.PIPE)
    for i in range(n):
        x = 20 + int(round(speed[0] * i if speed[0] >= 0 else abs(speed[0]) * (n - i)))
        y = 20 + int(round((speed[1] * i if speed[1] >= 0 else abs(speed[1]) * (n - i)) + 6 * math.sin(i / 23) - 6))
        y = min(max(y, 0), ch - h)
        p.stdin.write(np.ascontiguousarray(base[y:y + h, x:x + w]).tobytes())
    p.stdin.close()
    p.wait()
    return out


def clip_bg(src: Path, start: float, dur: float, out: Path, size=(W, BG_H), still: bool = False, crop: bool = False) -> Path:
    """手元の録画の一部（still なら start のコマを止めた絵。crop なら縦横比を保って真ん中を切り抜く）。"""
    fit = (f"scale={size[0]}:{size[1]}:force_original_aspect_ratio=increase:flags=area,crop={size[0]}:{size[1]}"
           if crop else f"scale={size[0]}:{size[1]}:flags=area")
    vf = f"{fit},fps={FPS},format=yuv420p"
    if still:
        _ff(["-ss", f"{start}", "-i", str(src), "-frames:v", "1", "-vf", vf, str(out.with_suffix(".png"))])
        _ff(["-loop", "1", "-t", f"{dur}", "-i", str(out.with_suffix(".png")), "-vf", vf, "-c:v", "libx264", "-crf", "16",
             str(out)])
    else:
        _ff(["-ss", f"{start}", "-t", f"{dur}", "-i", str(src), "-an", "-vf", vf, "-c:v", "libx264", "-crf", "16", str(out)])
    return out


def caption_png(out: Path, size=(360, 90), color=(230, 40, 40), seed: int = 1) -> Path:
    """字幕の代わり: 白い縁の色つきの帯に、字のような線を並べた絵（透明の地）。"""
    rng = np.random.default_rng(seed)
    w, h = size
    im = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([2, 2, w - 3, h - 3], radius=14, fill=(255, 255, 255, 255))
    d.rounded_rectangle([8, 8, w - 9, h - 9], radius=10, fill=color + (255,))
    x = 20
    while x < w - 40:
        cw = int(rng.integers(18, 34))
        for _ in range(3):
            x0, y0 = x + int(rng.integers(0, cw - 6)), int(rng.integers(18, h - 30))
            d.line([x0, y0, x0 + int(rng.integers(-10, 12)), y0 + int(rng.integers(6, 22))], fill=(255, 255, 255, 255),
                   width=4)
        x += cw + 6
    im.save(out)
    return out


# ---------- 演出 ----------

@dataclass
class Fx:
    kind: str              # 検出器の種類名
    sub: str
    t0: float
    dur: float
    layer: str = "all"     # all（帯・字幕ごと）/ bg（背景だけ）/ text（字幕）
    p: dict = field(default_factory=dict)

    @property
    def t1(self):
        return self.t0 + self.dur

    def en(self):
        return f"enable='between(t,{self.t0:.3f},{self.t1:.3f})'"


def _filters(fx: Fx, size) -> str:
    """1 つの演出の ffmpeg のフィルタ（入力 1 本 → 出力 1 本の鎖）。"""
    w, h = size
    a, b, p = fx.t0, fx.t1, fx.p
    win = f"between(t,{a:.3f},{b:.3f})"
    if fx.kind == "フラッシュ":
        if p.get("mode") == "eq":
            return f"eq=brightness={p.get('v', 0.15)}:{fx.en()}"
        return f"fade=t=in:st={a:.3f}:d={fx.dur:.3f}:color=white:{fx.en()}"
    if fx.kind == "揺れ":
        A, F = p.get("amp", 10), p.get("hz", 15)
        m = 2 * A + 4
        return (f"pad={w + m}:{h + m}:{m // 2}:{m // 2}:black,"
                f"crop={w}:{h}:x='{m // 2}+{A}*sin(2*PI*{F}*t)*{win}':y='{m // 2}+{A}*cos(2*PI*{F * 1.31:.2f}*t)*{win}'")
    if fx.kind == "寄り":
        Z = p.get("zoom", 0.08)
        if fx.sub.startswith("打ち込み"):
            z = f"if(gte(it,{a:.3f}),{1 + Z},1)"
        else:
            z = f"1+{Z}*sin(PI*min(max((it-{a:.3f})/{fx.dur:.3f},0),1))"
        return f"zoompan=z='{z}':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d=1:s={w}x{h}:fps={FPS}"
    if fx.kind == "ぼかし":
        return f"gblur=sigma={p.get('sigma', 4)}:{fx.en()}"
    if fx.kind == "色の変化":
        if fx.sub == "白黒":
            return f"hue=s=0:{fx.en()}"
        if fx.sub == "反転":
            return f"negate={fx.en()}"
        if fx.sub == "色相":
            return f"hue=h={p.get('h', 120)}:{fx.en()}"
        if fx.sub == "彩度":
            return f"eq=saturation={p.get('s', 2.2)}:{fx.en()}"
        if fx.sub == "暗く":
            return f"eq=brightness={-p.get('v', 0.2)}:{fx.en()}"
    if fx.kind == "グリッチ":
        if fx.sub == "RGB の色ずれ":
            s = p.get("px", 8)
            return f"rgbashift=rh={-s}:bh={s}:{fx.en()}"
        if fx.sub == "横の帯のずれ":
            by, bh_, dx = p.get("y", h // 3), p.get("h", 60), p.get("dx", 30)
            return (f"split[gA][gB];[gB]crop={w}:{bh_}:0:{by}[gC];"
                    f"[gA][gC]overlay=x={dx}:y={by}:{fx.en()}")
    raise ValueError(f"作れない演出: {fx.kind} {fx.sub}")


@dataclass
class Scene:
    name: str
    dur: float
    base: str = "pattern"          # pattern / clip / still / full（帯なしの全面の録画）
    src: str | None = None
    start: float = 0.0
    fx: list = field(default_factory=list)
    caption: bool = True
    letterbox: bool = True
    transitions: list = field(default_factory=list)   # [(種類, 時刻, 長さ)]。種類は cut / xfade の名前
    src2: str | None = None
    start2: float = 0.0
    note: str = ""


def _bg(scene: Scene, work: Path, idx: int = 1) -> Path:
    size = (W, BG_H) if scene.letterbox else (W, H)
    src = scene.src if idx == 1 else (scene.src2 or scene.src)
    start = scene.start if idx == 1 else scene.start2
    out = work / f"{scene.name}_bg{idx}.mp4"
    if scene.base == "pattern" or not src:
        return pattern_bg(out, scene.dur + 1, size, seed=idx, speed=(3.0, 0.8) if idx == 1 else (-2.0, 1.5))
    return clip_bg(Path(src), start, scene.dur + 1, out, size, still=scene.base == "still")


def build(scene: Scene, work: Path) -> tuple[Path, list[dict]]:
    """合成の動画と正解（[{kind, sub, t0, t1, layer}]）。"""
    work.mkdir(parents=True, exist_ok=True)
    out = work / f"{scene.name}.mp4"
    inputs = ["-i", str(_bg(scene, work, 1))]
    size_bg = (W, BG_H) if scene.letterbox else (W, H)
    chain = []
    truth = []
    # 背景（切り替えは 2 本の録画を交互に）
    if scene.transitions:
        inputs += ["-i", str(_bg(scene, work, 2))]
        # 区間 k は出力の時刻 t_k から見え始める（2 台のカメラが回り続けている見立てで、録画の時刻 = 出力の時刻）
        norm = f"fps={FPS},settb=AVTB,format=yuv420p"
        tr = scene.transitions
        starts = [0.0] + [t for _, t, _ in tr]
        segs = []
        for k, s0 in enumerate(starts):
            end = (tr[k][1] + max(tr[k][2], 0.05)) if k < len(tr) else scene.dur + 0.1
            chain.append(f"[{k % 2}:v]trim=start={s0:.3f}:duration={end - s0:.3f},setpts=PTS-STARTPTS,{norm}[s{k}]")
            segs.append(f"s{k}")
        cur = segs[0]
        for k, (kind, t, d) in enumerate(tr):
            nxt = f"x{k}"
            if kind == "cut":
                chain.append(f"[{cur}]trim=duration={t:.3f}[{cur}c];[{cur}c][{segs[k + 1]}]concat=n=2:v=1:a=0[{nxt}]")
                truth.append({"kind": "切り替え", "sub": "カット", "t0": t, "t1": t, "layer": "bg"})
            else:
                chain.append(f"[{cur}][{segs[k + 1]}]xfade=transition={kind}:duration={d:.3f}:offset={t:.3f}[{nxt}]")
                sub = {"fade": "フェード（重ねる）", "fadeblack": "フェード（黒を通る）", "fadewhite": "フェード（白を通る）",
                       "wipeleft": "ワイプ", "wiperight": "ワイプ", "wipeup": "ワイプ", "slideleft": "スライド",
                       "slideup": "スライド", "slideright": "スライド"}.get(kind, kind)
                truth.append({"kind": "切り替え", "sub": sub, "t0": t, "t1": t + d, "layer": "bg"})
            cur = nxt
        chain.append(f"[{cur}]trim=duration={scene.dur:.3f}[bg0]")
    else:
        chain.append(f"[0:v]trim=duration={scene.dur:.3f},setpts=PTS-STARTPTS,fps={FPS},format=yuv420p[bg0]")
    last = "bg0"
    for k, fx in enumerate([x for x in scene.fx if x.layer == "bg"]):
        chain.append(f"[{last}]{_filters(fx, size_bg)}[bgf{k}]")
        last = f"bgf{k}"
    # 黒地に置く
    if scene.letterbox:
        chain.append(f"color=black:s={W}x{H}:r={FPS}:d={scene.dur:.3f}[canvas]")
        chain.append(f"[canvas][{last}]overlay=0:{(H - BG_H) // 2}:shortest=1[c0]")
        last = "c0"
    # 字幕（止まったもの 1 つ・動くもの 1 つ）
    n_in = len(inputs) // 2
    if scene.caption:
        cap = caption_png(work / "cap_static.png", seed=1)
        inputs += ["-loop", "1", "-i", str(cap)]
        chain.append(f"[{last}][{n_in}:v]overlay=x=90:y=120:shortest=1[c1]")
        last = "c1"
        n_in += 1
    texts = [x for x in scene.fx if x.layer == "text"]
    if texts or scene.caption:
        cap2 = caption_png(work / "cap_move.png", size=(300, 80), color=(240, 200, 30), seed=2)
        inputs += ["-loop", "1", "-i", str(cap2)]
        X0, Y0 = 120, 700
        xs, ys = [str(X0)], [str(Y0)]
        for fx in texts:
            win = f"between(t,{fx.t0:.3f},{fx.t1:.3f})"
            A = fx.p.get("amp", 30)
            if fx.sub.startswith("はね"):
                ys.append(f"-{A}*sin(PI*(t-{fx.t0:.3f})/{fx.dur:.3f})*{win}")
            elif fx.sub == "揺れ":
                xs.append(f"+{A}*sin(2*PI*{fx.p.get('hz', 10)}*(t-{fx.t0:.3f}))*{win}")
        chain.append(f"[{last}][{n_in}:v]overlay=x='{''.join(xs)}':y='{''.join(ys)}':shortest=1[c2]")
        last = "c2"
        n_in += 1
    for k, fx in enumerate([x for x in scene.fx if x.layer == "all"]):
        chain.append(f"[{last}]{_filters(fx, (W, H) if scene.letterbox else size_bg)}[af{k}]")
        last = f"af{k}"
    chain.append(f"[{last}]format=yuv420p[vout]")
    _ff([*inputs, "-filter_complex", ";".join(chain), "-map", "[vout]", "-t", f"{scene.dur:.3f}", "-r", str(FPS),
         "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p", str(out)])
    for fx in scene.fx:
        kind = "重ね物の動き" if fx.layer == "text" else fx.kind
        truth.append({"kind": kind, "sub": fx.sub, "t0": round(fx.t0, 3), "t1": round(fx.t1, 3), "layer": fx.layer})
    (work / f"{scene.name}.truth.json").write_text(json.dumps(truth, ensure_ascii=False, indent=1), encoding="utf-8")
    return out, sorted(truth, key=lambda x: x["t0"])


# ---------- 採点 ----------

TOL_SEC = 0.2       # 頭の時刻の許すずれ（これを超えたら取りこぼし＋誤検出）


def score(events: list[dict], truth: list[dict], fps: float, tol: float = TOL_SEC) -> dict:
    """種類ごとに、頭の時刻の近い順に 1 対 1 で結ぶ。"""
    used = set()
    hits, misses = [], []
    for tr in sorted(truth, key=lambda x: x["t0"]):
        best = None
        for i, e in enumerate(events):
            if i in used or e["kind"] != tr["kind"]:
                continue
            # 区間が重なるか、頭が許すずれの内
            overlap = e["t0"] <= tr["t1"] + tol and e["t1"] >= tr["t0"] - tol
            d = abs(e["t0"] - tr["t0"])
            if (d <= tol or overlap) and (best is None or d < best[1]):
                best = (i, d)
        if best is None:
            misses.append(tr)
            continue
        used.add(best[0])
        e = events[best[0]]
        hits.append({"truth": tr, "event": e, "err_f": round((e["t0"] - tr["t0"]) * fps, 1),
                     "sub_ok": _sub_ok(tr, e)})
    fps_ = [e for i, e in enumerate(events) if i not in used]
    return {"hits": hits, "misses": misses, "false": fps_}


def _sub_ok(tr: dict, e: dict) -> bool | None:
    if tr["kind"] == "切り替え":
        return tr["sub"] == e["sub"]
    if tr["kind"] == "色の変化":
        key = {"白黒": "白黒", "反転": "反転", "色相": "色相", "彩度": "彩度が上がる", "暗く": "暗く"}[tr["sub"]]
        return key in e["sub"]
    if tr["kind"] == "寄り":
        return tr["sub"][:2] == e["sub"][:2]
    if tr["kind"] == "グリッチ":
        return tr["sub"] in e["sub"]
    if tr["kind"] == "重ね物の動き":
        return tr["sub"][:2] == e["sub"][:2]
    return None
