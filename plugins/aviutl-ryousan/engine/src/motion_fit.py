"""測った動き（フレームごとの値）に YMM4 の中間点とイージングを当てはめる（YMM4 版 P297 の写し）。

YMM4 の補間（`YukkuriMovieMaker.Commons.Animation.GetValue`、4.57 の本体を直接呼んで確かめた）:
- 中間点（アイテムの `KeyFrames.Frames`）はアイテムの頭からのフレームで、アイテムの全部の値が共有する。
- 値（`Values`）は「頭・中間点・終わり」で中間点の数 + 2 個。終わりの値はアイテムの長さのフレームで届く。
- イージング（`AnimationType`）は値ごとに 1 つで、中間点で区切った区間ごとに頭から掛け直す。
- 式は Penner の式（Elastic を除く 36 種で本体と 0.002 以内）。Elastic は式が違うので候補にしない。
AviUtl2 の動かし方に直すのは親の組み立ての仕事で、ここは測った動きを短い数で表すところまで。
"""
from __future__ import annotations

import math

import numpy as np

FAMILIES = ("Quad", "Cubic", "Quart", "Quint", "Sine", "Circ", "Expo", "Back", "Bounce")
MODES = ("In", "Out", "InOut", "OutIn")
LINEAR = "直線移動"
TYPES = (LINEAR,) + tuple(f"{f}_{m}" for f in FAMILIES for m in MODES)

# 当てはめで比べる値と、書き出しで許すずれ（受け入れの線の半分。残りを測りのずれに残す）
PROPS = ("x", "y", "zoom", "rot")
FIT_TOL = {"x": 1.5, "y": 1.5, "zoom": 1.5, "rot": 1.0}
# 比で許す値（拡大率は「今の大きさの 1.5%」。基準より小さく写る所で差のポイントのままだと、比では大きくずれる）
RELATIVE = ("zoom",)
REFINE_SPAN = 15


def _bounce_out(t):
    n1, d1 = 7.5625, 2.75
    t = np.asarray(t, dtype=float)
    return np.where(t < 1 / d1, n1 * t * t,
                    np.where(t < 2 / d1, n1 * (t - 1.5 / d1) ** 2 + 0.75,
                             np.where(t < 2.5 / d1, n1 * (t - 2.25 / d1) ** 2 + 0.9375,
                                      n1 * (t - 2.625 / d1) ** 2 + 0.984375)))


def _ease_in(fam: str, t):
    t = np.asarray(t, dtype=float)
    if fam == "Quad":
        return t ** 2
    if fam == "Cubic":
        return t ** 3
    if fam == "Quart":
        return t ** 4
    if fam == "Quint":
        return t ** 5
    if fam == "Sine":
        return 1 - np.cos(t * math.pi / 2)
    if fam == "Circ":
        return 1 - np.sqrt(np.clip(1 - t * t, 0, None))
    if fam == "Expo":
        return np.where(t <= 0, 0.0, 2.0 ** (10 * t - 10))
    if fam == "Back":
        return 2.70158 * t ** 3 - 1.70158 * t ** 2
    if fam == "Bounce":
        return 1 - _bounce_out(1 - t)
    raise ValueError(fam)


def ease(kind: str, t):
    """YMM4 の AnimationType の進み具合（t は 0〜1）。"""
    t = np.clip(np.asarray(t, dtype=float), 0.0, 1.0)
    if kind == LINEAR:
        return t
    fam, mode = kind.split("_")
    if mode == "In":
        return _ease_in(fam, t)
    if mode == "Out":
        return 1 - _ease_in(fam, 1 - t)
    a = _ease_in(fam, np.clip(2 * t, 0, 1)) / 2
    b = 0.5 + (1 - _ease_in(fam, np.clip(2 - 2 * t, 0, 1))) / 2
    if mode == "InOut":
        return np.where(t < 0.5, a, b)
    o1 = (1 - _ease_in(fam, np.clip(1 - 2 * t, 0, 1))) / 2
    i2 = 0.5 + _ease_in(fam, np.clip(2 * t - 1, 0, 1)) / 2
    return np.where(t < 0.5, o1, i2)


def ymm4_curve(keys: list[int], values: list[float], kind: str, frames) -> np.ndarray:
    """中間点 keys（昇順の絶対フレーム。先頭と末尾を含む）と値で、YMM4 が描く値をフレームごとに返す。

    先頭より前は先頭の値、末尾から後は末尾の値。区間 [k_i, k_{i+1}) ではイージングを頭から掛ける。
    """
    f = np.asarray(frames, dtype=float)
    k = np.asarray(keys, dtype=float)
    v = np.asarray(values, dtype=float)
    i = np.clip(np.searchsorted(k, f, side="right") - 1, 0, len(k) - 2)
    t = (f - k[i]) / (k[i + 1] - k[i])
    out = v[i] + (v[i + 1] - v[i]) * ease(kind, t)
    out[f < k[0]] = v[0]
    out[f >= k[-1]] = v[-1]
    return out


