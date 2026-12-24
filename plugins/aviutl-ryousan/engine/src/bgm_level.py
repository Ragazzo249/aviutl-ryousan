"""BGM の音量を声に合わせる（決定 P29。YMM4 版 P373・P374 を、声の wav を直接測る形に直した）。

声のある区間（声のオブジェクトの頭から終わり）ごとに、BGM を「声の大きさ − gap_db（既定 10 dB）」を超えない音量にする。
区間ごとに要る音量が STEP_DB より開くとき（曲の途中で大きくなる曲）は、その間の曲の大きさが一番変わる所で BGM の
オブジェクトを分け、片ごとの音量にする。
声も曲も、書き出し（src.audio）と同じ計画の音量・左右・グループ制御(音声) を掛けた後の、ステレオの音で測る
（モノラルの wav はステレオに直すと 3 dB 下がる。素材のままで比べると、声の大きさを見誤る）。

    python -m src.bgm_level check <.aup2>   # 声の区間ごとの声と BGM の dB と差を表にする
"""
from __future__ import annotations

import argparse
import math
import statistics
import subprocess
import sys
from pathlib import Path

from . import audio, aup2, config, parent as parent_mod
from .aup2 import Document, Object
from .console import utf8_console
from .errors import RyousanError
from .media import file_name

SR = 16000
GAP_DB = 10.0
STEP_DB = 3.0           # 区間ごとに要る音量の開きがこれ以下なら 1 つの音量（声の区間ごとの揺れで細切れにしない）
MIN_GROUP_SEC = 5.0     # これより短いまとまりは隣と合わせる
MERGE_DB = 2.0          # 隣どうしの音量の差がこれ以下なら 1 つにする（分けるのは曲が本当に大きく変わる所だけ）
SILENT_DB = -60.0       # これより小さい曲・声の区間は、音量を決める材料にしない
MAX_VOLUME = 100.0      # 上げるのは 100% まで（割れないように）
EDGE_F = 6              # 分け目を探すときに前後を比べる幅（フレーム）
SONG_MAX_SEC = 900.0
VOLUME = "音量"


def _decode(path: str, filters: str = "", max_sec: float | None = None):
    """ステレオの (標本, 2) の配列。"""
    import numpy as np
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-vn", "-map", "0:a:0", "-af",
           (filters + "," if filters else "") + f"aresample={SR},aformat=sample_fmts=flt:channel_layouts=stereo"]
    cmd += (["-t", f"{max_sec:.3f}"] if max_sec else []) + ["-f", "f32le", "-"]
    try:
        r = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL)
    except OSError as e:
        raise audio.AudioError(f"ffmpeg を起動できません: {e}") from e
    if r.returncode != 0:
        raise audio.AudioError(f"ffmpeg で音を読めません: {path}（{r.stderr.decode('utf-8', 'replace').strip()[-200:]}）")
    return np.frombuffer(r.stdout, np.float32).reshape(-1, 2)


def _db(power: float) -> float:
    return 10 * math.log10(power + 1e-24)


def lead_silence(path: str, below_db: float = -40.0) -> float:
    """曲の頭の無音の秒（10 ms ごとの大きさが、曲全体のピークから below_db を超える所まで）。"""
    import numpy as np
    x = _decode(path, max_sec=SONG_MAX_SEC)
    peak = float(np.abs(x).max()) if len(x) else 0.0
    if peak <= 0:
        return 0.0
    n = SR // 100
    k = len(x) // n
    env = np.sqrt((x[:k * n].reshape(k, -1) ** 2).mean(1))
    hit = np.nonzero(env > peak * 10 ** (below_db / 20))[0]
    return round(float(hit[0]) / 100, 2) if len(hit) else 0.0


def frame_power(seg: audio.Segment, fps: float):
    """フレームごとの音の大きさ（二乗の平均）。素材が途中で終われば、そこまでのフレームだけ。"""
    import numpy as np
    x = _decode(seg.path, f"atrim=start={seg.offset:.6f}:duration={seg.duration:.6f}").astype(np.float64)
    x = x * seg.gain * np.array([1 - max(0.0, seg.pan) / 100, 1 + min(0.0, seg.pan) / 100])
    for a, b, g in seg.windows:
        x[max(0, round((a - seg.start) * SR)):max(0, round((b - seg.start) * SR))] *= g
    n = min(round(seg.duration * fps), int(len(x) * fps / SR + 1e-6))
    edges = np.round(np.arange(n + 1) * SR / fps).astype(int)
    c = np.concatenate([[0.0], np.cumsum((x ** 2).mean(1))])
    edges = np.minimum(edges, len(x))
    return (c[edges[1:]] - c[edges[:-1]]) / np.maximum(edges[1:] - edges[:-1], 1)


