"""手持ちの効果音の素材（パックの効果音と、取り出した Minecraft の音と、手持ちの効果音のフォルダ）の頭の波形を型にして、参考の音の中で同じ素材が
鳴った所を探す（YMM4 版 P307 の写し）。

決まり:
1. 型: 素材の頭（無音を落とした先頭から MATCH_HEAD_SEC 秒）。速さ 1.0 のまま比べる（編集で足した効果音は素材そのもの）。
2. 比べ方: 動画の平均のパワースペクトル（WHITEN_HZ の幅で平らにしたもの）で動画と型の両方を割り（白色化）、
   波形の正規化相互相関を取る。白色化しないと、低音の多い素材が BGM の低音とどこでも 0.5 ほどで合う。
3. 候補: 相関の山のうち、その素材が動画のほかの所に当たる程度（BLOCK_SEC ごとの最大の BASE_PCT % 点）の
   PRE_RATIO 倍以上のもの。各候補に ratio（ほかの所との比）・level_db（一致した成分の大きさ）・halves（型を
   エネルギーの半分で前後に分けた相関）を付ける。採るかどうかは accept（声の混ざった音の閾値。YMM4 版 P307）。
4. 索引: 素材の頭を作業フォルダの _out/sfx_lib/match_index_<鍵>.npz に残す（素材の名前・大きさ・更新時刻が鍵）。
5. 手持ちのフォルダ（設定 se_dirs。YMM4 版 P359）の MATCH_MAX_SEC より長い音は、いくつもの音の詰め合わせとみて、
   SPLIT_GAP_SEC 以上の無音で区切り、区切った 1 つずつを素材にする（名前は "<ファイル>@<頭の秒>s"）。
"""
from __future__ import annotations

import hashlib
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import assets, config, credits
from .errors import RyousanError
from .mc_sounds import load_catalog

SR = 22050
SILENCE_DB = -50.0
MATCH_HEAD_SEC = 0.5
MATCH_MAX_SEC = 10.0           # これより長い素材は BGM・曲とみなし、型にしない
WHITEN_HZ = 5.0
BLOCK_SEC, BASE_PCT = 0.2, 90
BASE_EXCLUDE = 4               # 基準を測るときに除く山の数（素材が 4 回まで鳴っても基準を上げない）
BASE_MIN_BLOCKS = 5
SEP_SEC = 0.1                  # 同じ素材の山を、これより近くで 2 つに数えない
PRE_RATIO = 2.5
SIDE_MARGIN = 0.15             # 自己相関で説明できる山とみなす幅
MAX_PER_SOUND = 16
HALF_MIN_SEC = 0.02
SAME_C = 0.02                  # 同じ所で相関の差がこれ以内の素材は、中身が同じ音（random/orb と successful_hit）
INDEX_VERSION = 3
SPLIT_GAP_SEC = 0.08           # 詰め合わせの音を区切る無音の長さ（6 選の音の間は 0.1〜0.5 秒）
SPLIT_MAX_SEC = 600.0          # 詰め合わせとして読む長さの上限
# 採る条件（声も入った音で測る）。YMM4 版で写した参考で、声を抜いた音で採れた 7 個が、声の入った音では 比 10.5〜14.2・前後半の小さい方 0.37〜0.54・大きさ −9.3〜−2.0 dB、
# 採らない山は比 4.4 以下だった
MATCH_RATIO = 8.0
MATCH_LEVEL_DB = -12.0
MATCH_HALF = 0.3


def decode(path: str | Path) -> np.ndarray:
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
                       capture_output=True, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise RyousanError(f"ffmpeg で読めません: {path}（{r.stderr.decode('utf-8', 'replace')[-200:]}）")
    return np.frombuffer(r.stdout, dtype=np.float32).copy()


def trim(x: np.ndarray, db: float = SILENCE_DB) -> np.ndarray:
    if not len(x):
        return x
    peak = np.max(np.abs(x)) or 1.0
    loud = np.nonzero(np.abs(x) > peak * 10 ** (db / 20))[0]
    return x[loud[0]:loud[-1] + 1] if len(loud) else x[:0]