_GRID = np.linspace(0.0, 1.0, 4001)
_TABLE = None


def ease_all(t) -> np.ndarray:
    """全種類（TYPES の順）の進み具合を表引きでまとめて返す（形 (種類, len(t))）。当てはめの候補比べ用で、
    表の刻みによる差は 1e-3 未満。書き出す値の計算には ease() を使う。"""
    global _TABLE
    if _TABLE is None:
        _TABLE = np.stack([ease(k, _GRID) for k in TYPES])
    t = np.clip(np.asarray(t, dtype=float), 0.0, 1.0) * (len(_GRID) - 1)
    i0 = np.minimum(t.astype(int), len(_GRID) - 2)
    w = t - i0
    return _TABLE[:, i0] * (1 - w) + _TABLE[:, i0 + 1] * w


def curves_all(keys, values, frames) -> np.ndarray:
    """ymm4_curve を全種類まとめて（形 (種類, len(frames))）。"""
    f = np.asarray(frames, dtype=float)
    k = np.asarray(keys, dtype=float)
    v = np.asarray(values, dtype=float)
    i = np.clip(np.searchsorted(k, f, side="right") - 1, 0, len(k) - 2)
    t = (f - k[i]) / (k[i + 1] - k[i])
    out = v[i] + (v[i + 1] - v[i]) * ease_all(t)
    out[:, f < k[0]] = v[0]
    out[:, f >= k[-1]] = v[-1]
    return out


# ---------- 当てはめ ----------

def noise_sigma(s: np.ndarray, valid: np.ndarray) -> float:
    """測りの雑音の標準偏差の見積もり（2 階差分の MAD。滑らかな動きは 2 階差分にほとんど出ない）。"""
    ok = valid[2:] & valid[1:-1] & valid[:-2]
    d2 = (s[2:] - 2 * s[1:-1] + s[:-2])[ok]
    if len(d2) < 5:
        return 0.0
    return float(1.4826 * np.median(np.abs(d2 - np.median(d2))) / math.sqrt(6))


def _smooth(s: np.ndarray, valid: np.ndarray, r: int = 2) -> np.ndarray:
    """止まった判定だけに使う、測れたフレームの中での幅 2r+1 の中央値。"""
    out = s.copy()
    idx = np.flatnonzero(valid)
    for n, i in enumerate(idx):
        out[i] = float(np.median(s[idx[max(0, n - r):n + r + 1]]))
    return out


def _still_runs(series: dict, valid: np.ndarray, band: dict, min_len: int = 3) -> list[tuple[int, int]]:
    """全部の値が band の幅に収まり続ける区間（添字の [a, b]、両端を含む）。長さ min_len 以上だけ。"""
    n = len(valid)
    runs = []
    i = 0
    while i < n:
        if not valid[i]:
            i += 1
            continue
        j = i
        lo = {p: series[p][i] for p in series}
        hi = dict(lo)
        k = i + 1
        while k < n:
            if not valid[k]:
                k += 1
                continue
            ok = True
            for p in series:
                v = series[p][k]
                if max(hi[p], v) - min(lo[p], v) > band[p]:
                    ok = False
                    break
            if not ok:
                break
            for p in series:
                lo[p] = min(lo[p], series[p][k])
                hi[p] = max(hi[p], series[p][k])
            j = k
            k += 1
        if j - i + 1 >= min_len:
            runs.append((i, j))
            i = j + 1
        else:
            i += 1
    return runs


def _key_values(series, valid, keys_idx, still_of):
    """中間点の値。止まっている区間の中ならその区間の中央値、そうでなければ測った値。"""
    vals = {}
    for p, s in series.items():
        out = []
        for ki in keys_idx:
            r = still_of.get(ki)
            if r is not None:
                a, b = r
                seg = s[a:b + 1][valid[a:b + 1]]
                out.append(float(np.median(seg)))
            else:
                out.append(float(s[ki]))
        vals[p] = out
    return vals


