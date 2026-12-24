"""参考ショートの映像の演出を数字で探す（YMM4 版 P310 の写し）。

    python -m src.effect_detect 参考.mp4 -o 演出.json      # 8 種類を探して JSON に書く

探すもの: フラッシュ・揺れ・寄り（打ち込み・パルス）・ぼかし・色の変化・グリッチ・切り替え・重ね物の動き（文字のはね・揺れ）。
どれも「その種類の演出がかかったときにだけ大きくなる数」を 1 つ決め、閾値は合成の正解つき動画
（tests/effect_synth.py）で、演出の最も弱いものと演出の無い録画の最大の間に置いた。
誤検出が多い（YMM4 版の試しで、当たりは 15 件に 1 件）ので、写すかどうかは判定シートで人が決める（src.copy_ref）。

由来（編集か録画の中か）は 3 つの手がかりで決める:
1. 止まった層: 演出の前後で止まっている画素（黒帯・字幕・枠）が演出の間だけ一緒に変わるなら、画面全体にかけた編集。
2. 1 つの式で説明できるか: 画面全体の動きは 1 つの相似変換、明るさ・色は 1 つの色の式、ぼけは 1 つのガウスで、
   ほぼ全部の画素が説明できるなら編集らしい（録画の中の光・動きは場所ごとに違う）。
3. 時間の形: 急に始まって元に戻る（パルス）なら編集らしい。ゆっくり変わる・長く続くものは録画の中らしい。
止まった層が無い・変わらないときは、2・3 が編集らしくても「不明」にする（背景だけにかけた編集と録画の中を分けられない）。
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from .console import utf8_console

READ_W = 540          # 読む幅（鋭さとグリッチはこの幅で測る）
AN_W = 270            # 動き・色・切り替えを測る幅
SM_W = 135            # 止まった層・重ね物を測る幅
TINY_W = 60           # カットの見比べの幅（の 2 倍で区画に分ける）
BANDS = 32            # 横の帯の数

# ---- 閾値（合成の最弱の演出と、演出の無い録画の最大の間） ----
FLASH_RISE = 25.0      # 明るさ（0〜255 の平均）の跳ね上がり
FLASH_ONSET_SEC = 0.10  # 跳ね上がりの 6 割に届くまでの長さ（これより遅いのは明るさの変化）
FLASH_MAX_SEC = 1.0    # 戻るまでの長さの上限
FLASH_UNIFORM = 0.45   # 明るくなった割合（白へ寄る割合）のばらつき（MAD / 中央値）がこれ以下なら一様
SHAKE_AMP = 1.0        # 揺れの振れ（AN_W の画素、0.15 秒の二乗平均）
SHAKE_HP_SEC = 0.2     # 揺れを取り出す移動平均の幅
SHAKE_MIN_REV = 8      # 往復の向きが変わる回数（横と縦の合計）の下限
HOLD_STILL = 0.6      # 止まった点がこの割合以上なら、背景は止まっている（そのコマの画面全体の動きは 0）
RIGID_MIN = 0.67       # 揺れ: 1 つの相似変換に合う点の割合の下限（motion の CAM_RIGID と同じ）
RIGID_ZOOM = 0.8       # 寄り: 同じ下限（走る録画の前進の拡大は 0.65〜0.8）
ZOOM_PULSE = math.log(1.03)   # 寄りのパルスの山（対数の拡大率）
ZOOM_PUNCH = math.log(1.05)   # 打ち込みの段差
ZOOM_RISE_SEC = 0.5
ZOOM_BACK_SEC = 1.0
BLUR_RATIO = 0.2       # 鋭さが前の何倍未満になったらぼけ
BLUR_FIT = 0.45        # 前のコマをぼかすと今のコマに合う（相関）。合わないのは録画の中身が変わったもの
BLUR_FAST = 6.0        # これより速い画面の動き（AN_W の画素/コマ）の間のぼけは「動きのぼけ」かもしれない
COLOR_DL = 6.7         # 明るさ（Lab の L、0〜100）の段差
COLOR_SAT_LO, COLOR_SAT_HI = 0.8, 1.2    # 鮮やかさ（Lab の彩度の平均）の比
COLOR_HUE = 62.0       # 色相のずれ（度）
COLOR_GRAY = 0.30      # 鮮やかさの比がこれ以下なら白黒
COLOR_WIN_SEC = 0.15
COLOR_FAST_SEC = 0.5   # 前の窓と後の窓の間（この長さで変わり切るものを見る）
COLOR_ONSET_SEC = 0.2  # 変わり始めから変わり切るまでの長さの上限（ゆっくりした変化は録画の中の光の見込み）
GLITCH_RGB = 4.0       # R と B のずれ（READ_W の画素、4 区画の中央値）
GLITCH_BAND = 2.5      # 横の帯のずれ（AN_W の画素）
CUT_FRAC = 0.6         # 前のコマと形が合わない区画の割合
TRANS_DROP = 0.35      # 前後 0.4 秒の見比べの似かたの落ち込み
OVL_GAP_SEC = (0.03, 0.7)   # 重ね物が動いていた長さ
OVL_HOLD_SEC = 0.3     # 動く前・後に止まっていた長さの下限（字幕・絵は 0.3 秒より長く止まって出ている）
STATIC_HIT = 0.03      # 止まった層の画素がこの割合以上変われば「画面全体にかかった」（形の演出: 帯の縁が動く）
STATIC_HIT_TONE = 0.3  # 明るさ・色の演出は、止まった層の 3 割以上（録画の暗い所が止まって見えるのと分けるため）

KINDS = ("フラッシュ", "揺れ", "寄り", "ぼかし", "色の変化", "グリッチ", "切り替え", "重ね物の動き")


# ---------- 読む ----------

def probe(path: Path) -> tuple[int, int, float, int]:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height,r_frame_rate,nb_frames", "-of", "json", str(path)],
                       capture_output=True, check=True)
    s = json.loads(r.stdout)["streams"][0]
    num, den = s["r_frame_rate"].split("/")
    return int(s["width"]), int(s["height"]), float(num) / float(den), int(s.get("nb_frames") or 0)


def read_frames(path: Path, width: int = READ_W):
    w, h, _, _ = probe(path)
    hh = int(round(h * width / w / 2)) * 2
    cmd = ["ffmpeg", "-v", "error", "-i", str(path), "-vf", f"scale={width}:{hh}:flags=area", "-f", "rawvideo",
           "-pix_fmt", "rgb24", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    size = width * hh * 3
    try:
        while True:
            buf = p.stdout.read(size)
            if len(buf) < size:
                break
            yield np.frombuffer(buf, np.uint8).reshape(hh, width, 3)
    finally:
        p.stdout.close()
        p.wait()


def _resize(img, w):
    h = int(round(img.shape[0] * w / img.shape[1]))
    return cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA)


def _cells(a: np.ndarray, gh: int, gw: int) -> np.ndarray:
    """(…, H, W) を gh×gw の区画の平均に（端は切る）。"""
    H, W = a.shape[-2:]
    ch, cw = H // gh, W // gw
    a = a[..., :gh * ch, :gw * cw]
    return a.reshape(*a.shape[:-2], gh, ch, gw, cw).mean(axis=(-3, -1))


@dataclass
class Feat:
    fps: float
    n: int
    gray: np.ndarray            # (N, H, W) uint8、AN_W
    sm: np.ndarray              # (N, h, w) uint8、SM_W
    lab: np.ndarray             # (N, 4) L・a・b・彩度の平均
    luma: np.ndarray            # (N,) 明るさ（0〜255）の平均
    cell_y: np.ndarray          # (N, 12, 7) 区画ごとの明るさ
    sharp: np.ndarray           # (N, 16, 9) 区画ごとの鋭さ（ラプラシアンの分散 ÷ 明るさの分散、READ_W）
    cell_var: np.ndarray        # (N, 16, 9) 区画ごとの明るさの分散（模様があるか）
    rgb_shift: np.ndarray       # (N, 3) R と B のずれ x・y（4 区画の中央値、READ_W の画素）と区画どうしの食い違い
    mats: np.ndarray            # (N, 2, 3) 前のコマ → このコマの相似変換（AN_W）。0 番は恒等
    motion: np.ndarray          # (N, 6) dx・dy（中心の移動）・対数の拡大率・回転（度）・合う点の割合・止まった点の割合
    valid: np.ndarray           # (N,) 動きを測れたか
    cut: np.ndarray             # (N,) 前のコマと形が合わない区画の割合
    band: np.ndarray            # (N, BANDS) 横の帯のずれ（全体の動きを引いた残り、AN_W の画素）
    size: tuple = field(default=(0, 0))

    def t(self, f) -> float:
        return float(f) / self.fps


def _hann(shape):
    return cv2.createHanningWindow((shape[1], shape[0]), cv2.CV_32F)


def extract(path: Path, max_frames: int | None = None) -> Feat:
    _, _, fps, _ = probe(path)
    gray, sm, lab, luma, celly, sharp, cvar, rgbs = [], [], [], [], [], [], [], []
    win = None
    for i, rgb in enumerate(read_frames(path)):
        if max_frames and i >= max_frames:
            break
        g = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        lap = cv2.Laplacian(g, cv2.CV_32F)
        gf = g.astype(np.float32)
        # 鋭さ = 細かい模様の強さ ÷ 明るさの散らばり（フラッシュ・フェードで濃さが変わっても動かない）
        v = _cells(gf * gf, 16, 9) - _cells(gf, 16, 9) ** 2
        sharp.append((_cells(lap * lap, 16, 9) - _cells(lap, 16, 9) ** 2) / (v + 25.0))
        cvar.append(v)
        half = _resize(rgb, AN_W).astype(np.float32)
        r, b = half[..., 0], half[..., 2]
        r = r - cv2.GaussianBlur(r, (0, 0), 3.0)
        b = b - cv2.GaussianBlur(b, (0, 0), 3.0)
        # 4 つの区画で別々に測り、そろって同じだけずれたときだけ色ずれとみなす（色つきの字幕は 1 か所でずれて見える）
        qh, qw = r.shape[0] // 2, r.shape[1] // 2
        if win is None:
            win = _hann((qh, qw))
        got = []
        for yy in (0, qh):
            for xx in (0, qw):
                rr, bb = r[yy:yy + qh, xx:xx + qw], b[yy:yy + qh, xx:xx + qw]
                if rr.std() < 2 or bb.std() < 2:
                    continue
                (sx, sy), resp = cv2.phaseCorrelate(bb, rr, win)
                if resp > 0.05:
                    got.append((sx, sy))
        if len(got) >= 3:
            g_ = np.array(got) * READ_W / AN_W
            med = np.median(g_, axis=0)
            rgbs.append((med[0], med[1], float(np.abs(g_ - med).max())))
        else:
            rgbs.append((0.0, 0.0, float("nan")))
        ga = _resize(g, AN_W)
        gray.append(ga)
        sm.append(_resize(ga, SM_W))
        celly.append(_cells(ga.astype(np.float32), 12, 7))
        luma.append(float(ga.mean()))
        small = _resize(rgb, SM_W).astype(np.float32) / 255.0
        L = cv2.cvtColor(small, cv2.COLOR_RGB2Lab)
        chroma = np.sqrt(L[..., 1] ** 2 + L[..., 2] ** 2)
        lab.append((L[..., 0].mean(), L[..., 1].mean(), L[..., 2].mean(), chroma.mean()))
    n = len(gray)
    if n < 3:
        raise ValueError(f"コマが足りない（{n}）")
    gray = np.stack(gray)
    f = Feat(fps=fps, n=n, gray=gray, sm=np.stack(sm), lab=np.array(lab, np.float32), luma=np.array(luma),
             cell_y=np.stack(celly), sharp=np.stack(sharp), cell_var=np.stack(cvar), rgb_shift=np.array(rgbs, np.float32),
             mats=np.zeros((n, 2, 3), np.float32), motion=np.zeros((n, 6), np.float32), valid=np.zeros(n, bool),
             cut=np.zeros(n, np.float32), band=np.zeros((n, BANDS), np.float32),
             size=gray.shape[1:])
    f.mats[:] = np.eye(2, 3, dtype=np.float32)
    _pairs(f)
    _spread_holds(f)
    return f


def _fit_motion(g0, g1):
    """(2×3 の相似変換, 合う点の割合, 止まった点の割合, 点の数)。測れなければ None。"""
    p0 = cv2.goodFeaturesToTrack(g0, maxCorners=300, qualityLevel=0.01, minDistance=7, blockSize=7)
    if p0 is None or len(p0) < 12:
        return None
    p1, st, _ = cv2.calcOpticalFlowPyrLK(g0, g1, p0, None, winSize=(21, 21), maxLevel=3)
    pb, st2, _ = cv2.calcOpticalFlowPyrLK(g1, g0, p1, None, winSize=(21, 21), maxLevel=3)
    ok = (st[:, 0] == 1) & (st2[:, 0] == 1) & (np.linalg.norm((pb - p0)[:, 0], axis=1) < 0.5)
    if ok.sum() < 12:
        return None
    a, b = p0[ok, 0], p1[ok, 0]
    v = np.linalg.norm(b - a, axis=1)
    still = v < 0.25
    if still.mean() >= HOLD_STILL:
        # 背景が止まったコマ（30 fps の録画を 60 fps に入れた重複など）。動いた少しの点（字幕のポップ）に合わせない
        return np.eye(2, 3, dtype=np.float32), 1.0, float(still.mean()), int(len(a))
    use = ~still if (still.mean() >= 0.15 and (~still).sum() >= 12) else np.ones(len(a), bool)
    M, inl = cv2.estimateAffinePartial2D(a[use], b[use], method=cv2.RANSAC, ransacReprojThreshold=1.0,
                                         maxIters=2000, confidence=0.99)
    if M is None:
        return None
    return M.astype(np.float32), float(inl.mean()), float(still.mean()), int(use.sum())


def _ncc(a, b):
    a = a - a.mean()
    b = b - b.mean()
    d = math.sqrt(float((a * a).sum() * (b * b).sum()))
    return float((a * b).sum() / d) if d > 1e-6 else float("nan")


def _cell_ncc(a: np.ndarray, b: np.ndarray, gh: int, gw: int, flat: float) -> tuple[np.ndarray, np.ndarray]:
    """区画ごとの正規化相関と、両方に模様がある区画の印。"""
    ma, mb = _cells(a, gh, gw), _cells(b, gh, gw)
    va = _cells(a * a, gh, gw) - ma ** 2
    vb = _cells(b * b, gh, gw) - mb ** 2
    cov = _cells(a * b, gh, gw) - ma * mb
    info = (va >= flat ** 2) & (vb >= flat ** 2)
    ncc = cov / np.sqrt(np.maximum(va * vb, 1e-6))
    return ncc, info


def _cut_frac(w0: np.ndarray, g1: np.ndarray, g0: np.ndarray, gh: int = 20, gw: int = 12, R: int = 2) -> float:
    """前のコマ（合わせたもの）の近く ±R 画素を探しても形が合わない区画の割合。
    止まった区画（合わせる前のコマとそのまま同じ: 帯・字幕）と模様の無い区画は数えない。反転は |相関| で合うとみなす。"""
    a, b, u = (x.astype(np.float32) for x in (w0, g1, g0))
    H, W = b.shape
    ch, cw = H // gh, W // gw
    pad = cv2.copyMakeBorder(a, R, R, R, R, cv2.BORDER_REPLICATE)
    n = changed = 0
    for i in range(gh):
        for j in range(gw):
            y, x = i * ch, j * cw
            tb = b[y:y + ch, x:x + cw]
            if tb.std() < 4 or np.abs(u[y:y + ch, x:x + cw] - tb).mean() < 3:
                continue
            area = pad[y:y + ch + 2 * R, x:x + cw + 2 * R]
            if area.std() < 4:
                continue                       # 前が真っ黒・真っ白（暗転から戻る所）は比べられない
            res = cv2.matchTemplate(area, tb, cv2.TM_CCOEFF_NORMED)
            n += 1
            if np.abs(res).max() < 0.5:
                changed += 1
    return changed / n if n >= 6 else 0.0


def _spread_holds(f: Feat) -> None:
    """背景が止まったコマ（1〜2 コマ）とその次の動いたコマに、動きを等分する（重複コマで揺れに見えないように）。"""
    hold = f.valid & (f.motion[:, 5] >= HOLD_STILL)
    t = 1
    while t < f.n:
        if not hold[t]:
            t += 1
            continue
        a = t
        while t < f.n and hold[t]:
            t += 1
        if t < f.n and t - a <= 2 and a - 1 >= 1 and not hold[a - 1] and f.valid[t]:
            k = t - a + 1
            f.motion[a:t + 1, :4] = f.motion[t, :4] / k
            f.motion[a:t + 1, 4] = f.motion[t, 4]
        t += 1


def _pairs(f: Feat) -> None:
    H, W = f.size
    c = np.array([W / 2, H / 2], np.float32)
    bh = H // BANDS
    q = W // 4
    win = _hann((bh, q))
    for t in range(1, f.n):
        g0, g1 = f.gray[t - 1], f.gray[t]
        r = _fit_motion(g0, g1)
        if r is not None:
            M, inl, still, _ = r
            f.mats[t] = M
            A = M[:, :2]
            s = math.sqrt(float(np.linalg.det(A)))
            d = A @ c + M[:, 2] - c
            f.motion[t] = (d[0], d[1], math.log(max(s, 1e-6)), math.degrees(math.atan2(A[1, 0], A[0, 0])), inl, still)
            f.valid[t] = True
            w0 = cv2.warpAffine(g0, M, (W, H), borderMode=cv2.BORDER_REPLICATE)
        else:
            w0 = g0
        f.cut[t] = _cut_frac(_resize(w0, TINY_W * 2), _resize(g1, TINY_W * 2), _resize(g0, TINY_W * 2))
        # 横の帯: 差の大きい帯だけ、4 つに分けて別々にずれを測り、そろって同じだけずれた帯だけ数える
        w0f, g1f = w0.astype(np.float32), g1.astype(np.float32)
        sad = np.abs(w0f - g1f)[:bh * BANDS].reshape(BANDS, bh, W).mean(axis=(1, 2))
        for k in np.flatnonzero(sad > max(2 * np.median(sad), 6.0)):
            x = w0f[k * bh:(k + 1) * bh]
            y = g1f[k * bh:(k + 1) * bh]
            if x.std() < 3 or y.std() < 3:
                continue
            got = []
            for j in range(4):           # 4 つに分けて、帯の端から端まで同じだけずれたものだけ（字幕の揺れを除く）
                sl = slice(j * q, (j + 1) * q)
                if (x[:, sl].std(axis=0) >= 3).mean() < 0.6:
                    continue                     # 模様が端から端まで無い（帯の上の字幕だけ等）
                (sx, _), resp = cv2.phaseCorrelate(x[:, sl], y[:, sl], win)
                got.append(sx if resp > 0.15 else float("nan"))
            if len(got) == 4 and max(got) - min(got) <= 1.5:
                f.band[t, k] = float(np.median(got))


# ---------- 共通の部品 ----------

def _runs(mask: np.ndarray, gap: int = 0) -> list[tuple[int, int]]:
    """True の連なり [(頭, 終わり)]（終わりを含む）。gap コマ以下の切れ目はつなぐ。"""
    out = []
    idx = np.flatnonzero(mask)
    if not len(idx):
        return out
    s = p = int(idx[0])
    for i in idx[1:]:
        i = int(i)
        if i - p > gap + 1:
            out.append((s, p))
            s = i
        p = i
    out.append((s, p))
    return out


def _sec(f: Feat, sec: float) -> int:
    return max(1, int(round(sec * f.fps)))


def _strength(x: float, lo: float, hi: float) -> str:
    return "弱" if x < lo else ("中" if x < hi else "強")


def static_layer(f: Feat, f0: int, f1: int) -> dict:
    """演出の前後で止まっている画素（帯・字幕など）が、演出の間に変わったか。"""
    w = _sec(f, 0.25)
    a0, a1 = max(1, f0 - w), f0 - 1
    after = min(f.n - 1, f1 + w)          # 演出の尾が消えてから見る
    if a1 - a0 < 2 or after <= f1:
        return {"frac": None, "hit": None, "why": "前後が足りない"}
    sm = f.sm[a0:after + 1].astype(np.int16)
    ref = sm[a1 - a0]
    calm = (np.abs(np.diff(sm[:a1 - a0 + 1], axis=0)).max(axis=0) <= 6) & (np.abs(sm[0] - ref) <= 4)
    if calm.mean() > 0.9:
        return {"frac": None, "hit": None, "why": "背景も止まっている（止まった層と録画を分けられない）"}
    m = calm & (np.abs(ref - sm[-1]) <= 8)
    if m.mean() < 0.02:
        return {"frac": None, "hit": None, "why": "止まった層が無い"}
    hits = [float((np.abs(f.sm[t].astype(np.int16)[m] - ref[m]) > 12).mean()) for t in range(f0, f1 + 1)]
    frac = max(hits) if hits else 0.0
    return {"frac": round(frac, 3), "area": round(float(m.mean()), 3), "hit": frac >= STATIC_HIT, "why": ""}


def _origin(f: Feat, f0: int, f1: int, likely_edit: bool, likely_why: str, content_why: str = "",
            hit_min: float = STATIC_HIT) -> tuple[str, str, dict]:
    st = static_layer(f, f0, f1)
    if st["frac"] is not None:
        st["hit"] = st["frac"] >= hit_min
    if content_why:
        return "録画の中", content_why, st
    if st["hit"]:
        return "編集", f"止まった層（帯・字幕など）の {st['frac']:.0%} も一緒に変わる", st
    if st["hit"] is False:
        why = "止まった層は変わらない（背景だけにかけた編集か、録画の中か）"
    else:
        why = f"止まった層で確かめられない（{st['why']}）"
    if likely_edit:
        why += f"。{likely_why}"
    return "不明", why, st


def _ev(f: Feat, kind: str, sub: str, f0: int, f1: int, peak: int, strength: str, metric: dict, origin, why, st) -> dict:
    return {"kind": kind, "sub": sub, "f0": int(f0), "f1": int(f1), "peak": int(peak), "t0": round(f.t(f0), 3),
            "t1": round(f.t(f1), 3), "tpeak": round(f.t(peak), 3), "strength": strength,
            "metric": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in metric.items()},
            "origin": origin, "why": why, "static": st}


def _cumulative(f: Feat, a: int, b: int) -> np.ndarray:
    """コマ a → コマ b の相似変換（2×3）を、間のコマの変換を重ねて作る。"""
    M = np.eye(3, dtype=np.float64)
    for t in range(a + 1, b + 1):
        M = np.vstack([f.mats[t], [0, 0, 1]]).astype(np.float64) @ M
    return M[:2].astype(np.float32)


# ---------- 1. フラッシュ ----------

def detect_flash(f: Feat) -> list[dict]:
    out = []
    pre = _sec(f, 0.3)
    onset = _sec(f, FLASH_ONSET_SEC)
    mx = _sec(f, FLASH_MAX_SEC)
    L = f.luma
    t = pre + 2
    while t < f.n:
        base = float(np.median(L[t - pre:t - 1]))
        rise = L[t] - base
        if rise < FLASH_RISE:
            t += 1
            continue
        # 山まで
        p = t
        while p + 1 < f.n and L[p + 1] >= L[p] and p - t < mx:
            p += 1
        peak = L[p] - base
        # 6 割に届くまでの速さ（頭は base + 1 割を超えた所）
        h = t
        while h - 1 > t - pre and L[h - 1] - base > 0.1 * peak:
            h -= 1
        reach = next((k for k in range(h, p + 1) if L[k] - base >= 0.6 * peak), p)
        e = p
        while e + 1 < f.n and L[e] - base > 0.3 * peak and e - p <= mx:
            e += 1
        if reach - h > onset or e - p > mx or L[e] - base > 0.3 * peak:
            t = e + 1
            continue
        # 白へ寄るだけなら形は保たれる（相関が負なら反転、低ければ切り替え）
        a_, b_ = f.sm[max(0, h - 1)].astype(np.float32), f.sm[p].astype(np.float32)
        keep = _ncc(a_, b_) if b_.std() >= 3 else 1.0
        if keep < 0.3:
            t = e + 1
            continue
        ref = f.cell_y[max(0, h - 1)]
        cur = f.cell_y[p]
        room = 255.0 - ref
        ok = room > 30
        alpha = (cur - ref)[ok] / room[ok]
        med = float(np.median(alpha)) if ok.any() else 0.0
        spread = float(np.median(np.abs(alpha - med)) / max(med, 1e-3)) if ok.any() else 9.0
        uniform = med > 0.03 and spread <= FLASH_UNIFORM
        o, why, st = _origin(f, h, e, uniform, "一様に白へ寄る（編集らしい）" if uniform else "", hit_min=STATIC_HIT_TONE)
        if not uniform and o != "編集":
            why += "。明るくなったのは一部（大きな重ね物か録画の中の光）"
        out.append(_ev(f, "フラッシュ", "白" if med > 0 else "-", h, e, p, _strength(peak, 30, 70),
                       {"rise": float(peak), "alpha": med, "spread": spread, "onset_f": int(reach - h)}, o, why, st))
        t = e + 1
    return out


# ---------- 2. 揺れ・3. 寄り ----------

def _hp(x: np.ndarray, w: int) -> np.ndarray:
    k = np.ones(w) / w
    pad = np.pad(x, (w // 2, w - 1 - w // 2), mode="edge")
    return x - np.convolve(pad, k, mode="valid")


def detect_shake(f: Feat) -> list[dict]:
    m = f.motion
    dx = np.where(f.valid, m[:, 0], 0.0)
    dy = np.where(f.valid, m[:, 1], 0.0)
    cut = f.cut >= CUT_FRAC
    dx[cut] = dy[cut] = 0.0
    x, y = np.cumsum(dx), np.cumsum(dy)
    w = _sec(f, SHAKE_HP_SEC) | 1
    hx, hy = _hp(x, w), _hp(y, w)
    e = np.sqrt(hx ** 2 + hy ** 2)
    r = _sec(f, 0.15)
    rms = np.sqrt(np.convolve(e ** 2, np.ones(r) / r, mode="same"))
    out = []
    for a, b in _runs(rms >= SHAKE_AMP, gap=_sec(f, 0.1)):
        if b - a < _sec(f, 0.1):
            continue
        seg = slice(a, b + 1)
        rev = int(np.sum(np.diff(np.sign(dx[seg][np.abs(dx[seg]) > 0.3])) != 0) +
                  np.sum(np.diff(np.sign(dy[seg][np.abs(dy[seg]) > 0.3])) != 0))
        if rev < SHAKE_MIN_REV:
            continue
        rigid = float(np.median(m[seg, 4][f.valid[seg]])) if f.valid[seg].any() else 0.0
        amp = float(rms[seg].max())
        long_ = (b - a) / f.fps >= 3.0
        content = "" if rigid >= RIGID_MIN else f"1 つの相似変換に合う点が {rigid:.2f}（録画の中の物やカメラの動き）"
        o, why, st = _origin(f, a, b, rigid >= RIGID_MIN and not long_,
                             "画面がひとかたまりで短く往復する（編集らしい）", content)
        if long_ and o == "不明":
            why += f"。{(b - a) / f.fps:.1f} 秒続く（録画の中のカメラの揺れの見込み）"
        out.append(_ev(f, "揺れ", "画面全体" if rigid >= RIGID_MIN else "一部", a, b, a + int(np.argmax(rms[seg])),
                       _strength(amp, 2.0, 5.0), {"amp_px": amp, "amp_px_1080": amp * 1080 / AN_W, "reversals": rev,
                                                  "rigid": rigid}, o, why, st))
    return out


def detect_zoom(f: Feat) -> list[dict]:
    m = f.motion
    good = f.valid & (m[:, 4] >= RIGID_MIN) & (f.cut < CUT_FRAC)
    ls = np.where(good, m[:, 2], 0.0)
    z = np.cumsum(ls)
    pre = _sec(f, 0.4)
    rise = _sec(f, ZOOM_RISE_SEC)
    back = _sec(f, ZOOM_BACK_SEC)
    step = _sec(f, 0.07)
    hold = _sec(f, 0.3)
    out = []
    t = pre
    while t < f.n - 1:
        base = float(np.median(z[t - pre:t - step + 1])) if t - step + 1 > t - pre else z[t - 1]
        d = z[t] - base
        if abs(d) < ZOOM_PULSE:
            t += 1
            continue
        sgn = 1.0 if d > 0 else -1.0
        p = t
        while p + 1 < f.n and sgn * (z[p + 1] - z[p]) > 0 and p - t < rise:
            p += 1
        amp = sgn * (z[p] - base)
        h = t
        while h - 1 > t - pre and sgn * (z[h - 1] - base) > 0.1 * amp:
            h -= 1
        if p - h > rise:
            t = p + 1
            continue
        e = p
        while e + 1 < f.n and sgn * (z[e] - base) > 0.3 * amp and e - p <= back:
            e += 1
        returned = sgn * (z[e] - base) <= 0.3 * amp
        jump = sgn * (z[min(p, h + step)] - z[max(0, h - 1)])
        if returned:
            sub = "パルス（寄って戻る）" if sgn > 0 else "パルス（引いて戻る）"
        elif jump >= ZOOM_PUNCH and p - h <= 2 * step and p + hold < f.n and \
                sgn * (z[min(f.n - 1, p + hold)] - base) >= 0.7 * amp:
            sub = "打ち込み（寄ったまま）" if sgn > 0 else "打ち込み（引いたまま）"
            e = min(f.n - 1, p + hold)
        else:
            t = p + 1
            continue
        if amp < (ZOOM_PULSE if returned else ZOOM_PUNCH):
            t = e + 1
            continue
        rigid = float(np.median(m[h:e + 1, 4]))
        if rigid < RIGID_ZOOM:
            t = e + 1
            continue
        o, why, st = _origin(f, h, e, True, "画面がひとかたまりで急に拡大する（編集らしい）")
        out.append(_ev(f, "寄り", sub, h, e, p, _strength(amp, math.log(1.06), math.log(1.15)),
                       {"zoom": float(math.exp(sgn * amp)), "rise_f": int(p - h), "rigid": rigid}, o, why, st))
        t = e + 1
    return out


# ---------- 4. ぼかし ----------

def _blur_sigma(f: Feat, a: int, b: int) -> tuple[float, float, float]:
    """前のコマを合わせてガウスでぼかし、今のコマに一番似る σ（AN_W の画素）と、その相関・ぼかさない相関。"""
    H, W = f.size
    M = _cumulative(f, a, b)
    ref = cv2.warpAffine(f.gray[a], M, (W, H), borderMode=cv2.BORDER_REPLICATE).astype(np.float32)
    cur = f.gray[b].astype(np.float32)
    sl = (slice(H // 10, H - H // 10), slice(W // 10, W - W // 10))
    c0 = _ncc(ref[sl], cur[sl])
    best = (0.0, c0)
    for s in (0.5, 0.8, 1.2, 1.7, 2.4, 3.4, 4.8, 6.8):
        c = _ncc(cv2.GaussianBlur(ref, (0, 0), s)[sl], cur[sl])
        if c > best[1]:
            best = (s, c)
    return best[0], best[1], c0


def detect_blur(f: Feat, busy: np.ndarray | None = None) -> list[dict]:
    S = np.log(f.sharp + 1e-3)                   # (N, 16, 9)
    busy = np.zeros(f.n, bool) if busy is None else busy
    pre = _sec(f, 0.4)
    gap = _sec(f, 0.05)
    out = []
    t = pre + gap
    speed = np.hypot(f.motion[:, 0], f.motion[:, 1])
    while t < f.n:
        base = np.median(S[t - pre - gap:t - gap], axis=0)
        info = np.median(f.cell_var[t - pre - gap:t - gap], axis=0) >= 25.0
        if info.sum() < 8:
            t += 1
            continue
        ratio = float(np.exp(np.median((S[t] - base)[info])))
        if ratio >= BLUR_RATIO:
            t += 1
            continue
        if f.cut[max(0, t - 2):t + 3].max() >= CUT_FRAC or busy[t]:
            t += 1
            continue
        h = t
        while h - 1 > t - pre and float(np.exp(np.median((S[h - 1] - base)[info]))) < 0.85:
            h -= 1
        e = t
        lo, p = ratio, t
        while e + 1 < f.n and e - h < _sec(f, 10.0):
            r = float(np.exp(np.median((S[e + 1] - base)[info])))
            if r >= 0.8:
                break
            e += 1
            if r < lo:
                lo, p = r, e
        sig, cb, c0 = _blur_sigma(f, max(0, h - 1), p)
        if cb < BLUR_FIT or sig == 0:
            t = e + 1
            continue                       # 前のコマをぼかしても合わない（中身が変わった）か、ぼかす前の方が合う（暗転などで濃さが落ちただけ）
        uniform = sig > 0 and cb - c0 > 0.01 and cb > 0.85
        fast = float(np.median(speed[h:e + 1])) >= BLUR_FAST
        content = f"速い動きの間（{float(np.median(speed[h:e + 1])):.1f} px/コマ）のぼけ" if fast and not uniform else ""
        o, why, st = _origin(f, h, e, uniform, f"1 つのガウスで説明できる（σ {sig * 1080 / AN_W:.0f} px 相当、編集らしい）",
                             content)
        out.append(_ev(f, "ぼかし", f"σ{sig * 1080 / AN_W:.0f}px" if uniform else "-", h, e, p, _strength(1 - lo, 0.6, 0.85),
                       {"sharp_ratio": lo, "sigma_1080": sig * 1080 / AN_W, "fit_corr": cb, "plain_corr": c0},
                       o, why, st))
        t = e + 1
    return out


# ---------- 5. 色の変化 ----------

def _hue(ab):
    return math.degrees(math.atan2(ab[1], ab[0]))


def _color_delta(pre: np.ndarray, post: np.ndarray) -> dict:
    """pre・post は (L, a, b, 彩度) の中央値。"""
    dl = float(post[0] - pre[0])
    sat = float((post[3] + 0.5) / (pre[3] + 0.5))
    dh = 0.0
    if pre[3] > 6 and post[3] > 6 and math.hypot(pre[1], pre[2]) > 3 and math.hypot(post[1], post[2]) > 3:
        dh = abs((_hue(post[1:3]) - _hue(pre[1:3]) + 180) % 360 - 180)
    return {"dL": dl, "sat": sat, "dhue": dh}


def _color_hit(d: dict) -> list[str]:
    subs = []
    if d["sat"] <= COLOR_GRAY:
        subs.append("白黒")
    elif d["sat"] <= COLOR_SAT_LO:
        subs.append("彩度が下がる")
    elif d["sat"] >= COLOR_SAT_HI:
        subs.append("彩度が上がる")
    if d["dhue"] >= COLOR_HUE:
        subs.append("色相")
    if abs(d["dL"]) >= COLOR_DL:
        subs.append("明るく" if d["dL"] > 0 else "暗く")
    return subs


def _inverted(f: Feat, a: int, b: int) -> float:
    H, W = f.size
    M = _cumulative(f, a, b)
    ref = cv2.warpAffine(f.gray[a], M, (W, H), borderMode=cv2.BORDER_REPLICATE)
    return _ncc(_resize(ref, TINY_W).astype(np.float32), _resize(f.gray[b], TINY_W).astype(np.float32))


def detect_color(f: Feat, flashes: list[dict] = ()) -> list[dict]:
    w = _sec(f, COLOR_WIN_SEC)
    fast = _sec(f, COLOR_FAST_SEC)
    X = f.lab
    out = []
    busy = np.zeros(f.n, bool)                     # フラッシュ・グリッチ・切り替えの間（その明るさ・色の跳ねは数えない）
    for fl in flashes:
        busy[max(0, fl["f0"] - 2):fl["f1"] + 3] = True

    def far(k, pre):
        dk = _color_delta(pre, X[k])
        return abs(dk["dL"]) >= COLOR_DL / 3 or dk["sat"] <= 1 - (1 - COLOR_SAT_LO) / 3 or \
            dk["sat"] >= 1 + (COLOR_SAT_HI - 1) / 3 or dk["dhue"] >= COLOR_HUE / 3

    t = w + fast
    while t < f.n - w:
        if f.cut[t - fast - w:t + w].max() >= CUT_FRAC or busy[t - fast - w:t + w].any():
            t += 1
            continue
        pre = np.median(X[t - fast - w:t - fast], axis=0)
        post = np.median(X[t:t + w], axis=0)
        d = _color_delta(pre, post)
        inv = _inverted(f, t - fast - 1, t + w // 2)
        subs = _color_hit(d)
        if inv <= -0.3:
            subs = ["反転"]
        if not subs:
            t += 1
            continue
        # 頭: 前の止まりから離れ始めた所。届いた所: 後の窓の値の 8 割に届いた所
        h = next((k for k in range(t - fast, t + w) if far(k, pre)), t)
        reach = h
        for k in range(h, t + w):
            dk = _color_delta(pre, X[k])
            if (abs(dk["dL"]) >= 0.8 * abs(d["dL"]) and abs(math.log(dk["sat"])) >= 0.8 * abs(math.log(d["sat"])) and
                    dk["dhue"] >= 0.8 * d["dhue"]) or inv <= -0.3:
                reach = k
                break
        # 終わり: 前の色に戻る所（戻らなければ次の切り替えか 5 秒まで）
        e = max(reach, t)
        lim = min(f.n - 1, e + _sec(f, 5.0))
        while e + 1 <= lim and f.cut[e + 1] < CUT_FRAC:
            if inv <= -0.3:
                if _inverted(f, h - 1, e + 1) > -0.1:
                    break
            elif not far(e + 1, pre):
                break
            e += 1
        returned = e < lim
        onset = reach - h
        if onset > _sec(f, COLOR_ONSET_SEC):
            t = e + fast + w + 1
            continue
        abrupt = onset <= _sec(f, 0.06)
        o, why, st = _origin(f, h, e if returned else min(e, h + _sec(f, 1.0)), abrupt,
                             f"{onset} コマで変わる（急な変化。編集らしい）", hit_min=STATIC_HIT_TONE)
        if not abrupt and o == "不明":
            why += f"。{onset} コマかけて変わる（録画の中の光の変化もありうる）"
        mag = max(abs(d["dL"]) / 20, abs(math.log(d["sat"])) / 1.2, d["dhue"] / 90, 1.0 if "反転" in subs else 0)
        out.append(_ev(f, "色の変化", "・".join(subs) + ("" if returned else "（戻らない）"), h, e, reach,
                       _strength(mag, 0.5, 1.0),
                       {"dL": d["dL"], "sat_ratio": d["sat"], "dhue": d["dhue"], "inv_corr": inv, "onset_f": int(onset)},
                       o, why, st))
        t = e + fast + w + 1          # 戻りを新しい変化と数えない
    return out


# ---------- 6. グリッチ ----------

def detect_glitch(f: Feat, busy: np.ndarray | None = None) -> list[dict]:
    sx, sy, spread = f.rgb_shift[:, 0], f.rgb_shift[:, 1], f.rgb_shift[:, 2]
    mag = np.where(np.nan_to_num(spread, nan=99.0) <= 1.0, np.hypot(sx, sy), 0.0)
    med = float(np.median(mag))
    rgb_hit = mag >= max(GLITCH_RGB, med + GLITCH_RGB)
    # 帯のずれ: ずれて戻る（次の 5 コマのどれかで逆に動く）帯だけ
    band_hit = np.zeros(f.n, bool)
    bmax = np.zeros(f.n)
    for t in range(1, f.n - 1):
        k = int(np.argmax(np.abs(f.band[t])))
        v = f.band[t, k]
        if abs(v) < GLITCH_BAND or f.cut[t] >= CUT_FRAC or (busy is not None and busy[t]):
            continue
        back = f.band[t + 1:min(f.n, t + 6), k]
        if (np.sign(back) == -np.sign(v)).any() and (np.abs(back) >= 0.5 * abs(v)).any():
            band_hit[t] = True
            bmax[t] = abs(v)
    out = []
    for a, b in _runs(rgb_hit | band_hit, gap=_sec(f, 0.05)):
        seg = slice(a, b + 1)
        subs = []
        if rgb_hit[seg].any():
            subs.append("RGB の色ずれ")
        if band_hit[seg].any():
            subs.append("横の帯のずれ")
        rgbv = float(mag[seg].max())
        bandv = float(bmax[seg].max())
        o, why, st = _origin(f, a, b, True, "色ずれ・帯のずれはゲームの録画ではまず起きない（編集らしい）")
        out.append(_ev(f, "グリッチ", "・".join(subs), a, b, a + int(np.argmax(mag[seg] + bmax[seg])),
                       _strength(max(rgbv / 4, bandv / 6), 1.0, 2.5),
                       {"rgb_px_540": rgbv, "band_px": bandv, "rgb_base": med}, o, why, st))
    return out


# ---------- 7. 切り替え ----------

def _tex(img: np.ndarray, flat: float = 4.0) -> np.ndarray:
    """局所の散らばりが flat 以上の画素（模様のある所）。"""
    x = img.astype(np.float32)
    m = cv2.blur(x, (5, 5))
    v = cv2.blur(x * x, (5, 5)) - m * m
    return v >= flat ** 2


def _scene_frac(A: np.ndarray, B: np.ndarray) -> float:
    """2 枚で形が合わない区画の割合（大きな重ね物の出入りと場面の切り替えを分ける）。"""
    gh, gw = max(2, A.shape[0] // 12), max(2, A.shape[1] // 12)
    ncc, info = _cell_ncc(A, B, gh, gw, 2.0)
    return float((ncc[info] < 0.3).mean()) if info.any() else 0.0


def _filled_mats(f: Feat) -> np.ndarray:
    """測れなかったコマ・切り替わりのコマの変換を、前後の測れたコマの平行移動の平均で埋める。"""
    mats = f.mats.copy()
    ok = f.valid & (f.cut < CUT_FRAC)
    idx = np.flatnonzero(ok)
    if not len(idx):
        return mats
    for t in np.flatnonzero(~ok):
        if t == 0:
            continue
        j = np.searchsorted(idx, t)
        near = [idx[k] for k in (j - 1, j) if 0 <= k < len(idx)]
        m = np.eye(2, 3, dtype=np.float32)
        m[:, 2] = np.mean([f.mats[k][:, 2] for k in near], axis=0)
        mats[t] = m
    return mats


def _warp_sm(f: Feat, mats: np.ndarray, a: int, b: int) -> np.ndarray:
    """コマ a の SM_W の絵を、コマ b の位置に合わせる（a > b なら逆向き）。"""
    M = np.eye(3)
    for t in range(min(a, b) + 1, max(a, b) + 1):
        M = np.vstack([mats[t], [0, 0, 1]]) @ M
    if a > b:
        M = np.linalg.inv(M)
    s = SM_W / AN_W
    S = np.diag([s, s, 1.0])
    Mt = (S @ M @ np.linalg.inv(S))[:2].astype(np.float32)
    h, w = f.sm[a].shape
    return cv2.warpAffine(f.sm[a], Mt, (w, h), borderMode=cv2.BORDER_REPLICATE).astype(np.float32)


def _velocity(f: Feat, a: int, b: int) -> np.ndarray:
    """コマ a〜b の平行移動の中央値（AN_W の画素/コマ）。"""
    a, b = max(1, a), min(f.n - 1, b)
    ok = f.valid[a:b + 1] & (f.cut[a:b + 1] < CUT_FRAC)
    if not ok.any():
        return np.zeros(2, np.float32)
    return np.median(f.mats[a:b + 1][ok][:, :, 2], axis=0)


def _shift_sm(f: Feat, a: int, b: int, v: np.ndarray) -> np.ndarray:
    """コマ a の SM_W の絵を、1 コマ v ずつの平行移動で コマ b の位置へ。"""
    d = v * (b - a) * SM_W / AN_W
    M = np.float32([[1, 0, d[0]], [0, 1, d[1]]])
    h, w = f.sm[a].shape
    return cv2.warpAffine(f.sm[a], M, (w, h), borderMode=cv2.BORDER_REPLICATE).astype(np.float32)


def _masked_ncc(a, b, m) -> float:
    if m.sum() < 100:
        return float("nan")
    return _ncc(a[m], b[m])


def _classify_transition(P: np.ndarray, M: np.ndarray, Q: np.ndarray) -> tuple[str, dict]:
    """真ん中のコマ M を、前の場面 P・後の場面 Q（どれも M の位置に合わせ、変わった所だけ切り出したもの）から説明する。"""
    h, w = M.shape
    X = np.stack([P.ravel(), Q.ravel(), np.ones(P.size)], 1)
    coef, *_ = np.linalg.lstsq(X, M.ravel(), rcond=None)
    res = M.ravel() - X @ coef
    r2 = 1 - res.var() / max(M.var(), 1e-6)
    rp = _ncc(P, M) ** 2 if M.std() > 1 else 0.0
    rq = _ncc(Q, M) ** 2 if M.std() > 1 else 0.0
    info = {"mix_r2": float(r2), "a": float(coef[0]), "b": float(coef[1]), "r2_P": float(rp), "r2_Q": float(rq)}
    # 境目: 縦・横に切って片側が P、もう片側が Q にその場で合うか
    best_w = (0.0, None)
    for axis in (0, 1):
        n = M.shape[axis]
        for k in range(max(2, n // 10), n - max(2, n // 10)):
            sl1 = (slice(0, k), slice(None)) if axis == 0 else (slice(None), slice(0, k))
            sl2 = (slice(k, None), slice(None)) if axis == 0 else (slice(None), slice(k, None))
            for A, B in ((P, Q), (Q, P)):
                c1, c2 = _ncc(A[sl1], M[sl1]), _ncc(B[sl2], M[sl2])
                if math.isnan(c1) or math.isnan(c2):
                    continue
                if min(c1, c2) > best_w[0]:
                    best_w = (min(c1, c2), "縦" if axis == 0 else "横")
    info["wipe"] = round(best_w[0], 3)
    # 滑り: P か Q を大きくずらすと M に合うか
    win = _hann(M.shape)
    shifts = []
    for A in (P, Q):
        (dx, dy), resp = cv2.phaseCorrelate(A.astype(np.float32), M.astype(np.float32), win)
        shifts.append((dx / w, dy / h, resp))
    info["slide"] = [(round(a, 3), round(b, 3), round(c, 3)) for a, b, c in shifts]
    big = [x for x in shifts if max(abs(x[0]), abs(x[1])) >= 0.08 and x[2] >= 0.1]
    lum = (float(M.mean()), float(P.mean()), float(Q.mean()))
    low = M.std() < 0.6 * min(P.std(), Q.std())
    if low and lum[0] < min(lum[1], lum[2]) - 20:
        return "フェード（黒を通る）", info
    if low and lum[0] > max(lum[1], lum[2]) + 20:
        return "フェード（白を通る）", info
    if big:
        return "スライド", info
    if best_w[0] >= 0.7 and best_w[0] ** 2 >= r2 - 0.05:
        return "ワイプ", info
    if r2 >= 0.6 and min(coef[0], coef[1]) > 0.1:
        return "フェード（重ねる）", info
    return "その他", info


def detect_transition(f: Feat, busy: np.ndarray | None = None) -> list[dict]:
    out = []
    cuts = []
    # 前後の比べるコマは、背景が止まったコマ（重複）を飛ばした隣。速いカメラの動きは何コマも続けて合わないので外れる
    moving = np.flatnonzero(~(f.valid & (f.motion[:, 5] >= HOLD_STILL)))
    for t in range(1, f.n):
        if f.cut[t] < CUT_FRAC:
            continue
        k = int(np.searchsorted(moving, t))
        prev_ = moving[k - 1] if k > 0 else None
        j = k + 1 if k < len(moving) and moving[k] == t else k
        next_ = moving[j] if j < len(moving) else None
        if (prev_ is None or f.cut[prev_] < CUT_FRAC / 2) and (next_ is None or f.cut[next_] < CUT_FRAC / 2):
            cuts.append(t)
            out.append(_ev(f, "切り替え", "カット", t, t, t, "強", {"cut_frac": float(f.cut[t])}, "編集",
                           "1 コマで形が入れ替わる（切り貼り）", {}))
    # 移り変わりのある切り替え: 0.4 秒前のコマを今の位置に合わせても、模様のある所が合わない
    K = _sec(f, 0.4)
    mats = _filled_mats(f)
    D = np.zeros(f.n)
    for t in range(K, f.n - K):
        A = _warp_sm(f, mats, t - K, t + K)
        B = f.sm[t + K].astype(np.float32)
        # 合わせる前から同じ所（止まった帯・字幕）は外す
        m = _tex(A) & _tex(B) & (np.abs(B - f.sm[t - K]) >= 4)
        c = _masked_ncc(cv2.GaussianBlur(A, (0, 0), 1.5), cv2.GaussianBlur(B, (0, 0), 1.5), m)
        D[t] = 1 - (abs(c) if not math.isnan(c) else 1.0)       # 反転は形が保たれる
    loc = _sec(f, 2.0)
    # 近くの「ふつう」の落ち込み（切り替えが続いても引きずられないよう下の 4 分の 1）
    base = np.array([np.percentile(D[max(K, t - loc):max(K + 1, min(f.n - K, t + loc))], 25) for t in range(f.n)])
    hit = (D - base) >= TRANS_DROP
    for a, b in _runs(hit, gap=_sec(f, 0.1)):
        p = (a + b) // 2                 # D は移り変わりを挟む間ずっと高いので、山ではなく真ん中
        if any(abs(p - c) <= K for c in cuts) or p - K < 0 or p + K >= f.n:
            continue
        if busy is not None and (busy[p - K] or busy[p + K]):
            continue                     # 見比べるコマがフラッシュの中
        bl = lambda x: cv2.GaussianBlur(x, (0, 0), 1.5)  # noqa: E731
        # 移り変わりの間の動きは測れないので、前の場面は前の動き、後の場面は後の動きを延ばして合わせる
        P = bl(_shift_sm(f, p - K, p, _velocity(f, p - 2 * K, p - K)))
        Q = bl(_shift_sm(f, p + K, p, _velocity(f, p + K, p + 2 * K)))
        Mx = bl(f.sm[p].astype(np.float32))
        r0, r1, rm = (f.sm[x].astype(np.int16) for x in (p - K, p + K, p))
        still = (np.abs(r0 - r1) <= 6) & (np.abs(r0 - rm) <= 6)      # 止まった帯・字幕（ずらすと差が出るので外す）
        chg = cv2.dilate(((np.abs(P - Q) > 12) & ~still).astype(np.uint8), np.ones((5, 5), np.uint8))
        if chg.mean() < 0.05:
            continue
        ys, xs = np.nonzero(chg)
        y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
        Pc, Mc, Qc = P[y0:y1, x0:x1], Mx[y0:y1, x0:x1], Q[y0:y1, x0:x1]
        if _scene_frac(Pc, Qc) < CUT_FRAC or _ncc(Pc, Qc) <= -0.3:
            continue                       # 大きな重ね物の出入り（場面は同じ）か、反転（形は同じ）
        sub, info = _classify_transition(Pc, Mc, Qc)
        if sub == "その他":
            continue                       # 前後の場面の重ね・境目・滑りのどれでも説明できない（録画の中の速い動きの見込み）
        # 区間: 1 つ前のコマを合わせても合わない（移り変わっている）コマ。前後の落ち着いた所の 2 倍を超える所
        def resid(t):
            A = bl(_warp_sm(f, mats, t - 1, t))[y0:y1, x0:x1]
            B = bl(f.sm[t].astype(np.float32))[y0:y1, x0:x1]
            c = _ncc(A, B)
            return 1 - (abs(c) if not math.isnan(c) else 0.0)
        lo_, hi_ = max(1, p - 2 * K), min(f.n - 1, p + 2 * K)
        r = {t: resid(t) for t in range(lo_, hi_ + 1)}
        calm = [r[t] for t in r if abs(t - p) > K]
        thr = 2 * float(np.median(calm)) + 0.02 if calm else 0.05
        # 真ん中の近くに移り変わっているコマが無ければ、録画の中のカメラの動き（毎コマはつながっている）
        core = [t for t in range(p - K // 2, p + K // 2 + 1) if r.get(t, 0) > thr]
        if not core:
            continue
        f0, f1 = core[0], core[-1]
        while f0 - 1 >= lo_ and r[f0 - 1] > thr:
            f0 -= 1
        while f1 + 1 <= hi_ and r[f1 + 1] > thr:
            f1 += 1
        out.append(_ev(f, "切り替え", sub, f0, f1, p, "中", {"drop": float(D[p] - base[p]), **info},
                       "編集", "前後の場面が入れ替わる（移り変わりのある切り替え）", {}))
    return sorted(out, key=lambda e: e["f0"])


# ---------- 8. 重ね物の動き（文字のはね・揺れ） ----------

def detect_overlay(f: Feat) -> list[dict]:
    sm = f.sm.astype(np.int16)
    N, H, W = sm.shape
    cs = 9
    gh, gw = H // cs, W // cs
    d = np.abs(np.diff(sm, axis=0)) > 8                       # (N-1, H, W)
    moving = np.zeros((N, gh, gw), bool)
    moving[1:] = _cells(d.astype(np.float32), gh, gw) > 0.1
    tex = _cells(sm.astype(np.float32) ** 2, gh, gw) - _cells(sm.astype(np.float32), gh, gw) ** 2 >= 64
    g0, g1 = max(2, _sec(f, OVL_GAP_SEC[0])), _sec(f, OVL_GAP_SEC[1])
    hold = _sec(f, OVL_HOLD_SEC)
    evs = []
    for i in range(gh):
        for j in range(gw):
            mv = moving[:, i, j]
            for a, b in _runs(mv, gap=_sec(f, 0.08)):
                if not (g0 <= b - a + 1 <= g1) or a - hold < 0 or b + hold >= N:
                    continue
                if mv[a - hold:a].any() or mv[b + 1:b + 1 + hold].any():
                    continue
                if not (tex[a - 1, i, j] and tex[b + 1, i, j]):
                    continue
                # 動く前と後で同じ見た目（字幕の入れ替わりは別の見た目）。AN_W の細かさで比べる
                pa = f.gray[a - 1, 2 * i * cs:2 * (i + 1) * cs, 2 * j * cs:2 * (j + 1) * cs].astype(np.float32)
                pb = f.gray[b + 1, 2 * i * cs:2 * (i + 1) * cs, 2 * j * cs:2 * (j + 1) * cs].astype(np.float32)
                c_ = _ncc(pa, pb)
                if np.abs(pa - pb).mean() > 6 or math.isnan(c_) or c_ < 0.9:
                    continue
                evs.append((a, b, i, j))
    # 時刻が近く、隣り合う区画をまとめる
    parent = list(range(len(evs)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    tol = _sec(f, 0.05)
    for x in range(len(evs)):
        for y in range(x + 1, len(evs)):
            a1, b1, i1, j1 = evs[x]
            a2, b2, i2, j2 = evs[y]
            if abs(a1 - a2) <= tol and abs(b1 - b2) <= tol and abs(i1 - i2) <= 1 and abs(j1 - j2) <= 1:
                parent[find(x)] = find(y)
    groups: dict[int, list] = {}
    for x in range(len(evs)):
        groups.setdefault(find(x), []).append(evs[x])
    # 同じ重ね物が区画の継ぎ目で割れたもの（時刻が重なり、箱が 2 区画以内）を 1 つに
    gl = list(groups.values())
    merged = True
    while merged:
        merged = False
        for x in range(len(gl)):
            for y in range(x + 1, len(gl)):
                A, B = gl[x], gl[y]
                a0, a1 = min(e[0] for e in A), max(e[1] for e in A)
                b0, b1 = min(e[0] for e in B), max(e[1] for e in B)
                ov = min(a1, b1) - max(a0, b0) + 1
                if ov < 0.5 * min(a1 - a0 + 1, b1 - b0 + 1):
                    continue
                di = max(min(e[2] for e in B) - max(e[2] for e in A), min(e[2] for e in A) - max(e[2] for e in B))
                dj = max(min(e[3] for e in B) - max(e[3] for e in A), min(e[3] for e in A) - max(e[3] for e in B))
                if di <= 2 and dj <= 2:
                    gl[x] = A + B
                    del gl[y]
                    merged = True
                    break
            if merged:
                break
    out = []
    for g in gl:
        if len(g) < 2 or len(g) > 0.5 * gh * gw:
            continue
        a = min(e[0] for e in g)
        b = max(e[1] for e in g)
        i0, i1 = min(e[2] for e in g), max(e[2] for e in g) + 1
        j0, j1 = min(e[3] for e in g), max(e[3] for e in g) + 1
        box = (j0 * cs * 2, i0 * cs * 2, (j1 - j0) * cs * 2, (i1 - i0) * cs * 2)   # AN_W の画素
        x, y, bw, bh = box
        tpl = f.gray[a - 1, y:y + bh, x:x + bw]
        R = max(8, bh // 2)
        track = []
        for t in range(a, b + 1):
            ys, xs = max(0, y - R), max(0, x - R)
            area = f.gray[t, ys:min(f.size[0], y + bh + R), xs:min(f.size[1], x + bw + R)]
            if area.shape[0] < bh or area.shape[1] < bw:
                continue
            res = cv2.matchTemplate(area, tpl, cv2.TM_CCOEFF_NORMED)
            _, mx, _, loc = cv2.minMaxLoc(res)
            track.append((loc[0] + xs - x, loc[1] + ys - y, mx))
        if not track:
            continue
        tr = np.array(track, np.float32)
        corr = float(np.median(tr[:, 2]))
        dxs, dys = tr[:, 0], tr[:, 1]
        ext_x, ext_y = float(np.abs(dxs).max()), float(np.abs(dys).max())
        rev = int(np.sum(np.diff(np.sign(dxs[np.abs(dxs) >= 1])) != 0) + np.sum(np.diff(np.sign(dys[np.abs(dys) >= 1])) != 0))
        if max(ext_x, ext_y) < 2 and corr >= 0.8:
            continue                       # 動いていない（録画の明るさのちらつき・圧縮の揺れ）
        if corr < 0.8:
            sub = "形が変わる（回転・拡大・変形）"
        elif rev >= 2:
            sub = "揺れ"
        else:
            sub = "はね（縦）" if ext_y >= ext_x else "はね（横）"
        rigid = corr >= 0.8
        o = "編集" if rigid else "不明"
        why = ("止まっていた重ね物が、同じ見た目のまま動いて元の場所に戻る" if rigid else
               "止まっていた所が短く変わって元に戻る（形が保たれない: 編集の変形か、録画の中の動き）")
        out.append(_ev(f, "重ね物の動き", sub, a, b, a + int(np.argmax(np.hypot(dxs, dys))) if len(dxs) else a,
                       _strength(max(ext_x, ext_y) * 1080 / AN_W, 12, 40),
                       {"box_1080": [round(v * 1080 / AN_W) for v in box], "move_px_1080": max(ext_x, ext_y) * 1080 / AN_W,
                        "reversals": rev, "track_corr": corr, "cells": len(g)}, o, why, {}))
    return sorted(out, key=lambda e: e["f0"])


# ---------- まとめ ----------

def _overlap(a: dict, b: dict) -> float:
    """a の区間のうち b と重なる割合。"""
    lo, hi = max(a["f0"], b["f0"]), min(a["f1"], b["f1"])
    return max(0, hi - lo + 1) / (a["f1"] - a["f0"] + 1)


def _busy(f: Feat, evs: list[dict], pad: int = 2) -> np.ndarray:
    m = np.zeros(f.n, bool)
    for e in evs:
        m[max(0, e["f0"] - pad):e["f1"] + pad + 1] = True
    return m


def detect_all(f: Feat) -> list[dict]:
    fl = detect_flash(f)
    tr = detect_transition(f, _busy(f, fl))
    glob = fl + tr + detect_shake(f) + detect_zoom(f) + detect_glitch(f, _busy(f, tr))
    # 寄りに伴うぼけ（拡大で画がなまる）は寄りの一部として数える
    blur = []
    for b in detect_blur(f, _busy(f, fl + tr)):
        z = next((g for g in glob if g["kind"] == "寄り" and (_overlap(b, g) >= 0.5 or g["f0"] - 3 <= b["f0"] <= g["f1"])),
                 None)
        if z:
            z["metric"]["with_blur"] = b["metric"]["sharp_ratio"]
        else:
            blur.append(b)
    gl = [g for g in glob if g["kind"] == "グリッチ"]           # 色ずれは鮮やかさも上げる
    color = detect_color(f, fl + gl + [dict(e, f0=e["f0"] - _sec(f, 0.4), f1=e["f1"] + _sec(f, 0.4)) for e in tr])
    # 画面全体（止まった層ごと）にかかった演出で重ね物が動いて見えるだけのものは、その演出に任せる
    whole = [g for g in glob + blur + color if (g.get("static") or {}).get("hit") or g["kind"] == "切り替え"]
    # 画面全体の動き・明るさの演出と同じ時の重ね物の動きは、その演出に任せる（止まった層で確かめられないときも）
    whole += [g for g in glob if g["kind"] in ("フラッシュ", "揺れ", "寄り", "グリッチ")]
    ovl = [o for o in detect_overlay(f) if not any(_overlap(o, g) >= 0.5 for g in whole)]
    evs = glob + blur + color + ovl
    return sorted(evs, key=lambda e: (e["f0"], KINDS.index(e["kind"])))


def series(f: Feat) -> dict:
    """シート・突き合わせ用に、種類ごとの主な数を毎コマ返す。"""
    pre = _sec(f, 0.3)
    base = np.array([np.median(f.luma[max(0, t - pre):max(1, t - 1)]) for t in range(f.n)])
    S = np.log(f.sharp + 1e-3)
    sharp = np.exp(np.median(S - np.median(S, axis=0), axis=(1, 2)))     # 全編の中央値に対する比
    dx = np.where(f.valid, f.motion[:, 0], 0.0)
    dy = np.where(f.valid, f.motion[:, 1], 0.0)
    w = _sec(f, SHAKE_HP_SEC) | 1
    e = np.hypot(_hp(np.cumsum(dx), w), _hp(np.cumsum(dy), w))
    z = np.cumsum(np.where(f.valid & (f.motion[:, 4] >= RIGID_MIN), f.motion[:, 2], 0.0))
    return {"flash_rise": (f.luma - base).tolist(), "shake": e.tolist(), "zoom_log": (z - z[0]).tolist(),
            "sharp_rel": sharp.tolist(), "L": f.lab[:, 0].tolist(), "chroma": f.lab[:, 3].tolist(),
            "rgb_shift": np.where(np.nan_to_num(f.rgb_shift[:, 2], nan=99.0) <= 1.0,
                                  np.hypot(f.rgb_shift[:, 0], f.rgb_shift[:, 1]), 0.0).tolist(),
            "band": np.abs(f.band).max(axis=1).tolist(), "cut": f.cut.tolist(), "rigid": f.motion[:, 4].tolist()}


def run(path: Path, max_frames: int | None = None) -> dict:
    f = extract(path, max_frames)
    evs = detect_all(f)
    return {"video": str(path), "fps": f.fps, "frames": f.n, "events": evs, "series": series(f)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="参考ショートの映像の演出（フラッシュ・揺れ・寄り・ぼかし・色・グリッチ・切り替え・重ね物の動き）を探す")
    ap.add_argument("mp4")
    ap.add_argument("-o", "--out")
    a = ap.parse_args(argv)
    utf8_console()
    doc = run(Path(a.mp4))
    text = json.dumps(doc, ensure_ascii=False, indent=1)
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
    for e in doc["events"]:
        print(f"{e['t0']:7.2f}〜{e['t1']:6.2f} {e['kind']} {e['sub']} {e['strength']} {e['origin']}  {e['why']}")
    print(f"{len(doc['events'])} 件（{doc['frames']} コマ・{doc['fps']:.0f} fps）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
