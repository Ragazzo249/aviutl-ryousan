import io
import json
import subprocess
import sys
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

from src import config, doctor, voices as voices_cli
from src.voice import VoiceError, engine_table, voices
from src.voice import engines as eng
from src.voice.synth import cache_key, line_wav, wav_seconds
from tests.helpers import EnvCase


def make_wav(seconds: float, rate: int = 24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\0\0" * int(seconds * rate))
    return buf.getvalue()


class FakeVoicevox(BaseHTTPRequestHandler):
    calls: list = []

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/version":
            self._send(200, b'"0.99.0"')
        elif self.path == "/speakers":
            self._send(200, json.dumps([{"name": "ずんだもん", "styles": [{"name": "ノーマル", "id": 3}]}]).encode())
        else:
            self._send(404, b"{}")

    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        FakeVoicevox.calls.append((u.path, q, body))
        if u.path == "/audio_query":
            if q["speaker"] == ["999"]:
                self._send(422, b'{"detail":"no speaker"}')
                return
            self._send(200, json.dumps({"speedScale": 1.0, "text_len": len(q["text"][0])}).encode())
        elif u.path == "/synthesis":
            query = json.loads(body)
            self._send(200, make_wav(0.1 * query["text_len"] / query["speedScale"]), "audio/wav")


class ResolveTest(EnvCase):
    def test_pack_then_local_override(self):
        self.add_pack("p", {"name": "P", "characters": {
            "れいむ": {"voice": {"engine": "aquestalk", "preset": "れいむ"}},
            "ずんだもん": {"voice": {"engine": "voicevox", "speaker": 3}, "credit": "VOICEVOX:ずんだもん"}}})
        self.write_local_voices({"characters": {"れいむ": {"engine": "voicevox", "speaker": 2}}})
        vs = voices(config.packs(), config.local_voices())
        self.assertEqual(vs["れいむ"].engine_name, "voicevox")
        self.assertEqual(vs["れいむ"].source, "この PC（voices.json）")
        self.assertIsNone(vs["れいむ"].credit)
        self.assertEqual(vs["ずんだもん"].credit, "VOICEVOX:ずんだもん")

    def test_local_override_with_credit(self):
        self.write_local_voices({"characters": {"れいむ": {"voice": {"engine": "voicevox", "speaker": 2},
                                                           "credit": "VOICEVOX:四国めたん"}}})
        vs = voices([], config.local_voices())
        self.assertEqual(vs["れいむ"].credit, "VOICEVOX:四国めたん")

    def test_pack_cannot_define_command_engine(self):
        self.add_pack("p", {"characters": {"a": {"voice": {"engine": "mytts"}}}})
        with self.assertRaisesRegex(VoiceError, "mytts"):
            voices(config.packs(), {})
        self.add_pack("q", {"engines": {"x": {"type": "command", "command": ["evil", "{out}"]}},
                            "characters": {}})
        self.assertNotIn("x", engine_table({}))

    def test_local_engines(self):
        e = engine_table({"engines": {"voicevox": {"url": "http://127.0.0.1:1"},
                                 "mytts": {"type": "command", "command": ["tts", "{text}", "{out}"]}}})
        self.assertEqual(e["voicevox"], {"type": "voicevox", "url": "http://127.0.0.1:1"})
        self.assertEqual(e["mytts"]["type"], "command")
        for bad, msg in [({"type": "nope"}, "type"), ({"type": "command", "command": ["x"]}, "{out}"),
                         ({"type": "command", "command": "x {out}"}, "配列"),
                         ({"type": "voicevox", "url": "u", "foo": 1}, "知らない項目")]:
            with self.assertRaisesRegex(VoiceError, msg):
                engine_table({"engines": {"e": bad}})

    def test_spec_checks(self):
        for spec, msg in [({"engine": "voicevox"}, "speaker"), ({"engine": "voicevox", "speaker": "3"}, "整数"),
                          ({"engine": "aquestalk"}, "preset"), ({"engine": "voicevox", "speaker": 1, "preset": "x"}, "使えない項目")]:
            with self.assertRaisesRegex(VoiceError, msg):
                voices([], {"characters": {"a": spec}})

    def test_pack_conflict_needs_local_decision(self):
        self.add_pack("a", {"characters": {"れいむ": {"voice": {"engine": "aquestalk", "preset": "れいむ"}}}})
        self.add_pack("b", {"characters": {"れいむ": {"voice": {"engine": "voicevox", "speaker": 2}}}})
        with self.assertRaisesRegex(VoiceError, "食い違って"):
            voices(config.packs(), {})


class VoicevoxTest(EnvCase):
    def setUp(self):
        super().setUp()
        FakeVoicevox.calls = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeVoicevox)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.write_local_voices({"engines": {"voicevox": {"url": self.url}},
                                 "characters": {"ずんだもん": {"engine": "voicevox", "speaker": 3, "speed": 2.0}}})

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def test_synthesize_and_cache(self):
        v = voices([], config.local_voices())["ずんだもん"]
        wav, sec, made = line_wav(v, "こんにちは", self.ws / "v")
        self.assertTrue(made)
        self.assertAlmostEqual(sec, 0.1 * 5 / 2.0, places=3)
        synth = [c for c in FakeVoicevox.calls if c[0] == "/synthesis"][0]
        self.assertEqual(json.loads(synth[2])["speedScale"], 2.0)
        n = len(FakeVoicevox.calls)
        wav2, _, made2 = line_wav(v, "こんにちは", self.ws / "v")
        self.assertEqual((wav2, made2, len(FakeVoicevox.calls)), (wav, False, n))
        self.assertFalse(list((self.ws / "v").glob("*.part")))

    def test_http_error_and_ping(self):
        v = voices([], {"engines": {"voicevox": {"url": self.url}},
                        "characters": {"x": {"engine": "voicevox", "speaker": 999}}})["x"]
        with self.assertRaisesRegex(VoiceError, "HTTP 422"):
            line_wav(v, "あ", self.ws / "v")
        self.assertEqual(eng.ping("voicevox", {"type": "voicevox", "url": self.url})[0], True)
        ok, detail = eng.ping("voicevox", {"type": "voicevox", "url": "http://127.0.0.1:9"})
        self.assertFalse(ok)
        self.assertIn("起動してください", detail)

    def test_speakers_cli(self):
        with mock.patch("sys.stdout", new=io.StringIO()) as out:
            self.assertEqual(voices_cli.main(["speakers"]), 0)
        self.assertIn("3\tずんだもん\tノーマル", out.getvalue())

    def test_doctor_rows(self):
        rows = doctor.check_voices(self.ws, self.packs)
        self.assertEqual(rows[0].result, doctor.OK)
        self.assertEqual(rows[-1].item, "声のクレジット")
        self.assertEqual(rows[-1].result, doctor.WARN)