def _best_kind(frames, s, valid, keys, vals, tol):
    """値 1 つについて、許すずれで割った誤差の最大が最も小さいイージングを選ぶ（同じなら平均の小さい方）。
    tol はフレームごとの許すずれ（valid の分）。動かない値は直線移動。"""
    if np.ptp(vals) <= 1e-9:
        return LINEAR, float((np.abs(s[valid] - vals[0]) / tol).max(initial=0.0))
    e = np.abs(curves_all(keys, vals, frames[valid]) - s[valid]) / tol
    mx, mean = e.max(axis=1), e.mean(axis=1)
    i = min(range(len(TYPES)), key=lambda k: (round(float(mx[k]), 9), float(mean[k])))
    return TYPES[i], float(mx[i])


def fit_track(frames, series: dict, valid, tol: dict | None = None, max_keys: int | None = None) -> dict:
    """フレームごとの値に、中間点（全部の値で共有）と値ごとのイージングを当てはめる。

    frames: 絶対フレーム（昇順・連続）。series: 値の名前 → 配列。valid: 測れたフレーム。
    返す: keys（絶対フレーム）、values（名前 → 中間点の値）、kinds（名前 → AnimationType）、
    err（名前 → 測った値との差の最大）、moves（動いた区間 [頭, 終わり] の絶対フレーム）。
    """
    tol = dict(FIT_TOL if tol is None else tol)
    frames = np.asarray(frames, dtype=int)
    valid = np.asarray(valid, dtype=bool)
    series = {p: np.asarray(v, dtype=float) for p, v in series.items()}
    tol = {p: tol[p] for p in series}
    idx = np.flatnonzero(valid)
    if len(idx) < 2:
        raise ValueError("測れたフレームが 2 つ未満なので当てはめられない")
    # フレームごとの許すずれ（比で許す値は今の大きさに比べる）と、止まった判定に使う値（比で許す値は対数にして、
    # 1 の差がおよそ 1% になるようにする）
    tw = {p: (tol[p] * np.maximum(np.abs(np.nan_to_num(series[p], nan=100.0)), 1.0) / 100.0 if p in RELATIVE
              else np.full(len(frames), float(tol[p]))) for p in series}
    judge = {p: (100.0 * np.log(np.maximum(np.abs(series[p]), 1e-3) / 100.0) if p in RELATIVE else series[p])
             for p in series}
    # 止まった判定の幅: 許すずれの半分か、雑音の 4σ の大きい方（雑音で止まった区間が細切れにならないように）
    band = {p: max(tol[p] * 0.5, 4.0 * noise_sigma(judge[p], valid)) for p in series}
    runs = _still_runs({p: _smooth(judge[p], valid) for p in series}, valid, band)
    keys_idx = {int(idx[0]), int(idx[-1])}
    still_of = {}
    for a, b in runs:
        keys_idx.update((a, b))
        for k in range(a, b + 1):
            still_of[k] = (a, b)
    keys_idx = sorted(keys_idx)
    max_keys = max_keys or len(idx)

    def evaluate(kidx):
        """中間点 kidx での当てはめ（値ごとにイージングを全種類から選ぶ）。返す: 中間点・値・種類・値ごとの
        （許すずれで割った）差の最大・フレームごとの差の最大・二乗誤差の和・値ごとの差の最大。"""
        keys = [int(frames[k]) for k in kidx]
        vals = _key_values(series, valid, kidx, still_of)
        kinds, worst, worst_n = {}, {}, {}
        errs = np.zeros(len(frames))
        tot = 0.0
        for p, s in series.items():
            if np.ptp(vals[p]) <= 1e-9:
                kind = LINEAR
            else:
                kind, _ = _best_kind(frames, s, valid, keys, vals[p], tw[p][valid])
            kinds[p] = kind
            c = ymm4_curve(keys, vals[p], kind, frames)
            e = np.where(valid, np.abs(c - s), 0.0)
            en = e / tw[p]
            worst[p] = float(e.max())
            worst_n[p] = float(en.max())
            errs = np.maximum(errs, en)
            tot += float(np.sum(en[valid] ** 2))
        return keys, vals, kinds, worst_n, errs, tot, worst

    moving_props = [p for p in series if np.ptp(judge[p][valid]) > band[p]]

    def local_table(kidx, j):
        """中間点 j と j+1 の間の動きのまわり（j-1 〜 j+2 の間）だけの二乗誤差。
        返す: 止まっている値の和、動く値ごとの種類ごとの和（TYPES の順の配列）。"""
        lo = kidx[max(j - 1, 0)]
        hi = kidx[min(j + 2, len(kidx) - 1)]
        sub = kidx[max(j - 1, 0):min(j + 2, len(kidx) - 1) + 1]
        keys = [int(frames[k]) for k in sub]
        vals = _key_values(series, valid, sub, still_of)
        m = valid[lo:hi + 1]
        fr = frames[lo:hi + 1][m]
        fixed, per = 0.0, {}
        for p, s in series.items():
            sp = s[lo:hi + 1][m]
            tp = tw[p][lo:hi + 1][m]
            if p not in moving_props:
                fixed += float(np.sum(((ymm4_curve(keys, vals[p], LINEAR, fr) - sp) / tp) ** 2))
                continue
            per[p] = np.sum(((curves_all(keys, vals[p], fr) - sp) / tp) ** 2, axis=1)
        return fixed, per

    def refine(kidx, js=None):
        """止まった区間の端は、緩やかに入る・抜ける動き（Expo_Out など）だと本当の頭・終わりより内側に出る。
        止まった区間の終わり → 次の止まった区間の頭、の 1 つの動きごとに、頭と終わりを
        （±REFINE_SPAN、それぞれの止まった区間の中で）同時にずらし、二乗誤差の和が最も小さい組に置く。
        片方ずつだと、頭と終わりが両方内側に出たときに戻れない（両方を直さないと誤差が下がらない）。
        イージングは全種類から選ぶ（今の位置で良い種類に絞ると、本当の種類が落ちて局所解に止まる）。
        探し方: 3 f おきの格子で、値ごと・種類ごとにいちばん良い組を種にし、上位の種のまわり ±2 f を 1 f 刻みで探す
        （正しい頭から 1 f ずれるだけで誤差が大きく増える緩急もあり、格子だけでは谷を飛び越える）。"""
        kidx = list(kidx)
        for j in (range(1, len(kidx) - 2) if js is None else js):
            if not 1 <= j <= len(kidx) - 3:
                continue
            k0, k1 = kidx[j], kidx[j + 1]
            r0, r1 = still_of.get(k0), still_of.get(k1)
            if r0 is None or r1 is None or r0 == r1:
                continue
            lo0 = max(r0[0], kidx[j - 1] + 1, k0 - REFINE_SPAN)
            hi0 = min(r0[1], k0 + REFINE_SPAN)
            lo1 = max(r1[0], k1 - REFINE_SPAN)
            hi1 = min(r1[1], kidx[j + 2] - 1, k1 + REFINE_SPAN)
            cache = {}

            def table(c0, c1):
                if (c0, c1) not in cache:
                    ok = lo0 <= c0 <= hi0 and lo1 <= c1 <= hi1 and valid[c0] and valid[c1]
                    cache[(c0, c1)] = local_table(kidx[:j] + [c0, c1] + kidx[j + 2:], j) if ok else None
                return cache[(c0, c1)]

            def total(t):
                return math.inf if t is None else t[0] + sum(float(v.min()) for v in t[1].values())

            grid = [(c0, c1) for c0 in sorted(set(range(lo0, hi0 + 1, 3)) | {hi0, k0})
                    for c1 in sorted(set(range(lo1, hi1 + 1, 3)) | {hi1, k1}) if c0 < c1]
            seeds = {(k0, k1)}
            for p in moving_props:
                cand = []
                for g in grid:
                    t = table(*g)
                    if t is None:
                        continue
                    rest = t[0] + sum(float(v.min()) for q, v in t[1].items() if q != p)
                    for ki, e in enumerate(t[1][p]):
                        cand.append((rest + e, ki, g))
                best_by_kind = {}
                for e, ki, g in sorted(cand):
                    best_by_kind.setdefault(ki, (e, g))
                for e, g in sorted(best_by_kind.values())[:3]:
                    seeds.add(g)
            best = (total(table(k0, k1)), k0, k1)
            for g in list(seeds) + grid:
                e = total(table(*g))
                if e < best[0] - 1e-9:
                    best = (e, *g)
            for g0, g1 in seeds:
                for c0 in range(g0 - 2, g0 + 3):
                    for c1 in range(g1 - 2, g1 + 3):
                        e = total(table(c0, c1))
                        if e < best[0] - 1e-9:   # 同じなら元の位置のまま
                            best = (e, c0, c1)
            kidx[j], kidx[j + 1] = best[1], best[2]
        return kidx

    # 減らす: 動きの途中の遅い所（Expo の尾・Back の行き過ぎの頂点・Bounce の跳ね返り）も止まった区間に
    # 見えて動きが細切れになる。2 つの中間点の間を全部外して 1 つの動きにし、頭と終わりを合わせ直しても
    # 全部の値が止まった判定の幅（許すずれの半分か雑音の 4σ。許すずれは超えない）に収まるなら外す。
    # 許すずれまで認めると、ゆっくりの動きは前後の止まりごと 1 本の直線にまとめられて頭と終わりがぼやける。
    # 外せる数がいちばん多い案（同じなら二乗誤差の小さい案）から採る。
    keep = np.array([min(band[p], tol[p]) / tol[p] for p in series])
    keys_idx = refine(keys_idx)
    while len(keys_idx) > 2:
        n = len(keys_idx)
        best = None
        for i in range(n - 2):
            for j in range(i + 2, n):
                kid = refine(keys_idx[:i + 1] + keys_idx[j:], [i])
                _, _, _, worst_n, _, tot, _ = evaluate(kid)
                if all(worst_n[p] <= keep[n_] for n_, p in enumerate(series)):
                    score = (-(n - len(kid)), tot)
                    if best is None or score < best[0]:
                        best = (score, kid)
        if best is None:
            break
        keys_idx = best[1]

    # 足す: まだ許すずれを超える所があれば、いちばん外れたフレームに中間点を足す（揺れなど）
    while True:
        keys, vals, kinds, _, errs, _, worst = evaluate(keys_idx)
        if errs.max() <= 1.0 or len(keys_idx) >= max_keys:
            break
        cand = int(np.argmax(errs))
        if cand in keys_idx:
            if cand not in still_of:
                break
            still_of.pop(cand)   # 止まった区間の中央値では合わない中間点は、測った値にする
            continue
        keys_idx = sorted(set(keys_idx) | {cand})
    moves = moving_spans(keys, vals, tol)
    return {"keys": keys, "values": vals, "kinds": kinds, "err": worst, "moves": moves}


