"""組み直した `.aup2` を mp4 に書き出して検査する（決定 P8・P16・P17）。

使い方: python -m src.export <組み直した>.aup2 [-o <出力.mp4>] [--scene <シーン名>] [--json]

書き出し専用の AviUtl2 を起動してファイルを開き、AviUtl2 MCP で全フレームを描いて ffmpeg に流す。
利用者が開いている AviUtl2 には触らない。音声は .aup2 から ffmpeg で混ぜる（src.audio）。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from . import audio, aup2, aviutl, export_log
from .errors import RyousanError
from .mcp import McpClient, McpError

READY_TIMEOUT = 90
BUSY_RETRIES = 10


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


class AviUtlProcess:
    """書き出し専用に起動した AviUtl2。閉じるのは自分で起動したものだけ。"""

    def __init__(self, exe: Path, project: Path):
        try:
            self.p = subprocess.Popen([str(exe), str(project)])
        except OSError as e:
            raise ExportError(f"AviUtl2 を起動できません: {e}") from e
        self.pid = self.p.pid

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


def encoder(t: Target, audio_wav: Path, out: Path, ffmpeg: str) -> subprocess.Popen:
    rate = f"{t.rate.numerator}/{t.rate.denominator}"
    args = [ffmpeg, "-v", "error", "-y", "-f", "image2pipe", "-c:v", "png", "-framerate", rate, "-i", "-",
            "-i", str(audio_wav), "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "-r", rate,
            "-c:a", "aac", "-b:a", "192k", "-t", f"{t.frames / t.rate:.6f}", "-movflags", "+faststart", str(out)]
    return subprocess.Popen(args, stdin=subprocess.PIPE, stderr=subprocess.PIPE)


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


def export(path: Path, out: Path | None = None, scene_name: str | None = None, progress=print,
           launcher=None, client_factory=None) -> Report:
    t = target(path, scene_name)
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise ExportError("ffmpeg・ffprobe が見つかりません（winget install Gyan.FFmpeg のあと開き直す）")
    if out is None:
        of = t.doc.scenes()[t.scene].get("output.file")
        out = Path(of) if of else t.path.with_suffix(".mp4")
    out = out.resolve()
    if launcher is None or client_factory is None:
        exe = aviutl.find_exe()
        m = aviutl.mcp_install()
        if exe is None:
            raise ExportError("AviUtl ExEdit2 の本体が見つかりません（setup の点検を見てください）")
        if m.server_script is None:
            raise ExportError("AviUtl2 MCP が入っていません（setup の点検を見てください）")
        launcher = launcher or (lambda: AviUtlProcess(exe, t.path))
        client_factory = client_factory or (lambda: McpClient.for_install(m.server_script, m.instance_dir))

    segs, total = audio.plan(t.doc, t.scene, float(t.rate))
    rate = int(t.doc.scenes()[t.scene].get("audio.rate") or audio.SAMPLE_RATE_DEFAULT)
    with tempfile.TemporaryDirectory(prefix="aviutl-ryousan-") as td:
        wav = Path(td) / "audio.wav"
        audio.mix(segs, total, wav, rate, ffmpeg)
        progress(f"音声を混ぜた（{len(segs)} 本）")
        part = out.with_name(out.stem + ".part.mp4")
        out.parent.mkdir(parents=True, exist_ok=True)
        proc = launcher()
        enc = None
        try:
            try:
                with client_factory() as client:
                    inst, current = wait_instance(client, proc.pid, t.path)
                    if current != t.scene:
                        # 描画は表に出ているシーンにしか効かない
                        client.call("aviutl_open_scene", {"instanceId": inst, "sceneId": t.scene})
                    progress(f"AviUtl2 で開いた。{t.frames} フレームを描く")
                    enc = encoder(t, wav, part, ffmpeg)
                    started, step = time.monotonic(), max(1, t.frames // 10)
                    for f in range(t.frames):
                        png = render_frame(client, inst, t, f)
                        try:
                            enc.stdin.write(png)
                        except OSError as err:
                            raise ExportError("ffmpeg が止まりました: " + _stderr(enc)) from err
                        if (f + 1) % step == 0:
                            progress(f"{(f + 1) * 100 // t.frames}%（{time.monotonic() - started:.0f} 秒）")
                    enc.stdin.close()
                    if enc.wait() != 0:
                        raise ExportError("ffmpeg の書き出しが失敗しました: " + _stderr(enc))
            finally:
                if enc:
                    _stop(enc)
        except BaseException:
            part.unlink(missing_ok=True)
            raise
        finally:
            # 起動した AviUtl2 は、どこで失敗しても閉じる
            proc.close()
        os.replace(part, out)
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
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        r = export(Path(a.aup2), Path(a.out) if a.out else None, a.scene,
                   progress=lambda s: print(s, file=sys.stderr, flush=True))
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
