"""`.aup2` の音声を ffmpeg で混ぜる（決定 P8・P16）。

MCP には音声を描く操作が無いので、シーンの音声ファイル・音声付きの動画・グループ制御(音声) から
ffmpeg のフィルタを組む。扱えない設定（動く音量、音声のフィルタ、ループ、再生速度の変更など）が
あれば、描画を始める前に止める。
"""
from __future__ import annotations

import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .aup2 import Document, Object
from .errors import RyousanError

AUDIO_FILE = "音声ファイル"
VIDEO_FILE = "動画ファイル"
GROUP = "グループ制御(音声)"
AUDIO_PLAY = "音声再生"
VIDEO_PLAY = "映像再生"
SAMPLE_RATE_DEFAULT = 44100


class AudioError(RyousanError):
    pass


@dataclass
class Segment:
    path: str
    start: float          # タイムライン上の秒
    duration: float
    offset: float         # 素材の何秒目から
    gain: float           # 1.0 が 100%
    pan: float            # -100（左）〜 100（右）
    windows: list[tuple[float, float, float]] = field(default_factory=list)  # (開始秒, 終了秒, 掛ける音量)
    where: str = ""
    oid: int = -1         # オブジェクトの番号


def _plain(v: str | None, what: str, where: str, default: float | None = None) -> float:
    if v is None:
        if default is None:
            raise AudioError(f"{where} に {what} がありません")
        return default
    try:
        return float(v)
    except ValueError:
        raise AudioError(f"{where} の {what} が動く値です（{v}）。音声の書き出しでは、まだ扱えません") from None


def _offset(v: str | None, where: str) -> float:
    if v is None:
        return 0.0
    parts = v.split(",")
    if len(parts) == 1:
        return _plain(v, "再生位置", where)
    # 「開始,終了,再生範囲,0」で開始と終了が同じなら、その秒から普通に鳴らす形（手で作った親はみな 0,0）
    if len(parts) >= 3 and parts[2] == "再生範囲":
        try:
            a, b = float(parts[0]), float(parts[1])
        except ValueError:
            a, b = None, None
        if a is not None and a == b:
            return a
    raise AudioError(f"{where} の 再生位置 が動く値です（{v}）。音声の書き出しでは、まだ扱えません")


def _where(o: Object) -> str:
    return f"レイヤー {o.layer + 1}・{o.start + 1} フレーム目の{o.kind}"


def plan(doc: Document, scene: int, fps: float) -> tuple[list[Segment], float]:
    """(混ぜる音声の一覧, シーンの秒)。"""
    objects = doc.objects(scene)
    total = (max(o.end for o in objects) + 1) / fps if objects else 0.0
    segs: list[tuple[Object, Segment]] = []
    groups: list[tuple[Object, float, int]] = []
    for o in objects:
        w = _where(o)
        if o.kind == AUDIO_FILE:
            src = o.effects[0]
            extra = [e.get("effect.name") for e in o.effects[1:] if e.get("effect.name") != AUDIO_PLAY]
            if extra:
                raise AudioError(f"{w}に {', '.join(extra)} が付いています。音声の書き出しでは、まだ扱えません")
            play = next((e for e in o.effects[1:] if e.get("effect.name") == AUDIO_PLAY), None)
            segs.append((o, _segment(o, src, play, fps, w)))
        elif o.kind == VIDEO_FILE and (o.effects[0].get("音声付き") or "0") != "0":
            play = next((e for e in o.effects[1:] if e.get("effect.name") == VIDEO_PLAY), None)
            segs.append((o, _segment(o, o.effects[0], play, fps, w)))
        elif o.kind == GROUP:
            e = o.effects[0]
            if _plain(e.get("左右"), "左右", w, 0.0) != 0:
                raise AudioError(f"{w}の 左右 が 0 ではありません。音声の書き出しでは、まだ扱えません")
            groups.append((o, _plain(e.get("音量"), "音量", w, 100.0) / 100.0,
                           int(_plain(e.get("対象レイヤー数"), "対象レイヤー数", w, 0.0))))
    for g, gain, n in groups:
        g0, g1 = g.start / fps, (g.end + 1) / fps
        for o, s in segs:
            # 対象レイヤー数 0 は、下のレイヤーすべて
            if o.layer > g.layer and (n == 0 or o.layer <= g.layer + n):
                a, b = max(g0, s.start), min(g1, s.start + s.duration)
                if a < b:
                    s.windows.append((a, b, gain))
    return [s for _, s in segs], total


