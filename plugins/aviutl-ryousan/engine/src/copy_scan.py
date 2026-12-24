"""mp4 を走査して、出来事（字幕・絵の出とカット）と、その出で新しく現れた重ね物（文字か絵）の箱を取り出す（YMM4 版 P298）。

YMM4 版の copy_scan の写し。mp4 だけを見るので、参考にも、書き出した親にも同じ手順で当てられる。

- 出来事: 縮めた灰色の画（SCAN_W 幅）で、前のコマから大きく変わった画素の割合が、直前の落ち着いた値より跳ね上がった
  コマ（頭）。ポップなどの動きが落ち着いたコマ（落ち着き）までを 1 つの出来事にする。画面の升目の大半が変われば
  カット。
- 重ね物: 出来事の前のコマと落ち着いたあとのコマで変わり、そのあと動かず、縁（輪郭）の強い画素を、文字の行がつながる
  大きさで閉じた塊。動く録画の背景は「動かない」で、ぼかした背景は「縁が弱い」で外れる。画面の大半を覆う塊は背景とみなす。
- 消え: 重ね物の画素が、後の出来事で前後のコマで変わったら、その出来事で消えたとする。
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .errors import RyousanError

SCAN_W = 180            # 出来事を探す画の幅
ELEM_W = 360            # 重ね物の箱を測る画の幅
CHANGE_LEVEL = 20       # 0〜255 の明るさの差。これより大きく変わった画素を「変わった」と数える
ONSET_MIN = 0.015       # 頭とみなす変わった画素の割合の下限
ONSET_RATIO = 2.5       # 直前の落ち着いた値（中央値）の何倍を超えたら頭とするか
SETTLE_MAX_SEC = 0.6    # 落ち着くまでを探す長さ
PERSIST_SEC = 0.1       # 字幕・絵の出: 変わったあとこの長さ止まっている画素を数える
PERSIST_MIN = 0.003     # 字幕・絵の出: 止まる画素の割合の下限
PERSIST_RATIO = 2.0     # 字幕・絵の出: 直前の値の何倍を超えたら出とするか
POP_SEC = 0.25          # 字幕・絵の出: 止まったコマからこの長さ前までの全体の変化の跳ね上がりを頭とする（ポップの長さ）
VANISH_SEC = 0.2        # 字幕の切り替わり: この長さ止まっていた輪郭が一斉に変わったコマを探す
VANISH_MIN = 0.005      # 字幕の切り替わり: その画素の割合の下限（大きい字幕で 0.02 以上、小さい 1 行で 0.006 ほど）
ARRIVE_SEC = 0.25       # 小さく出て膨らむ字幕・絵: これからこの長さ止まる輪郭のうち、
ARRIVE_BACK = 0.3       # この長さ前には無かった画素を数える
ARRIVE_MIN = 0.008      # その画素の割合の下限
ARRIVE_LEAD = 0.05      # 値が上がり始めるのは膨らみ終わるころなので、出来事の頭はこれだけ前に置く
MERGE_SEC = 0.1         # 前の出来事の落ち着きからこれ以内に始まった出来事は、前の出来事にまとめる
CUT_CELLS = 0.6         # 6×10 の升目のうち、これより多くが変わればカット
CELL_LEVEL = 8.0        # 升目の平均の明るさの差がこれを超えたら「その升目が変わった」
ELEM_CHANGE = 30        # 重ね物: 前後のコマの差（色の最大）の下限
ELEM_STABLE = 12        # 重ね物: 落ち着いたあとの 2 コマの差の上限
EDGE_LEVEL = 40         # 重ね物: 縁とみなす明るさの勾配
MIN_AREA = 0.0008       # 重ね物: 画面に対する面積の下限
BACKGROUND_AREA = 0.55  # 重ね物: これより大きく画面を覆う塊は背景（カットのあとの止め絵など）
GONE_FRAC = 0.35        # 消え: 重ね物の画素のうちこの割合が変われば消えた
INK_MIN = 0.45          # 重ね物: 文字・絵らしさ（ink）の下限。下回る塊は止まった録画の一部などとみなす
AFTER_SEC = 0.3         # 重ね物: 出来事の頭からこの長さあと（ポップが済んだころ）のコマで見る
STABLE_SEC = 0.25       # 重ね物: 落ち着いたコマとこの長さあと（次の出来事の前まで）のコマで変わらない（0.5 秒で替わる短い字幕がある）
SAME_SEC = 0.35         # この間に続けて出た同じ場所の重ね物は、1 つの出来事の動きの続きとみなす


@dataclass
class Video:
    path: Path
    width: int
    height: int
    fps: float
    frames: int

    @property
    def duration(self) -> float:
        return self.frames / self.fps


@dataclass
class Element:
    """出来事で新しく現れた重ね物。箱は画面に対する割合（0〜1）で、x0・y0・x1・y1。"""
    box: tuple[float, float, float, float]
    area: float
    ink: float                   # 塊の画素のうち、濃い黒・白・鮮やかな色の割合（文字の縁・地や絵らしさ）
    born: int                    # 出来事の番号
    look: int = 0                # 箱を取ったコマ（ポップが済んだころ）
    gone: int | None = None      # 消えた出来事の番号（最後まで残れば None）
    mask: np.ndarray | None = field(default=None, repr=False)   # ELEM_W の画での画素の印

    @property
    def width(self) -> float:
        return self.box[2] - self.box[0]

    @property
    def height(self) -> float:
        return self.box[3] - self.box[1]

    @property
    def center(self) -> tuple[float, float]:
        return (self.box[0] + self.box[2]) / 2, (self.box[1] + self.box[3]) / 2


@dataclass
class Event:
    onset: int       # 変わり始めたコマ
    settle: int      # 落ち着いたコマ
    peak: float      # 変わった画素の割合の最大
    cut: bool
    elements: list[Element] = field(default_factory=list)
    soft: bool = False   # 落ち着いた所だけで見つけた出来事（_peaks）。前の出来事の続きのことがある

    @property
    def moving(self) -> int:
        """頭から落ち着きまでのコマ数（ポップなどの動きの長さ）。"""
        return self.settle - self.onset


@dataclass
class Scan:
    video: Video
    frac: np.ndarray      # コマごとの変わった画素の割合
    events: list[Event]

    def sec(self, frame: float) -> float:
        return frame / self.video.fps

    def key_events(self) -> list[int]:
        """対応付けに使う出来事（カットか、新しい重ね物がある）。録画の速い動きだけの出来事は外す。"""
        return [i for i, e in enumerate(self.events) if e.cut or e.elements]


def _run(cmd: list[str]) -> bytes:
    r = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise RyousanError(f"{cmd[0]} が失敗しました: {r.stderr.decode('utf-8', 'replace').strip()[-300:]}")
    return r.stdout


def probe(path: Path) -> Video:
    import json
    out = _run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
                "stream=width,height,avg_frame_rate,nb_read_packets", "-of", "json", str(path)])
    st = (json.loads(out).get("streams") or [None])[0]
    if not st:
        raise RyousanError(f"映像がありません: {path}")
    num, den = (st.get("avg_frame_rate") or "0/1").split("/")
    fps = float(num) / float(den) if float(den) else 0.0
    n = int(st.get("nb_read_packets") or 0)
    if fps <= 0 or n <= 0:
        raise RyousanError(f"fps かフレーム数を読めません: {path}")
    return Video(path, int(st["width"]), int(st["height"]), fps, n)


def scaled_height(v: Video, w: int) -> int:
    return int(round(v.height * w / v.width / 2)) * 2


def read_gray(v: Video, w: int = SCAN_W) -> np.ndarray:
    h = scaled_height(v, w)
    raw = _run(["ffmpeg", "-v", "error", "-i", str(v.path), "-vf", f"scale={w}:{h}:flags=area", "-fps_mode",
                "passthrough", "-f", "rawvideo", "-pix_fmt", "gray", "-"])
    n = len(raw) // (w * h)
    return np.frombuffer(raw, np.uint8)[: n * w * h].reshape(n, h, w)


def read_at(v: Video, frames: list[int], w: int, gray: bool = False) -> dict[int, np.ndarray]:
    """指定したコマ（0 から）を 1 回のデコードで読む。尺の外は最後のコマ。"""
    want = sorted({min(max(0, f), v.frames - 1) for f in frames})
    if not want:
        return {}
    h = scaled_height(v, w)
    ch = 1 if gray else 3
    out: dict[int, np.ndarray] = {}
    for k in range(0, len(want), 200):   # select の式が長くなりすぎないように分ける
        part = want[k:k + 200]
        # ffmpeg の式は深さ 100 ほどで「Cannot allocate memory」になる。「+」の列は 1 つごとに深くなるので、括弧で束ねる
        eqs = [f"eq(n\\,{f})" for f in part]
        expr = "+".join(f"({'+'.join(eqs[i:i + 20])})" for i in range(0, len(eqs), 20))
        raw = _run(["ffmpeg", "-v", "error", "-i", str(v.path), "-vf", f"select={expr},scale={w}:{h}:flags=area",
                    "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "gray" if gray else "rgb24", "-"])
        n = len(raw) // (w * h * ch)
        arr = np.frombuffer(raw, np.uint8)[: n * w * h * ch].reshape((n, h, w) if gray else (n, h, w, 3))
        for f, img in zip(part, arr):
            out[f] = img
        for f in part[n:]:   # 末尾の読めなかったコマは読めた最後で埋める
            out[f] = arr[-1] if n else np.zeros((h, w) if gray else (h, w, 3), np.uint8)
    return out


def change_fraction(gray: np.ndarray, fps: float) -> np.ndarray:
    """コマごとの、変わった画素の割合。60 fps なら 2 コマ前と比べる（30 fps の録画を 60 fps に置くと、変わるコマと
    変わらないコマが交互になり、1 コマ前との差では録画の動きが出来事に見える）。変わり始めのコマで値が立ち上がる。"""
    step = max(1, round(fps / 30))
    frac = np.zeros(len(gray))
    for i in range(1, len(gray)):
        frac[i] = float((np.abs(gray[i].astype(np.int16) - gray[max(0, i - step)]) > CHANGE_LEVEL).mean())
    return frac


def _cut(a: np.ndarray, b: np.ndarray) -> bool:
    h, w = a.shape
    d = np.abs(a.astype(np.float32) - b)
    cells = [d[y * h // 10:(y + 1) * h // 10, x * w // 6:(x + 1) * w // 6].mean() for y in range(10) for x in range(6)]
    return float(np.mean(np.array(cells) > CELL_LEVEL)) > CUT_CELLS


def persist_fraction(gray: np.ndarray, fps: float) -> np.ndarray:
    """コマごとの、変わってそのあと止まった画素の割合（字幕・絵の出）。動く録画の画素は変わり続けるので数えない。"""
    step, k = max(1, round(fps / 30)), max(2, round(PERSIST_SEC * fps))
    n = len(gray)
    out = np.zeros(n)
    for i in range(step, n - k):
        g = gray[i].astype(np.int16)
        ch = np.abs(g - gray[i - step]) > CHANGE_LEVEL
        st = np.ones(g.shape, bool)
        for j in range(step, k + 1, step):   # 30 fps の録画の重なったコマで止まって見える画素を外すため、何コマも見る
            st &= np.abs(g - gray[i + j]) <= CHANGE_LEVEL // 2
        out[i] = float((ch & st).mean())
    return out


def vanish_fraction(gray: np.ndarray, fps: float) -> np.ndarray:
    """コマごとの、しばらく止まっていて今変わった輪郭の画素の割合（前の字幕・絵が消えたコマ）。大きく出て縮みながら落ち着く
    字幕は、止まる画素がじわじわ増えるので persist_fraction では拾えない。前の字幕は切り替わりの瞬間に消える。
    動く録画の空や壁のような平らな所も止まって見えるので、輪郭だけを数える。"""
    step, k = max(1, round(fps / 30)), max(2, round(VANISH_SEC * fps))
    out = np.zeros(len(gray))
    for i in range(k + step, len(gray)):
        a = gray[i - step].astype(np.int16)
        m = np.abs(gray[i] - a) > CHANGE_LEVEL
        if m.mean() < VANISH_MIN:
            continue
        for j in range(step, k + 1, step):
            m &= np.abs(a - gray[i - step - j]) <= CHANGE_LEVEL // 2
        if m.any():
            out[i] = float((m & (_sobel(gray[i - step]) > EDGE_LEVEL)).mean())
    return out


def arrive_fraction(gray: np.ndarray, fps: float) -> np.ndarray:
    """コマごとの、これからしばらく止まる輪郭のうち、少し前には無かった画素の割合（動く録画の上で、膨らみながら出た
    小さい字幕・絵が落ち着いたコマで立ち上がる）。"""
    hold, back, step = round(ARRIVE_SEC * fps), round(ARRIVE_BACK * fps), max(1, round(fps / 20))
    out = np.zeros(len(gray))
    for i in range(1, len(gray) - hold):
        g = gray[i].astype(np.int16)
        m = np.abs(g - gray[max(0, i - back)]) > CHANGE_LEVEL
        for j in range(step, hold + 1, step):
            m &= np.abs(g - gray[i + j]) <= CHANGE_LEVEL // 2
        if m.any():
            out[i] = float((m & (_sobel(gray[i]) > EDGE_LEVEL)).mean())
    return out


def _rises(x: np.ndarray, floor: float, ratio: float, base_n: int) -> list[int]:
    out, f = [], 1
    while f < len(x):
        base = float(np.percentile(x[max(0, f - base_n):f], 75))
        if x[f] > max(floor, ratio * base):
            out.append(f)
            f += 1
            while f < len(x) and x[f] > max(floor, ratio * base) * 0.5:
                f += 1
        else:
            f += 1
    return out


def _peaks(x: np.ndarray, floor: float, w: int) -> list[tuple[int, int]]:
    """前後 w コマでいちばん大きい所（floor 以上）と、そこへ上がり始めたコマの (上がり始め, 頂点)。模様の流れる録画では
    元の値が高く、直前の何倍かでは拾えない。多めに拾い、新しい重ね物の無い出来事は key_events が外す。"""
    out = []
    for f in range(len(x)):
        a, b = max(0, f - w), min(len(x), f + w + 1)
        if x[f] >= floor and x[f] == x[a:b].max() and (f == a or x[a:f].max(initial=0.0) < x[f]):
            lo = float(x[a:f + 1].min())
            s = f
            while s > a and x[s - 1] > lo + 0.3 * (x[f] - lo):
                s -= 1
            out.append((s, f))
    return out


def find_events(gray: np.ndarray, frac: np.ndarray, fps: float, persist: np.ndarray | None = None) -> list[Event]:
    """全体の変化の跳ね上がり（画面の升目の大半が変わればカット）と、止まる画素の跳ね上がり（動く録画の上の
    字幕・絵の出）と、止まっていた輪郭の一斉の変化（字幕の切り替わり）。"""
    n = len(gray)
    step = max(1, round(fps / 30))
    base_n = max(3, round(0.25 * fps))
    merge_n = max(1, round(MERGE_SEC * fps))
    pop_n = round(POP_SEC * fps)
    found: list[tuple[int, int, bool]] = []   # (頭, 落ち着き, カット)
    soft: set[int] = set()
    rises = _rises(frac, ONSET_MIN, ONSET_RATIO, base_n)
    for f in rises:
        found.append((f, f, _cut(gray[max(0, f - step)], gray[min(f + step, n - 1)])))
    if persist is None:
        persist = persist_fraction(gray, fps)
    for f in _rises(persist, PERSIST_MIN, PERSIST_RATIO, base_n):
        # ポップ・スライドは止まったコマで見つかるので、頭はその前の全体の変化の跳ね上がり（無ければ止まったコマ）
        before = [r for r in rises if f - pop_n <= r <= f]
        found.append((max(before) if before else f, f, False))
    found += [(f, f, False) for f in _rises(vanish_fraction(gray, fps), VANISH_MIN, PERSIST_RATIO, base_n)]
    near = round(ARRIVE_BACK * fps)
    for a, f in _peaks(arrive_fraction(gray, fps), ARRIVE_MIN, near):
        a = max(0, a - round(ARRIVE_LEAD * fps))
        if not any(s - merge_n <= f <= e + near for s, e, _ in found):   # ほかで見つけた出来事が落ち着く所は数えない
            found.append((a, a, False))
            soft.add(a)
    found.sort()
    out: list[Event] = []
    for onset, settle, cut in found:
        if out and onset - out[-1].settle <= merge_n:   # 同じ時に出たカットと字幕、数コマに分かれた切り替えは 1 つ
            last = out[-1]
            last.settle, last.cut = max(last.settle, settle), last.cut or cut
            last.onset = min(last.onset, onset)
            continue
        out.append(Event(onset, settle, 0.0, cut, soft=onset in soft))
    for e in out:
        e.peak = float(frac[e.onset:e.settle + 1].max())
    return out


def _sobel(g: np.ndarray) -> np.ndarray:
    import cv2
    gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)
    return np.sqrt(gx * gx + gy * gy) / 4


def inky(img: np.ndarray) -> np.ndarray:
    """濃い黒・白・鮮やかな色の画素（字幕の縁と地、絵の線に多く、マイクラの録画の中間の色に少ない）。"""
    import cv2
    hsv = cv2.cvtColor(img, cv2.COLOR_RGB2HSV)
    g = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)
    return (g < 45) | ((g > 215) & (hsv[..., 1] < 50)) | ((hsv[..., 1] > 170) & (hsv[..., 2] > 150))


def element_mask(before: np.ndarray, after: np.ndarray, later: np.ndarray) -> np.ndarray:
    """出来事の前のコマ・現れたあとのコマ・その少しあとのコマ（どれも色）から、新しく現れて止まっている重ね物の画素。"""
    import cv2
    a = after.astype(np.int16)
    change = np.abs(a - before).max(axis=2) > ELEM_CHANGE
    stable = np.abs(a - later).max(axis=2) < ELEM_STABLE
    g = cv2.cvtColor(after, cv2.COLOR_RGB2GRAY)
    edges = cv2.dilate((_sobel(g) > EDGE_LEVEL).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    near_ink = cv2.dilate(inky(after).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    return change & stable & edges & near_ink


def boxes(mask: np.ndarray) -> list[tuple[tuple[int, int, int, int], np.ndarray]]:
    """印を文字の行・絵の塊にまとめた箱（画素の x0, y0, x1, y1。x1・y1 は含まない）と、その塊の印。"""
    import cv2
    h, w = mask.shape
    m = mask.astype(np.uint8)
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    # 字と字・行と行をつなぐ（字の間は字の幅の半分ほど、行の間は字の高さの 1/3 ほど）
    joined = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((max(3, h // 64), max(5, w // 18)), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(joined, connectivity=8)
    out = []
    for i in range(1, n):
        x, y, bw, bh, area = st[i]
        inside = (lab == i) & (m > 0)
        if inside.sum() < MIN_AREA * h * w or bh < 4:
            continue
        ys, xs = np.nonzero(inside)
        out.append(((int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1), inside))
    return out


def ink(img: np.ndarray, m: np.ndarray) -> float:
    return float(inky(img)[m].mean()) if m.any() else 0.0


def _gone(mask: np.ndarray, before: np.ndarray, after: np.ndarray) -> bool:
    if not mask.any():
        return False
    d = np.abs(after.astype(np.int16) - before).max(axis=2)
    return float((d[mask] > ELEM_CHANGE).mean()) > GONE_FRAC


def _looks(e: Event, nxt: int, v: Video) -> tuple[int, int, int]:
    """重ね物を見るコマ: 出来事の前・現れたあと（ポップが済むよう頭から AFTER_SEC。動きが長ければ落ち着き）・その少しあと。
    どれも次の出来事より前。"""
    last = min(nxt - 1, v.frames - 1)
    after = max(min(max(e.settle + 1, e.onset + round(AFTER_SEC * v.fps)), last), min(e.onset, last))
    later = max(min(after + round(STABLE_SEC * v.fps), last), after)
    return max(0, e.onset - 1), after, later


def _covered(b: Element, a: Element) -> float:
    """b の箱のうち a の箱に入っている割合。"""
    w = min(a.box[2], b.box[2]) - max(a.box[0], b.box[0])
    h = min(a.box[3], b.box[3]) - max(a.box[1], b.box[1])
    return max(0.0, w) * max(0.0, h) / b.area if b.area else 0.0


def _join_settling(events: list[Event], fps: float) -> list[Event]:
    """落ち着いた所だけで見つけた出来事が、直前の出来事の重ね物（まだ大きく薄い・動いている途中）の中に収まっていれば、
    続きとみなして 1 つにまとめる。箱は落ち着いたほうを使う。"""
    out: list[Event] = []
    for e in events:
        p = out[-1] if out else None
        if e.soft and p and p.elements and e.elements and e.onset - p.onset <= SAME_SEC * fps:
            main = max(e.elements, key=lambda b: b.area)
            if max(_covered(main, a) for a in p.elements) >= 0.6:
                p.elements = [a for a in p.elements if not any(max(_covered(b, a), _covered(a, b)) >= 0.5 for b in e.elements)] + e.elements
                continue
        out.append(e)
    return out


def scan(path: Path, out=None) -> Scan:
    v = probe(path)
    gray = read_gray(v)
    if out:
        out(f"走査: {path.name}（{v.width}x{v.height}・{v.fps:g}fps・{v.frames} f）")
    frac = change_fraction(gray, v.fps)
    events = find_events(gray, frac, v.fps)
    look = [_looks(e, events[i + 1].onset if i + 1 < len(events) else v.frames, v) for i, e in enumerate(events)]
    img = read_at(v, [f for x in look for f in x], ELEM_W)
    h = scaled_height(v, ELEM_W)
    for i, e in enumerate(events):
        before, after, later = (img[f] for f in look[i])
        for (x0, y0, x1, y1), m in boxes(element_mask(before, after, later)):
            area = (x1 - x0) * (y1 - y0) / (ELEM_W * h)
            k = ink(after, m)
            if area > BACKGROUND_AREA or k < INK_MIN:
                continue
            e.elements.append(Element((x0 / ELEM_W, y0 / h, x1 / ELEM_W, y1 / h), area, k, i, look[i][1], mask=m))
    sides = {id(e): (img[a], img[b]) for e, (a, b, _) in zip(events, look)}
    events = _join_settling(events, v.fps)
    for i, e in enumerate(events):
        before, after = sides[id(e)]
        for el in e.elements:
            el.born = i
        for j in range(i):   # この出来事で消えた前の重ね物
            for el in events[j].elements:
                if el.gone is None and _gone(el.mask, before, after):
                    el.gone = i
    return Scan(v, frac, events)
