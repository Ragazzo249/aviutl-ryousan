"""声の長さに合わせてタイムラインを伸び縮みさせる（決定 P14）。

親の声の区間 [開始, 終了+1) を新しい声の長さへ一次で写し、区間の外（台詞の間など）は前の区間の
ずれの分だけ動かす。写像は単調なので、オブジェクトの前後は入れ替わらない。
"""
from __future__ import annotations

import bisect
from dataclasses import dataclass

from .aup2 import Object


@dataclass
class Warp:
    starts: list[int]       # 親の声の開始
    stops: list[int]        # 親の声の終了 + 1
    new_starts: list[int]
    new_lengths: list[int]

    @classmethod
    def build(cls, intervals: list[tuple[int, int]], new_lengths: list[int]) -> "Warp":
        """intervals は親の声の (開始, 終了)。重ならず、開始の順に並んでいること。"""
        starts = [s for s, _ in intervals]
        stops = [e + 1 for _, e in intervals]
        new_starts, shift = [], 0
        for s, stop, n in zip(starts, stops, new_lengths):
            ns = s + shift
            new_starts.append(ns)
            shift = ns + n - stop
        return cls(starts, stops, new_starts, list(new_lengths))

    def __call__(self, f: float) -> float:
        i = bisect.bisect_right(self.starts, f) - 1
        if i < 0:
            return f
        s, stop = self.starts[i], self.stops[i]
        if f <= stop:
            return self.new_starts[i] + (f - s) * self.new_lengths[i] / (stop - s)
        return f + (self.new_starts[i] + self.new_lengths[i] - stop)

    def frame(self, f: int) -> int:
        return int(round(self(f)))


def apply(objects: list[Object], warp: Warp, voice_ids: dict[int, int], audio_kind: str) -> list[str]:
    """objects（1 つのシーンのもの）の frame を書き換える。voice_ids はオブジェクトの id → 台詞の番号。
    戻り値は注意（同じレイヤーで重なったので切り詰めた、など）。"""
    old_end = max(o.end for o in objects)
    new_end = warp.frame(old_end + 1) - 1
    for o in objects:
        fr = o.frames
        if o.id in voice_ids:
            i = voice_ids[o.id]
            o.frames = [warp.new_starts[i], warp.new_starts[i] + warp.new_lengths[i] - 1]
        elif o.kind == audio_kind:
            # 効果音は長さを保って頭だけ動かす（伸ばすと素材の続きや無音が鳴る）。最後まで鳴る BGM だけ伸ばす
            d = warp.frame(fr[0]) - fr[0]
            moved = [f + d for f in fr]
            if fr[-1] == old_end:
                moved[-1] = max(new_end, moved[-2] if len(moved) > 1 else moved[0])
            o.frames = moved
        else:
            body = [warp.frame(f) for f in fr[:-1]]
            o.frames = body + [max(warp.frame(fr[-1] + 1) - 1, body[-1])]
    return _fix_overlaps(objects)


def _fix_overlaps(objects: list[Object]) -> list[str]:
    notes = []
    by_layer: dict[int, list[Object]] = {}
    for o in objects:
        by_layer.setdefault(o.layer, []).append(o)
    for layer, objs in by_layer.items():
        objs.sort(key=lambda o: o.start)
        for a, b in zip(objs, objs[1:]):
            if a.end >= b.start:
                fr = a.frames
                fr[-1] = b.start - 1
                if len(fr) > 1 and fr[-1] <= fr[-2]:
                    fr = [f for f in fr[:-1] if f < b.start - 1] + [b.start - 1]
                a.frames = fr
                notes.append(f"レイヤー {layer + 1} の {a.kind}（{a.start + 1} フレーム目から）が次と重なるので、"
                             f"{b.start} フレーム目で切った")
    return notes