class CommandAndAquesTalkTest(EnvCase):
    def test_command_engine(self):
        script = self.root / "tts.py"
        script.write_text(
            "import sys, wave\n"
            "text, out, rate = sys.argv[1], sys.argv[2], int(sys.argv[3])\n"
            "w = wave.open(out, 'wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)\n"
            "w.writeframes(b'\\0\\0' * (rate * len(text) // 10)); w.close()\n", encoding="utf-8")
        local = {"engines": {"mytts": {"type": "command", "command": [sys.executable, str(script), "{text}", "{out}", "{rate}"]}},
                 "characters": {"a": {"engine": "mytts", "rate": 8000}}}
        v = voices([], local)["a"]
        _, sec, _ = line_wav(v, "あいうえお", self.ws / "v")
        self.assertAlmostEqual(sec, 0.5)
        v.spec.pop("rate")
        with self.assertRaisesRegex(VoiceError, "入れる値"):
            line_wav(v, "かきくけこ", self.ws / "v")

    def test_command_failure(self):
        local = {"engines": {"bad": {"type": "command", "command": [sys.executable, "-c", "import sys; sys.exit(3)", "{out}"]}},
                 "characters": {"a": {"engine": "bad"}}}
        with self.assertRaisesRegex(VoiceError, "終了コード 3"):
            line_wav(voices([], local)["a"], "あ", self.ws / "v")

    def test_aquestalk_args_and_presets(self):
        exe = self.root / "AquesTalkPlayer" / "AquesTalkPlayer.exe"
        exe.parent.mkdir()
        exe.write_bytes(b"")
        (exe.parent / "AquesTalkPlayer.preset").write_bytes(
            "プリセット名,棒読み\n\"れいむ\",\"true\"\n\"まりさ\",\"true\"\n".encode("cp932"))
        self.set_env(aquestalk_player_exe=str(exe))
        seen = []

        def fake_run(args, **kw):
            seen.append(args)
            Path(args[args.index("/W") + 1]).write_bytes(make_wav(0.25, 8000))
            return subprocess.CompletedProcess(args, 0, b"", b"")

        v = voices([], {"characters": {"れいむ": {"engine": "aquestalk", "preset": "れいむ"}}})["れいむ"]
        with mock.patch.object(eng.subprocess, "run", side_effect=fake_run):
            _, sec, _ = line_wav(v, "ゆっくりしていってね", self.ws / "v")
        self.assertAlmostEqual(sec, 0.25)
        self.assertEqual(seen[0][1:5], ["/P", "れいむ", "/T", "ゆっくりしていってね"])
        self.assertEqual(eng.aquestalk_presets({"type": "aquestalk"}), ["れいむ", "まりさ"])
        self.add_pack("p", {"characters": {"まりさ": {"voice": {"engine": "aquestalk", "preset": "まりさ_999"}}}})
        rows = doctor.check_voices(self.ws, self.packs)
        self.assertEqual(rows[0].result, doctor.NG)
        self.assertIn("まりさ_999", rows[0].detail)

    def test_cache_key_ignores_location(self):
        a = voices([], {"characters": {"x": {"engine": "voicevox", "speaker": 1}}})["x"]
        b = voices([], {"engines": {"voicevox": {"url": "http://other:1"}},
                        "characters": {"x": {"engine": "voicevox", "speaker": 1}}})["x"]
        self.assertEqual(cache_key(a, "あ"), cache_key(b, "あ"))
        self.assertNotEqual(cache_key(a, "あ"), cache_key(a, "い"))

    def test_bad_wav(self):
        f = self.root / "x.wav"
        f.write_bytes(b"nope")
        with self.assertRaisesRegex(VoiceError, "wav を読めません"):
            wav_seconds(f)

    def test_empty_text(self):
        v = voices([], {"characters": {"x": {"engine": "voicevox", "speaker": 1}}})["x"]
        with self.assertRaisesRegex(VoiceError, "空"):
            line_wav(v, "  ", self.ws / "v")
