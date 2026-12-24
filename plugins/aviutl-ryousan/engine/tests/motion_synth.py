"""動きの追跡の合成の正解つき動画（YMM4 版の写し）。

静止画（模様を道具で作る）に、YMM4 と同じ補間（motion_fit.ymm4_curve）で既知の拡大・移動・回転・
イージングを付け、ffmpeg で H.264 の mp4 に書く。正解はフレームごとの値と、動いた区間。
"""
from __future__ import annotations

import math
import subprocess
from pathlib import Path

import numpy as np

from src.motion_fit import moving_spans, ymm4_curve


def texture(h: int, w: int, seed: int, cell: int = 24) -> np.ndarray:
    """マイクラの画面に似た、四角いマスと細かいむらの模様（RGB）。"""
    rng = np.random.default_rng(seed)
    gh, gw = h // cell + 2, w // cell + 2
    pal = rng.integers(30, 226, size=(12, 3))
    grid = pal[rng.integers(0, len(pal), size=(gh, gw))]
    img = np.repeat(np.repeat(grid, cell, axis=0), cell, axis=1)[:h, :w].astype(np.int16)
    img += rng.integers(-18, 19, size=(h, w, 1)).astype(np.int16)
    return np.clip(img, 0, 255).astype(np.uint8)


def card(h: int, w: int, seed: int) -> np.ndarray:
    """要素の見本（RGBA）: 縁取りのある模様の札。縁の外は透明。"""
    import cv2
    rgb = texture(h, w, seed, cell=max(8, min(h, w) // 8))
    cv2.rectangle(rgb, (0, 0), (w - 1, h - 1), (255, 255, 255), max(3, min(h, w) // 30))
    cv2.putText(rgb, "AB12", (w // 8, h * 2 // 3), cv2.FONT_HERSHEY_SIMPLEX, min(h, w) / 70, (255, 240, 0),
                max(2, min(h, w) // 40), cv2.LINE_AA)
    a = np.full((h, w, 1), 255, np.uint8)
    return np.concatenate([rgb, a], axis=2)


def curves(spec: dict, frames) -> dict:
    """spec: 値の名前 → {"keys": [...], "values": [...], "kind": AnimationType}。フレームごとの値にする。"""
    return {p: ymm4_curve(s["keys"], s["values"], s["kind"], frames) for p, s in spec.items()}


def truth_moves(spec: dict, tol: dict) -> list[list[int]]:
    """正解の動いた区間（中間点を共有しない spec でも、全部の値の中間点を合わせて数える）。"""
    keys = sorted({k for s in spec.values() for k in s["keys"]})
    vals = {p: [float(v) for v in ymm4_curve(s["keys"], s["values"], s["kind"], keys)] for p, s in spec.items()}
    return moving_spans(keys, vals, tol)


class _Writer:
    def __init__(self, path: Path, w: int, h: int, fps: int):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
                                   "-s", f"{w}x{h}", "-r", str(fps), "-i", "-", "-c:v", "libx264", "-crf", "18",
                                   "-preset", "veryfast", "-pix_fmt", "yuv420p", str(path)],
                                  stdin=subprocess.PIPE)

    def write(self, rgb: np.ndarray) -> None:
        self.p.stdin.write(np.ascontiguousarray(rgb).tobytes())

    def close(self) -> None:
        self.p.stdin.close()
        if self.p.wait() != 0:
            raise RuntimeError("ffmpeg で書けなかった")


def _over(dst: np.ndarray, rgba: np.ndarray, m: np.ndarray) -> None:
    """rgba を m（絵の座標 → 画面）で重ねる。縮めるときは先に面積平均で縮めてから写す（間引きのちらつきを出さない。
    YMM4 の描画も縮小で間引かない）。"""
    import cv2
    h, w = dst.shape[:2]
    s = math.sqrt(abs(np.linalg.det(m[:, :2].astype(float))))
    if s < 0.9:
        small = cv2.resize(rgba, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        m = m.copy()
        m[:, :2] = m[:, :2] * (rgba.shape[1] / small.shape[1])
        rgba = small
    lay = cv2.warpAffine(rgba, m, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    a = lay[..., 3:4].astype(np.float32) / 255.0
    dst[:] = (dst * (1 - a) + lay[..., :3] * a).astype(np.uint8)


def element_video(path: Path, n: int, spec: dict, size=(540, 960), fps: int = 60, elem=(150, 220), seed: int = 1,
                  bg_drift: float = 0.0, occlude: tuple | None = None, blur: tuple | None = None,
                  visible: tuple | None = None) -> dict:
    """背景の上で札（要素）を spec のとおりに動かした動画を書く。

    spec の値: x・y（札の中心の画素）・zoom（%）・rot（度。画面で時計回りが正）。省いた値は既定（中心・100・0）。
    bg_drift: 背景を 1 フレームに何画素ずつ横へ流すか（要素と背景の動きを分けて測れるか）。
    occlude: (f0, f1, 覆う割合) この区間は札の左から指定の割合を灰色の板で隠す。
    blur: (f0, f1, ぼかしの強さ) この区間は札を強くぼかす。
    visible: (f0, f1) 札をこの区間だけ出す（ほかは背景だけ）。
    返す: フレームごとの正解（x, y, zoom, rot）。
    """
    import cv2
    w, h = size
    fr = np.arange(n)
    full = {"x": {"keys": [0, n - 1], "values": [w / 2, w / 2], "kind": "直線移動"},
            "y": {"keys": [0, n - 1], "values": [h / 2, h / 2], "kind": "直線移動"},
            "zoom": {"keys": [0, n - 1], "values": [100, 100], "kind": "直線移動"},
            "rot": {"keys": [0, n - 1], "values": [0, 0], "kind": "直線移動"}}
    full.update(spec)
    tv = curves(full, fr)
    bg = texture(h, w + int(abs(bg_drift) * n) + 2, seed + 100)
    el = card(elem[1], elem[0], seed)
    eh, ew = el.shape[:2]
    out = _Writer(Path(path), w, h, fps)
    for i in range(n):
        off = int(round(abs(bg_drift) * i))
        frame = bg[:, off:off + w].copy()
        e = el
        if blur and blur[0] <= i <= blur[1]:
            e = el.copy()
            e[..., :3] = cv2.GaussianBlur(el[..., :3], (0, 0), blur[2])
        s, r = tv["zoom"][i] / 100.0, math.radians(tv["rot"][i])
        a = np.array([[s * math.cos(r), -s * math.sin(r)], [s * math.sin(r), s * math.cos(r)]])
        t = np.array([tv["x"][i], tv["y"][i]]) - a @ np.array([ew / 2, eh / 2])
        if visible is None or visible[0] <= i <= visible[1]:
            _over(frame, e, np.hstack([a, t[:, None]]).astype(np.float32))
        if occlude and occlude[0] <= i <= occlude[1]:
            cx, cy = tv["x"][i], tv["y"][i]
            x0 = int(cx - ew * s / 2) - 4
            cv2.rectangle(frame, (x0, int(cy - eh * s / 2) - 4), (int(x0 + ew * s * occlude[2]), int(cy + eh * s / 2) + 4),
                          (128, 128, 128), -1)
        out.write(frame)
    out.close()
    return {k: v for k, v in tv.items()}


def camera_video(path: Path, n: int, spec: dict, size=(540, 960), fps: int = 60, seed: int = 2,
                 overlay: bool = False, depth: float = 0.0) -> dict:
    """大きな静止画を spec のとおりに寄せ・引き・パン・回転した動画を書く（画面の中心まわり）。

    spec の値: zoom（%）・rot（度）・x・y（中心の動き、画素）。overlay: 動かない字幕の帯を重ねる。
    depth: 0 でなければ、画面の下半分（手前の地面に見立てる）だけ横の動きを (1 + depth) 倍にする
    （録画の中のカメラの動きの見立て。奥行きで動き方が違い、1 つの相似変換に合わない）。
    返す: フレームごとの正解。最初のフレームからの変換 p_t = s R (p0 - c) + c + (x, y)。
    """
    import cv2
    w, h = size
    fr = np.arange(n)
    full = {p: {"keys": [0, n - 1], "values": [v, v], "kind": "直線移動"}
            for p, v in (("x", 0.0), ("y", 0.0), ("zoom", 100.0), ("rot", 0.0))}
    full.update(spec)
    tv = curves(full, fr)
    big = texture(h * 2, w * 2, seed, cell=20)
    c_big = np.array([w, h], dtype=float)
    c = np.array([w / 2, h / 2])
    out = _Writer(Path(path), w, h, fps)
    for i in range(n):
        s, r = tv["zoom"][i] / 100.0, math.radians(tv["rot"][i])
        a = np.array([[s * math.cos(r), -s * math.sin(r)], [s * math.sin(r), s * math.cos(r)]])
        # 大きな絵の中心が、最初のフレームの中心に来る。p_t = a (q - c_big) + c + (x, y)
        t = c + np.array([tv["x"][i], tv["y"][i]]) - a @ c_big
        frame = cv2.warpAffine(big, np.hstack([a, t[:, None]]).astype(np.float32), (w, h),
                               flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
        if depth:
            t2 = t + np.array([tv["x"][i] * depth, 0.0])
            near = cv2.warpAffine(big, np.hstack([a, t2[:, None]]).astype(np.float32), (w, h),
                                  flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
            frame[h // 2:] = near[h // 2:]
        if overlay:
            cv2.rectangle(frame, (20, h - 220), (w - 20, h - 120), (255, 255, 255), -1)
            cv2.putText(frame, "CAPTION 123", (40, h - 150), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (0, 0, 0), 4)
        out.write(frame)
    out.close()
    return {k: v for k, v in tv.items()}


# ---------- 合成の場面一式と採点 ----------

# 受け入れの線（docs/動きの追跡.md 2 章。作る前に決めた。位置は参考の画素、拡大率は基準の時刻に対する %）
LINE = {"pos": 3.0, "zoom": 3.0, "rot": 2.0, "time": 2}


def _el(keys, values, kind):
    return {"keys": keys, "values": values, "kind": kind}


# 1080×1920・60 fps の座標で書く（小さい大きさで作るときは位置を縮める）。どれも作る前に決めた値で、
# 実際の参考に合わせていない。よく使うイージング（YMM4 の登場・退場の既定の Expo_Out、ポップの Back_Out）を入れる。
ELEMENT_CASES = [
    {"name": "ポップ（拡大 30→100%・Back_Out・12 f）", "n": 80, "anchor": 60, "bg_drift": 2.0,
     "spec": {"zoom": _el([0, 20, 32, 79], [30, 30, 100, 100], "Back_Out")}},
    {"name": "滑り込み（横 300 px・Expo_Out・20 f）", "n": 80, "anchor": 60, "bg_drift": 0.0,
     "spec": {"x": _el([0, 15, 35, 79], [240, 240, 540, 540], "Expo_Out")}},
    {"name": "回りながら寄る（回転 −30→0°・拡大 60→100%・Quad_Out・15 f）", "n": 80, "anchor": 60, "bg_drift": 1.0,
     "spec": {"rot": _el([0, 10, 25, 79], [-30, -30, 0, 0], "Quad_Out"),
              "zoom": _el([0, 10, 25, 79], [60, 60, 100, 100], "Quad_Out")}},
    {"name": "ゆっくり寄る（拡大 100→115%・直線・70 f）", "n": 90, "anchor": 5, "bg_drift": 0.0,
     "spec": {"zoom": _el([0, 10, 80, 89], [100, 100, 115, 115], "直線移動")}},
    {"name": "斜めに動いて戻る（Cubic_InOut 25 f → 止まる → Quad_In 15 f）", "n": 100, "anchor": 45, "bg_drift": 1.5,
     "spec": {"x": _el([0, 5, 30, 60, 75, 99], [400, 400, 600, 600, 450, 450], "Cubic_InOut"),
              "y": _el([0, 5, 30, 60, 75, 99], [800, 800, 1000, 1000, 1100, 1100], "Cubic_InOut")}},
    {"name": "ごく短い動き（縦 60 px・3 f）", "n": 60, "anchor": 50, "bg_drift": 0.0,
     "spec": {"y": _el([0, 20, 23, 59], [960, 960, 1020, 1020], "直線移動")}},
    {"name": "揺れ（横 ±10 px・3 f ごと）", "n": 60, "anchor": 0, "bg_drift": 0.0,
     "spec": {"x": _el(list(range(0, 57, 3)) + [59],
                       [540 + (10 if k % 2 else -10) * (0 < k < 19) for k in range(20)], "直線移動")}},
]

CAMERA_CASES = [
    {"name": "寄り（100→130%・Sine_InOut・40 f）", "n": 70, "spec": {"zoom": _el([0, 10, 50, 69], [100, 100, 130, 130], "Sine_InOut")}},
    {"name": "パン（横 200 px・Quad_InOut・30 f）", "n": 60, "spec": {"x": _el([0, 10, 40, 59], [0, 0, -200, -200], "Quad_InOut")}},
    {"name": "引き＋回転（100→85%・5°・Expo_Out・20 f）、字幕の帯あり", "n": 60, "overlay": True,
     "spec": {"zoom": _el([0, 10, 30, 59], [100, 100, 85, 85], "Expo_Out"),
              "rot": _el([0, 10, 30, 59], [0, 0, 5, 5], "Expo_Out")}},
    {"name": "手持ち風の揺れ（縦横 ±12 px・4 f ごと）", "n": 48, "spec": {
        "x": _el(list(range(0, 45, 4)) + [47], [0] + [12 * (-1) ** k for k in range(1, 12)] + [0], "Sine_InOut"),
        "y": _el(list(range(0, 45, 4)) + [47], [0] + [8 * (-1) ** (k // 2) for k in range(1, 12)] + [0], "Sine_InOut")}},
]


def _scaled(spec: dict, k: float) -> dict:
    out = {}
    for p, s in spec.items():
        v = s["values"] if p in ("zoom", "rot") else [x * k for x in s["values"]]
        out[p] = {"keys": s["keys"], "values": v, "kind": s["kind"]}
    return out


def _dev(v, base, p, tol) -> float:
    """base からのずれを許すずれで割った値（比で許す値は base の大きさに比べる）。"""
    from src.motion_fit import RELATIVE
    lim = tol[p] * (max(abs(base), 1.0) / 100.0 if p in RELATIVE else 1.0)
    return abs(v - base) / lim


def score(fr, truth: dict, fit: dict | None, raw: dict, ok, anchor: int | None, tm: list, tol: dict) -> dict:
    """当てはめた曲線（YMM4 に書く値）と正解の差。位置は距離、拡大率は比の %、回転は度、時刻は f。"""
    if fit is None:
        return {"measured": False}
    fr = np.asarray(fr)
    c = {p: ymm4_curve(fit["keys"], fit["values"][p], fit["kinds"][p], fr) for p in fit["values"]}
    base_z = truth["zoom"][anchor] if anchor is not None else truth["zoom"][0]
    base_r = truth["rot"][anchor] if anchor is not None else truth["rot"][0]
    tz = truth["zoom"] / base_z * 100.0
    tr = truth["rot"] - base_r
    m = np.asarray(ok, bool)
    pos = np.hypot(c["x"] - truth["x"], c["y"] - truth["y"])[m]
    zoom = np.abs(c["zoom"] / tz - 1) * 100.0
    rot = np.abs(c["rot"] - tr)[m]
    zoom = zoom[m]
    raw_pos = np.hypot(raw["x"] - truth["x"], raw["y"] - truth["y"])[m]
    # 動きの頭・終わりは「見える動き」で数える: 動きの前の止まりの値から、どれかの値が許すずれの半分を超えて
    # 離れた最初のフレームと、動きの後の止まりの値から半分を超えて離れている最後のフレーム。正解と当てはめの両方の曲線に同じ決まりを
    # 当てる（中間点の位置で数えると、止まり＋直線＋止まりを 1 本の InOut で書いたときなど、見た目が同じでも数がずれる）。
    t_c = {"x": truth["x"], "y": truth["y"], "zoom": tz, "rot": tr}
    terr = []
    for n_, (a, b) in enumerate(tm):
        lo = tm[n_ - 1][1] if n_ > 0 else 0
        hi = tm[n_ + 1][0] if n_ + 1 < len(tm) else len(fr) - 1
        st, en = [], []
        for cv in (t_c, c):
            # それぞれの曲線の、動きの前と後の止まりの値から数える（測りの偏りで止まりの値が少しずれても、
            # 止まりの間を「動いている」と数えない）
            va = {p: cv[p][lo] for p in t_c}
            vb = {p: cv[p][hi] for p in t_c}
            far_a = [f for f in range(lo, hi + 1) if max(_dev(cv[p][f], va[p], p, tol) for p in t_c) > 0.5]
            far_b = [f for f in range(lo, hi + 1) if max(_dev(cv[p][f], vb[p], p, tol) for p in t_c) > 0.5]
            st.append(far_a[0] if far_a else None)
            en.append(far_b[-1] if far_b else None)
        terr.append(None if None in st + en else max(abs(st[0] - st[1]), abs(en[0] - en[1])))
    mm = fit["moves"]
    return {"measured": True, "pos_med": float(np.median(pos)), "pos_max": float(pos.max()),
            "zoom_med": float(np.median(zoom)), "zoom_max": float(zoom.max()),
            "rot_med": float(np.median(rot)), "rot_max": float(rot.max()),
            "raw_pos_max": float(raw_pos.max()),
            "time_max": None if not terr or None in terr else int(max(terr)),
            "moves_truth": tm, "moves_fit": mm, "keys": len(fit["keys"])}


def _tag(case: dict) -> str:
    import hashlib
    return hashlib.md5(case["name"].encode("utf-8")).hexdigest()[:8]


def run_element_case(case: dict, work: Path, size=(1080, 1920)) -> dict:
    from src import motion as T
    from src.motion_fit import FIT_TOL
    k = size[0] / 1080
    spec = _scaled(case["spec"], k)
    path = Path(work) / f"el_{_tag(case)}_{size[0]}.mp4"
    elem = (int(300 * k), int(440 * k))
    truth = element_video(path, case["n"], spec, size=size, elem=elem, bg_drift=case.get("bg_drift", 0.0) * k)
    fr = T.read_frames(path, 0, case["n"] - 1)
    a = case["anchor"]
    s0 = truth["zoom"][a] / 100.0
    bw, bh = elem[0] * s0, elem[1] * s0
    box = [truth["x"][a] - bw / 2, truth["y"][a] - bh / 2, bw, bh]
    tr = T.track_element(fr, 0, a, box)
    info = {"fps": 60, "width": size[0], "height": size[1]}
    res = T.summarize_element(tr, info)
    tol = {p: FIT_TOL[p] * (k if p in ("x", "y") else 1) for p in FIT_TOL}
    raw = {"x": tr["cx"], "y": tr["cy"]}
    sc = score(np.arange(case["n"]), truth, res["fit"], raw, tr["ok"], a, truth_moves(spec, tol), tol)
    sc.update({"name": case["name"], "verdict": res["verdict"]})
    return sc


# 録画の中のカメラの動きの見立て（編集の動きではないので書かない。docs 5.2 節）
DEPTH_CASE = {"name": "奥行きのある動き（下半分だけ横の動きが 2 倍）", "n": 40, "depth": 1.0,
              "spec": {"x": _el([0, 39], [0, -160], "直線移動")}}


def run_camera_case(case: dict, work: Path, size=(1080, 1920)) -> dict:
    from src import motion as T
    from src.motion_fit import FIT_TOL
    k = size[0] / 1080
    spec = _scaled(case["spec"], k)
    path = Path(work) / f"cam_{_tag(case)}_{size[0]}.mp4"
    truth = camera_video(path, case["n"], spec, size=size, overlay=case.get("overlay", False),
                         depth=case.get("depth", 0.0))
    res = T.trace_camera(path, 0, case["n"] - 1)
    ok = np.asarray(res["ok"], bool)
    tol = {p: FIT_TOL[p] * (k if p in ("x", "y") else 1) for p in FIT_TOL}
    raw = {"x": np.array([np.nan if v is None else v for v in res["series"]["x"]]),
           "y": np.array([np.nan if v is None else v for v in res["series"]["y"]])}
    sc = score(np.arange(case["n"]), truth, res["fit"], raw, ok, None, truth_moves(spec, tol), tol)
    sc.update({"name": case["name"], "verdict": res["verdict"], "rigid": res.get("rigid")})
    return sc


# 測れない場合（docs 6 章）。どれも落ちずに、測れないフレームに理由を付けて返すこと。
EDGE_CASES = [
    {"name": "画面の外へ出る", "n": 60, "anchor": 5, "expect": "画面外",
     "spec": {"x": _el([0, 10, 40, 59], [540, 540, 1500, 1500], "Quad_In")}},
    {"name": "半分隠れる", "n": 60, "anchor": 5, "expect": "隠れる", "occlude": (25, 45, 0.5), "spec": {}},
    {"name": "ぼける", "n": 60, "anchor": 5, "expect": "ぼける", "blur": (25, 45, 24.0), "spec": {}},
    {"name": "動きが無い（静止）", "n": 60, "anchor": 30, "expect": "動き無し", "spec": {}},
    {"name": "1 f しか見えない", "n": 30, "anchor": 15, "expect": "測れない", "visible": (15, 15), "spec": {}},
]


def run_edge_case(case: dict, work: Path, size=(540, 960)) -> dict:
    """返す: 判定の文、理由ごとのフレーム数、期待した理由のフレーム（正解で隠れる・ぼける・外にある所）。"""
    from src import motion as T
    k = size[0] / 1080
    spec = _scaled(case["spec"], k)
    path = Path(work) / f"edge_{_tag(case)}_{size[0]}.mp4"
    elem = (int(300 * k), int(440 * k))
    occ = case.get("occlude")
    blur = case.get("blur")
    truth = element_video(path, case["n"], spec, size=size, elem=elem, occlude=occ,
                          blur=None if blur is None else (blur[0], blur[1], blur[2] * k), visible=case.get("visible"))
    fr = T.read_frames(path, 0, case["n"] - 1)
    a = case["anchor"]
    box = [truth["x"][a] - elem[0] / 2, truth["y"][a] - elem[1] / 2, elem[0], elem[1]]
    tr = T.track_element(fr, 0, a, box)
    res = T.summarize_element(tr, {"fps": 60, "width": size[0], "height": size[1]})
    reasons = {}
    for r in tr["reason"]:
        if r:
            reasons[r] = reasons.get(r, 0) + 1
    return {"name": case["name"], "verdict": res["verdict"], "reasons": reasons, "ok": int(tr["ok"].sum()),
            "n": case["n"], "fit": res["fit"]}
