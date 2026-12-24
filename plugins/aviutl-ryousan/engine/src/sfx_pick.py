"""参考ショートの効果音: 拾う・系統を見分ける・近い Minecraft の音を選ぶ・字幕の出ごとの有無の表（YMM4 版 P306〜P308）。

YMM4 版の sfx_pick の写し。声を抜かずに、声も入った参考の音で測る（YMM4 版 P306）。Gemini に聞く段は写さない（決定 P38）。要点:

1. 拾う: 1 kHz 以上の 2 つの帯（1〜4 kHz・4 kHz〜）の大きさが 30 ms で立ち上がった所。閾値はその動画の
   「0.25 秒の窓の最大の立ち上がり」の 85% 点（12 dB 未満なら 12 dB）。0.15 秒以内の立ち上がりは 1 つにまとめる。
2. 繰り返し: 頭から 0.15 秒の 1 kHz より上の形が、同じ大きさ（±6 dB）・拍の格子の上に現れる回数。多ければ BGM の見込み。
3. 判定（道具）: 繰り返しと前比（直前 0.25 秒からの上がり）で 効果音・要確認（弱い）・要確認（繰り返す）・BGM の見込み。
   声も入った音なので、声の頭も拾う。道具の判定は候補を並べるためだけに使い、字幕の出ごとの表では「あり」の根拠にしない。
4. 系統: 長さ・立ち上がり・重心・低音の割合・平坦度・頭の音の高さの動きで決まり（family）に当てはめる。
5. 近い音: 同じ系統の Minecraft の音を、特徴の差と対数周波数 64 帯の平均スペクトルの形（速さ 0.52〜1.92 倍）で並べる。

字幕の出ごとの表（YMM4 版 P308）: 出来事（字幕・絵の出とカット）の頭の −0.1〜+0.25 秒に、素材と一致した音があれば
「あり（素材）」、無ければ「要確認」。素材と一致しないことは「無い」根拠にしない（YMM4 版で、一致した 5 個だけを置いて
ほとんどの効果音が抜けた）。要確認は利用者が判定シートで聞いて決める。
"""
from __future__ import annotations

import hashlib
import inspect
import json
import subprocess
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import sfx_lib_match as L

