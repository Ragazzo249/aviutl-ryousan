import math
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
import unittest
import wave
import zlib
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from src import audio, aup2, export
from src.mcp import McpError
from tests.helpers import EnvCase

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
W, H, FPS = 32, 48, 30


def sine_wav(path: Path, seconds: float, rate: int = 8000, amp: float = 0.5) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", int(amp * 32767 * math.sin(2 * math.pi * 440 * i / rate)))
                               for i in range(int(seconds * rate))))


def png(w: int, h: int, rgb=(200, 30, 30)) -> bytes:
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def scene_doc(objs: list[str], width=W, height=H) -> str:
    head = ["[project]", "version=2011801", "file=C:\\x.aup2", "display.scene=1",
            "[scene.0]", "scene=0", "name=Root", "video.rate=30", "video.scale=1",
            "[scene.1]", "scene=1", "name=本編", f"video.width={width}", f"video.height={height}",
            f"video.rate={FPS}", "video.scale=1", "audio.rate=44100"]
    return "\r\n".join(head + objs) + "\r\n"


def audio_obj(i, layer, start, end, path, vol="100.00", pos="0.000,0.000,再生範囲,0", speed="100.00", loop="0",
              extra=()):
    out = [f"[{i}]", f"layer={layer}", "scene=1", f"frame={start},{end}",
           f"[{i}.0]", "effect.name=音声ファイル", f"再生位置={pos}", f"再生速度={speed}", f"ファイル={path}",
           f"ループ再生={loop}", f"[{i}.1]", "effect.name=音声再生", f"音量={vol}", "左右=0.00"]
    for k, name in enumerate(extra, 2):
        out += [f"[{i}.{k}]", f"effect.name={name}"]
    return out


def group_obj(i, layer, start, end, vol, n=0):
    return [f"[{i}]", f"layer={layer}", "scene=1", f"frame={start},{end}",
            f"[{i}.0]", "effect.name=グループ制御(音声)", f"音量={vol}", "左右=0.00", f"対象レイヤー数={n}"]


def text_obj(i, layer, start, end):
    return [f"[{i}]", f"layer={layer}", "scene=1", f"frame={start},{end}",
            f"[{i}.0]", "effect.name=テキスト", "テキスト=あ"]


class AudioPlanTest(EnvCase):
    def setUp(self):
        super().setUp()
        self.a = self.root / "a.wav"
        sine_wav(self.a, 1.0)

    def plan(self, objs):
        return audio.plan(aup2.loads(scene_doc(objs)), 1, FPS)

    def test_segments_and_group(self):
        objs = group_obj(0, 0, 0, 29, "50.00", n=1) + audio_obj(1, 1, 15, 44, self.a, vol="80.00") \
            + audio_obj(2, 2, 0, 9, self.a, pos="0.250") + text_obj(3, 3, 0, 59)
        segs, total = self.plan(objs)
        self.assertEqual(total, 2.0)
        s1, s2 = segs
        self.assertEqual((s1.start, s1.duration, s1.gain), (0.5, 1.0, 0.8))
        self.assertEqual(s1.windows, [(0.5, 1.0, 0.5)])   # グループ制御はレイヤー 1 だけ、0〜1 秒
        self.assertEqual((s2.offset, s2.windows), (0.25, []))

    def test_group_zero_means_all_below(self):
        segs, _ = self.plan(group_obj(0, 0, 0, 59, "30.00") + audio_obj(1, 5, 0, 29, self.a))
        self.assertEqual(segs[0].windows, [(0.0, 1.0, 0.3)])

    def test_unsupported(self):
        for kw, msg in [({"vol": "100.00,0.00,直線移動,0"}, "動く値"), ({"speed": "150.00"}, "再生速度"),
                        ({"loop": "1"}, "ループ"), ({"extra": ["音量フェード"]}, "音量フェード"),
                        ({"pos": "1.000,3.000,再生範囲,0"}, "再生位置")]:
            with self.assertRaisesRegex(audio.AudioError, msg):
                self.plan(audio_obj(1, 1, 0, 29, self.a, **kw))

    def test_missing_file(self):
        with self.assertRaisesRegex(audio.AudioError, "見つかりません"):
            self.plan(audio_obj(1, 1, 0, 29, self.root / "none.wav"))

    def test_video_audio_only_when_enabled(self):
        v = ["[1]", "layer=0", "scene=1", "frame=0,29", "[1.0]", "effect.name=動画ファイル", "再生位置=0.000",
             "再生速度=100.00", f"ファイル={self.a}", "ループ再生=0", "音声付き=0", "[1.1]", "effect.name=映像再生", "音量=50.00"]
        self.assertEqual(self.plan(v)[0], [])
        v[v.index("音声付き=0")] = "音声付き=1"
        self.assertEqual(self.plan(v)[0][0].gain, 0.5)

    @unittest.skipUnless(HAS_FFMPEG, "ffmpeg が無い")
    def test_mix(self):
        segs, total = self.plan(audio_obj(1, 1, 30, 44, self.a) + text_obj(2, 2, 0, 59))
        out = self.root / "mix.wav"
        audio.mix(segs, total, out, 8000)
        with wave.open(str(out)) as w:
            self.assertEqual((w.getnchannels(), w.getframerate()), (2, 8000))
            self.assertAlmostEqual(w.getnframes() / 8000, 2.0, places=2)
            data = w.readframes(w.getnframes())
        samples = struct.unpack(f"<{len(data) // 2}h", data)

        def peak(t0, t1):
            return max(abs(x) for x in samples[int(t0 * 8000) * 2:int(t1 * 8000) * 2])
        self.assertEqual(peak(0, 0.95), 0)          # 1 秒目より前は無音
        self.assertGreater(peak(1.05, 1.45), 10000)  # 1〜1.5 秒は鳴る（オブジェクトの長さ 15 フレーム）
        self.assertEqual(peak(1.55, 2.0), 0)        # オブジェクトの終わりで切れる

    @unittest.skipUnless(HAS_FFMPEG, "ffmpeg が無い")
    def test_mix_from_middle_of_source(self):
        # 頭から鳴る音が無く、素材の途中から使う音だけでも、鳴り始めと長さが保たれる
        long = self.root / "long.wav"
        sine_wav(long, 5.0)
        segs, total = self.plan(audio_obj(1, 1, 30, 44, long, pos="3.000") + text_obj(2, 2, 0, 59))
        out = self.root / "mix.wav"
        audio.mix(segs, total, out, 8000)
        with wave.open(str(out)) as w:
            self.assertAlmostEqual(w.getnframes() / 8000, 2.0, places=2)
            samples = struct.unpack(f"<{w.getnframes() * 2}h", w.readframes(w.getnframes()))
        self.assertEqual(max(map(abs, samples[:int(0.95 * 8000) * 2])), 0)
        self.assertGreater(max(map(abs, samples[int(1.05 * 8000) * 2:int(1.45 * 8000) * 2])), 10000)
        self.assertEqual(max(map(abs, samples[int(1.55 * 8000) * 2:])), 0)


