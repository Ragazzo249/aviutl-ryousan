"""参考の BGM を、手持ちの BGM のフォルダ（この PC の設定 bgm_dirs）の曲と波形で照らす（決定 P29。YMM4 版 P360 から写した）。

Shazam は配信されている曲しか知らず、手元の音源のどのファイルかは言えない。参考の音を WIN_SEC ずつの窓に切り、
窓ごとに各曲との正規化相互相関の山を探す。窓も曲もそれぞれの平均の振幅スペクトルで割って平らにしてから比べる
（声や低音の多さに引かれないように）。速さ・高さを変えた曲（Slowed など）は、
フォルダにその版が無ければ当たらない。
フォルダの SONG_MIN_SEC 以下の音は効果音とみて、曲の候補にしない（YMM4 版 P363）。
"""
from __future__ import annotations

import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import config
from .media import media_duration

SR = 8000
SONG_MIN_SEC = 10.0
WIN_SEC = 6.0
MIN_SEC = 2.0             # これより短い参考は照らさない
MAX_WINDOWS = 10
QUIET_DB = -45.0          # 参考全体の最大からこれより小さい窓は使わない
SONG_MAX_SEC = 900.0
WHITEN_HZ = 5.0
BLOCK_SEC = 0.2
BASE_PCT = 90
# 窓が曲に当たったとみる比（山 ÷ 曲のほかの所の相関）。YMM4 版の試しで、当たりの窓は 4.9〜25.9、外れは 2.1 以下だった
HIT_RATIO = 4.0
MIN_HITS = 2              # 窓が 1 つしか無いときは 1
ID_RE = re.compile(r"\s*\[[A-Za-z0-9_-]{11}\]")
SUFFIX_RE = re.compile(r"\s*\(音声\)$")


def title_of(path: str | Path) -> str:
    """ファイル名の曲名（yt-dlp の [動画の ID] と、末尾の (音声) を除く）。"""
    return SUFFIX_RE.sub("", ID_RE.sub("", Path(path).stem)).strip() or Path(path).stem


def is_song(path: str | Path) -> bool:
    """曲の候補か（SONG_MIN_SEC より長い）。長さが測れなければ候補にする。"""
    d = media_duration(str(path))
    return d is None or d > SONG_MIN_SEC


def use_name(folder: Path, f: Path) -> str:
    """台本の bgm に書く名前（<フォルダ名>:<フォルダからの相対パス>）。"""
    return f"{folder.name or folder.drive}:{f.relative_to(folder).as_posix()}"


def decode(path: str | Path, max_sec: float = SONG_MAX_SEC) -> np.ndarray:
    r = subprocess.run(["ffmpeg", "-v", "error", "-t", f"{max_sec:.1f}", "-i", str(path), "-vn", "-ac", "1",
                        "-ar", str(SR), "-f", "f32le", "-"], capture_output=True, stdin=subprocess.DEVNULL)
    return np.frombuffer(r.stdout, np.float32).copy() if r.returncode == 0 else np.zeros(0, np.float32)


def whiten(x: np.ndarray) -> np.ndarray:
    n = len(x)
    if n < 2:
        return x.astype(np.float32)
    X = np.fft.rfft(x.astype(np.float64))
    a = np.abs(X)
    k = max(1, int(round(WHITEN_HZ * n / SR)))
    c = np.concatenate([[0.0], np.cumsum(a)])
    i = np.arange(len(a))
    lo, hi = np.clip(i - k, 0, len(a)), np.clip(i + k + 1, 0, len(a))
    s = (c[hi] - c[lo]) / (hi - lo)
    return np.fft.irfft(X / (s + s.mean() * 1e-3), n).astype(np.float32)