SR = L.SR
N_FFT = 1024
HOP = 220                      # 約 10 ms
FR = SR / HOP                  # 1 秒のフレーム数
BANDS = 64
DETECT = ((1000, 4000), (4000, SR // 2))
RISE_MIN_DB = 12.0
RISE_PCT = 85
LEVEL_RANGE_DB = 30.0          # 帯の最大から 30 dB 以内の山だけ
MERGE_SEC = 0.15
SAME_SHAPE = 0.75
TAIL_DB = 20.0
TAIL_MAX_SEC = 2.0
PRE_SEC = 0.25
LIB_MAX_SEC = 3.0
ENV_N = 16
BAND_RATIO = (11025 / 60) ** (1 / BANDS)
SHIFTS = range(-8, 9)
SFX_DB, WEAK_DB = 20.0, 6.0     # 直前 0.25 秒の大きさからの上がり: 20 dB 以上は効果音、6 dB 以上は要確認
NEAR_MAX = 1.0                 # これより遠い候補しか無ければ「近い音が無い」
MERGE_STRONGER_DB = 6.0        # 0.15 秒以内の後の立ち上がりがこれだけ強ければ、そちらを頭にする
REP_LO, REP_BANDS, REP_FRAMES = 1000.0, 24, 15
REP_SIM = 0.8
REP_EXCL = (0.3, 2.0)
REP_LEVEL_DB = 6.0
REP_GRID_SEC, REP_GRID_FRAC = 0.03, 0.1
REP_GRID_DIV = 2
REP_BEAT_MIN = 0.1
REP_MAX = 3
REP_SURE = 2
SYNC_TOL = 3 / 60
VIS_GRID_FRAC = 0.5
MATCH_TOL = 3 / 60             # 拾った音と素材の一致がこの秒以内なら同じ音
WINDOW = (-0.1, 0.25)          # 出来事の頭から見て、この間に鳴った音をその出来事の音とする
CLIP_SEC, CLIP_PRE = 1.5, 0.3   # 判定シートで聞く切り出しの長さと、出来事の頭より前の長さ
DEFAULT_SEC = 0.4              # 拾えていない音の系統を測る長さ

SFX, ASK, BGM = "効果音", "要確認", "BGM の見込み"
ONOMATOPOEIA = {"爆発": "ドーン", "短い打撃": "ドン・ゴッ", "こすれる音": "シュッ・シャッ", "シャーン": "シャーン",
                "上がる音": "ヒューン↑", "下がる音": "ヒュー↓", "きらめく音": "キラーン", "短い鳴り": "ポン",
                "長い鳴り": "ジャーン"}


# ---------- 信号 ----------

def stft(x: np.ndarray) -> np.ndarray:
    x = np.pad(x, (N_FFT // 2, N_FFT // 2))
    n = 1 + (len(x) - N_FFT) // HOP
    idx = np.arange(N_FFT)[None, :] + HOP * np.arange(n)[:, None]
    return np.fft.rfft(x[idx] * np.hanning(N_FFT), axis=1)


def istft(z: np.ndarray, length: int) -> np.ndarray:
    win = np.hanning(N_FFT)
    frames = np.fft.irfft(z, N_FFT, axis=1) * win
    out = np.zeros(HOP * (len(z) - 1) + N_FFT)
    norm = np.zeros_like(out)
    for i, f in enumerate(frames):
        out[i * HOP:i * HOP + N_FFT] += f
        norm[i * HOP:i * HOP + N_FFT] += win ** 2
    return (out / np.maximum(norm, 1e-6))[N_FFT // 2:N_FFT // 2 + length].astype(np.float32)


def db(x) -> np.ndarray:
    return 10 * np.log10(np.asarray(x, dtype=float) + 1e-12)


_EDGES = np.geomspace(60, SR / 2, BANDS + 1)
_FREQS = np.fft.rfftfreq(N_FFT, 1 / SR)
_BAND_OF = np.clip(np.searchsorted(_EDGES, _FREQS) - 1, 0, BANDS - 1)


def bands(x: np.ndarray) -> np.ndarray:
    """(フレーム数, BANDS) の対数パワー。"""
    if len(x) < N_FFT:
        x = np.pad(x, (0, N_FFT - len(x)))
    n = 1 + (len(x) - N_FFT) // HOP
    idx = np.arange(N_FFT)[None, :] + HOP * np.arange(n)[:, None]
    spec = np.abs(np.fft.rfft(x[idx] * np.hanning(N_FFT), axis=1)) ** 2
    out = np.zeros((n, BANDS))
    np.add.at(out.T, _BAND_OF, spec.T)
    return np.log10(out + 1e-10)


def cut_clip(src: Path, t: float, out: Path) -> bool:
    """t の CLIP_PRE 秒前から CLIP_SEC 秒の音を、判定シートで聞く wav に切り出す。"""
    p = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{max(0.0, t - CLIP_PRE):.3f}", "-i", str(src), "-t", str(CLIP_SEC),
                        "-vn", "-af", f"apad=whole_dur={CLIP_SEC}", "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(out)],
                       capture_output=True, stdin=subprocess.DEVNULL)
    return p.returncode == 0 and out.is_file()


def write_wav(path: Path, x: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes())


# ---------- 特徴と系統 ----------

def _centroid(pw: np.ndarray, freqs: np.ndarray) -> float:
    return float((pw.sum(0) * freqs).sum() / (pw.sum() + 1e-12)) if len(pw) else 0.0


def features(x: np.ndarray) -> dict:
    """1 つの音（頭と終わりの無音を落としたもの）の特徴。"""
    if len(x) < N_FFT:
        x = np.pad(x, (0, N_FFT - len(x)))
    pw = np.abs(stft(x)) ** 2
    e = pw.sum(axis=1)
    freqs = np.fft.rfftfreq(N_FFT, 1 / SR)
    peak = int(np.argmax(e))
    above = np.nonzero(e >= e[peak] * 0.1)[0]
    attack = (peak - above[0]) / FR if len(above) else 0.0
    w = pw.sum(axis=0)
    a, b = int(0.1 * FR), int(0.3 * FR)
    move = _centroid(pw[a:b], freqs) / (_centroid(pw[:a], freqs) + 1e-9) if len(pw) > a + 2 else 1.0
    flat = float(np.exp(np.mean(np.log(w[1:] + 1e-12))) / (np.mean(w[1:]) + 1e-12))
    env = db(e)
    env = np.interp(np.linspace(0, len(env) - 1, ENV_N), np.arange(len(env)), env) - env.max()
    spec = np.log10(np.mean(10 ** bands(x), axis=0) + 1e-10)
    return {"sec": round(len(x) / SR, 3), "attack_ms": round(attack * 1000), "centroid_hz": round(_centroid(pw, freqs)),
            "move": round(move, 2), "flatness": round(flat, 3),
            "low_ratio": round(float(w[freqs < 300].sum() / (w.sum() + 1e-12)), 3),
            "_spec": spec, "_env": np.maximum(env, -40)}


def family(f: dict) -> str:
    """系統（上から順に当てはめる）。"""
    if f["low_ratio"] >= 0.4:
        return "爆発" if f["sec"] >= 0.5 else "短い打撃"
    if f["flatness"] >= 0.2:
        return "シャーン" if f["sec"] >= 0.5 and f["attack_ms"] < 40 else "こすれる音"
    if f["move"] >= 1.3:
        return "上がる音"
    if f["move"] <= 0.77:
        return "下がる音"
    if f["centroid_hz"] >= 2500 and f["sec"] >= 0.25:
        return "きらめく音"
    return "短い鳴り" if f["sec"] < 0.4 else "長い鳴り"


# ---------- 拾う ----------

def band_db(mag: np.ndarray, lo: float, hi: float) -> np.ndarray:
    f = np.fft.rfftfreq(N_FFT, 1 / SR)
    return db((mag[:, (f >= lo) & (f < hi)] ** 2).sum(1))


def rises(e: np.ndarray, k: int) -> np.ndarray:
    return np.array([e[i] - e[max(0, i - k):i].min() if i else 0.0 for i in range(len(e))])


def beat_period(mag: np.ndarray) -> float | None:
    """動画全体の拍の周期（秒）。帯ごとの立ち上がりの和の自己相関が、0.2〜1.0 秒で一番大きい遅れ。
    周期性が弱ければ None（拍の無い音 = 繰り返しを BGM の証拠にしない）。"""
    f = np.fft.rfftfreq(N_FFT, 1 / SR)
    edges = np.geomspace(60, SR / 2, 25)
    L_ = db(np.stack([(mag[:, (f >= lo) & (f < hi)] ** 2).sum(1) for lo, hi in zip(edges[:-1], edges[1:])], 1))
    L_ = np.maximum(L_, L_.max() - 60)
    o = np.maximum(np.diff(L_, axis=0), 0).sum(1)
    o = o - o.mean()
    a, b = int(0.2 * FR), int(1.0 * FR)
    if len(o) < 2 * b:
        return None
    ac = np.array([o[:-k] @ o[k:] / (len(o) - k) for k in range(a, b + 1)]) / (o @ o / len(o) + 1e-12)
    k = int(np.argmax(ac))
    return (a + k) / FR if ac[k] >= REP_BEAT_MIN else None


def repeat_counter(mag: np.ndarray):
    """頭のフレーム → 同じ形の音が動画の別の所（拍の格子の上）に現れる回数、を返す関数。"""
    f = np.fft.rfftfreq(N_FFT, 1 / SR)
    edges = np.geomspace(REP_LO, SR / 2, REP_BANDS + 1)
    p = np.stack([(mag[:, (f >= lo) & (f < hi)] ** 2).sum(1) for lo, hi in zip(edges[:-1], edges[1:])], 1)
    L_ = db(p)
    L_ = np.maximum(L_, L_.max() - 60)
    n = len(L_)
    if n < REP_FRAMES + 2:
        return lambda i: 0
    w = np.lib.stride_tricks.sliding_window_view(L_, (REP_FRAMES, REP_BANDS))[:, 0].reshape(n - REP_FRAMES + 1, -1)
    level = w.mean(1)
    w = w - level[:, None]
    w = w / (np.linalg.norm(w, axis=1, keepdims=True) + 1e-9)
    period = beat_period(mag)

    def count(i: int) -> int:
        i = min(max(0, i), len(w) - 1)
        s = w @ w[i]
        s[max(0, i - int(REP_EXCL[0] * FR)):i + int(REP_EXCL[1] * FR)] = -1
        s[np.abs(level - level[i]) > REP_LEVEL_DB] = -1
        top = np.nonzero((s[1:-1] >= REP_SIM) & (s[1:-1] >= s[:-2]) & (s[1:-1] >= s[2:]))[0] + 1
        if period is None:
            return 0
        ph = (top - i) / FR / (period / REP_GRID_DIV)
        off = np.abs(ph - np.round(ph)) * period / REP_GRID_DIV
        return int((off <= max(REP_GRID_SEC, REP_GRID_FRAC * period / REP_GRID_DIV)).sum())
    return count


def pick(x: np.ndarray) -> tuple[list[dict], np.ndarray, float]:
    # 閾値は 16 bit の wav で決めた。無音が 0 のままの音だと、立ち上がりが桁違いに大きく出て閾値が跳ね上がる
    x = np.round(np.clip(x, -1, 1) * 32767) / 32767
    z = stft(x)
    mag = np.abs(z)
    k3 = max(1, int(round(0.03 * FR)))
    es = [band_db(mag, lo, hi) for lo, hi in DETECT]
    rs = [rises(e, k3) for e in es]
    w = int(0.25 * FR)
    win_max = [max(r[i:i + w].max() for r in rs) for i in range(0, len(es[0]) - w, w // 2)]
    if not win_max:
        return [], z, RISE_MIN_DB
    thr = max(RISE_MIN_DB, float(np.percentile(win_max, RISE_PCT)))
    hits: dict[int, int] = {}
    for i in range(1, len(es[0])):
        for bi, (e, r) in enumerate(zip(es, rs)):
            if r[i] >= thr and r[i - 1] < thr and e[i:i + int(0.08 * FR)].max() >= e.max() - LEVEL_RANGE_DB:
                lo = max(0, i - k3)   # 頭の 3 枚より前で空の範囲にしない
                hits.setdefault(lo + int(np.argmin(e[lo:i + 1])), bi)
                break
    hi_mask = np.fft.rfftfreq(N_FFT, 1 / SR) >= DETECT[0][0]

    def shape(i):
        s = np.log10(mag[i:i + 15, hi_mask].mean(0) + 1e-9)
        return s - s.mean()

    ehi = band_db(mag, DETECT[0][0], SR / 2)
    k5 = int(0.05 * FR)
    eall = db(np.convolve((mag ** 2).sum(1), np.ones(k5) / k5, mode="same"))

    def strength(i):
        return max(r[i:i + k3 + 2].max() for r in rs)

    heads: list[int] = []
    for on in sorted(hits):
        if heads and on - heads[-1] < MERGE_SEC * FR:
            if strength(on) >= strength(heads[-1]) + MERGE_STRONGER_DB:
                heads[-1] = on
            continue
        heads.append(on)
    reps = repeat_counter(mag)
    events: list[dict] = []
    for on in heads:
        if events:
            prev = events[-1]
            a, b = shape(prev["on"]), shape(on)
            if on < prev["end"] and float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9)) >= SAME_SHAPE:
                continue
        pk = on + int(np.argmax(ehi[on:on + int(0.15 * FR)]))
        pre = float(db(np.mean(10 ** (ehi[max(0, on - int(PRE_SEC * FR)):on] / 10)))) if on else -120.0
        eb = es[hits[on]]
        pkb = on + int(np.argmax(eb[on:on + int(0.15 * FR)]))
        preb = float(db(np.mean(10 ** (eb[max(0, on - int(PRE_SEC * FR)):on] / 10)))) if on else -120.0
        floor = max(eb[pkb] - TAIL_DB, preb + 3)
        end = pkb
        while end + 1 < min(len(eb), pkb + int(TAIL_MAX_SEC * FR)) and eb[end + 1] > floor:
            end += 1
        a0, a1 = max(0, on - int(1.0 * FR)), max(1, on - int(0.05 * FR))
        loud = float(eall[on:on + int(0.3 * FR)].max() - db(np.mean(10 ** (eall[a0:a1] / 10))))
        events.append({"on": on, "end": end + 1, "over_pre_db": round(float(ehi[pk] - pre), 1),
                       "band": f"{DETECT[hits[on]][0]}〜{DETECT[hits[on]][1]} Hz", "loud_db": round(loud, 1),
                       "rise_db": round(strength(on), 1), "repeats": reps(on)})
    for k, ev in enumerate(events[:-1]):
        ev["end"] = min(ev["end"], events[k + 1]["on"])
    return events, z, thr


# ---------- 画面との結び付き ----------

def vis_on_grid(vis: list[float], period: float | None) -> list[float]:
    """画面の出来事ごとに、ほかの出来事のうち拍の格子に乗るものの割合。拍が無い・ほかが無いときは 0。"""
    if period is None:
        return [0.0] * len(vis)
    unit = period / REP_GRID_DIV
    tol = max(REP_GRID_SEC, REP_GRID_FRAC * unit)
    v = np.asarray(vis, float)
    out = []
    for x in v:
        o = v[np.abs(v - x) > 0.1]
        ph = (o - x) / unit
        out.append(round(float((np.abs(ph - np.round(ph)) * unit <= tol).mean()), 3) if len(o) else 0.0)
    return out


def sync_ok(t: float, vis: list[float], grid: list[float]) -> bool:
    """±SYNC_TOL に画面の出来事があり、その出来事が拍の格子に規則的に乗る動画のものではない。"""
    if not vis:
        return False
    k = int(np.argmin([abs(v - t) for v in vis]))
    return abs(t - vis[k]) <= SYNC_TOL + 1e-9 and grid[k] < VIS_GRID_FRAC


def verdict(over_pre_db: float, repeats: int, synced: bool = False) -> str:
    """道具の判定。画面と結び付かないことは BGM の証拠にしない。"""
    if repeats >= REP_MAX * REP_SURE or (repeats >= REP_MAX and over_pre_db < SFX_DB):
        return BGM
    if repeats >= REP_MAX:
        return SFX if synced else f"{ASK}（繰り返す）"
    if over_pre_db >= SFX_DB:
        return SFX
    return f"{ASK}（弱い）" if over_pre_db >= WEAK_DB else BGM


# ---------- 切り出しと測り ----------

def cut_out(z: np.ndarray, a: int, b: int) -> np.ndarray:
    """a〜b 枚の音から、直前 0.25 秒の平均を BGM とみなして引いた音（頭と終わりの無音は落とす）。"""
    pre = int(PRE_SEC * FR)
    bgp = (np.abs(z[max(0, a - pre):a]) ** 2).mean(0) if a else 0.0
    mag = np.abs(z[a:b])
    keep = np.where(mag ** 2 > 2 * bgp, np.sqrt(np.maximum(mag ** 2 - bgp, 0)) / (mag + 1e-9), 0.0)
    return L.trim(istft(z[a:b] * keep, (b - a) * HOP), -40)


def measure_at(z: np.ndarray, t: float, sec: float) -> tuple[dict, dict | None, np.ndarray]:
    """t 秒から sec 秒の音を切り出して測る。(特徴と系統, features の結果, 切り出し)。測れなければ特徴は None。"""
    a = max(0, int(round(t * FR)))
    b = min(len(z), a + max(2, int(round(sec * FR))))
    clip = cut_out(z, a, b) if b > a else np.zeros(0, np.float32)
    if len(clip) < HOP:
        return {}, None, clip
    f = features(clip)
    fam = family(f)
    return {**{k: v for k, v in f.items() if not k.startswith("_")}, "family": fam, "sound": ONOMATOPOEIA[fam]}, f, clip


# ---------- Minecraft の音 ----------

def library(catalog: dict, cache_dir: Path | None) -> dict:
    names = sorted(n for n, s in catalog["sounds"].items() if s["sec"] <= LIB_MAX_SEC)
    rules = inspect.getsource(features) + inspect.getsource(family)
    key = hashlib.sha1(("\n".join(names) + f"{ENV_N}/{BANDS}" + rules).encode()).hexdigest()[:12]
    cache = cache_dir / f"sfx_lib_{key}.json" if cache_dir else None
    if cache is not None and cache.exists():
        d = json.loads(cache.read_text(encoding="utf-8"))
    else:
        def one(n):
            try:
                x = L.trim(L.decode(str(Path(catalog["root"]) / catalog["sounds"][n]["path"])))
            except Exception:   # 壊れた 1 個で全体を止めない
                return None
            if len(x) <= HOP:
                return None
            f = features(x)
            return {**{k: v for k, v in f.items() if not k.startswith("_")}, "spec": f["_spec"].round(4).tolist(),
                    "env": f["_env"].round(2).tolist(), "family": family(f)}

        with ThreadPoolExecutor(8) as ex:
            fs = list(ex.map(one, names))
        d = {n: f for n, f in zip(names, fs) if f}
        if cache is not None:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    names = list(d)
    return {"names": names, "info": d, "spec": np.array([d[n]["spec"] for n in names]),
            "env": np.array([d[n]["env"] for n in names]), "sec": np.array([d[n]["sec"] for n in names]),
            "family": np.array([d[n]["family"] for n in names])}


def nearest(f: dict, fam: str, lib: dict, catalog: dict, top: int) -> list[dict]:
    """同じ系統の Minecraft の音を、特徴の差とスペクトルの形（速さを変えた形も）で並べる。"""
    if not lib["names"]:
        return []
    info = [lib["info"][n] for n in lib["names"]]
    cen = np.array([i["centroid_hz"] for i in info], float)
    att = np.array([i["attack_ms"] for i in info], float)
    low = np.array([i["low_ratio"] for i in info], float)
    flat = np.array([i["flatness"] for i in info], float)
    q = f["_spec"] - f["_spec"].mean()
    best = np.full(len(info), np.inf)
    rate = np.ones(len(info))
    for s in SHIFTS:
        sp = np.roll(lib["spec"], s, axis=1)
        if s > 0:
            sp[:, :s] = sp[:, s:s + 1]
        elif s < 0:
            sp[:, s:] = sp[:, s - 1:s]
        sp = sp - sp.mean(axis=1, keepdims=True)
        cos = (sp @ q) / (np.linalg.norm(sp, axis=1) * np.linalg.norm(q) + 1e-9)
        r = BAND_RATIO ** s
        d = (0.5 * (1 - cos) + np.abs(np.log((lib["sec"] / r) / max(f["sec"], 0.03)))
             + 0.5 * np.abs(np.log2((cen * r + 1) / (f["centroid_hz"] + 1))) + np.abs(att / r - f["attack_ms"]) / 200
             + np.abs(low - f["low_ratio"]) + np.abs(flat - f["flatness"]) + 0.1 * abs(s) / 8)
        better = d < best
        best[better], rate[better] = d[better], r
    if f["attack_ms"] <= 30:
        best[att > 50] += 0.5
    best[lib["family"] != fam] = np.inf
    out = []
    for i in np.argsort(best)[:top]:
        if not np.isfinite(best[i]):
            break
        n = lib["names"][i]
        out.append({"name": n, "dist": round(float(best[i]), 3), "rate": round(float(rate[i]), 2),
                    "desc": catalog["sounds"][n].get("desc", "")})
    return out


# ---------- まとめ ----------

def analyze(x: np.ndarray, vis: list[float], index: dict | None) -> tuple[list[dict], dict]:
    """声も入った音 x から候補（道具の判定つき）と、採った素材の一致を出す。vis は画面の出来事の秒。

    戻り値: (候補 [{id, t, end, verdict_tool, ...特徴}], ctx {"z", "thr", "matches", "near"})。"""
    events, z, thr = pick(x)
    period = beat_period(np.abs(z))
    grid = vis_on_grid(vis, period)
    cands = []
    for ev in events:
        t = round(ev["on"] / FR, 3)
        m, _, _ = measure_at(z, t, (ev["end"] - ev["on"]) / FR)
        if not m:
            continue
        cands.append({"id": f"S{len(cands) + 1:02d}", "t": t, "end": round(ev["end"] / FR, 3), "band": ev["band"],
                      "rise_db": ev["rise_db"], "over_pre_db": ev["over_pre_db"], "loud_db": ev["loud_db"],
                      "repeats": ev["repeats"], **m,
                      "verdict_tool": verdict(ev["over_pre_db"], ev["repeats"], sync_ok(t, vis, grid))})
    matches, near = [], []
    if index is not None and len(index["names"]):
        found = L.scan(x, index)
        matches = [{k: g[k] for k in ("name", "t", "c", "ratio", "level_db", "halves", "sec", "same")}
                   for g in L.group([m for m in found if L.accept(m)])]
        near = [{k: g[k] for k in ("name", "t", "c", "ratio", "level_db", "halves")}
                for g in L.group([m for m in found if not L.accept(m) and m["ratio"] >= L.MATCH_RATIO])
                if all(abs(g["t"] - m["t"]) > MATCH_TOL for m in matches)]
    for c in cands:
        hit = [m for m in matches if abs(m["t"] - c["t"]) <= MATCH_TOL + 1e-9]
        if hit:
            c["match"] = max(hit, key=lambda m: m["c"])["name"]
    return cands, {"z": z, "thr": round(thr, 1), "matches": matches, "near": near, "beat_sec": period}


def event_rows(times: list[float], cands: list[dict], matches: list[dict]) -> list[dict]:
    """字幕の出ごとの効果音の有無。判定は「あり（素材）」「要確認」。has は true（あり）か null（要確認）。"""
    lo, hi = WINDOW
    rows = []
    for t in times:
        m = [x for x in matches if lo <= x["t"] - t <= hi]
        c = [x for x in cands if lo <= x["t"] - t <= hi]
        basis = []
        if m:
            best = max(m, key=lambda x: x["c"])
            v, onset = "あり（素材）", best["t"]
            basis.append(f"素材 {best['name']}（相関 {best['c']}・比 {best['ratio']}）")
        else:
            v, onset = "要確認", c[0]["t"] if c else None
        if c:
            basis.append("候補 " + "・".join(f"{x['id']}（{x['family']}・{x['verdict_tool']}）" for x in c))
        rows.append({"sec": round(t, 3), "verdict": v, "has": True if m else None,
                     "onset": onset, "lag_f60": None if onset is None else round((onset - t) * 60, 1),
                     "material": max(m, key=lambda x: x["c"])["name"] if m else None,
                     "candidates": [x["id"] for x in c], "basis": basis})
    return rows
