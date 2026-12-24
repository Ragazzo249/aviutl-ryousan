"""参考を測る（フォーマットコピーの段 1）: 参考ショートの URL か mp4 から、写しに要る測りを 1 回で作る（決定 P36〜P39）。

使い方: python -m src.copy_ref <参考の URL か mp4> [-o 出力フォルダ]

1. 取得（URL なら yt-dlp で mp4 を落とす。同じ出力フォルダに既にあれば使い回す）
2. 文字起こし（faster-whisper。語ごとの時刻。src.transcribe）
3. 場面と重ね物の走査（src.copy_scan。字幕・絵の出とカット）と、読み上げの文ごとの時刻と間
4. 動きの追跡（src.motion。出来事の重ね物の動きと、カットのあとの画面全体の動き）
5. 効果音: 候補を拾い（src.sfx_pick）、手持ちの素材と照らす（src.sfx_lib_match）。字幕の出ごとに有無を表にする
   （素材と一致しないだけで「無し」にしない）
6. BGM の特定（src.bgm の identify）
7. 演出の候補（src.effect_detect）と、利用者が 1 回見て決める判定シート（判定シート/判定シート.html）

出力（既定は作業フォルダの copies/<動画の ID かファイル名>/ref/）: 測定.json（あとの段が読む）・測定.md（全部の表）・
文字起こし.json・判定シート/。標準出力は要約の表だけ。経過は標準エラーに 1 段 1 行で出す。
終了コード: 0 = 済んだ、1 = エラー（何も測れていない）。
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config
from .errors import RyousanError
from .console import utf8_console

MEASURE = "測定.json"
TABLES = "測定.md"
WORDS = "文字起こし.json"
SHEET_DIR = "判定シート"
SHEET = "判定シート.html"
SETUP_GUIDE = "「setup して」と頼むと venv に入ります（入れたら Claude Code を開き直す）"
YTDLP_FORMAT = "bv*[vcodec^=avc1][height<=1920]+ba[ext=m4a]/bv*[height<=1920]+ba/b[ext=mp4]/b"
VOICE_NEAR = 0.5         # 出来事の頭からこの秒以内に始まる語を、その出来事の声とする
WORDS_SEC = 1.0          # 表に出す声は、その語の頭からこの秒の間に始まる語まで
TRACE_PER_EVENT = 3      # 1 つの出来事で動きを測る重ね物の数（大きい順）
CAMERA_SEC = 0.75        # カットのあとの画面全体の動きを測る長さ（背景の寄り・引きは数〜30 コマ）
TRACE_WORKERS = 4        # 動きを同時に測る数（1 つで 1080×1920 のコマを数十枚持つので、CPU が多くても増やさない）
MOVE_MIN = {"zoom": 3.0, "x": 3.0, "y": 3.0, "rot": 1.0}
SHEET_CLIP_MAX = 3.0
NO_AUDIO = "なし（音声が無い）"
CLIP_PAD = 0.6


def need() -> None:
    missing = []
    for mod, name in (("numpy", "numpy"), ("cv2", "opencv-python-headless")):
        try:
            __import__(mod)
        except ImportError:
            missing.append(name)
    if missing:
        raise RyousanError(f"{'・'.join(missing)} が入っていないので参考を測れません。{SETUP_GUIDE}")
    from . import transcribe
    transcribe.need()
    gone = [x for x in ("ffmpeg", "ffprobe") if not shutil.which(x)]
    if gone:
        raise RyousanError(f"{'・'.join(gone)} が見つからないので参考を測れません。winget install Gyan.FFmpeg のあと Claude Code を開き直してください")


# --- 取得 ---

def is_url(s: str) -> bool:
    return bool(re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", s.strip()))


def key_of(target: str) -> str:
    from . import bgm
    if is_url(target):
        vid = bgm.video_id(target)
        if not vid:
            raise RyousanError(f"YouTube の動画の URL ではありません: {target}")
        return vid
    return re.sub(r'[\\/:*?"<>|\s]+', "_", Path(target).stem)


def default_out(target: str) -> Path:
    try:
        root = config.workspace_dir()
    except config.ConfigError as e:
        raise RyousanError(f"出力先を決められません（{e}）。-o で出力フォルダを指定してください") from e
    return root / "copies" / key_of(target) / "ref"


def fetch(url: str, out_dir: Path) -> tuple[Path, dict]:
    """URL の参考を out_dir/<ID>.mp4 に落とす。既にあれば使い回す。(mp4, メタデータ)。"""
    from . import titles
    vid = key_of(url)
    mp4, meta = out_dir / f"{vid}.mp4", out_dir / f"{vid}.info.json"
    if mp4.is_file() and meta.is_file():
        return mp4, json.loads(meta.read_text(encoding="utf-8"))
    cmd = titles.ytdlp_command() + ["--no-playlist", "--no-warnings", "-J", "--no-simulate", "-f", YTDLP_FORMAT,
                                    "--merge-output-format", "mp4", "--no-part", "-o", str(out_dir / "%(id)s.%(ext)s"), url]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=600, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise RyousanError("yt-dlp が 600 秒で終わりませんでした（ネットが遅い・つながらない可能性）")
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", errors="replace").strip()
        raise RyousanError(f"参考を取れませんでした: {titles._explain(err)}。yt-dlp: {(err.splitlines() or [''])[-1][-300:]}")
    try:
        info = json.loads(p.stdout.decode("utf-8", errors="replace"))
    except ValueError:
        raise RyousanError("yt-dlp の出力が読めませんでした（yt-dlp が古い可能性。「setup して」で最新に上がります）")
    if not mp4.is_file():
        got = next((f for f in out_dir.glob(f"{vid}.*") if f.suffix.lower() in (".mp4", ".mkv", ".webm")), None)
        raise RyousanError(f"yt-dlp の出力が mp4 ではありません（{got.name if got else '何も無い'}）。ffmpeg を確かめてください")
    keep = {k: info.get(k) for k in ("id", "title", "channel", "channel_id", "uploader", "duration", "view_count",
                                       "upload_date", "webpage_url", "width", "height", "fps", "vcodec", "track", "artist")}
    meta.write_text(json.dumps(keep, ensure_ascii=False, indent=1), encoding="utf-8")
    return mp4, keep


# --- 場面と字幕の出 ---

def where(box) -> str:
    cy = (box[1] + box[3]) / 2
    return "上" if cy < 1 / 3 else "中" if cy < 2 / 3 else "下"


def voice_at(t: float, words: list[dict], segs: list[dict]) -> dict:
    """出来事の頭 t の声: いちばん近い語の頭（VOICE_NEAR 秒以内）と、そこから WORDS_SEC 秒の語（日本語の語は 1〜2 字に
    切れるのでつなぐ）と、その時の文。"""
    near = [k for k, w in enumerate(words) if abs(w["start"] - t) <= VOICE_NEAR]
    k = min(near, key=lambda k: abs(words[k]["start"] - t)) if near else None
    seg = next((s for s in segs if s["start"] - 0.2 <= t < s["end"]), None)
    said = None
    if k is not None:
        w0 = words[k]["start"]
        said = "".join(w["word"] for w in words[k:] if w["start"] < w0 + WORDS_SEC)
    return {"words": said, "word_start": None if k is None else words[k]["start"],
            "line": seg["text"] if seg else None}


def scene_rows(sc) -> list[dict]:
    fps = sc.video.fps
    rows = []
    for n, i in enumerate(sc.key_events(), 1):
        e = sc.events[i]
        t = e.onset / fps
        gone = [f"E{m:02d}" for m, j in enumerate(sc.key_events(), 1) if any(el.gone == i for el in sc.events[j].elements)]
        rows.append({"id": f"E{n:02d}", "event": i, "sec": round(t, 3), "frame": e.onset, "cut": e.cut,
                     "moving_f": e.moving, "elements": [{"box": [round(x, 3) for x in el.box], "where": where(el.box),
                                                          "width_pct": round(el.width * 100, 1),
                                                          "height_pct": round(el.height * 100, 1)} for el in e.elements],
                     "clears": gone})
    return rows


def add_voice(scenes: list[dict], words: list[dict], segs: list[dict], fps: float) -> None:
    """出来事ごとに、頭の時刻の声を付ける。"""
    for r in scenes:
        t = r["sec"]
        v = voice_at(t, words, segs)
        r.update(v, voice_lag_f=None if v["word_start"] is None else round((t - v["word_start"]) * fps, 1))


# --- 読み上げ ---

def voice_rows(words: list[dict], segs: list[dict], scenes: list[dict]) -> list[dict]:
    """読み上げの文ごとの、頭・終わり・次の文までの間と、その間に出た出来事。頭と終わりは文の中の語から取る。"""
    rows = []
    for n, s in enumerate(segs):
        ws = [w for w in words if s["start"] - 0.01 <= w["start"] < s["end"] or (n == len(segs) - 1 and w["start"] >= s["start"])]
        a, b = (ws[0]["start"], ws[-1]["end"]) if ws else (s["start"], s["end"])
        rows.append({"id": f"V{n + 1:02d}", "start": a, "end": b, "sec": round(b - a, 3), "text": s["text"]})
    for r, nxt in zip(rows, rows[1:] + [None]):
        r["gap"] = None if nxt is None else round(nxt["start"] - r["end"], 3)
        r["events"] = [e["id"] for e in scenes if r["start"] - VOICE_NEAR / 2 <= e["sec"] < (nxt["start"] - VOICE_NEAR / 2 if nxt else 1e9)]
    return rows


# --- 動き ---

def _trace(sc, k: int, el):
    """出来事 k で出た重ね物の動き。頭の少し前から、落ち着いた少しあとまで。"""
    from . import motion
    v, e = sc.video, sc.events[k]
    nxt = sc.events[k + 1].onset if k + 1 < len(sc.events) else v.frames
    after = el.look   # 箱を取ったコマを、追う基準にする
    f0 = max(0, e.onset - round(0.1 * v.fps))
    f1 = max(after, min(after + round(0.2 * v.fps), nxt - 1, v.frames - 1))
    box = (el.box[0] * v.width, el.box[1] * v.height, el.width * v.width, el.height * v.height)
    try:
        return motion.trace_element(v.path, after, box, f0, f1)
    except (ValueError, subprocess.CalledProcessError) as ex:
        return {"verdict": f"測れない（{ex}）", "fit": None}


def _camera(sc, k: int):
    """カットのあとの画面全体の動き（背景の寄り・引き・スライド）。カットの次のコマから CAMERA_SEC か次のカットの前まで。"""
    from . import motion
    v, e = sc.video, sc.events[k]
    nxt = next((x.onset for x in sc.events[k + 1:] if x.cut), v.frames)
    f0 = min(e.settle + 1, v.frames - 1)
    f1 = min(f0 + round(CAMERA_SEC * v.fps), nxt - 1, v.frames - 1)
    if f1 - f0 < 3:
        return {"verdict": "測れない（カットの間が短い）", "fit": None}
    boxes = [(el.box[0] * v.width, el.box[1] * v.height, el.width * v.width, el.height * v.height) for el in e.elements]
    try:
        return motion.trace_camera(v.path, f0, f1, exclude=boxes)
    except (ValueError, subprocess.CalledProcessError) as ex:
        return {"verdict": f"測れない（{ex}）", "fit": None}


def _steps(v: list[float], rel: bool, unit: str) -> str:
    """中間点の値を短く: 続けて同じ値を 1 つにし、5 つ以上なら頭・山（頭からいちばん離れた値）・終わり。"""
    base = v[0] if rel else 0.0
    seq = []
    for x in v:
        r = round(x - base)
        if not seq or seq[-1] != r:
            seq.append(r)
    if len(seq) > 4:
        peak = max(seq[1:-1], key=lambda r: abs(r - seq[0]))
        seq = [seq[0], peak, seq[-1]] if abs(peak - seq[0]) > abs(seq[-1] - seq[0]) else [seq[0], seq[-1]]
    fmt = (lambda r: f"{r:+d}") if rel else (lambda r: f"{r:d}")
    return "→".join(fmt(r) for r in seq) + unit


def describe_fit(res: dict, fps: float, onset: int) -> tuple[bool | None, str]:
    fit = res.get("fit")
    if not fit:
        return None, res.get("verdict") or "測れない"
    if not fit["moves"]:
        return False, "動きなし"
    vals = fit["values"]
    parts = []
    for p, label, unit in (("zoom", "拡大率", "%"), ("x", "X", " px"), ("y", "Y", " px"), ("rot", "回転", "°")):
        v = vals.get(p)
        if not v or max(v) - min(v) < MOVE_MIN[p]:
            continue
        parts.append(f"{label} {_steps(v, p in ('x', 'y'), unit)}")
    spans = "・".join(f"{(a - onset) / fps:+.2f}〜{(b - onset) / fps:+.2f} 秒（{b - a} f）" for a, b in fit["moves"])
    kinds = "・".join(sorted({k for k in fit["kinds"].values()}))
    return True, f"{spans}: {'、'.join(parts) or '小さな動き'}（{kinds}）"


def appear_frame(res: dict, anchor: int) -> int | None:
    """重ね物がはっきり見えた最初のコマ: 箱を取ったコマ anchor から前へ、追えたまま途切れない最初のコマ。
    出来事の頭と合わせて 2 つ出す。一瞬で切り替わる字幕は頭が正しく、薄く大きく出る間を追えないのでこちらは遅れる。前の字幕が
    縮んで消えてから出る字幕は、頭が消え始めの時刻になり、こちらが正しい。"""
    fr, ok = res.get("frames"), res.get("ok")
    if not fr or not fr[0] <= anchor <= fr[-1] or not ok[anchor - fr[0]]:
        return None
    a = anchor - fr[0]
    while a > 0 and ok[a - 1]:
        a -= 1
    return fr[a]


def motion_rows(sc, scenes: list[dict], log) -> list[dict]:
    """重ね物と、カットのあとの画面の動き。scenes の重ね物に、はっきり見えた時刻（appear）も書き足す。"""
    import cv2
    fps = sc.video.fps
    todo = []
    for r in scenes:
        e = sc.events[r["event"]]
        if e.cut:
            todo.append(("camera", r, None))
        for k in sorted(range(len(e.elements)), key=lambda k: -e.elements[k].area)[:TRACE_PER_EVENT]:
            todo.append(("element", r, k))
    if todo:
        log(f"動きを測ります（重ね物 {sum(1 for x in todo if x[0] == 'element')}・カットのあとの画面 "
            f"{sum(1 for x in todo if x[0] == 'camera')}）")
    def measure(x):
        what, r, k = x
        return _camera(sc, r["event"]) if what == "camera" else _trace(sc, r["event"], sc.events[r["event"]].elements[k])

    threads = cv2.getNumThreads()
    cv2.setNumThreads(1)   # 何件も同時に測るので、1 件は 1 スレッドで済ませる（速く、ほかの作業の邪魔も小さい）
    try:
        with ThreadPoolExecutor(max(1, min(TRACE_WORKERS, (os.cpu_count() or 2) // 2))) as ex:
            found = list(ex.map(measure, todo))
    finally:
        cv2.setNumThreads(threads)
    for r in scenes:
        r["appear"] = None
        for el in r["elements"]:
            el["appear"] = None
    rows = []
    for (what, r, k), res in zip(todo, found):
        e = sc.events[r["event"]]
        if what == "camera":
            moved, text = describe_fit(res, fps, e.settle + 1)
            target = "カットのあとの画面（背景）"
        else:
            el = e.elements[k]
            f = appear_frame(res, el.look)
            if f is not None:
                r["elements"][k]["appear"] = round(f / fps, 3)
                if r["appear"] is None:   # todo は大きい順なので、いちばん大きい重ね物の時刻になる
                    r["appear"] = round(f / fps, 3)
            moved, text = describe_fit(res, fps, e.onset)
            target = f"重ね物 {where(el.box)}（幅 {el.width * 100:.0f}%）"
        rows.append({"event": r["id"], "sec": r["sec"], "what": what, "target": target, "moved": moved, "text": text,
                     "keys": (res.get("fit") or {}).get("keys"), "values": (res.get("fit") or {}).get("values"),
                     "kinds": (res.get("fit") or {}).get("kinds"), "moves": (res.get("fit") or {}).get("moves"),
                     "segment_kinds": (res.get("fit") or {}).get("segment_kinds"),
                     "frames": res.get("frames"), "ok": res.get("ok"), "series": res.get("series")})
    return rows


# --- 効果音 ---

def _mc_catalog() -> Path | None:
    from . import mc_sounds
    try:
        p = mc_sounds.default_catalog()
    except config.ConfigError:
        return None
    return p if p.is_file() else None


def _cache_dir() -> Path | None:
    try:
        return config.out_dir() / "sfx_lib"
    except config.ConfigError:
        return None


def has_audio(mp4: Path) -> bool:
    p = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0",
                        str(mp4)], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return bool(p.stdout.strip())


def sfx_measure(mp4: Path, scenes: list[dict], out_dir: Path, log, audio: bool = True) -> dict:
    from . import sfx_lib_match as L
    from . import sfx_pick as P
    from .mc_sounds import load_catalog
    notes = []
    if not audio:
        rows = [{"id": r["id"], "sec": r["sec"], "verdict": NO_AUDIO, "has": False, "onset": None, "lag_f60": None,
                 "material": None, "candidates": [], "basis": ["動画に音声が無い"], "family": None, "near_mc": []}
                for r in scenes]
        return {"by_event": rows, "candidates": [], "matches": [], "near": [], "rise_threshold_db": None,
                "beat_sec": None, "materials": 0, "notes": []}
    x = L.decode(mp4)
    catalog = _mc_catalog()
    try:
        packs = config.packs()
    except config.ConfigError:
        packs = []
    try:
        local, local_bgm = config.local_audio("se_dirs"), config.local_audio("bgm_dirs")
    except config.ConfigError:
        local, local_bgm = [], []
    src = L.sources(catalog, packs, local, local_bgm)
    if not src:
        notes.append("照らす素材が無い（パックの効果音も、取り出した Minecraft の音も、手持ちの効果音のフォルダも見つからない）。"
                     "素材との一致は測っていない")
    index = L.load_index(src, _cache_dir()) if src else None
    if index:
        mine, short = {str(f) for _, f in local}, {str(f) for _, f in local_bgm}
        log(f"照らす素材 {len(index['names'])}（うち手持ちの効果音のフォルダ {len(mine)} ファイル・"
            f"{sum(p in mine for p in index['paths'])} 個、BGM のフォルダの短い音 {sum(p in short for p in index['paths'])} 個）")
    times = [r["sec"] for r in scenes]
    cands, ctx = P.analyze(x, times, index)
    lo, hi = P.WINDOW
    outside = [c for c in cands if not any(lo <= c["t"] - t <= hi for t in times) and c["verdict_tool"] != P.BGM]
    cat = load_catalog(catalog) if catalog else None
    by_event = P.event_rows(times, cands, ctx["matches"])
    lib = P.library(cat, _cache_dir()) if cat else None
    if not cat:
        notes.append("Minecraft の音のカタログが無いので、近い音は選んでいない（「setup して」で取り出せる）")
    clips = out_dir / "効果音"
    if clips.exists():
        shutil.rmtree(clips)
    for r, s in zip(by_event, scenes):
        r["id"] = s["id"]
        c = next((c for c in cands if c["id"] in r["candidates"]), None)
        r["family"], r["near_mc"] = None, []
        if r["has"] or c:   # 根拠の無い所を測ると声の頭を測ってしまう
            t0 = r["onset"] if r["onset"] is not None else r["sec"]
            m, f, _ = P.measure_at(ctx["z"], t0, (c["end"] - c["t"]) if c else P.DEFAULT_SEC)
            r["family"] = m.get("family")
            r["near_mc"] = [n["name"] for n in P.nearest(f, m["family"], lib, cat, 3)] if f is not None and lib else []
        if r["has"] is None:
            clips.mkdir(parents=True, exist_ok=True)
            if P.cut_clip(mp4, r["sec"], clips / f"{r['id']}.wav"):
                r["clip"] = f"効果音/{r['id']}.wav"
    for c in cands:
        c["outside"] = c in outside
    return {"by_event": by_event, "candidates": cands, "matches": ctx["matches"], "near": ctx["near"],
            "rise_threshold_db": ctx["thr"], "beat_sec": ctx["beat_sec"], "materials": len(index["names"]) if index else 0,
            "notes": notes}


# --- BGM ---

def bgm_measure(target: str, mp4: Path, info: dict | None, audio: bool = True) -> dict:
    from . import bgm
    if not audio:
        return {"status": "音声が無い"}
    try:
        if is_url(target):
            rec = bgm.identify(target, ytdlp=lambda url, tmp: (info or {}, mp4))
        else:
            rec = bgm.identify(str(mp4))
    except config.ConfigError as e:
        return {"status": "測っていない", "note": f"BGM の特定は作業フォルダに記録を書くので、作業フォルダが要る（{e}）"}
    except RyousanError as e:
        return {"status": "失敗", "note": str(e)}
    song = rec.get("song") or {}
    cls = rec.get("classification") or {}
    return {"status": cls.get("status") or ("特定" if song else "不明"), "title": song.get("title"),
            "artist": song.get("artist"), "by": song.get("by") or song.get("source"), "note": cls.get("reason"),
            "distributors": [d.get("name") or d.get("id") for d in cls.get("distributors", [])],
            "record": rec.get("record"), "notes": rec.get("notes", []),
            "local": {k: m[k] for k in ("use", "path", "title", "hits", "of")} if (m := (rec.get("local") or {}).get("match")) else None}


# --- 演出 ---

def effect_rows(doc: dict, motions: list[dict]) -> list[dict]:
    """演出の検出器の結果 doc と、カットのあとの背景の動きから、判定シートに出す候補。"""
    out = []
    for e in doc["events"]:
        if e["origin"] == "録画の中" or (e["kind"] == "切り替え" and e["sub"] == "カット"):   # ただのカットは場面の表にある
            continue
        out.append({"kind": e["kind"], "sub": e["sub"], "t0": round(e["t0"], 3), "t1": round(e["t1"], 3),
                    "strength": e["strength"], "origin": e["origin"], "why": e["why"], "by": "検出器"})
    # YMM4 版の写しで、背景の引き・スライドを録画のカメラの動きと見て写さなかった。編集か録画かは人が決める
    for m in motions:
        if m["what"] == "camera" and m["moved"]:
            a, b = m["moves"][0][0], m["moves"][-1][1]
            fps = doc["fps"]
            out.append({"kind": "背景の動き", "sub": "編集か録画か", "t0": round(a / fps, 3), "t1": round(b / fps, 3),
                        "strength": "-", "origin": "不明", "why": m["text"], "by": "動きの追跡"})
    out.sort(key=lambda r: r["t0"])
    for n, r in enumerate(out, 1):
        r["id"] = f"C{n:02d}"
    return out


# --- 判定シート ---

CSS = """
:root{--bg:#fafafa;--fg:#222;--card:#fff;--line:#ddd;--sub:#666}
@media (prefers-color-scheme: dark){:root{--bg:#1b1b1b;--fg:#eee;--card:#262626;--line:#444;--sub:#aaa}}
body{background:var(--bg);color:var(--fg);font-family:"Yu Gothic UI",sans-serif;margin:16px}
.c{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px;margin:0 0 16px}
.row{display:flex;gap:6px;overflow-x:auto;align-items:flex-start}
.row figure{margin:0;text-align:center;font-size:12px;color:var(--sub)}
.row img{width:160px;display:block;cursor:zoom-in}
video{width:240px}
.q{margin-top:8px;display:flex;gap:16px;flex-wrap:wrap}
textarea{width:100%;max-width:640px}
h2{font-size:17px;margin:0 0 6px}.sub{color:var(--sub);font-size:13px}
"""

JS = """
const KEY=document.body.dataset.key;
function load(){try{return JSON.parse(localStorage.getItem(KEY)||'{}')}catch(e){return {}}}
function save(s){try{localStorage.setItem(KEY,JSON.stringify(s))}catch(e){}}
function init(){const s=load();document.querySelectorAll('[data-id]').forEach(el=>{
  const id=el.dataset.id,f=el.dataset.f,v=(s[id]||{})[f];
  if(el.type==='radio'){if(v===el.value)el.checked=true;el.onchange=()=>{const t=load();t[id]=t[id]||{};t[id][f]=el.value;save(t)}}
  else{if(v)el.value=v;el.oninput=()=>{const t=load();t[id]=t[id]||{};t[id][f]=el.value;save(t)}}});
 document.querySelectorAll('button[data-rate]').forEach(b=>b.onclick=()=>{const v=b.closest('.c').querySelector('video');v.playbackRate=+b.dataset.rate;v.play()});
 document.querySelectorAll('.row img').forEach(i=>i.onclick=()=>window.open(i.src));}
function copyAll(){const s=load();const ids=[...document.querySelectorAll('.c[data-cid]')].map(e=>e.dataset.cid);
 const t=['id\\tある\\t写す\\tメモ',...ids.map(i=>[i,(s[i]||{}).has||'',(s[i]||{}).copy||'',((s[i]||{}).memo||'').replace(/\\s+/g,' ')].join('\\t'))].join('\\n');
 const shown=()=>{const o=document.getElementById('out');o.value=t;o.hidden=false;o.select();
  document.getElementById('msg').textContent='コピーできなかったので、下の枠の中を選んでコピーしてください'};
 if(!navigator.clipboard){shown();return}
 navigator.clipboard.writeText(t).then(()=>{document.getElementById('msg').textContent='コピーしました（'+ids.length+' 件）'},shown)}
window.onload=init;
"""


def _frame(mp4: Path, t: float, out: Path, width: int = 270) -> bool:
    p = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{max(0.0, t):.3f}", "-i", str(mp4), "-frames:v", "1",
                        "-vf", f"scale={width}:-2", "-q:v", "4", str(out)], capture_output=True, stdin=subprocess.DEVNULL)
    return p.returncode == 0 and out.is_file()


def _clip(mp4: Path, t0: float, t1: float, out: Path) -> bool:
    s = max(0.0, t0 - CLIP_PAD)
    dur = min(t1, t0 + SHEET_CLIP_MAX) + CLIP_PAD - s
    p = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{s:.3f}", "-i", str(mp4), "-t", f"{dur:.3f}",
                        "-vf", "scale=540:-2", "-c:v", "libx264", "-crf", "22", "-preset", "veryfast", "-c:a", "aac",
                        "-b:a", "128k", str(out)], capture_output=True, stdin=subprocess.DEVNULL)
    return p.returncode == 0 and out.is_file()


def _radios(cid: str, field: str, values: tuple[str, ...]) -> str:
    return "".join(f'<label><input type="radio" name="{cid}_{field}" value="{v}" data-id="{cid}" data-f="{field}"> {v}</label>'
                   for v in values)


def write_sheet(mp4: Path, key: str, effects: list[dict], sfx_rows: list[dict], out_dir: Path) -> Path:
    d = out_dir / SHEET_DIR
    if d.exists():
        shutil.rmtree(d)
    media = d / "media"
    media.mkdir(parents=True)
    e = html.escape
    cards = []
    for c in effects:
        figs = []
        for t in sorted({c["t0"], (c["t0"] + c["t1"]) / 2, c["t1"]}):
            name = f"{c['id']}_{t:06.3f}.jpg"
            if _frame(mp4, t, media / name):
                figs.append(f'<figure><img src="media/{name}" alt="{t:.2f} 秒"><figcaption>{t:.2f} 秒</figcaption></figure>')
        vid = f"{c['id']}.mp4"
        video = (f'<div><video src="media/{vid}" controls preload="metadata"></video><br>'
                 '<button data-rate="0.25">1/4 倍</button> <button data-rate="0.5">1/2 倍</button> '
                 f'<button data-rate="1">等倍</button><div class="sub">前後 {CLIP_PAD} 秒つき</div></div>'
                 if _clip(mp4, c["t0"], c["t1"], media / vid) else "")
        cards.append(f"""<div class="c" data-cid="{c['id']}">
<h2>{c['id']}　{c['t0']:.2f}〜{c['t1']:.2f} 秒　{e(c['kind'])}（{e(c['sub'])}）</h2>
<p class="sub">見つけた道具: {e(c['by'])}・強さ {e(c['strength'])}・由来の見立て {e(c['origin'])}<br>{e(c['why'])}</p>
<div class="row">{video}{''.join(figs)}</div>
<div class="q"><span>編集の演出か:</span>{_radios(c['id'], 'has', ('ある', 'ない', '分からない'))}<span>　親に:</span>{_radios(c['id'], 'copy', ('写す', '写さない', '控えめに'))}</div>
<textarea rows="2" placeholder="メモ" data-id="{c['id']}" data-f="memo"></textarea></div>""")
    sfx_cards = []
    for r in sfx_rows:
        if r["has"] is not None or not r.get("clip"):
            continue
        src = out_dir / r["clip"]
        dst = media / f"{r['id']}.wav"
        shutil.copyfile(src, dst)
        img = f"{r['id']}_sfx.jpg"
        fig = (f'<figure><img src="media/{img}" alt="{r["sec"]:.2f} 秒"><figcaption>{r["sec"]:.2f} 秒</figcaption></figure>'
               if _frame(mp4, r["sec"] + 0.1, media / img) else "")
        sfx_cards.append(f"""<div class="c" data-cid="{r['id']}">
<h2>{r['id']}　{r['sec']:.2f} 秒の字幕・絵の出　{e(r['verdict'])}</h2>
<p class="sub">{e(' ／ '.join(r['basis']))}</p>
<div class="row"><div><audio src="media/{r['id']}.wav" controls preload="none"></audio>
<div class="sub">{r['sec'] - 0.3:.2f} 秒から 1.5 秒（声・BGM も入った音）</div></div>{fig}</div>
<div class="q"><span>効果音が:</span>{_radios(r['id'], 'has', ('ある', 'ない', '分からない'))}</div>
<textarea rows="1" placeholder="メモ（音の感じなど）" data-id="{r['id']}" data-f="memo"></textarea></div>""")
    page = f"""<!doctype html><html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>演出の判定</title><style>{CSS}</style><script>{JS}</script></head><body data-key="copy_ref:{e(key)}">
<h1>参考 {e(key)} の判定シート</h1>
<p class="sub">演出の候補 {len(cards)} 件と、効果音が要確認の字幕の出 {len(sfx_cards)} 件。演出の検出器は誤検出が多いので、
「編集の演出か」と「親に写すか」を決めてください。効果音は声・BGM の入った音のまま聞いて、字幕の出に効果音が足されているかを答えてください。
答えはこのブラウザに残ります。最後に「結果をコピー」を押して、Claude に貼ってください。</p>
<h2>演出の候補</h2>{''.join(cards) or '<p class="sub">候補はありません</p>'}
<h2>効果音（要確認）</h2>{''.join(sfx_cards) or '<p class="sub">要確認の字幕の出はありません</p>'}
<p><button onclick="copyAll()">結果をコピー</button> <span id="msg"></span></p>
<textarea id="out" rows="8" hidden readonly></textarea></body></html>"""
    (d / SHEET).write_text(page, encoding="utf-8")
    return d / SHEET


# --- 表 ---

def _cell(s) -> str:
    return str("" if s is None else s).replace("|", "／").replace("\n", " ")


def to_md(doc: dict) -> str:
    v = doc["video"]
    L = [f"# 参考の測り: {doc['key']}", "", f"- 参考: {doc['mp4']}（{v['width']}x{v['height']}・{v['fps']:g}fps・{v['duration']:.2f} 秒）"]
    if doc.get("info"):
        i = doc["info"]
        L.append(f"- 題: {i.get('title')}（{i.get('channel')}・{i.get('webpage_url')}）")
    L += [f"- {n}" for n in doc["notes"]]
    L += ["", "## 場面と字幕の出", "", "重ね物が出たのは、「秒」から「はっきり見えた」までの間。一瞬で切り替わる字幕は「秒」、前の字幕が縮んで消えてから出る字幕は「はっきり見えた」に近い。", "",
          "| id | 秒 | はっきり見えた | カット | 重ね物（場所・幅%） | 動いた f | 消した出来事 | 声の頭からのずれ（f） | 声（1 秒） | 文 |",
          "|---|---:|---:|---|---|---:|---|---:|---|---|"]
    for r in doc["scenes"]:
        els = "・".join(f"{x['where']} {x['width_pct']:.0f}%" for x in r["elements"]) or "—"
        L.append(f"| {r['id']} | {r['sec']:.2f} | {_cell(r['appear'])} | {'カット' if r['cut'] else ''} | {els} | {r['moving_f']} | "
                 f"{'・'.join(r['clears'])} | {_cell(r['voice_lag_f'])} | {_cell(r['words'])} | {_cell(r['line'])} |")
    L += ["", "## 読み上げ", "", "| id | 頭 | 終わり | 長さ | 次までの間 | この間の出来事 | 文 |", "|---|---:|---:|---:|---:|---|---|"]
    for r in doc["voice"]:
        L.append(f"| {r['id']} | {r['start']:.2f} | {r['end']:.2f} | {r['sec']:.2f} | {_cell(r['gap'])} | {'・'.join(r['events'])} | {_cell(r['text'])} |")
    if not doc["voice"]:
        L.append("| — | | | | | | |")
    s = doc["sfx"]
    L += ["", "## 字幕の出ごとの効果音", "", f"判定: {summary_sfx(s['by_event'])}", "",
          "| id | 秒 | 判定 | 鳴り始め（f、60 fps） | 素材 | 系統 | 近い Minecraft の音 | 根拠 |", "|---|---:|---|---:|---|---|---|---|"]
    for r in s["by_event"]:
        L.append(f"| {r['id']} | {r['sec']:.2f} | {r['verdict']} | {_cell(r['lag_f60'])} | {_cell(r['material'])} | "
                 f"{_cell(r.get('family'))} | {_cell('・'.join(r.get('near_mc') or []))} | {_cell(' ／ '.join(r['basis']))} |")
    out = [c for c in s["candidates"] if c["outside"]]
    L += ["", "## 字幕の出の外の効果音の候補", "", "道具の判定（声の頭も拾う）と、素材の一致。", "",
          "| id | 秒 | 道具の判定 | 素材 | 系統 | 前比 dB | 繰り返し |", "|---|---:|---|---|---|---:|---:|"]
    for c in out:
        L.append(f"| {c['id']} | {c['t']:.2f} | {c['verdict_tool']} | {_cell(c.get('match'))} | "
                 f"{c['family']} | {c['over_pre_db']:+.0f} | {c['repeats']} |")
    if not out:
        L.append("| — | | | | | | |")
    L += ["", "素材との一致（全部）: " + ("、".join(f"{m['t']:.2f} 秒 {m['name']}" for m in s["matches"]) or "なし")]
    if s["near"]:
        L.append("採らなかったが比の大きい一致（耳で確かめる）: " + "、".join(f"{m['t']:.2f} 秒 {m['name']}（比 {m['ratio']}・前後半 {m['halves']}）" for m in s["near"]))
    L += ["", "## 動き", "", "| 出来事 | 秒 | 測った物 | 動き |", "|---|---:|---|---|"]
    for m in doc["motion"]:
        L.append(f"| {m['event']} | {m['sec']:.2f} | {m['target']} | {_cell(m['text'])} |")
    if not doc["motion"]:
        L.append("| — | | | |")
    L += ["", "## 演出の候補（判定シートで人が決める）", "", "| id | 秒 | 種類 | 細目 | 強さ | 由来の見立て | 道具 | 根拠 |",
          "|---|---|---|---|---|---|---|---|"]
    for c in doc["effects"]:
        L.append(f"| {c['id']} | {c['t0']:.2f}〜{c['t1']:.2f} | {c['kind']} | {c['sub']} | {c['strength']} | {c['origin']} | {c['by']} | {_cell(c['why'])} |")
    if not doc["effects"]:
        L.append("| — | | | | | | | |")
    b = doc["bgm"]
    L += ["", "## BGM", "", f"- {bgm_line(b)}"] + [f"- {n}" for n in b.get("notes") or []]
    t = doc["transcript"]
    L += ["", "## 文字起こし", "", f"{t['model']}・{t['device'] or '流していない'}・{len(t['segments'])} 文・{t['words']} 語（語ごとの時刻は {WORDS}）", ""]
    L += [f"- {s['start']:.2f}〜{s['end']:.2f} {s['text']}" for s in t["segments"]] or ["- （声が無い）"]
    return "\n".join(L) + "\n"


def summary_sfx(rows: list[dict]) -> str:
    n = len(rows)
    if not n:
        return "字幕の出が無い"
    mat = sum(r["verdict"] == "あり（素材）" for r in rows)
    none = sum(r["has"] is False for r in rows)
    ask = n - mat - none
    return (f"字幕の出 {n} のうち あり（素材と一致）{mat}・要確認 {ask}・なし {none}"
            f" → あり＋要確認 {100 * (mat + ask) / n:.0f}%（あり {100 * mat / n:.0f}%）")


def bgm_line(b: dict) -> str:
    loc = f"。手持ちの曲 {b['local']['use']}（{b['local']['hits']}/{b['local']['of']} 窓）" if b.get("local") else ""
    if b.get("title"):
        return (f"{b['title']} / {b.get('artist') or '?'}（{b['status']}" + (f"・配布元 {'・'.join(b['distributors'])}" if b.get("distributors") else "")
                + "）" + loc)
    return f"{b['status']}" + (f"（{b['note']}）" if b.get("note") else "") + loc


# --- 本体 ---

def _stamped(log):
    t0 = [time.time()]

    def f(s: str) -> None:
        now = time.time()
        log(f"[{now - t0[0]:5.0f} 秒] {s}")
    return f


def speech(mp4: Path, out_dir: Path, log) -> dict:
    """文字起こし。いちばん長くかかり、同じ動画なら同じ結果なので、出力フォルダに残した物があれば使い回す。"""
    from . import transcribe
    st = mp4.stat()
    stamp = {"model": transcribe.MODEL, "size": st.st_size, "mtime_ns": st.st_mtime_ns}
    p = out_dir / WORDS
    try:
        old = json.loads(p.read_text(encoding="utf-8"))
        if old.get("stamp") == stamp:
            log("文字起こしは前に作った物を使います")
            return old
    except (OSError, ValueError, AttributeError):
        pass
    tr = {**transcribe.transcribe(mp4, out=log), "stamp": stamp}
    p.write_text(json.dumps(tr, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"文字起こしが済みました（{tr['device'] or '無音'}・{tr['sec']:.0f} 秒）")
    return tr


def run(target: str, out_dir: Path, log=lambda s: print(s, file=sys.stderr, flush=True)) -> tuple[dict, str]:
    need()
    from . import copy_scan as S
    from . import effect_detect, transcribe
    t_start = time.time()
    log = _stamped(log)
    out_dir.mkdir(parents=True, exist_ok=True)
    info = None
    key = key_of(target)
    if is_url(target):
        log("参考を落とします（yt-dlp）")
        mp4, info = fetch(target, out_dir)
    else:
        mp4 = Path(target).resolve()
        if not mp4.is_file():
            raise RyousanError(f"参考の動画がありません: {mp4}")
    v = S.probe(mp4)
    notes = []
    if v.height <= v.width:
        notes.append(f"縦長でない（{v.width}x{v.height}）。ショートの写しの前提から外れるので、配置の割合は参考の画面に対する値として読む")
    audio = has_audio(mp4)
    ex = ThreadPoolExecutor(3)   # 互いの結果を使わない測りは同時に流す。BGM の特定はほとんどが通信の待ち
    try:
        log("文字起こし（faster-whisper）・演出の候補・BGM の特定・場面と重ね物を同時に測ります")
        said = ex.submit(speech, mp4, out_dir, log) if audio else None
        song = ex.submit(bgm_measure, target, mp4, info, audio)
        fx = ex.submit(effect_detect.run, mp4)
        sc = S.scan(mp4)
        tr = said.result() if said else None
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    if tr is None:
        notes.append("動画に音声が無い（文字起こし・効果音・BGM は測っていない）")
        tr = {"model": transcribe.MODEL, "device": None, "sec": 0.0, "words": [], "segments": [], "dropped": []}
        (out_dir / WORDS).write_text(json.dumps(tr, ensure_ascii=False, indent=1), encoding="utf-8")
    if audio and not tr["words"]:
        notes.append("声が無い（文字起こし 0 語）" + (f"。{tr['note']}" if tr.get("note") else ""))
    if tr["dropped"]:
        notes.append("声ではないとみて文字起こしから落とした所: " + "、".join(f"{d['start']:.1f}〜{d['end']:.1f} 秒「{d['text'][:20]}」" for d in tr["dropped"]))
    scenes = scene_rows(sc)
    motions = motion_rows(sc, scenes, log)
    add_voice(scenes, tr["words"], tr["segments"], v.fps)
    voice = voice_rows(tr["words"], tr["segments"], scenes)
    log("効果音")
    sfx = sfx_measure(mp4, scenes, out_dir, log, audio)
    notes += sfx.pop("notes")
    log("BGM と演出の結果を待っています")
    bgm = song.result()
    effects = effect_rows(fx.result(), motions)
    log("判定シートを作っています")
    sheet = write_sheet(mp4, key, effects, sfx["by_event"], out_dir)
    doc = {"version": 1, "key": key, "target": target, "mp4": str(mp4), "info": info,
           "video": {"width": v.width, "height": v.height, "fps": v.fps, "frames": v.frames, "duration": round(v.duration, 3)},
           "notes": notes,
           "transcript": {"model": tr["model"], "device": tr["device"], "words": len(tr["words"]),
                          "segments": tr["segments"], "file": WORDS},
           "scenes": scenes, "voice": voice, "motion": motions, "sfx": sfx, "bgm": bgm, "effects": effects,
           "sheet": str(sheet.relative_to(out_dir)), "sec": round(time.time() - t_start, 1)}
    (out_dir / MEASURE).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    (out_dir / TABLES).write_text(to_md(doc), encoding="utf-8")
    return doc, summary(doc, out_dir)


def voice_line(rows: list[dict]) -> str:
    if not rows:
        return "声が無い"
    gaps = sorted(r["gap"] for r in rows if r["gap"] is not None)
    return f"{len(rows)} 文・声の合計 {sum(r['sec'] for r in rows):.1f} 秒" + (f"・文の間の中央値 {gaps[len(gaps) // 2]:.2f} 秒" if gaps else "")


def summary(doc: dict, out_dir: Path) -> str:
    v = doc["video"]
    sc = doc["scenes"]
    mo = doc["motion"]
    el = [m for m in mo if m["what"] == "element"]
    cam = [m for m in mo if m["what"] == "camera"]
    s = doc["sfx"]
    lines = [f"参考の測り: {out_dir}（{doc['sec']:.0f} 秒）",
             f"  参考: {Path(doc['mp4']).name}（{v['width']}x{v['height']}・{v['fps']:g}fps・{v['duration']:.2f} 秒）", "",
             "| 項目 | 結果 |", "|---|---|",
             f"| 文字起こし | {len(doc['transcript']['segments'])} 文・{doc['transcript']['words']} 語（{doc['transcript']['model']}） |",
             f"| 読み上げ | {voice_line(doc['voice'])} |",
             f"| 場面と字幕の出 | 出来事 {len(sc)}（カット {sum(r['cut'] for r in sc)}） |",
             f"| 字幕の出ごとの効果音 | {summary_sfx(s['by_event'])} |",
             f"| 効果音の候補（字幕の出の外） | {sum(c['outside'] for c in s['candidates'])}（素材の一致は全部で {len(s['matches'])}、"
             f"照らした素材 {s['materials']}） |",
             f"| 動き | 重ね物 {len(el)}（動きあり {sum(m['moved'] is True for m in el)}）・カットのあとの画面 {len(cam)}"
             f"（動きあり {sum(m['moved'] is True for m in cam)}）・測れない {sum(m['moved'] is None for m in mo)} |",
             f"| 演出の候補 | {len(doc['effects'])}（判定シートで見る） |",
             f"| BGM | {bgm_line(doc['bgm'])} |"]
    if doc["notes"]:
        lines += [""] + [f"注意: {n}" for n in doc["notes"]]
    lines += ["", f"全部の表: {out_dir / TABLES}（{MEASURE}・{WORDS} も同じ所）",
              f"判定シート: {out_dir / doc['sheet']}（利用者に 1 回見てもらう）"]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="参考ショートを測る（取得・文字起こし・場面・動き・効果音・BGM・演出）")
    ap.add_argument("target", help="参考の URL か mp4")
    ap.add_argument("-o", "--out", help="出力フォルダ（既定は作業フォルダの copies/<ID>/ref）")
    a = ap.parse_args(argv)
    utf8_console()
    try:
        out_dir = Path(a.out).resolve() if a.out else default_out(a.target)
        _, text = run(a.target, out_dir)
    except RyousanError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    except subprocess.TimeoutExpired as e:
        print(f"エラー: 時間切れ（{e.cmd[0]}）", file=sys.stderr)
        return 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