def sources(catalog_path: Path | None, packs: list[config.Pack],
            local: list[tuple[Path, Path]] = (), local_bgm: list[tuple[Path, Path]] = ()) -> list[tuple]:
    """型にする素材の (名前, パス) と、手持ちの効果音のフォルダの音は (名前, パス, True)（長ければ区切る印）。
    Minecraft の音は "mc:<カタログの名前>"、パックの効果音は "<パック>:<id>"、手持ちのフォルダの音は
    "<フォルダ名>:<フォルダからの相対パス>"（local・local_bgm は config.local_audio の形）。手持ちの BGM のフォルダの
    音は区切らないので、MATCH_MAX_SEC 以下の短い音（BGM のフォルダに混ざった効果音）だけが型になる（YMM4 版 P363）。
    同じファイルは 1 度だけ。見つからない物は飛ばす。"""
    out: list[tuple] = []
    seen: set[str] = set()

    def add(name: str, p: Path, *split: bool) -> None:
        k = assets.norm(str(p))
        if k not in seen and p.is_file():
            seen.add(k)
            out.append((name, p, *split))

    if catalog_path and Path(catalog_path).is_file():
        cat = load_catalog(catalog_path)
        root = Path(cat["root"])
        for n, s in sorted(cat["sounds"].items()):
            if s["sec"] <= MATCH_MAX_SEC:
                add("mc:" + n, root / s["path"])
    for e in credits.manifest(packs):
        if e.data.get("kind") == "se":
            add(e.id, Path(e.path))
    for d, f in local:
        add(f"{d.name or d.drive}:{f.relative_to(d).as_posix()}", f, True)
    for d, f in local_bgm:
        add(f"{d.name or d.drive}:{f.relative_to(d).as_posix()}", f)
    return out


def _decode_head(path: Path, sec: float) -> np.ndarray:
    r = subprocess.run(["ffmpeg", "-v", "error", "-t", f"{sec:.3f}", "-i", str(path), "-ac", "1", "-ar", str(SR),
                        "-f", "f32le", "-"], capture_output=True, stdin=subprocess.DEVNULL)
    return np.frombuffer(r.stdout, dtype=np.float32).copy() if r.returncode == 0 else np.zeros(0, np.float32)


def split_silence(x: np.ndarray, db: float = SILENCE_DB, gap: float = SPLIT_GAP_SEC) -> list[tuple[int, int]]:
    """無音（全体の最大から db より小さい）が gap 秒以上続く所で区切った、鳴っている区間の [始め, 終わり) の標本。"""
    if not len(x):
        return []
    loud = np.abs(x) > (np.max(np.abs(x)) or 1.0) * 10 ** (db / 20)
    idx = np.nonzero(loud)[0]
    if not len(idx):
        return []
    cut = np.nonzero(np.diff(idx) > gap * SR)[0]
    starts = np.concatenate([[idx[0]], idx[cut + 1]])
    ends = np.concatenate([idx[cut] + 1, [idx[-1] + 1]])
    return [(int(a), int(b)) for a, b in zip(starts, ends)]


def _row(name: str, path: Path, x: np.ndarray, start: float = 0.0):
    if len(x) < HALF_MIN_SEC * 2 * SR or len(x) > MATCH_MAX_SEC * SR:
        return None
    h = x[:int(MATCH_HEAD_SEC * SR)]
    return name, str(path), (h / (np.abs(h).max() + 1e-12)).astype(np.float16), len(x) / SR, start


def _one(item: tuple) -> list:
    name, path, *split = item
    # 長さを確かめるために MATCH_MAX_SEC を少し超えて読む。長さは無音を落とす前で見る（頭に無音のある曲を
    # 落とした後の長さで見ると、読んだ分が MATCH_MAX_SEC 以下になって素材に入ってしまう）
    raw = _decode_head(path, MATCH_MAX_SEC + 0.5)
    if len(raw) <= MATCH_MAX_SEC * SR:
        r = _row(name, path, trim(raw))
        return [r] if r else []
    if not (split and split[0]):
        return []
    x = _decode_head(path, SPLIT_MAX_SEC)
    rows = [_row(f"{name}@{a / SR:.2f}s", path, x[a:b], round(a / SR, 3)) for a, b in split_silence(x)]
    return [r for r in rows if r]