def moving_spans(keys: list[int], vals: dict, tol: dict, gap: int = 2) -> list[list[int]]:
    """隣り合う中間点で値が許すずれの半分を超えて変わる区間（比で許す値は比で）を、すき間 gap f 以内なら
    つなげた、動いた区間 [頭, 終わり]。1〜2 f の止まりで割れた動き（緩い尾の手前の止まりなど）は 1 つの動き。"""
    spans = []
    for i in range(len(keys) - 1):
        moved = False
        for p, v in vals.items():
            d = abs(v[i + 1] - v[i])
            lim = tol[p] * 0.5 * (max(min(abs(v[i]), abs(v[i + 1])), 1.0) / 100.0 if p in RELATIVE else 1.0)
            moved = moved or d > lim
        if not moved:
            continue
        if spans and keys[i] - spans[-1][1] <= gap:
            spans[-1][1] = keys[i + 1]
        else:
            spans.append([keys[i], keys[i + 1]])
    return spans


def segment_kinds(fit: dict, frames, series: dict, valid) -> list[dict]:
    """区間ごと（中間点 i → i+1）・値ごとに、測った値にいちばん合うイージング（二乗誤差の最小）。

    中間点では 1 つの値に 1 種類しか書けないが、区間ごとに分けて書くときは
    区間ごとに種類を選べる。動かない区間は直線移動。"""
    frames = np.asarray(frames)
    valid = np.asarray(valid, bool)
    keys = fit["keys"]
    out = []
    for i in range(len(keys) - 1):
        m = valid & (frames >= keys[i]) & (frames <= keys[i + 1])
        seg = {}
        for p, vals in fit["values"].items():
            v0, v1 = vals[i], vals[i + 1]
            if abs(v1 - v0) <= 1e-9 or m.sum() < 3:
                seg[p] = fit["kinds"][p] if abs(v1 - v0) > 1e-9 else LINEAR
                continue
            s = np.asarray(series[p], dtype=float)[m]
            c = curves_all([keys[i], keys[i + 1]], [v0, v1], frames[m])
            seg[p] = TYPES[int(np.argmin(np.sum((c - s) ** 2, axis=1)))]
        out.append(seg)
    return out


def linearize(keys: list[int], values: list[float], kind: str, tol: float) -> tuple[list[int], list[float]]:
    """イージングの曲線を、直線移動の中間点の列で近似する（ずれが tol 以下になる最少に近い折れ点。
    中間点の数は増えるが、どの値も同じ「直線移動」で書ける）。"""
    fr = np.arange(keys[0], keys[-1] + 1)
    c = ymm4_curve(keys, values, kind, fr)
    pts = {0, len(fr) - 1} | {k - keys[0] for k in keys}

    def worst(ps):
        ps = sorted(ps)
        lin = np.interp(np.arange(len(fr)), ps, c[ps])
        e = np.abs(lin - c)
        return int(np.argmax(e)), float(e.max())

    while True:
        i, e = worst(pts)
        if e <= tol:
            break
        pts.add(i)
    ps = sorted(pts)
    return [int(fr[i]) for i in ps], [float(c[i]) for i in ps]