def _track(pieces: list[Object], segs: dict[int, audio.Segment], total_f: int, fps: float):
    """タイムラインのフレームごとの BGM の大きさ。鳴っていないフレームは NaN。"""
    import numpy as np
    t = np.full(total_f, np.nan)
    for o in pieces:
        p = frame_power(segs[o.id], fps)
        t[o.start:o.start + len(p)] = p
    return t


def _span_db(track, a: int, b: int) -> float | None:
    import numpy as np
    s = track[max(a, 0):b]
    s = s[~np.isnan(s)]
    return _db(float(s.mean())) if len(s) else None


def measure(voices: list[Object], pieces: list[Object], segs: dict[int, audio.Segment], total: float, fps: float):
    """(声の区間ごとの行, BGM のフレームごとの大きさ)。BGM の鳴っていない区間の song_db は None。"""
    track = _track(pieces, segs, round(total * fps), fps)
    rows = []
    for o in voices:
        p = frame_power(segs[o.id], fps)
        rows.append({"a": o.start, "b": o.end + 1, "voice_db": _db(float(p.mean())) if len(p) else -240.0,
                     "song_db": _span_db(track, o.start, o.end + 1)})
    return rows, track


def _group(spans: list[dict], fps: float) -> list[list[dict]]:
    groups: list[list[dict]] = []
    for s in spans:
        g = groups[-1] if groups else None
        if g is not None and max(t["need"] for t in g + [s]) - min(t["need"] for t in g + [s]) <= STEP_DB:
            g.append(s)
        else:
            groups.append([s])
    while len(groups) > 1:
        short = [k for k, g in enumerate(groups) if (g[-1]["b"] - g[0]["a"]) / fps < MIN_GROUP_SEC]
        if not short:
            break
        k = short[0]
        gain = min(t["need"] for t in groups[k])
        nb = [j for j in (k - 1, k + 1) if 0 <= j < len(groups)]
        j = min(nb, key=lambda j: abs(min(t["need"] for t in groups[j]) - gain))
        lo, hi = sorted((k, j))
        groups[lo:hi + 1] = [groups[lo] + groups[hi]]
    while len(groups) > 1:
        gains = [min(t["need"] for t in g) for g in groups]
        k = min(range(len(groups) - 1), key=lambda k: abs(gains[k] - gains[k + 1]))
        if abs(gains[k] - gains[k + 1]) > MERGE_DB:
            break
        groups[k:k + 2] = [groups[k] + groups[k + 1]]
    return groups


def _cut_at(track, a: int, b: int) -> int:
    """a〜b の間で、曲の大きさが一番変わるフレーム。"""
    best, at = -1.0, b
    for f in range(a + 1, b):
        before, after = _span_db(track, f - EDGE_F, f), _span_db(track, f, f + EDGE_F)
        if before is not None and after is not None and abs(after - before) > best:
            best, at = abs(after - before), f
    return at


def _play(o: Object):
    return next((e for e in o.effects[1:] if e.get("effect.name") == audio.AUDIO_PLAY), None)


def _split(doc: Document, o: Object, at: int, offset: float, fps: float) -> Object:
    """o を at で 2 つに分け、後ろの片を返す。"""
    tail = doc.duplicate(o)
    tail.frames = [at, o.end]
    tail.effects[0].set("再生位置", f"{offset + (at - o.start) / fps:.3f}")
    o.frames = [o.start, at - 1]
    return tail