def load_index(src: list[tuple[str, Path]], cache_dir: Path | None) -> dict:
    """素材の頭の索引。{"names", "paths", "heads"（素材数 × 頭の長さ、float16、最大 1）, "lens"（頭の長さ）, "sec"（全長）,
    "starts"（ファイルの中の素材の頭の秒。詰め合わせを区切った物のほかは 0）}。cache_dir が None なら残さない。"""
    stamp = []
    for n, p, *_ in src:
        st = p.stat()
        stamp.append(f"{n}\t{st.st_size}\t{st.st_mtime_ns}")
    key = hashlib.sha1(("\n".join(stamp) + f"{INDEX_VERSION}/{MATCH_HEAD_SEC}/{MATCH_MAX_SEC}/{SR}/{SPLIT_GAP_SEC}").encode()).hexdigest()[:12]
    cache = Path(cache_dir) / f"match_index_{key}.npz" if cache_dir else None
    if not src:
        return {"names": [], "paths": [], "heads": np.zeros((0, int(MATCH_HEAD_SEC * SR)), np.float16),
                "lens": np.zeros(0, int), "sec": np.zeros(0), "starts": np.zeros(0), "cache": None}
    if cache is not None and cache.exists():
        d = np.load(cache)
        return {"names": [str(v) for v in d["names"]], "paths": [str(v) for v in d["paths"]], "heads": d["heads"],
                "lens": d["lens"], "sec": d["sec"], "starts": d["starts"], "cache": str(cache)}
    with ThreadPoolExecutor(os.cpu_count() or 4) as ex:
        rows = [r for rs in ex.map(_one, src) for r in rs]
    n = int(MATCH_HEAD_SEC * SR)
    heads = np.zeros((len(rows), n), np.float16)
    for i, r in enumerate(rows):
        heads[i, :len(r[2])] = r[2]
    d = {"names": [r[0] for r in rows], "paths": [r[1] for r in rows], "heads": heads,
         "lens": np.array([len(r[2]) for r in rows], int), "sec": np.array([r[3] for r in rows], float),
         "starts": np.array([r[4] for r in rows], float)}
    if cache is not None:
        cache.parent.mkdir(parents=True, exist_ok=True)
        np.savez(cache, **{k: np.array(v) for k, v in d.items()})
    return d | {"cache": str(cache) if cache else None}


def _fast_len(n: int) -> int:
    """n 以上で、素因数が 2・3・5 だけの長さ（FFT が速い）。"""
    best = 1 << (n - 1).bit_length()
    p5 = 1
    while p5 < best:
        p35 = p5
        while p35 < best:
            m = p35
            while m < n:
                m *= 2
            best = min(best, m)
            p35 *= 3
        p5 *= 5
    return best


def _parseval(T: np.ndarray, size: int) -> float:
    """rfft の係数から、時間の側の二乗和。"""
    s = 2 * float((np.abs(T[1:]) ** 2).sum()) + float(np.abs(T[0]) ** 2)
    if size % 2 == 0:
        s -= float(np.abs(T[-1]) ** 2)
    return s / size


def _base(bm: np.ndarray, r: int) -> float:
    """素材がほかの所に当たる程度: 区切りごとの最大の BASE_PCT % 点。ただし大きい順に BASE_EXCLUDE 個の山の
    まわり（± 型の長さ = r 区切り）を除く。素材が実際に鳴った所と、そこに型が半分だけ重なる所を数に入れると、
    短い動画や同じ素材が何度も鳴る動画で基準が上がり、本物の一致の比が下がる。"""
    keep = np.ones(len(bm), bool)
    taken = 0
    for q in np.argsort(bm)[::-1]:
        if taken >= BASE_EXCLUDE:
            break
        if keep[q]:
            keep[max(0, q - r):q + r + 1] = False
            taken += 1
    rest = bm[keep] if keep.sum() >= BASE_MIN_BLOCKS else bm
    return float(np.percentile(rest, BASE_PCT))