class FakeClient:
    def __init__(self, pid, project, frames_rgb=None):
        self.pid, self.project, self.calls, self.closed = pid, project, [], False
        self.busy_once = True

    def call(self, tool, args=None):
        self.calls.append((tool, args))
        if tool == "aviutl_get_status":
            return {"instances": [{"processId": 1, "instanceId": "other", "state": "available"},
                                  {"processId": self.pid, "instanceId": "mine", "state": "available"}]}, []
        if tool == "aviutl_get_project":
            if args["instanceId"] != "mine":
                return {"path": "C:\\someone\\else.aup2", "currentSceneId": 0}, []
            return {"path": str(self.project), "currentSceneId": 0}, []
        if tool == "aviutl_open_scene":
            return {}, []
        if tool == "aviutl_render_preview":
            assert args["instanceId"] == "mine"
            if self.busy_once:
                self.busy_once = False
                raise McpError("aviutl_render_preview: preview_busy")
            return {"width": args["maxWidth"], "height": args["maxHeight"]}, [png(args["maxWidth"], args["maxHeight"])]
        raise AssertionError(tool)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True


class FakeProc:
    pid = 4242
    closed = False

    def close(self):
        FakeProc.closed = True


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg が無い")
class ExportTest(EnvCase):
    def test_export_with_fake_aviutl(self):
        a = self.root / "a.wav"
        sine_wav(a, 1.0)
        p = self.root / "short.aup2"
        p.write_bytes(scene_doc(audio_obj(1, 1, 0, 29, a) + text_obj(2, 2, 0, 44)).encode("utf-8"))
        client = FakeClient(4242, p.resolve())
        FakeProc.closed = False
        r = export.export(p, progress=lambda s: None, launcher=FakeProc, client_factory=lambda: client)
        self.assertTrue(r.ok, r.checks)
        self.assertEqual(r.mp4, p.with_suffix(".mp4").resolve())
        self.assertEqual(r.frames, 45)
        self.assertTrue(FakeProc.closed)
        self.assertIn(("aviutl_open_scene", {"instanceId": "mine", "sceneId": 1}), client.calls)
        self.assertFalse(list(self.root.glob("*.part.mp4")))
        self.assertIn("| フレーム数 | OK | 45（シーンは 45） |", export.render_report(r))

    def _fleet(self, project, fail_at=None):
        """AviUtl2 を何個でも起動できる偽物。絵の明るさがフレームの番号になる。"""
        procs, lock = [], threading.Lock()
        local = threading.local()

        class Proc:
            def __init__(self):
                with lock:
                    self.pid, self.closed = 100 + len(procs), False
                    procs.append(self)
                local.pid = self.pid

            def close(self):
                self.closed = True

        class Client(FakeClient):
            def call(self, tool, args=None):
                if tool == "aviutl_render_preview":
                    f = args["frame"] - 1
                    if f == fail_at:
                        raise McpError("aviutl_render_preview: 描けない")
                    return {"width": W, "height": H}, [png(W, H, (40 + 2 * f,) * 3)]
                return super().call(tool, args)
        return procs, Proc, lambda: Client(local.pid, project)

    def _project(self, frames):
        a = self.root / "a.wav"
        sine_wav(a, 1.0)
        p = self.root / "short.aup2"
        p.write_bytes(scene_doc(audio_obj(1, 1, 0, 29, a) + text_obj(2, 2, 0, frames - 1)).encode("utf-8"))
        return p

    def test_parallel_export_keeps_the_order_of_frames(self):
        p = self._project(100)
        procs, launcher, client = self._fleet(p.resolve())
        r = export.export(p, progress=lambda s: None, launcher=launcher, client_factory=client, workers=3)
        self.assertTrue(r.ok, r.checks)
        self.assertEqual((len(procs), all(x.closed for x in procs)), (3, True))
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(r.mp4), "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                             capture_output=True, check=True).stdout
        means = [sum(raw[i:i + W * H]) / (W * H) for i in range(0, len(raw), W * H)]
        self.assertEqual(len(means), 100)
        off = [f for f, m in enumerate(means) if abs(m - (40 + 2 * f)) >= 1.5]
        self.assertEqual(off, [])  # 1 枚も抜けず、入れ替わらない

    def test_one_failure_closes_every_aviutl(self):
        p = self._project(90)
        procs, launcher, client = self._fleet(p.resolve(), fail_at=70)
        with self.assertRaisesRegex(McpError, "描けない"):
            export.export(p, progress=lambda s: None, launcher=launcher, client_factory=client, workers=3)
        self.assertEqual((len(procs), all(x.closed for x in procs)), (3, True))
        self.assertFalse(p.with_suffix(".mp4").exists() or list(self.root.glob("*.part.mp4")))

    def _means(self, mp4):
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(mp4), "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True, check=True).stdout
        return [sum(raw[i:i + W * H]) / (W * H) for i in range(0, len(raw), W * H)]

    def test_resume_draws_only_what_is_left(self):
        p = self._project(90)                                  # 15 フレームずつの 6 区間
        keep = self.ws / "_out" / "書き出しの途中"
        _, launcher, client = self._fleet(p.resolve(), fail_at=70)
        with self.assertRaises(McpError):
            export.export(p, progress=lambda s: None, launcher=launcher, client_factory=client, workers=1)
        [folder] = [d for d in keep.iterdir() if d.is_dir()]
        self.assertEqual(sorted(f.name for f in folder.iterdir()), [f"{a:06d}-{a + 15:06d}.mp4" for a in (0, 15, 30, 45)])
        drawn, (_, launcher, client) = [], self._fleet(p.resolve())

        def counting():
            c = client()
            call = c.call
            c.call = lambda tool, args=None: (drawn.append(args["frame"] - 1) if tool == "aviutl_render_preview" else None, call(tool, args))[1]
            return c
        r = export.export(p, progress=lambda s: None, launcher=launcher, client_factory=counting, workers=2)   # 数が変わっても続けられる
        self.assertTrue(r.ok, r.checks)
        self.assertEqual(sorted(drawn), list(range(60, 90)))
        self.assertEqual([f for f, m in enumerate(self._means(r.mp4)) if abs(m - (40 + 2 * f)) >= 1.5], [])
        self.assertEqual(list(keep.iterdir()), [])             # 書き出せたら残さない

    def test_resume_starts_over_when_a_material_changed(self):
        p = self._project(90)
        before = export.resume_key(export.target(p))
        self.assertEqual(export.resume_key(export.target(p)), before)
        sine_wav(self.root / "a.wav", 0.9)
        self.assertNotEqual(export.resume_key(export.target(p)), before)

    def test_same_file_is_not_exported_twice_at_once(self):
        t = export.target(self._project(30))
        with mock.patch.object(export.filelock.time, "monotonic", side_effect=[0, 0, 11]), export.part_folder(t):
            with self.assertRaisesRegex(export.ExportError, "ほかで書き出しています"):
                with export.part_folder(t):
                    pass

    def test_chunks_split_evenly_among_one_to_three(self):
        for frames in (1, 5, 332, 3249, 31318):
            c = export.chunks(frames)
            self.assertEqual((c[0].start, c[-1].stop, sum(map(len, c))), (0, frames, frames))
            self.assertLessEqual(max(map(len, c)), export.CHUNK)
            self.assertEqual(len(c) % 6 if frames >= 6 else 0, 0)

    def test_worker_count_follows_the_pc(self):
        self.assertEqual(export.worker_count(3249, 14.0, 16), 3)
        self.assertEqual(export.worker_count(3249, 7.5, 16), 2)   # 空きメモリが少ない
        self.assertEqual(export.worker_count(3249, 1.0, 16), 1)
        self.assertEqual(export.worker_count(3249, 14.0, 4), 1)   # CPU が少ない
        self.assertEqual(export.worker_count(200, 14.0, 16), 1)   # 短い動画
        self.assertEqual(export.worker_count(3249, None, None), 1)
        self.assertEqual([len(r) for r in export.ranges(10, 3)], [3, 3, 4])

    def test_wrong_size_stops_and_closes(self):
        a = self.root / "a.wav"
        sine_wav(a, 1.0)
        p = self.root / "short.aup2"
        p.write_bytes(scene_doc(audio_obj(1, 1, 0, 29, a), width=64).encode("utf-8"))

        class Shrunk(FakeClient):
            def call(self, tool, args=None):
                if tool == "aviutl_render_preview":
                    return {"width": 32, "height": 48}, [png(32, 48)]
                return super().call(tool, args)
        FakeProc.closed = False
        with self.assertRaisesRegex(export.ExportError, "大きさ"):
            export.export(p, progress=lambda s: None, launcher=FakeProc,
                          client_factory=lambda: Shrunk(4242, p.resolve()))
        self.assertTrue(FakeProc.closed)
        self.assertFalse(p.with_suffix(".mp4").exists())
        self.assertFalse(list(self.root.glob("*.part.mp4")))

    def test_unsupported_audio_stops_before_launch(self):
        a = self.root / "a.wav"
        sine_wav(a, 1.0)
        p = self.root / "short.aup2"
        p.write_bytes(scene_doc(audio_obj(1, 1, 0, 29, a, loop="1")).encode("utf-8"))

        def launcher():
            raise AssertionError("起動してはいけない")
        with self.assertRaisesRegex(audio.AudioError, "ループ"):
            export.export(p, progress=lambda s: None, launcher=launcher, client_factory=lambda: None)


