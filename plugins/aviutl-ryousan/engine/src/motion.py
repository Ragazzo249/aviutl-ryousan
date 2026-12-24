"""参考ショートの動きをフレームごとに測り、中間点とイージングに当てはめる（YMM4 版 P297 の写し）。

- 要素の追跡（案 1）: 止まった時刻の 1 枚から切り出した要素（テンプレート）を、前後のフレームへ
  ECC（OpenCV の findTransformECC、アフィン）で追い、相似変換（位置・拡大率・回転）にして返す。
- 画面全体の動き（案 2）: 特徴点の流れ（Lucas-Kanade）に RANSAC で相似変換を当て、基準のフレームから
  直接合わせて（合わなくなったときだけ基準を進める）、最初のフレームからの寄り・引き・パン・回転にする。

使い方（最簡）:
  python -m src.motion <mp4> --at 12.3 --box 100,200,300,150   要素を追う（--at の時刻の箱を基準に）
  python -m src.motion <mp4> --camera --from 0.2 --to 2.0       画面全体の動きを測る
どちらも区間は省くと基準の時刻の前後 2 秒。結果は表で出し、--out に JSON（当てはめた中間点つき）を書く。
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path

import numpy as np

from .motion_fit import fit_track, segment_kinds

# 合格・不合格の物差しではなく「この要素はこのフレームで測れた」とみなす決まり（1 本の動画に合わせていない）
CORR_MIN = 0.80      # 相似変換に直して重ねたときの相関（ゼロ平均の正規化相互相関）の下限
INSIDE_MIN = 0.70    # 要素の面積のうち画面の中にある割合の下限
SHAPE_MAX = 1.15     # アフィンの 2 つの伸び（特異値）の比の上限。超えたら相似変換としては測らない
SHAPE_SOFT = 1.03    # 相関が足りないとき、伸びの比がこれを超えてアフィンなら合うなら「形が変わる」
BLUR_MIN = 0.50      # 鋭さ（ラプラシアンの分散）のテンプレートに対する比の下限
THIN_CORR = 0.40     # 「薄い」とみなす相関の下限（これより下は形も合っていない）
THIN_GAIN = (0.15, 0.85)   # 「薄い」とみなす濃さの強さ（不透明度に近い値）の範囲
ROI_MARGIN = 96      # 要素を探す範囲を、予測の位置から少なくともこの画素だけ広げる
CAM_MIN_INLIERS = 15   # 画面全体: RANSAC の当たりの点の数の下限
CAM_MIN_RATIO = 0.40   # 画面全体: 当たりの割合の下限
CAM_WIDTH = 360        # 画面全体はこの幅に縮めて測る
CAM_REANCHOR = 0.5     # 画面全体: 当たりの点が基準に合わせた最初の数のこの割合を切ったら基準を進める
CAM_RIGID = 0.67       # 画面全体: 1 つの相似変換に合う点の割合（場面の中央値）の下限。下回れば録画内の動き
CUT_HIST = 0.5         # 画面全体: 測れなかったフレームで、明るさの分布の相関がこれより下ならカットとみなす


# ---------- フレームを読む ----------

def probe(mp4: str | Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height,r_frame_rate,nb_frames,start_time", "-of", "json", str(mp4)],
                         capture_output=True, text=True, check=True).stdout
    st = json.loads(out)["streams"][0]
    num, den = st["r_frame_rate"].split("/")
    return {"width": int(st["width"]), "height": int(st["height"]), "fps": float(num) / float(den),
            "frames": int(st.get("nb_frames") or 0), "start": float(st.get("start_time") or 0)}


def read_frames(mp4: str | Path, f0: int, f1: int, width: int | None = None, gray: bool = True) -> np.ndarray:
    """フレーム番号 f0〜f1（両端を含む）を読む。f0 の半コマ前へ飛んでから読む（頭から数えると後ろの区間ほど遅い）。"""
    info = probe(mp4)
    w, h = info["width"], info["height"]
    vf = "null"
    if width and width != w:
        h = int(round(h * width / w / 2)) * 2
        w = int(width)
        vf = f"scale={w}:{h}:flags=area"
    ch = 1 if gray else 3
    # YMM4 の書き出しは映像の最初のコマの時刻が 1 コマぶん後ろ（start_time = 1/60）なので、その分を足して飛ぶ
    seek = ["-ss", f"{info['start'] + (int(f0) - 0.5) / info['fps']:.6f}"] if f0 > 0 else []
    cmd = ["ffmpeg", "-v", "error", *seek, "-i", str(mp4), "-frames:v", str(int(f1) - int(f0) + 1), "-vf", vf,
           "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "gray" if gray else "rgb24", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    n = len(raw) // (w * h * ch)
    a = np.frombuffer(raw, dtype=np.uint8)[: n * w * h * ch]
    return a.reshape((n, h, w) if gray else (n, h, w, ch))


# ---------- 相似変換 ----------

def sim_to_affine(cx: float, cy: float, s: float, rot_deg: float, tw: int, th: int) -> np.ndarray:
    """テンプレート（幅 tw・高さ th）の座標 → 画面の座標。テンプレートの中心が (cx, cy) に来る。"""
    r = math.radians(rot_deg)
    a = np.array([[s * math.cos(r), -s * math.sin(r)], [s * math.sin(r), s * math.cos(r)]])
    t = np.array([cx, cy]) - a @ np.array([tw / 2, th / 2])
    return np.hstack([a, t[:, None]]).astype(np.float32)


def affine_to_sim(w: np.ndarray, tw: int, th: int) -> tuple[float, float, float, float, float]:
    """アフィン → (中心 x, 中心 y, 拡大率, 回転（度。画面で時計回りが正）, 伸びの比)。"""
    a = w[:, :2].astype(float)
    sv = np.linalg.svd(a, compute_uv=False)
    s = math.sqrt(abs(np.linalg.det(a)))
    rot = math.degrees(math.atan2(a[1, 0] - a[0, 1], a[0, 0] + a[1, 1]))
    c = a @ np.array([tw / 2, th / 2]) + w[:, 2]
    return float(c[0]), float(c[1]), s, rot, float(sv[0] / max(sv[1], 1e-9))


def _warp_back(frame: np.ndarray, w: np.ndarray, tw: int, th: int) -> np.ndarray:
    import cv2
    return cv2.warpAffine(frame, w, (tw, th), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=0)


def _ncc(a: np.ndarray, b: np.ndarray, m: np.ndarray) -> float:
    a = a[m].astype(float)
    b = b[m].astype(float)
    if a.size < 16:
        return 0.0
    a -= a.mean()
    b -= b.mean()
    d = math.sqrt(float((a * a).sum() * (b * b).sum()))
    return float((a * b).sum() / d) if d > 1e-9 else 0.0


def _inside_fraction(w: np.ndarray, tw: int, th: int, fw: int, fh: int) -> float:
    ys, xs = np.mgrid[0:th:8j, 0:tw:8j]
    pts = np.stack([xs.ravel(), ys.ravel(), np.ones(xs.size)])
    p = w.astype(float) @ pts
    return float(np.mean((p[0] >= 0) & (p[0] < fw) & (p[1] >= 0) & (p[1] < fh)))


def _sharp(img: np.ndarray, m: np.ndarray) -> float:
    import cv2
    lap = cv2.Laplacian(img.astype(np.float32), cv2.CV_32F)
    return float(lap[m].var()) if m.any() else 0.0


# ---------- 要素の追跡（案 1） ----------

def _around(w, tw: int, th: int, shape, unit: int) -> tuple[int, int, int, int]:
    """w で写したテンプレートの外接する箱を、大きさの半分（少なくとも ROI_MARGIN 画素）広げた範囲 x0, y0, x1, y1。
    左上は unit の倍数（縮めた絵の画素の境目を、画面全体を縮めたときとそろえる）。"""
    p = w.astype(float) @ np.array([[0, tw, 0, tw], [0, 0, th, th], [1, 1, 1, 1]])
    lo, hi = p.min(axis=1), p.max(axis=1)
    pad = max(ROI_MARGIN, float((hi - lo).max()) / 2)
    x0, y0 = (max(0, int(v - pad) // unit * unit) for v in lo)
    x1, y1 = (min(n, int(math.ceil((v + pad) / unit)) * unit) for v, n in zip(hi, (shape[1], shape[0])))
    return x0, y0, x1, y1


def _ecc(tpl, tmask, frame, w0, levels):
    """多段（粗い → 細かい）の ECC。失敗したら None。画面全体ではなく、予測の位置のまわりだけで計算する（重さの大半が
    画面全体の勾配だった）。"""
    x0, y0, x1, y1 = _around(w0, tpl.shape[1], tpl.shape[0], frame.shape, 2 ** levels)
    if x1 - x0 < 16 or y1 - y0 < 16:
        return None
    w = w0.copy()
    w[:, 2] -= (x0, y0)
    w = _ecc_in(tpl, tmask, frame[y0:y1, x0:x1], w, levels)
    if w is not None:
        w[:, 2] += (x0, y0)
    return w


def _ecc_in(tpl, tmask, frame, w0, levels):
    import cv2
    w = w0.copy()
    crit = (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 60, 1e-5)
    for lv in range(levels, -1, -1):
        d = 2 ** lv
        if d > 1:
            t = cv2.resize(tpl, None, fx=1 / d, fy=1 / d, interpolation=cv2.INTER_AREA)
            m = cv2.resize(tmask, (t.shape[1], t.shape[0]), interpolation=cv2.INTER_NEAREST)
            f = cv2.resize(frame, None, fx=1 / d, fy=1 / d, interpolation=cv2.INTER_AREA)
        else:
            t, m, f = tpl, tmask, frame
        if min(t.shape) < 12:
            continue
        ws = w.copy()
        ws[:, 2] /= d
        try:
            # 入力の有効範囲を渡す（渡さないと画面の外の黒も要素の一部として合わせ、外にかかると歪む）
            _, ws = cv2.findTransformECCWithMask(t, f, m, np.full(f.shape, 255, np.uint8), ws,
                                                 cv2.MOTION_AFFINE, crit, 3)
        except cv2.error:
            return None
        w = ws.copy()
        w[:, 2] *= d
    return w


def _search(tpl, tmask, frame, cx, cy, s, rot, radius):
    """見失ったときの探し直し: 予測の位置のまわりで、拡大率を振ってテンプレート照合する（回転は前のまま）。"""
    import cv2
    th, tw = tpl.shape
    best = None
    d = max(1, int(max(tw, th) * s / 96))   # テンプレートの長辺が 96 px くらいになるよう縮めて探す
    small = cv2.resize(frame, None, fx=1 / d, fy=1 / d, interpolation=cv2.INTER_AREA)
    for k in (0.6, 0.75, 0.9, 1.0, 1.1, 1.25, 1.5):
        ss = s * k
        w = sim_to_affine(tw / 2, th / 2, ss / d, rot, tw, th)
        # 回転・拡大したテンプレートを、外接する箱の大きさで作る
        ow = int(math.ceil(abs(w[0, 0]) * tw + abs(w[0, 1]) * th)) + 2
        oh = int(math.ceil(abs(w[1, 0]) * tw + abs(w[1, 1]) * th)) + 2
        if ow < 8 or oh < 8:
            continue
        w[:, 2] += np.array([ow / 2 - tw / 2, oh / 2 - th / 2], dtype=np.float32)
        t2 = cv2.warpAffine(tpl, w, (ow, oh))
        m2 = cv2.warpAffine(tmask, w, (ow, oh), flags=cv2.INTER_NEAREST)
        x0 = int(max(0, (cx - radius) / d))
        y0 = int(max(0, (cy - radius) / d))
        x1 = int(min(small.shape[1], (cx + radius) / d))
        y1 = int(min(small.shape[0], (cy + radius) / d))
        roi = small[y0:y1, x0:x1]
        if roi.shape[0] < oh or roi.shape[1] < ow:
            continue
        r = cv2.matchTemplate(roi, t2, cv2.TM_CCOEFF_NORMED, mask=m2)
        r = np.nan_to_num(r, nan=-1.0, posinf=-1.0, neginf=-1.0)
        _, mx, _, loc = cv2.minMaxLoc(r)
        if best is None or mx > best[0]:
            best = (mx, (x0 + loc[0] + ow / 2) * d, (y0 + loc[1] + oh / 2) * d, ss)
    if best is None:
        return None
    return sim_to_affine(best[1], best[2], best[3], rot, tw, th)


def _gain(tpl, back, m) -> float:
    """back ≈ a·tpl + b の a（テンプレートの濃淡がどれだけの強さで写っているか。半透明なら不透明度に近い）。"""
    a = tpl[m].astype(float)
    b = back[m].astype(float)
    va = a.var()
    return float(((a - a.mean()) * (b - b.mean())).mean() / va) if va > 1e-9 else 0.0


def _blurred_match(tpl, back, m) -> bool:
    """テンプレートをぼかすと合う（ぼけた要素がそこにある）か。合わなければ要素ではない絵（見失った）。"""
    import cv2
    for sg in (2.0, 4.0, 8.0, 16.0):
        if _ncc(cv2.GaussianBlur(tpl, (0, 0), sg), back, m) >= CORR_MIN:
            return True
    return False


def _rescale(tpl, tmask, frame, w, levels):
    """小さく写る所の拡大率の決め直し。小さい所では ECC の解が初期値で変わり、拡大率が数 % ずれる（合成で
    30% の所が 28.9〜30.4%）。相関（相似変換に直して重ねたもの）は正しい所に山があるので、ECC の答えの
    ±6% を 1% 刻みで振って山を探し（放物線で補間）、そこから ECC をかけ直して、相関の高い方を採る。"""
    th, tw = tpl.shape
    m = tmask > 0
    cx, cy, s0, rot, _ = affine_to_sim(w, tw, th)
    ks = np.arange(-6, 7) * 0.01 + 1.0
    sc = [_ncc(tpl, _warp_back(frame, sim_to_affine(cx, cy, s0 * k, rot, tw, th), tw, th), m) for k in ks]
    j = int(np.argmax(sc))
    k = ks[j]
    if 0 < j < len(ks) - 1:
        a, b, c = sc[j - 1], sc[j], sc[j + 1]
        den = a - 2 * b + c
        if den < 0:
            k += 0.01 * 0.5 * (a - c) / den
    w2 = _ecc(tpl, tmask, frame, sim_to_affine(cx, cy, s0 * k, rot, tw, th), levels)
    best = w
    best_c = _ncc(tpl, _warp_back(frame, sim_to_affine(cx, cy, s0, rot, tw, th), tw, th), m)
    for cand in (w2, sim_to_affine(cx, cy, s0 * k, rot, tw, th)):
        if cand is None:
            continue
        c2 = _ncc(tpl, _warp_back(frame, sim_to_affine(*affine_to_sim(cand, tw, th)[:4], tw, th), tw, th), m)
        if c2 > best_c:
            best, best_c = cand, c2
    return best


def _soft_key(scale: float) -> float:
    return round(min(max(scale, 0.05), 1.0) * 20) / 20


def _soft_tpl(tpl, tmask, scale):
    """拡大率 scale で写った要素に合わせてなまらせたテンプレートと、その鋭さ。scale が 0.8 以上ならそのまま。
    面積平均で 1/scale に縮めた絵を元の大きさで見たときのなまり（幅 1/scale の箱の標準偏差 = 0.29 / scale）を
    ガウスで近づける。"""
    import cv2
    s = _soft_key(scale)
    t = tpl if s >= 0.8 else cv2.GaussianBlur(tpl, (0, 0), 0.29 / s)
    return t, _sharp(t, tmask > 0)


def _judge(tpl, tmask, frame, w, tsharp):
    """1 フレームの測りの良し悪し。(相関, 伸びの比, 画面内の割合, 理由 or None)。"""
    th, tw = tpl.shape
    fh, fw = frame.shape
    cx, cy, s, rot, aniso = affine_to_sim(w, tw, th)
    ws = sim_to_affine(cx, cy, s, rot, tw, th)
    inside = _inside_fraction(ws, tw, th, fw, fh)
    back = _warp_back(frame, ws, tw, th)
    vis = _warp_back(np.full(frame.shape, 255, np.uint8), ws, tw, th) > 0
    m = (tmask > 0) & vis
    corr = _ncc(tpl, back, m)
    reason = None
    if inside < INSIDE_MIN:
        reason = "画面外"
    elif corr < CORR_MIN or aniso > SHAPE_MAX:
        corr_aff = _ncc(tpl, _warp_back(frame, w, tw, th), m)
        cells = []
        for gy in range(3):
            for gx in range(3):
                sl = (slice(gy * th // 3, (gy + 1) * th // 3), slice(gx * tw // 3, (gx + 1) * tw // 3))
                cells.append(_ncc(tpl[sl], back[sl], m[sl]))
        if aniso > SHAPE_SOFT and corr_aff >= CORR_MIN:
            reason = "形が変わる"   # 歪めれば合う（縦伸びなど）。相似変換（拡大率は縦横同じ）では表せない
        elif sum(c > 0.8 for c in cells) >= 3 and min(cells) < 0.3:
            reason = "隠れる"       # 一部だけよく合う（ほかの絵が前に重なった）
        elif _sharp(back, m) < BLUR_MIN * tsharp and _blurred_match(tpl, back, m):
            reason = "ぼける"       # 全体がなまって、テンプレートをぼかすと合う
        elif corr >= THIN_CORR and THIN_GAIN[0] <= _gain(tpl, back, m) <= THIN_GAIN[1]:
            reason = "薄い"         # 形は合うが濃さが足りない（フェードで背景が透ける）
        else:
            reason = "見失う"
    return corr, aniso, inside, reason


def track_element(frames: np.ndarray, f0: int, anchor: int, box, mask: np.ndarray | None = None) -> dict:
    """frames[i] がフレーム f0+i。anchor のフレームの box（x, y, 幅, 高さ。画素）の中身を前後へ追う。

    返す（フレームごとの配列）: frame, ok, cx, cy（中心の画素）, scale（基準の時刻を 1）, rot（度）,
    corr, reason（測れないフレームの理由。測れたら ""）。
    """
    x, y, bw, bh = (int(round(v)) for v in box)
    n, fh, fw = frames.shape
    ai = anchor - f0
    if not 0 <= ai < n:
        raise ValueError("基準のフレームが読んだ区間の外にある")
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(fw, x + bw), min(fh, y + bh)
    if x1 - x0 < 8 or y1 - y0 < 8:
        raise ValueError("箱が小さすぎるか画面の外にある")
    tpl = frames[ai, y0:y1, x0:x1].copy()
    th, tw = tpl.shape
    tmask = np.full(tpl.shape, 255, np.uint8) if mask is None else mask.astype(np.uint8)
    levels = max(0, int(math.log2(max(tw, th) / 64))) if max(tw, th) > 64 else 0
    out = {k: np.full(n, np.nan) for k in ("cx", "cy", "scale", "rot", "corr")}
    out["ok"] = np.zeros(n, bool)
    out["reason"] = [""] * n
    w_anchor = sim_to_affine(x0 + tw / 2, y0 + th / 2, 1.0, 0.0, tw, th)
    soft = {}

    for step in (1, -1):
        hist = [(ai, affine_to_sim(w_anchor, tw, th)[:4])]   # 測れたフレームと値（中心 x, y, 拡大率, 回転）
        i = ai if step == 1 else ai - 1
        while 0 <= i < n:
            if i == ai:
                cx, cy, s, r = hist[-1][1]
                out["cx"][i], out["cy"][i], out["scale"][i], out["rot"][i] = cx, cy, s, r
                out["corr"][i], out["ok"][i] = 1.0, True
                i += step
                continue
            # 最後に測れた 2 つから等速で予測する（間に測れないフレームがあっても、その数だけ進める）
            last_i, last = hist[-1]
            p = np.array(last)
            if len(hist) >= 2:
                prev_i, prev = hist[-2]
                p = p + (p - np.array(prev)) / abs(last_i - prev_i) * abs(i - last_i)
                p[2] = max(p[2], 0.05)
            w0 = sim_to_affine(*p, tw, th)
            # 小さく写る所では要素がなまるので、テンプレートも同じだけぼかして合わせる（鋭いまま合わせると
            # 拡大率が 2〜3% 小さく出て、相関も下がる。合成で確かめた）
            tq, tqs = soft[_soft_key(p[2])] if _soft_key(p[2]) in soft else soft.setdefault(
                _soft_key(p[2]), _soft_tpl(tpl, tmask, p[2]))
            if _inside_fraction(w0, tw, th, fw, fh) < INSIDE_MIN:
                # 予測で画面の外へ出ている。外にかかった要素は ECC が画面の縁に合わせて歪むので測らない
                out["reason"][i] = "画面外"
                i += step
                continue
            w = _ecc(tq, tmask, frames[i], w0, levels)
            if w is not None and affine_to_sim(w, tw, th)[2] < 0.8:
                w = _rescale(tq, tmask, frames[i], w, levels)
            res = _judge(tq, tmask, frames[i], w, tqs) if w is not None else None
            if res is None or res[3] is not None:
                cx, cy, s, r = last
                ws = _search(tpl, tmask, frames[i], cx, cy, s, r, radius=max(tw, th) * s * 1.5 + 40)
                if ws is not None:
                    w2 = _ecc(tq, tmask, frames[i], ws, levels)
                    if w2 is not None:
                        r2 = _judge(tq, tmask, frames[i], w2, tqs)
                        if res is None or r2[0] > res[0]:
                            w, res = w2, r2
            if res is None:
                out["reason"][i] = "見失う"
            else:
                corr, aniso, inside, reason = res
                cx, cy, s, r = affine_to_sim(w, tw, th)[:4]
                out["corr"][i] = corr
                if reason is None:
                    out["cx"][i], out["cy"][i], out["scale"][i], out["rot"][i] = cx, cy, s, r
                    out["ok"][i] = True
                    hist.append((i, (cx, cy, s, r)))
                else:
                    out["reason"][i] = reason
            i += step
    out["frame"] = np.arange(f0, f0 + n)
    out["box"] = [x0, y0, tw, th]
    out["template"] = tpl
    return out


def refine_mask(frames: np.ndarray, tr: dict, diff_max: float = 24.0) -> np.ndarray | None:
    """要素の画素だけの印（テンプレートの座標）。測れたフレームをテンプレートに戻し、時間を通して
    テンプレートとの差の中央値が小さい画素を要素とする。背景が要素と一緒に動く（違いが出ない）なら None。"""
    import cv2
    tpl = tr["template"]
    th, tw = tpl.shape
    idx = np.flatnonzero(tr["ok"])
    if len(idx) < 5:
        return None
    diffs = []
    for i in idx[:: max(1, len(idx) // 40)]:
        ws = sim_to_affine(tr["cx"][i], tr["cy"][i], tr["scale"][i], tr["rot"][i], tw, th)
        diffs.append(np.abs(_warp_back(frames[i], ws, tw, th).astype(float) - tpl))
    med = np.median(np.stack(diffs), axis=0)
    m = (med < diff_max).astype(np.uint8)
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    frac = float(m.mean())
    if frac > 0.95 or frac < 0.15:
        return None
    return m * 255


def trace_element(mp4: str | Path, anchor: int, box, f0: int, f1: int, refine: bool = True) -> dict:
    """要素を追って当てはめるまで。返す値は JSON にできる dict（series・fit・測れないフレームの理由）。"""
    info = probe(mp4)
    frames = read_frames(mp4, f0, f1)
    tr = track_element(frames, f0, anchor, box)
    used_mask = False
    if refine:
        m = refine_mask(frames, tr)
        if m is not None:
            tr2 = track_element(frames, f0, anchor, box, mask=m)
            if tr2["ok"].sum() >= tr["ok"].sum():
                tr, used_mask = tr2, True
                tr["mask"] = m
    return summarize_element(tr, info, used_mask)


def summarize_element(tr: dict, info: dict, used_mask: bool = False) -> dict:
    ok = tr["ok"]
    series = {"x": tr["cx"], "y": tr["cy"], "zoom": tr["scale"] * 100.0, "rot": tr["rot"]}
    res = {"kind": "element", "fps": info["fps"], "width": info["width"], "height": info["height"],
           "box": tr["box"], "mask": used_mask, "frames": tr["frame"].tolist(), "ok": ok.tolist(),
           "reason": tr["reason"], "corr": _jl(tr["corr"]),
           "series": {k: _jl(v) for k, v in series.items()}}
    res["fit"], res["verdict"] = _fit_or_reason(tr["frame"], series, ok, tr["reason"])
    return res


def _jl(a) -> list:
    return [None if not np.isfinite(v) else round(float(v), 4) for v in np.asarray(a, dtype=float)]


def _fit_or_reason(frames, series, ok, reasons):
    """当てはめるか、測れない理由を返す。(fit or None, 判定の文)。"""
    n_ok = int(np.sum(ok))
    if n_ok < 2:
        bad = [r for r in reasons if r]
        top = max(set(bad), key=bad.count) if bad else "見失う"
        return None, f"測れない（{top}）"
    clean = {k: np.nan_to_num(v) for k, v in series.items()}
    fit = fit_track(frames, clean, ok)
    # 中間点で区切った区間ごとのイージング
    fit["segment_kinds"] = segment_kinds(fit, frames, clean, ok)
    base = "測れた" if fit["moves"] else "動き無し"
    miss = len(ok) - n_ok
    if miss:
        bad = [r for r in reasons if r]
        top = max(set(bad), key=bad.count)
        return fit, f"{base}・一部測れない（{miss} f、主に{top}）"
    return fit, base


# ---------- 画面全体の動き（案 2） ----------

def _hist_corr(a: np.ndarray, b: np.ndarray) -> float:
    """2 枚の明るさの分布（32 段）の相関。カメラが動いても同じ場面なら高く、カットの後は下がる。"""
    ha = np.histogram(a, bins=32, range=(0, 256))[0].astype(float)
    hb = np.histogram(b, bins=32, range=(0, 256))[0].astype(float)
    ha -= ha.mean()
    hb -= hb.mean()
    d = math.sqrt(float((ha * ha).sum() * (hb * hb).sum()))
    return float((ha * hb).sum() / d) if d > 0 else 1.0


def _static_mask(small: np.ndarray, thr: float = 2.0) -> np.ndarray | None:
    """区間を通して動かない画素（字幕・枠などの重ね物）。画面の半分より多く動かないなら None（全体が止まっている）。"""
    import cv2
    st = small.std(axis=0)
    m = (st < thr).astype(np.uint8)
    if m.mean() > 0.5:
        return None
    return cv2.dilate(m, np.ones((5, 5), np.uint8)) > 0


def track_camera(frames: np.ndarray, exclude=(), full_width: int | None = None) -> dict:
    """画面全体の相似変換（最初のフレームから各フレームへ、画面の中心まわり）。

    exclude: 除く箱（x, y, 幅, 高さ。元の画素）。返す: ok・scale・rot（度）・tx・ty（元の画素）・inliers。
    """
    import cv2
    n, h, w = frames.shape
    full_width = full_width or w
    d = full_width / w
    keep = np.ones((h, w), bool)
    for (bx, by, bw, bh) in exclude:
        keep[int(by / d):int((by + bh) / d) + 1, int(bx / d):int((bx + bw) / d) + 1] = False
    st = _static_mask(frames)
    if st is not None:
        keep &= ~st
    mask = keep.astype(np.uint8) * 255
    c = np.array([w / 2, h / 2])
    out = {k: np.full(n, np.nan) for k in ("scale", "rot", "tx", "ty")}
    out["ok"] = np.zeros(n, bool)
    out["inliers"] = np.zeros(n, int)
    out["cut"] = np.zeros(n, bool)   # 測れず、最後に測れたフレームと絵の色の分布が大きく違う（カットの後）
    out["rigid"] = np.full(n, np.nan)   # 1 つの相似変換に合う点の割合（編集の動きか録画内の動きかを分ける）
    rigid = [np.nan]
    def match(ri, i):
        """基準 ri → i の相似変換と当たりの点の数。合わなければ (None, 0)。"""
        p0 = cv2.goodFeaturesToTrack(frames[ri], maxCorners=500, qualityLevel=0.005, minDistance=6, mask=mask)
        if p0 is None or len(p0) < CAM_MIN_INLIERS:
            return None, 0
        p1, st1, _ = cv2.calcOpticalFlowPyrLK(frames[ri], frames[i], p0, None, winSize=(21, 21), maxLevel=3)
        pb, st2, _ = cv2.calcOpticalFlowPyrLK(frames[i], frames[ri], p1, None, winSize=(21, 21), maxLevel=3)
        good = (st1.ravel() == 1) & (st2.ravel() == 1) & (np.linalg.norm((pb - p0).reshape(-1, 2), axis=1) < 0.5)
        if good.sum() < CAM_MIN_INLIERS:
            return None, 0
        a, inl = cv2.estimateAffinePartial2D(p0[good], p1[good], method=cv2.RANSAC,
                                             ransacReprojThreshold=0.7, confidence=0.995)
        if a is None or inl is None:
            return None, 0
        k = int(inl.sum())
        if k < CAM_MIN_INLIERS or k / good.sum() < CAM_MIN_RATIO:
            return None, 0
        rigid[0] = k / good.sum()
        return a, k

    # 基準のフレームを固定して直接合わせ、合わなくなったとき（当たりの点が基準に合わせた最初の数の半分を切るか
    # 合わない）だけ、基準を最後に測れたフレームへ進める。毎フレーム前のフレームとつなぐと、小さな偏りが
    # たまって動きの量が 1 割以上ずれる（YMM4 で描いた絵の寄りで確かめた）。
    ref_i, ref_g, ref_k = 0, np.eye(3), None
    last_i, last_g = 0, np.eye(3)
    out["scale"][0], out["rot"][0], out["tx"][0], out["ty"][0] = 1.0, 0.0, 0.0, 0.0
    out["ok"][0] = True
    for i in range(1, n):
        m, k = match(ref_i, i)
        if m is not None and ref_k is not None and k < CAM_REANCHOR * ref_k:
            m = None
        if m is None and last_i != ref_i:
            ref_i, ref_g, ref_k = last_i, last_g, None
            m, k = match(ref_i, i)
        if m is None:
            out["cut"][i] = _hist_corr(frames[last_i], frames[i]) < CUT_HIST
            continue
        if ref_k is None:
            ref_k = k
        g = np.vstack([m, [0, 0, 1]]) @ ref_g
        a2 = g[:2, :2]
        s = math.sqrt(abs(np.linalg.det(a2)))
        rot = math.degrees(math.atan2(a2[1, 0] - a2[0, 1], a2[0, 0] + a2[1, 1]))
        t = a2 @ c + g[:2, 2] - c
        out["scale"][i], out["rot"][i], out["tx"][i], out["ty"][i] = s, rot, t[0] * d, t[1] * d
        out["ok"][i] = True
        out["inliers"][i] = k
        out["rigid"][i] = rigid[0]
        last_i, last_g = i, g
    return out


def trace_camera(mp4: str | Path, f0: int, f1: int, exclude=()) -> dict:
    info = probe(mp4)
    frames = read_frames(mp4, f0, f1, width=min(CAM_WIDTH, info["width"]))
    cam = track_camera(frames, exclude, full_width=info["width"])
    ok = cam["ok"]
    series = {"x": cam["tx"], "y": cam["ty"], "zoom": cam["scale"] * 100.0, "rot": cam["rot"]}
    fr = np.arange(f0, f0 + len(ok))
    rigid = float(np.nanmedian(cam["rigid"])) if np.isfinite(cam["rigid"]).any() else float("nan")
    res = {"kind": "camera", "fps": info["fps"], "width": info["width"], "height": info["height"],
           "frames": fr.tolist(), "ok": ok.tolist(), "inliers": cam["inliers"].tolist(), "rigid": _jl([rigid])[0],
           "reason": [("" if o else ("切り替わる" if c else "特徴点が足りない")) for o, c in zip(ok, cam["cut"])],
           "series": {k: _jl(v) for k, v in series.items()}}
    if np.isfinite(rigid) and rigid < CAM_RIGID:
        # 編集でかけた動き（一枚の絵の拡大・回転・移動）なら、静止した重ね物を除いたほぼ全部の点が 1 つの相似変換に
        # 合う（合成・YMM4 の再現で 1.00、実際の参考の引きで 0.79）。録画の中のカメラの動きは奥行きと
        # 動く物で場所ごとに動きが違い、半分ほどしか合わない（歩くキャラ 0.47、カメラの振り 0.53、
        # 合成の奥行きのある動き 0.55）。下限は、録画内の最大 0.55 と編集の最小 0.79 の真ん中に置いた。
        # 録画の動きを編集の動きとして写すのは誤りなので、当てはめず書かない。
        res["reason"] = ["録画内の動き"] * len(ok)
        res["fit"], res["verdict"] = None, f"測れない（録画内の動き。1 つの相似変換に合う点 {rigid:.2f}）"
        return res
    res["fit"], res["verdict"] = _fit_or_reason(fr, series, ok, res["reason"])
    return res


# ---------- 出力 ----------

def table(res: dict) -> str:
    """当てはめの結果を人が読む表にする。"""
    fps = res["fps"]
    lines = [f"判定: {res['verdict']}"]
    fit = res.get("fit")
    if not fit:
        return "\n".join(lines)
    names = {"x": "X（画素）", "y": "Y（画素）", "zoom": "拡大率（%）", "rot": "回転（度）"}
    lines.append("中間点（フレーム / 秒）: " + ", ".join(f"{k} / {k / fps:.3f}" for k in fit["keys"]))
    for p, v in fit["values"].items():
        lines.append(f"  {names[p]}: {fit['kinds'][p]}  " + " → ".join(f"{x:.1f}" for x in v)
                     + f"  （測った値との差の最大 {fit['err'][p]:.2f}）")
    for a, b in fit["moves"]:
        lines.append(f"  動き: {a}〜{b} f（{a / fps:.3f}〜{b / fps:.3f} 秒、{b - a} f）")
    return "\n".join(lines)


def _parse_box(s: str):
    v = [float(x) for x in s.split(",")]
    if len(v) != 4:
        raise argparse.ArgumentTypeError("--box は x,y,幅,高さ")
    return v


def main(argv=None) -> int:
    from .console import utf8_console
    utf8_console()
    ap = argparse.ArgumentParser(description="参考の動きを測って中間点にする")
    ap.add_argument("mp4")
    ap.add_argument("--at", type=float, help="要素: 基準の時刻（秒）。要素が止まって全部見えている時刻")
    ap.add_argument("--box", type=_parse_box, help="要素: 基準の時刻の箱 x,y,幅,高さ（画素）")
    ap.add_argument("--camera", action="store_true", help="画面全体の寄り・引き・パンを測る")
    ap.add_argument("--from", dest="t0", type=float, help="区間の頭（秒）")
    ap.add_argument("--to", dest="t1", type=float, help="区間の終わり（秒）")
    ap.add_argument("--exclude", type=_parse_box, action="append", default=[], help="画面全体: 除く箱")
    ap.add_argument("--out", help="結果の JSON")
    a = ap.parse_args(argv)
    info = probe(a.mp4)
    fps = info["fps"]
    if a.camera:
        t0 = a.t0 if a.t0 is not None else max(0.0, (a.at or 0.0) - 2.0)
        t1 = a.t1 if a.t1 is not None else t0 + 4.0
        res = trace_camera(a.mp4, round(t0 * fps), round(t1 * fps), a.exclude)
    else:
        if a.at is None or a.box is None:
            ap.error("要素を追うには --at と --box が要る（画面全体なら --camera）")
        t0 = a.t0 if a.t0 is not None else max(0.0, a.at - 2.0)
        t1 = a.t1 if a.t1 is not None else a.at + 2.0
        res = trace_element(a.mp4, round(a.at * fps), a.box, round(t0 * fps), round(t1 * fps))
    print(table(res))
    if a.out:
        Path(a.out).write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
        print(f"書いた: {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