def scan(x: np.ndarray, index: dict) -> list[dict]:
    """声以外の音 x（SR の単音）で、素材ごとの候補（PRE_RATIO 以上の山）を探す。

    戻り値は候補の一覧 [{"name", "path", "t"（素材の頭が鳴った秒）, "c", "ratio", "level_db", "halves", "sec"}]。
    白色化 W は偶関数の実のフィルタなので ⟨Wx, Wt⟩ = ⟨W²x, t⟩。動画の側を 2 回割っておけば、素材は生の波形のまま
    短い区切り（overlap-save）で当てられる（動画全体の長さの FFT を素材ごとにするより 2〜3 倍速い）。
    """
    heads = index["heads"]
    if not len(heads) or len(x) < SR * 0.1:
        return []
    x = x.astype(np.float32)
    lmax = heads.shape[1]
    size = _fast_len(len(x) + lmax)
    X = np.fft.rfft(x, size)
    P = np.abs(X).astype(np.float64) ** 2
    k = max(1, int(round(WHITEN_HZ * size / SR)))
    c0 = np.concatenate([[0.0], np.cumsum(P)])
    lo, hi = np.clip(np.arange(len(P)) - k, 0, len(P)), np.clip(np.arange(len(P)) + k + 1, 0, len(P))
    Ps = (c0[hi] - c0[lo]) / (hi - lo)
    H = 1 / np.sqrt(Ps + Ps.mean() * 1e-4)
    xw = np.fft.irfft(X * H, size)[:len(x)].astype(np.float32)
    xww = np.fft.irfft(X * H * H, size)[:len(x)].astype(np.float32)
    cs = np.concatenate([[0.0], np.cumsum(xw.astype(np.float64) ** 2)])
    w5 = int(0.5 * SR)
    wins = [float(np.mean(xw[i:i + w5] ** 2)) for i in range(0, max(1, len(xw) - w5), w5 // 2)]
    typ = float(np.median(wins)) + 1e-20
    blk = int(BLOCK_SEC * SR)
    sep = int(SEP_SEC * SR)
    # overlap-save: 長さ B の区切りで、頭の長さ lmax までの型との線形の相関を step ずつ求める
    B = 1 << max(15, (2 * lmax - 1).bit_length())
    step = B - lmax + 1
    nb = (len(x) + step - 1) // step
    xp = np.pad(xww, (0, nb * step + B - len(xww)))
    XB = np.fft.rfft(xp[np.arange(nb)[:, None] * step + np.arange(B)[None, :]], axis=1).astype(np.complex64)
    HB = np.interp(np.fft.rfftfreq(B, 1 / SR), np.fft.rfftfreq(size, 1 / SR), H)
    dens: dict[int, np.ndarray] = {}

    def den(L: int) -> np.ndarray:
        if L not in dens:
            e = cs[L:] - cs[:len(cs) - L]
            dens[L] = np.sqrt(np.maximum(e, typ * L * 1e-3)).astype(np.float32)
        return dens[L]

    def one(j: int):
        L = int(index["lens"][j])
        t = heads[j, :L].astype(np.float32)
        if L < 2 * HALF_MIN_SEC * SR or L > len(x):
            return []
        T = np.fft.rfft(t, B)
        tn = np.sqrt(_parseval(T * HB, B))
        c = np.fft.irfft(XB * np.conj(T).astype(np.complex64)[None, :], B, axis=1)[:, :step].reshape(-1)
        c = c[:len(x) - L + 1] / (den(L) * np.float32(tn))
        a = np.abs(c)
        m = len(a) // blk * blk
        base = _base(a[:m].reshape(-1, blk).max(1), L // blk + 1) if m else float(a.max())
        idx = np.nonzero(c >= PRE_RATIO * base)[0]
        idx = idx[(idx > 0) & (idx < len(c) - 1)]
        idx = idx[(c[idx] >= c[idx - 1]) & (c[idx] >= c[idx + 1])]
        if not len(idx):
            return []
        out = []
        for i in idx[np.argsort(c[idx])[::-1]]:
            if all(abs(int(i) - o) > sep for o in out):
                out.append(int(i))
            if len(out) >= MAX_PER_SOUND:
                break
        # 前後半と大きさは、白色化した型（区切りの長さで作る。前後へのはみ出しは捨てる）と白色化した動画で測る
        tw = np.fft.irfft(T * HB, B)[:L]
        # 素材の中の繰り返し（揺れ・ポク・ポク）で、本物の一致から d ずれた所にも山が出る。強い山から L 以内で、
        # 素材だけが鳴っていたときにそのずれで出る相関（自己相関を、窓に入る素材の部分の大きさで割ったもの）で
        # 説明できる弱い山は落とす
        if len(out) > 1:
            F = np.fft.rfft(tw, 2 * B)
            ac = np.fft.irfft(np.abs(F) ** 2, 2 * B)[:L]
            e2 = np.concatenate([[0.0], np.cumsum(tw.astype(np.float64) ** 2)])

            def side(d: int) -> float:   # d > 0: 型が後ろへずれた（窓に素材の d から後ろ）、d < 0: 前へずれた
                part = e2[L] - e2[d] if d > 0 else e2[L + d]
                return float(abs(ac[abs(d)]) / np.sqrt(e2[L] * max(part, 1e-20)))

            kept: list[int] = []
            for i in out:
                if not any(abs(i - o) < L and c[i] < c[o] * side(i - o) + SIDE_MARGIN for o in kept):
                    kept.append(i)
            out = kept
        ce = np.cumsum(tw.astype(np.float64) ** 2)
        mid = max(int(np.searchsorted(ce, ce[-1] * 0.5)) + 1, int(HALF_MIN_SEC * SR))
        rows = []
        for i in out:
            seg = xw[i:i + L]
            cc = float(seg @ tw / (np.linalg.norm(seg) * np.linalg.norm(tw) + 1e-20))
            halves = []
            for p, q in ((0, mid), (mid, L)):
                if q - p < HALF_MIN_SEC * SR:
                    halves.append(None)
                    continue
                u, v = seg[p:q], tw[p:q]
                halves.append(round(float(u @ v / (np.linalg.norm(u) * np.linalg.norm(v) + 1e-20)), 3))
            level = 10 * np.log10(max(cc, 0.0) ** 2 * float(np.mean(seg ** 2)) / typ + 1e-12)
            rows.append({"name": index["names"][j], "path": index["paths"][j], "t": round(i / SR, 3),
                         "c": round(cc, 3), "ratio": round(float(c[i]) / (base + 1e-12), 2),
                         "level_db": round(float(level), 1), "halves": halves, "sec": round(float(index["sec"][j]), 3)})
        return rows

    with ThreadPoolExecutor(os.cpu_count() or 4) as ex:
        found = [r for rows in ex.map(one, range(len(heads))) for r in rows]
    return sorted(found, key=lambda r: r["t"])


def group(accepted: list[dict]) -> list[dict]:
    """採った候補を、鳴った所ごとに 1 つにまとめる（SEP_SEC 以内）。一番相関の高い素材を代表にし、相関の差が
    SAME_C 以内の素材は "same"（中身が同じ音）に、ほかは "others" に入れる。"""
    out: list[dict] = []
    for r in sorted(accepted, key=lambda r: -r["c"]):
        g = next((g for g in out if abs(g["t"] - r["t"]) <= SEP_SEC), None)
        if g is None:
            out.append({**r, "same": [], "others": []})
        elif g["c"] - r["c"] <= SAME_C:
            g["same"].append(r["name"])
        else:
            g["others"].append(r["name"])
    return sorted(out, key=lambda g: g["t"])


def accept(m: dict) -> bool:
    """照合の候補を採るか（MATCH_* の 3 つをすべて満たす）。前後半のどちらかが短くて測れない素材は採らない。"""
    h = [v for v in m["halves"] if v is not None]
    return m["ratio"] >= MATCH_RATIO and m["level_db"] >= MATCH_LEVEL_DB and len(h) == 2 and min(h) >= MATCH_HALF