def _segment(o: Object, src, play, fps: float, where: str) -> Segment:
    if _plain(src.get("再生速度"), "再生速度", where, 100.0) != 100.0:
        raise AudioError(f"{where}の 再生速度 が 100 ではありません。音声の書き出しでは、まだ扱えません")
    if (src.get("ループ再生") or "0") != "0":
        raise AudioError(f"{where}が ループ再生 です。音声の書き出しでは、まだ扱えません")
    path = src.get("ファイル")
    if not path:
        raise AudioError(f"{where}に ファイル がありません")
    if not Path(path).is_file():
        raise AudioError(f"{where}の素材が見つかりません: {path}")
    gain = _plain(play.get("音量"), "音量", where, 100.0) / 100.0 if play else 1.0
    pan = _plain(play.get("左右"), "左右", where, 0.0) if play else 0.0
    return Segment(path, o.start / fps, (o.end - o.start + 1) / fps, _offset(src.get("再生位置"), where),
                   gain, pan, [], where, o.id)


def filter_graph(segs: list[Segment], total: float, rate: int) -> str:
    chains, labels = [], []
    for i, s in enumerate(segs):
        f = [f"atrim=start={s.offset:.6f}:duration={s.duration:.6f}", "asetpts=PTS-STARTPTS",
             f"aresample={rate}", "aformat=sample_fmts=fltp:channel_layouts=stereo", f"volume={s.gain:.6f}"]
        if s.pan:
            # 左右は片側を絞る（AviUtl2 の厳密な掛け方は未確認。決定 P16）
            left, right = 1 - max(0.0, s.pan) / 100, 1 + min(0.0, s.pan) / 100
            f.append(f"pan=stereo|c0={left:.6f}*c0|c1={right:.6f}*c1")
        ms = int(round(s.start * 1000))
        if ms:
            # 素材の途中から使うと adelay が時刻の無いフレームを出し、後ろの apad・atrim が音を捨てるので、時刻を振り直す
            f += [f"adelay={ms}:all=1", "asetpts=N/SR/TB"]
        f += [f"volume={g:.6f}:enable='between(t,{a:.6f},{b:.6f})'" for a, b, g in s.windows]
        chains.append(f"[{i}:a]{','.join(f)}[a{i}]")
        labels.append(f"[a{i}]")
    if segs:
        mix = f"{''.join(labels)}amix=inputs={len(segs)}:normalize=0:dropout_transition=0"
    else:
        mix = f"anullsrc=r={rate}:cl=stereo"
    chains.append(f"{mix},apad=whole_dur={total:.6f},atrim=duration={total:.6f}[out]")
    return ";\n".join(chains)


def mix(segs: list[Segment], total: float, out: Path, rate: int = SAMPLE_RATE_DEFAULT, ffmpeg: str = "ffmpeg") -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        graph = Path(td) / "graph.txt"
        graph.write_text(filter_graph(segs, total, rate), encoding="utf-8")
        args = [ffmpeg, "-v", "error", "-y"]
        for s in segs:
            args += ["-i", s.path]
        # フィルタはファイルで渡す（台詞が多いとコマンドの長さの上限を超える）
        args += ["-/filter_complex", str(graph), "-map", "[out]", "-c:a", "pcm_s16le", "-ar", str(rate), str(out)]
        r = subprocess.run(args, capture_output=True)
    if r.returncode != 0:
        raise AudioError(f"ffmpeg で音声を混ぜられませんでした: {r.stderr.decode('utf-8', 'replace').strip()[-300:]}")