@pytest.mark.skipif(os.name != "nt", reason="Windows だけ")
def test_started_program_dies_with_us():
    """書き出しが強制終了されても、AviUtl2 が残ってメモリを使い続けない（決定 P50）。"""
    code = ("import subprocess, sys, time; from src import export\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; print(1, flush=True); time.sleep(60)'], stdout=subprocess.PIPE)\n"
            "job = export._tie_to_me(p); p.stdout.read(1); print(p.pid, flush=True); time.sleep(60)")
    me = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, cwd=Path(__file__).parent.parent)
    pid = int(me.stdout.readline())
    alive = lambda: str(pid) in subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, errors="replace").stdout
    assert alive()
    # venv の python.exe は本体を子として起こすので、木ごと落とさず、本体だけを強制終了する
    subprocess.run(["taskkill", "/F", "/PID", str(me.pid)], capture_output=True)
    deadline = time.monotonic() + 10
    while alive() and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not alive()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg が無い")
def test_colors_survive_as_bt709(tmp_path):
    """赤が、HD を BT.709 とみなす再生側で元の色に見える（決定 P42）。"""
    from io import BytesIO
    from PIL import Image
    b = BytesIO()
    Image.new("RGB", (1280, 720), (0xe4, 0x55, 0x5a)).save(b, "PNG")
    t = SimpleNamespace(rate=Fraction(30))
    out = tmp_path / "a.mp4"
    p = export.encoder(t, out, "ffmpeg")
    p.communicate(b.getvalue() * 3)
    assert p.returncode == 0
    tags = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=color_space,color_transfer,color_primaries", "-of", "csv=p=0", str(out)],
                          capture_output=True, text=True, check=True).stdout.strip()
    assert tags == "bt709,bt709,bt709"
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(out), "-frames:v", "1", "-vf",
                          "scale=in_color_matrix=bt709:in_range=tv:out_range=pc,format=rgb24", "-f", "rawvideo", "-"],
                         capture_output=True, check=True).stdout
    assert all(abs(a - b) <= 4 for a, b in zip(raw[:3], (0xe4, 0x55, 0x5a))), raw[:3]