def level(doc: Document, scene: int, fps: float, pieces: list[Object], voice_ids: set[int],
          gap_db: float | None = None) -> tuple[dict, list[str]]:
    """pieces（BGM の片）の音量を声に合わせ、doc を書き換える。測れないときは音量を変えずに注意を返す。"""
    gap = float(config.pc_setting("bgm_gap_db", GAP_DB) if gap_db is None else gap_db)
    name = file_name(pieces[0])
    old = [_play(o).get(VOLUME) or "100.00" for o in pieces]
    for o in pieces:
        _play(o).set(VOLUME, "100.00")
    try:
        segs, total = audio.plan(doc, scene, fps)
        by = {s.oid: s for s in segs}
        voices = sorted((o for o in doc.objects(scene) if o.id in voice_ids), key=lambda o: o.start)
        rows, track = measure(voices, pieces, by, total, fps)
    except audio.AudioError as e:
        for o, v in zip(pieces, old):
            _play(o).set(VOLUME, v)
        return {"changed": False, "reason": str(e)}, [f"BGM {name} の音量は親のまま（声に合わせられなかった: {e}）"]
    olds = list(dict.fromkeys(old))
    spans = [{**r, "need": r["voice_db"] - gap - r["song_db"]} for r in rows
             if r["song_db"] is not None and r["song_db"] >= SILENT_DB and r["voice_db"] >= SILENT_DB]
    quiet = sum(1 for r in rows if r["song_db"] is not None) - len(spans)
    if not spans:
        for o, v in zip(pieces, old):
            _play(o).set(VOLUME, v)
        return {"changed": False, "reason": "重なる声が無い"}, [
            f"BGM {name} と重なる声が無い（か、声か曲が無音）ので、音量は親のまま"]
    groups = _group(spans, fps)
    vols = [math.floor(min(MAX_VOLUME, 100 * 10 ** (min(t["need"] for t in g) / 20)) * 10) / 10 for g in groups]
    cuts = [_cut_at(track, groups[k][-1]["b"], groups[k + 1][0]["a"]) for k in range(len(groups) - 1)]
    offsets = {o.id: by[o.id].offset for o in pieces}
    pieces = list(pieces)
    for o in pieces:
        if len(o.frames) > 2:
            o.frames = [o.start, o.end]  # 音量を 1 つの値にするので、中間点は要らない
    for at in cuts:
        hit = next((o for o in pieces if o.start < at <= o.end), None)
        if hit is not None:
            tail = _split(doc, hit, at, offsets[hit.id], fps)
            offsets[tail.id] = offsets[hit.id] + (at - hit.start) / fps
            pieces.append(tail)
    for o in pieces:
        _play(o).set(VOLUME, f"{vols[sum(1 for at in cuts if o.start >= at)]:.2f}")
    diffs = [t["voice_db"] - (t["song_db"] + 20 * math.log10(max(v, 0.1) / 100)) for g, v in zip(groups, vols) for t in g]
    seg = "、".join(f"{(cuts[k - 1] if k else min(o.start for o in pieces)) / fps:.1f} 秒から {v:g}%" for k, v in enumerate(vols))
    notes = [f"BGM {name} の音量を声に合わせた（声より {gap:g} dB 以上小さく。{seg}。親の音量は {'・'.join(olds)}）"]
    if cuts:
        notes.append(f"曲の途中で大きさが変わるので、BGM を {len(cuts)} か所で分けて片ごとの音量にした")
    if quiet:
        notes.append(f"声か曲が無音の区間 {quiet} 本は、音量を決める材料にしていない")
    if any("," in v for v in old):
        notes.append("親の BGM の音量は動く値だったが、1 つの値にした")
    return {"changed": True, "gap_db": gap, "parent_volumes": olds, "volumes": vols, "cuts_f": cuts, "pieces": len(pieces),
            "min_diff_db": round(min(diffs), 1)}, notes


def check(path: Path, scene_name: str | None = None) -> list[dict]:
    from . import bgm
    doc = aup2.load(path)
    p = parent_mod.read(doc, scene_name, where=path.name)
    ids = {ln.voice.id for ln in p.lines}
    pieces = [o for g in bgm.bgm_objects(doc.objects(p.scene), ids, p.fps).values() for o in g]
    if not pieces:
        raise RyousanError("BGM（5 秒以上鳴る音声）がありません")
    segs, total = audio.plan(doc, p.scene, p.fps)
    rows, _ = measure([ln.voice for ln in p.lines], pieces, {s.oid: s for s in segs}, total, p.fps)
    return [{"line": ln.index + 1, "sec": round(r["a"] / p.fps, 2), "text": " ".join(ln.caption_texts()).replace("\n", "")[:16],
             "voice_db": round(r["voice_db"], 1), "bgm_db": None if r["song_db"] is None else round(r["song_db"], 1),
             "diff_db": None if r["song_db"] is None else round(r["voice_db"] - r["song_db"], 1)} for ln, r in zip(p.lines, rows)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="声の区間ごとの声と BGM の大きさを表にする")
    sub = ap.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("check")
    k.add_argument("aup2")
    k.add_argument("--scene")
    a = ap.parse_args(argv)
    utf8_console()
    try:
        rows = check(Path(a.aup2), a.scene)
    except RyousanError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    print("| 行 | 頭（秒） | 字幕 | 声 dB | BGM dB | 差 dB |\n|---|---|---|---|---|---|")
    for r in rows:
        cells = ["—" if r[c] is None else f"{r[c]:.1f}" for c in ("voice_db", "bgm_db", "diff_db")]
        print(f"| {r['line']} | {r['sec']:.2f} | {r['text'].replace('|', '／')} | " + " | ".join(cells) + " |")
    diffs = [r["diff_db"] for r in rows if r["diff_db"] is not None]
    if diffs:
        print(f"差の最小 {min(diffs):.1f} dB・中央 {statistics.median(diffs):.1f} dB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
