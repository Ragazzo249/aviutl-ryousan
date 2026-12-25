"""組み直した `.aup2` を mp4 に書き出して検査する（決定 P8・P16・P17）。

使い方: python -m src.export <組み直した>.aup2 [-o <出力.mp4>] [--scene <シーン名>] [--workers <数>] [--json]

書き出し専用の AviUtl2 を起動してファイルを開き、AviUtl2 MCP で全フレームを描いて ffmpeg に流す。長い動画は区間に分け、
AviUtl2 を最大 3 つ同時に動かす（決定 P35）。描けた区間は作業フォルダに残し、途中で止まったら同じコマンドで続きから描く（決定 P50）。
利用者が開いている AviUtl2 には触らない。音声は .aup2 から ffmpeg で混ぜる（src.audio）。
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from . import audio, aup2, aviutl, config, credits, export_log, filelock
from .errors import RyousanError
from .mcp import McpClient, McpError

READY_TIMEOUT = 90
BUSY_RETRIES = 10
# 同時に動かす AviUtl2 の数（決定 P35）。1 つで、メモリを 2 GB ほど使う（AviUtl2・MCP のサーバー）
MAX_WORKERS = 3
MIN_FRAMES = 300
CPUS_PER_WORKER = 4
GB_PER_WORKER = 2.5
KEEP_FREE_GB = 2.0
# 区間は CHUNK フレームまで。数は 1〜3 のどれでも等分できる 6 の倍数にする（決定 P50）
CHUNK = 1500
CHUNKS_STEP = 6
KEEP_DAYS = 7
# 何も書かないと ffmpeg は BT.601 で変換し、HD の動画を BT.709 とみなす再生側で色がずれる（赤 e4555a が f06257 になる。決定 P42）
COLOR_ARGS = ("-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,"
              "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709",      # PNG の sRGB の印が残ると、上の -color_trc が効かない
              "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709")
X264_ARGS = ("-c:v", "libx264", "-preset", "medium", "-crf", "18")


class ExportError(RyousanError):
    pass


@dataclass
class Target:
    path: Path
    doc: aup2.Document
    scene: int
    scene_name: str
    rate: Fraction
    width: int
    height: int
    frames: int


@dataclass
class Report:
    mp4: Path
    frames: int
    seconds: float
    checks: list[tuple[str, bool, str]]

    @property
    def ok(self) -> bool:
        return all(ok for _, ok, _ in self.checks)


def target(path: Path, scene_name: str | None = None) -> Target:
    doc = aup2.load(path)
    scenes = doc.scenes()
    if scene_name is not None:
        hits = [sid for sid, s in scenes.items() if s.get("name") == scene_name]
        if not hits:
            raise ExportError(f"シーン {scene_name!r} がありません")
        sid = hits[0]
    else:
        sid = int(doc.section("project").get("display.scene") or 0)
        if sid not in scenes:
            raise ExportError("どのシーンを書き出すか分かりません（--scene で名前を指定してください）")
    s = scenes[sid]
    objects = doc.objects(sid)
    if not objects:
        raise ExportError(f"シーン {s.get('name')!r} にオブジェクトがありません")
    rate = Fraction(s.require("video.rate", "書き出す .aup2")) / Fraction(s.get("video.scale") or "1")
    return Target(path.resolve(), doc, sid, s.get("name") or "", rate, int(s.require("video.width", "書き出す .aup2")),
                  int(s.require("video.height", "書き出す .aup2")), max(o.end for o in objects) + 1)


def _tie_to_me(p: subprocess.Popen) -> int | None:
    """このプログラムが強制終了されたら、p も閉じられるようにする（Windows のジョブ）。戻り値はジョブのハンドルで、終わるまで閉じない。"""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes as w

    class Basic(ctypes.Structure):
        _fields_ = [("process_time", ctypes.c_longlong), ("job_time", ctypes.c_longlong), ("flags", w.DWORD), ("min_ws", ctypes.c_size_t),
                    ("max_ws", ctypes.c_size_t), ("active", w.DWORD), ("affinity", ctypes.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("basic", Basic), ("io", ctypes.c_ulonglong * 6), ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                    ("peak_process", ctypes.c_size_t), ("peak_job", ctypes.c_size_t)]
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = w.HANDLE
    k.CreateJobObjectW.argtypes = [w.LPVOID, w.LPCWSTR]
    k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD]
    k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    job = k.CreateJobObjectW(None, None)
    info = Extended()
    info.basic.flags = 0x2000                            # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if job and k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):      # 9 = ExtendedLimitInformation
        k.AssignProcessToJobObject(job, int(p._handle))
    return job


class AviUtlProcess:
    """書き出し専用に起動した AviUtl2。閉じるのは自分で起動したものだけ。"""

    def __init__(self, exe: Path, project: Path):
        try:
            self.p = subprocess.Popen([str(exe), str(project)])
        except OSError as e:
            raise ExportError(f"AviUtl2 を起動できません: {e}") from e
        self.pid = self.p.pid
        self.job = _tie_to_me(self.p)

    def close(self) -> None:
        if self.p.poll() is not None:
            return
        subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                        f"$p = Get-Process -Id {self.pid} -ErrorAction SilentlyContinue; if ($p) {{ [void]$p.CloseMainWindow() }}"],
                       capture_output=True)
        try:
            self.p.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.p.kill()


def _same_path(a: str, b: Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(str(b))


def wait_instance(client: McpClient, pid: int, project: Path, timeout: float = READY_TIMEOUT) -> tuple[str, int | None]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        st, _ = client.call("aviutl_get_status")
        for inst in st.get("instances") or []:
            # state は 1 つだけなら ready、複数なら available になる。状態ではなく開いているファイルで決める
            if inst.get("processId") == pid:
                try:
                    pr, _ = client.call("aviutl_get_project", {"instanceId": inst["instanceId"]})
                except McpError:
                    break
                if pr.get("path") and _same_path(pr["path"], project):
                    return inst["instanceId"], pr.get("currentSceneId")
        time.sleep(1)
    raise ExportError(f"起動した AviUtl2 に {timeout} 秒たっても MCP でつながりません（AviUtl2 MCP のブリッジを確かめてください）")


def render_frame(client: McpClient, inst: str, t: Target, frame: int) -> bytes:
    for attempt in range(BUSY_RETRIES):
        try:
            data, images = client.call("aviutl_render_preview", {
                "instanceId": inst, "sceneId": t.scene, "frame": frame + 1,
                "maxWidth": t.width, "maxHeight": t.height})
        except McpError as e:
            if "busy" in str(e) and attempt + 1 < BUSY_RETRIES:
                time.sleep(0.3)
                continue
            raise
        if not images:
            raise ExportError(f"{frame + 1} フレーム目の絵が返ってきません")
        if (data.get("width"), data.get("height")) != (t.width, t.height):
            raise ExportError(f"{frame + 1} フレーム目の大きさが {data.get('width')}×{data.get('height')} です"
                              f"（シーンは {t.width}×{t.height}）")
        return images[0]
    raise ExportError("描画が混んでいて進みません")


def encoder(t: Target, out: Path, ffmpeg: str) -> subprocess.Popen:
    """1 区間の映像だけの mp4。どの区間も同じ設定にし、あとで符号化し直さずにつなぐ。"""
    rate = f"{t.rate.numerator}/{t.rate.denominator}"
    args = [ffmpeg, "-v", "error", "-y", "-f", "image2pipe", "-c:v", "png", "-framerate", rate, "-i", "-",
            *COLOR_ARGS, *X264_ARGS, "-r", rate, str(out)]
    return subprocess.Popen(args, stdin=subprocess.PIPE, stderr=subprocess.PIPE)


def join(t: Target, segments: list[Path], audio_wav: Path, out: Path, ffmpeg: str) -> None:
    listing = segments[0].with_name("segments.txt")
    listing.write_text("".join(f"file '{p.name}'\n" for p in segments), encoding="utf-8")
    r = subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-i", str(audio_wav),
                        "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                        "-t", f"{t.frames / t.rate:.6f}", "-movflags", "+faststart", str(out)],
                       capture_output=True, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise ExportError("映像と音声をつなげません: " + r.stderr.decode("utf-8", "replace").strip()[-300:])


def free_memory_gb() -> float | None:
    if os.name != "nt":
        return None
    import ctypes

    class Status(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
            (n, ctypes.c_ulonglong) for n in ("total", "avail", "total_page", "avail_page", "total_virtual", "avail_virtual", "ext")]
    st = Status(length=ctypes.sizeof(Status))
    return st.avail / 1024 ** 3 if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)) else None


def worker_count(frames: int, memory_gb: float | None, cpus: int | None) -> int:
    """同時に動かす AviUtl2 の数。短い動画・空きメモリや CPU の少ない PC では減らす。"""
    n = min(MAX_WORKERS, frames // MIN_FRAMES, (cpus or 1) // CPUS_PER_WORKER)
    if memory_gb is not None:
        n = min(n, int((memory_gb - KEEP_FREE_GB) // GB_PER_WORKER))
    return max(1, n)


def ranges(frames: int, n: int) -> list[range]:
    cuts = [frames * i // n for i in range(n + 1)]
    return [range(a, b) for a, b in zip(cuts, cuts[1:])]


def chunks(frames: int) -> list[range]:
    """描く区間。フレーム数だけで決まるので、続きから描くときに AviUtl2 の数が違っても同じ区切りになる。"""
    return ranges(frames, min(frames, math.ceil(frames / CHUNK / CHUNKS_STEP) * CHUNKS_STEP))


def resume_key(t: Target) -> str:
    """描けた区間を使い回してよい書き出しの鍵。.aup2・素材・書き出しの設定のどれかが変わると、別の鍵になる。"""
    files = []
    for f in credits.files_of_doc(t.doc):
        try:
            st = os.stat(f)
            files.append((f, st.st_size, st.st_mtime_ns))
        except OSError:
            files.append((f, None, None))
    ident = [export_log.sha256(t.path), t.scene, files, COLOR_ARGS, X264_ARGS]
    return hashlib.sha256(json.dumps(ident, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


@contextlib.contextmanager
def part_folder(t: Target):
    """描けた区間の置き場所。書き出せたら消し、途中で止まったら残す。古いものは次の書き出しで片づける。"""
    root = config.out_dir() / "書き出しの途中"
    root.mkdir(parents=True, exist_ok=True)
    key = resume_key(t)
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(filelock.guard(root / key, f"{key}.lock"))
        except RyousanError as e:
            raise ExportError("同じ .aup2 を、ほかで書き出しています。終わるのを待ってください") from e
        for d in root.iterdir():
            if re.fullmatch(r"[0-9a-f]{16}", d.name) and d.name != key and time.time() - d.stat().st_mtime > KEEP_DAYS * 86400:
                shutil.rmtree(d, ignore_errors=True)
        folder = root / key
        folder.mkdir(exist_ok=True)
        try:
            yield folder
        except BaseException:
            for f in folder.iterdir():
                if not re.fullmatch(r"\d+-\d+\.mp4", f.name):
                    with contextlib.suppress(OSError):
                        f.unlink()
            with contextlib.suppress(OSError):
                folder.rmdir()                     # 描けた区間が 1 つも無いときだけ消える
            raise
        shutil.rmtree(folder, ignore_errors=True)
    with contextlib.suppress(OSError):
        (root / f"{key}.lock").unlink()


def inspect(mp4: Path, t: Target, ffprobe: str = "ffprobe", ffmpeg: str = "ffmpeg") -> list[tuple[str, bool, str]]:
    r = subprocess.run([ffprobe, "-v", "error", "-count_packets", "-show_entries",
                        "stream=codec_type,width,height,nb_read_packets:format=duration", "-of", "json", str(mp4)],
                       capture_output=True)
    if r.returncode != 0:
        return [("mp4 を読めるか", False, r.stderr.decode("utf-8", "replace").strip()[:200])]
    info = json.loads(r.stdout)
    v = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    a = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    want = t.frames / t.rate
    dur = float(info["format"].get("duration") or 0)
    checks = [
        ("映像の大きさ", bool(v) and (v["width"], v["height"]) == (t.width, t.height),
         f"{v['width']}×{v['height']}" if v else "映像が無い"),
        ("フレーム数", bool(v) and int(v.get("nb_read_packets") or 0) == t.frames,
         f"{v.get('nb_read_packets') if v else 0}（シーンは {t.frames}）"),
        ("長さ", abs(dur - float(want)) < 0.1, f"{dur:.2f} 秒（シーンは {float(want):.2f} 秒）"),
        ("音声", a is not None, "あり" if a else "無い"),
    ]
    if a is not None:
        r = subprocess.run([ffmpeg, "-v", "info", "-i", str(mp4), "-map", "0:a:0", "-af", "volumedetect", "-f", "null", "-"],
                           capture_output=True)
        text = r.stderr.decode("utf-8", "replace")
        mean = next((float(ln.split("mean_volume:")[1].split("dB")[0]) for ln in text.splitlines() if "mean_volume:" in ln), None)
        checks.append(("無音でないか", mean is not None and mean > -60, f"平均 {mean} dB" if mean is not None else "測れない"))
    return checks


def _stderr(enc: subprocess.Popen) -> str:
    try:
        return enc.stderr.read().decode("utf-8", "replace").strip()[-300:]
    except (OSError, ValueError):
        return "（ffmpeg のエラーを読めません）"


def _stop(enc: subprocess.Popen) -> None:
    """ffmpeg を止めて、パイプを閉じる。閉じるときのエラー（止めたあとのパイプなど）で元のエラーを隠さない。"""
    if enc.poll() is None:
        enc.kill()
    enc.wait()
    for f in (enc.stdin, enc.stderr):
        try:
            if not f.closed:
                f.close()
        except OSError:
            pass


@contextlib.contextmanager
def session(t: Target, launcher, client_factory):
    """書き出し専用の AviUtl2 を 1 つ起動し、(client, instanceId) を渡す。どこで失敗しても閉じる。"""
    proc = launcher()
    try:
        with client_factory() as client:
            inst, current = wait_instance(client, proc.pid, t.path)
            if current != t.scene:
                # 描画は表に出ているシーンにしか効かない
                client.call("aviutl_open_scene", {"instanceId": inst, "sceneId": t.scene})
            yield client, inst
    finally:
        proc.close()


def _render_chunk(t: Target, client, inst: str, frames: range, part: Path, ffmpeg: str, stop: threading.Event, tick) -> None:
    tmp = part.with_suffix(".tmp.mp4")
    enc = encoder(t, tmp, ffmpeg)
    try:
        for f in frames:
            if stop.is_set():
                return
            png = render_frame(client, inst, t, f)
            try:
                enc.stdin.write(png)
            except OSError as err:
                raise ExportError("ffmpeg が止まりました: " + _stderr(enc)) from err
            tick()
        enc.stdin.close()
        if enc.wait() != 0:
            raise ExportError("ffmpeg の書き出しが失敗しました: " + _stderr(enc))
    finally:
        _stop(enc)
    os.replace(tmp, part)


def _render_all(t: Target, folder: Path, ffmpeg: str, launcher, client_factory, workers: int, progress) -> list[Path]:
    """全フレームを区間に分けて同時に描く。描けている区間は飛ばす。1 つでも失敗したら、ほかも止めて最初のエラーを上げる。"""
    parts = [(r, folder / f"{r.start:06d}-{r.stop:06d}.mp4") for r in chunks(t.frames)]
    todo = [p for p in parts if not p[1].is_file()]
    if not todo:
        progress("どの区間も描けているので、つなぐだけにする")
        return [p for _, p in parts]
    left = sum(len(r) for r, _ in todo)
    if left < t.frames:
        progress(f"前に描けた {t.frames - left} フレームを使い、続きから描く")
    # 1 つの AviUtl2 には続きの区間を渡す（録画の頭出しの待ちを増やさない。決定 P35）
    shares = [todo[r.start:r.stop] for r in ranges(len(todo), min(workers, len(todo)))]
    stop, lock = threading.Event(), threading.Lock()
    done, n_open, step, started = 0, 0, max(1, left // 10), time.monotonic()

    def opened():
        nonlocal n_open, started
        with lock:
            n_open += 1
            if n_open == len(shares):
                started = time.monotonic()
                progress(f"AviUtl2 を {len(shares)} つ開いた。{left} フレームを描く")

    def tick():
        nonlocal done
        with lock:
            done += 1
            if done % step == 0:
                progress(f"{done * 100 // left}%（{time.monotonic() - started:.0f} 秒）")

    def run(share):
        try:
            with session(t, launcher, client_factory) as (client, inst):
                opened()
                for frames, part in share:
                    if stop.is_set():
                        return
                    _render_chunk(t, client, inst, frames, part, ffmpeg, stop, tick)
        except BaseException:
            stop.set()
            raise
    with ThreadPoolExecutor(max_workers=len(shares)) as ex:
        futures = [ex.submit(run, s) for s in shares]
        try:
            for fu in as_completed(futures):
                fu.result()
        except BaseException:
            stop.set()  # 中断（Ctrl+C）でも、描いている途中の AviUtl2 を閉じさせる
            raise
    return [p for _, p in parts]


def tools(t: Target):
    """(AviUtl2 を起動する関数, MCP につなぐ関数)。"""
    exe = aviutl.find_exe()
    m = aviutl.mcp_install()
    if exe is None:
        raise ExportError("AviUtl ExEdit2 の本体が見つかりません（setup の点検を見てください）")
    if m.server_script is None:
        raise ExportError("AviUtl2 MCP が入っていません（setup の点検を見てください）")
    return lambda: AviUtlProcess(exe, t.path), lambda: McpClient.for_install(m.server_script, m.instance_dir)


def export(path: Path, out: Path | None = None, scene_name: str | None = None, progress=print,
           launcher=None, client_factory=None, workers: int | None = None) -> Report:
    t = target(path, scene_name)
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise ExportError("ffmpeg・ffprobe が見つかりません（winget install Gyan.FFmpeg のあと開き直す）")
    if out is None:
        of = t.doc.scenes()[t.scene].get("output.file")
        out = Path(of) if of else t.path.with_suffix(".mp4")
    out = out.resolve()
    if launcher is None or client_factory is None:
        real = tools(t)
        launcher, client_factory = launcher or real[0], client_factory or real[1]

    segs, total = audio.plan(t.doc, t.scene, float(t.rate))
    rate = int(t.doc.scenes()[t.scene].get("audio.rate") or audio.SAMPLE_RATE_DEFAULT)
    with part_folder(t) as td:
        wav = td / "audio.wav"
        audio.mix(segs, total, wav, rate, ffmpeg)
        progress(f"音声を混ぜた（{len(segs)} 本）")
        out.parent.mkdir(parents=True, exist_ok=True)
        workers = workers or worker_count(t.frames, free_memory_gb(), os.cpu_count())
        segments = _render_all(t, td, ffmpeg, launcher, client_factory, workers, progress)
        part = out.with_name(out.stem + ".part.mp4")
        try:
            join(t, segments, wav, part, ffmpeg)
            os.replace(part, out)
        finally:
            part.unlink(missing_ok=True)
    note = export_log.append(out, t.path, export_log.sha256(t.path), "src.export")
    if note:
        progress(note)
    return Report(out, t.frames, float(t.frames / t.rate), inspect(out, t, ffprobe, ffmpeg))


def render_report(r: Report) -> str:
    lines = [f"書き出した: {r.mp4}（{r.seconds:.2f} 秒・{r.frames} フレーム）", "", "| 検査 | 結果 | 中身 |", "|---|---|---|"]
    lines += [f"| {name} | {'OK' if ok else 'NG'} | {detail} |" for name, ok, detail in r.checks]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=".aup2 を mp4 に書き出す")
    ap.add_argument("aup2")
    ap.add_argument("-o", "--out")
    ap.add_argument("--scene")
    ap.add_argument("--workers", type=int, choices=range(1, MAX_WORKERS + 1),
                    help="同時に動かす AviUtl2 の数（既定は PC の空きに合わせて 1〜3）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        r = export(Path(a.aup2), Path(a.out) if a.out else None, a.scene,
                   progress=lambda s: print(s, file=sys.stderr, flush=True), workers=a.workers)
    except RyousanError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    if a.json:
        print(json.dumps({"mp4": str(r.mp4), "frames": r.frames, "seconds": r.seconds, "ok": r.ok,
                          "checks": [{"name": n, "ok": ok, "detail": d} for n, ok, d in r.checks]},
                         ensure_ascii=False, indent=2))
    else:
        print(render_report(r))
    return 0 if r.ok else 1


if __name__ == "__main__":
    sys.exit(main())