def windows(x: np.ndarray) -> list[tuple[float, np.ndarray]]:
    """参考の音の窓（頭の秒, 平らにした窓）。静かな窓は落とし、多ければ間引く。"""
    w = int(WIN_SEC * SR)
    peak = float(np.max(np.abs(x))) if len(x) else 0.0
    if peak <= 0 or len(x) < MIN_SEC * SR:
        return []
    if len(x) < w:
        return [(0.0, whiten(x))]
    out = []
    for a in range(0, len(x) - w + 1, w):
        seg = x[a:a + w]
        if 20 * np.log10(np.sqrt(np.mean(seg ** 2)) / peak + 1e-12) >= QUIET_DB:
            out.append((a / SR, seg))
    if len(out) > MAX_WINDOWS:
        out = [out[int(i)] for i in np.linspace(0, len(out) - 1, MAX_WINDOWS)]
    return [(t, whiten(s)) for t, s in out]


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


def _song_hits(song: np.ndarray, wins: list[tuple[float, np.ndarray]]) -> list[dict]:
    if not wins:
        return []
    L = max(len(w) for _, w in wins)
    if len(song) < L:
        return []
    size = _fast_len(len(song) + L)
    S = np.fft.rfft(song, size)
    cs = np.concatenate([[0.0], np.cumsum(song.astype(np.float64) ** 2)])
    blk = int(BLOCK_SEC * SR)
    out = []
    for t, w in wins:
        n = len(w)
        c = np.fft.irfft(S * np.conj(np.fft.rfft(w, size)), size)[:len(song) - n + 1]
        e = cs[n:] - cs[:len(cs) - n]
        c = c / (np.sqrt(np.maximum(e, 1e-12)) * (np.linalg.norm(w) + 1e-12))
        i = int(np.argmax(c))
        m = len(c) // blk * blk
        bm = c[:m].reshape(-1, blk).max(1) if m else c
        keep = np.ones(len(bm), bool)
        r = n // blk + 1
        q = i // blk
        keep[max(0, q - r):q + r + 1] = False
        base = float(np.percentile(bm[keep], BASE_PCT)) if keep.sum() >= 5 else float(np.percentile(bm, BASE_PCT))
        out.append({"t": round(t, 2), "at": round(i / SR, 2), "c": round(float(c[i]), 3),
                    "ratio": round(float(c[i]) / max(base, 1e-6), 1)})
    return out


def _song(f: Path) -> np.ndarray:
    return whiten(decode(f))


def match(audio: str | Path, files: list[tuple[Path, Path]] | None = None) -> dict:
    """参考の音声（mp4 でもよい）を手持ちの曲と照らす。files は config.local_audio() の形（既定はそれ）。

    戻り値: {"used", "songs"（照らした曲の数）, "windows", "match"（当たった曲。無ければ None）, "others"（当たった窓が
    1 つ以上あったほかの曲）, "reason"（使わなかったわけ）}。match は {"path", "use", "title", "hits", "of", "windows"}。
    """
    files = config.local_audio() if files is None else files
    res: dict = {"used": False, "songs": len(files), "short": 0, "windows": 0, "match": None, "others": []}
    if not files:
        res["reason"] = "手持ちの BGM のフォルダが無い"
        return res
    wins = windows(decode(audio))
    res["windows"] = len(wins)
    if not wins:
        res["reason"] = "参考に音が無い"
        return res
    res["used"] = True
    with ThreadPoolExecutor(min(8, os.cpu_count() or 4)) as ex:
        songs = list(ex.map(_song, [f for _, f in files]))
    keep = [(df, s) for df, s in zip(files, songs) if len(s) > SONG_MIN_SEC * SR]
    res["songs"], res["short"] = len(keep), len(files) - len(keep)
    need = MIN_HITS if len(wins) > 1 else 1
    rows = []
    for (d, f), s in keep:
        ws = _song_hits(s, wins)
        hits = [w for w in ws if w["ratio"] >= HIT_RATIO]
        if hits:
            rows.append({"path": str(f), "use": use_name(d, f), "title": title_of(f), "hits": len(hits), "of": len(ws),
                         "windows": hits, "best": max(w["ratio"] for w in hits)})
    rows.sort(key=lambda r: (-r["hits"], -r["best"]))
    if rows and rows[0]["hits"] >= need:
        res["match"] = rows[0]
        rows = rows[1:]
    res["others"] = rows
    return res
