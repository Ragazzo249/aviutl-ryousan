import json
import sys

from src import aup2, build, lines, parent, timewarp
from src.aup2 import Aup2Error
from tests.helpers import EnvCase

FPS = 60


def obj(i, layer, start, end, effects, scene=1, name=None):
    out = [f"[{i}]", f"layer={layer}", f"scene={scene}", f"frame={start},{end}"]
    if name:
        out.insert(1, f"name={name}")
    for k, eff in enumerate(effects):
        out.append(f"[{i}.{k}]")
        out += [f"{a}={b}" for a, b in eff]
    return out


def text(t):
    return [("effect.name", "テキスト"), ("サイズ", "80.00"), ("テキスト", t)]


def audio(path):
    return [("effect.name", "音声ファイル"), ("再生位置", "0.000,0.000,再生範囲,0"), ("再生速度", "100.00"),
            ("ファイル", path), ("トラック", "0"), ("ループ再生", "0")]


PLAY = [("effect.name", "音声再生"), ("音量", "100.00"), ("左右", "0.00")]
DRAW = [("effect.name", "標準描画"), ("X", "0.00"), ("拡大率", "100.000,120.000,直線移動,0")]


def parent_text(voice_b_start=80, extra=()):
    lines_ = ["[project]", "version=2011801", "file=C:\\old\\parent.aup2",
              "[scene.0]", "scene=0", "name=Root", "video.rate=30", "video.scale=1",
              "[scene.1]", "scene=1", "name=本編", "video.width=1080", "video.height=1920",
              f"video.rate={FPS}", "video.scale=1", "audio.rate=44100", "output.file=C:\\old\\a.mp4"]
    lines_ += obj(0, 0, 0, 299, [[("effect.name", "動画ファイル"), ("再生位置", "0.000"), ("ファイル", "C:\\bg.mp4")],
                                 [("effect.name", "映像再生"), ("X", "0.00")]])
    lines_ += obj(1, 10, 0, 59, [audio("C:\\v\\a.wav"), PLAY])
    lines_ += obj(2, 3, 0, 79, [text("いち"), DRAW])
    lines_ += obj(3, 11, voice_b_start, voice_b_start + 39, [audio("C:\\v\\b.wav"), PLAY])
    lines_ += obj(4, 3, 80, 149, [text("に\\nだよ"), DRAW])
    lines_ += obj(5, 9, 100, 129, [audio("C:\\se\\pon.mp3"), PLAY])
    lines_ += obj(6, 12, 0, 299, [audio("C:\\bgm\\bgm.mp3"), PLAY])
    lines_ += obj(7, 2, 80, 149, [[("effect.name", "画像ファイル"), ("ファイル", "C:\\img.png")], DRAW])
    lines_ += obj(8, 4, 200, 249, [text("固定の文"), DRAW])
    lines_ += list(extra)
    lines_ += ["[layer.0]", "layer=10", "scene=1", "name=声:れいむ",
               "[layer.1]", "layer=11", "scene=1", "name=声:まりさ",
               "[layer.2]", "layer=3", "scene=1", "name=字幕",
               "[layer.3]", "layer=4", "scene=1", "name=字幕:固定"]
    return "\r\n".join(lines_) + "\r\n"


TTS = ("import sys, wave\n"
       "text, out = sys.argv[1], sys.argv[2]\n"
       "w = wave.open(out, 'wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(6000)\n"
       "w.writeframes(b'\\0\\0' * (600 * len(text))); w.close()\n")  # 1 文字 0.1 秒


class Aup2Test(EnvCase):
    def test_roundtrip_is_identical(self):
        t = parent_text()
        self.assertEqual(aup2.loads(t).dumps(), t)
        self.assertEqual(aup2.loads("\ufeff" + t).dumps(), t)

    def test_objects_and_names(self):
        doc = aup2.loads(parent_text())
        objs = doc.objects(1)
        self.assertEqual([o.kind for o in objs][:3], ["動画ファイル", "音声ファイル", "テキスト"])
        self.assertEqual(doc.layer_names(1)[10], "声:れいむ")
        self.assertEqual(objs[0].frames, [0, 299])

    def test_save_renumbers_objects_without_gaps(self):
        doc = aup2.loads(parent_text())
        for s in doc.sections:
            if s.name in ("1", "1.0", "1.1"):
                s.name = {"1": "30", "1.0": "30.0", "1.1": "30.1"}[s.name]
        out = self.root / "gap.aup2"
        aup2.save(doc, out)
        names = [s.name for s in aup2.load(out).sections if aup2.OBJECT_RE.fullmatch(s.name)]
        self.assertEqual(names, [str(i) for i in range(len(names))])
        again = aup2.load(out)
        self.assertEqual(again.objects(1)[1].effects[0].get("ファイル"), "C:\\v\\a.wav")

    def test_not_aup2(self):
        with self.assertRaises(Aup2Error):
            aup2.loads("hello\n[x]\n")
        with self.assertRaises(Aup2Error):
            aup2.loads("[scene.0]\nscene=0\n")

    def test_encode_text(self):
        self.assertEqual(aup2.encode_text("a\nb"), "a\\nb")
        with self.assertRaises(Aup2Error):
            aup2.encode_text("C:\\x")


class ParentTest(EnvCase):
    def test_lines(self):
        p = parent.read(aup2.loads(parent_text()))
        self.assertEqual(p.scene_name, "本編")
        self.assertEqual(p.fps, 60)
        self.assertEqual([(ln.character, ln.start, ln.end) for ln in p.lines], [("れいむ", 0, 59), ("まりさ", 80, 119)])
        self.assertEqual(p.lines[1].caption_texts(), ["に\nだよ"])
        self.assertEqual(len(p.loose_captions), 1)

    def test_overlapping_voices_rejected(self):
        with self.assertRaisesRegex(Aup2Error, "重なって"):
            parent.read(aup2.loads(parent_text(voice_b_start=50)))

    def test_wrong_kind_on_voice_layer(self):
        extra = obj(9, 10, 200, 210, [text("x")])
        with self.assertRaisesRegex(Aup2Error, "音声ファイルでない"):
            parent.read(aup2.loads(parent_text(extra=extra)))

    def test_no_voice_layer(self):
        t = parent_text().replace("name=声:れいむ", "name=x").replace("name=声:まりさ", "name=y")
        with self.assertRaisesRegex(Aup2Error, "声:<キャラ>"):
            parent.read(aup2.loads(t))

    def test_scene_by_name(self):
        with self.assertRaisesRegex(Aup2Error, "ありません"):
            parent.read(aup2.loads(parent_text()), "無い")


class WarpTest(EnvCase):
    def test_monotonic_and_exact_voice_bounds(self):
        w = timewarp.Warp.build([(0, 59), (80, 119)], [30, 100])
        self.assertEqual(w.new_starts, [0, 50])
        self.assertEqual(w.frame(60), 30)    # 1 つ目の声の終わり
        self.assertEqual(w.frame(80), 50)    # 間（20 フレーム）は保つ
        self.assertEqual(w.frame(120), 150)
        self.assertEqual(w.frame(300), 330)
        vals = [w(f) for f in range(0, 301)]
        self.assertEqual(vals, sorted(vals))


class BuildTest(EnvCase):
    def setUp(self):
        super().setUp()
        tts = self.root / "tts.py"
        tts.write_text(TTS, encoding="utf-8")
        self.write_local_voices({
            "engines": {"fake": {"type": "command", "command": [sys.executable, str(tts), "{text}", "{out}"]}},
            "characters": {"れいむ": {"engine": "fake"}, "まりさ": {"engine": "fake"}}})
        (self.root / "parent.aup2").write_bytes(parent_text().encode("utf-8"))

    def script(self, lines_, **kw):
        p = self.root / "s1.json"
        p.write_text(json.dumps({"parent": "parent.aup2", "lines": lines_, **kw}, ensure_ascii=False), encoding="utf-8")
        return p

    def test_build(self):
        # 声: 5 文字 → 0.5 秒 → 30 フレーム、10 文字 → 1.0 秒 → 60 フレーム
        r = build.build(self.script([{"text": "あいうえお"}, {"text": "かきく\nけこ", "read": "かきくけこさしすせそ"}]))
        doc = aup2.load(r.out)
        o = {x.id: x for x in doc.objects(1)}
        self.assertEqual(o[1].frames, [0, 29])
        self.assertEqual(o[2].frames, [0, 49])           # 字幕は次の台詞の手前まで
        self.assertEqual(o[3].frames, [50, 109])
        self.assertEqual(o[4].frames, [50, 139])
        self.assertEqual(o[7].frames, [50, 139])         # 画像も字幕と同じに動く
        self.assertEqual(o[5].frames, [80, 109])         # 効果音は長さを保つ（親 100〜129 は声の中）
        self.assertEqual(o[6].frames, [0, 289])          # BGM は新しい終わりまで
        self.assertEqual(o[0].frames, [0, 289])
        self.assertEqual(o[8].frames, [190, 239])        # 組にならない字幕は動くが文は変えない
        self.assertEqual(o[8].effects[0].get("テキスト"), "固定の文")
        self.assertEqual(o[4].effects[0].get("テキスト"), "かきく\\nけこ")
        self.assertEqual(o[1].effects[0].get("再生位置"), "0.000,0.000,再生範囲,0")
        self.assertTrue(o[1].effects[0].get("ファイル").endswith(".wav"))
        self.assertIn(str(self.ws), o[1].effects[0].get("ファイル"))
        self.assertEqual(doc.section("project").get("file"), str(r.out.resolve()))
        self.assertEqual(doc.scenes()[1].get("output.file"), str(r.mp4.resolve()))
        self.assertEqual(r.out, self.ws / "out" / "s1.aup2")
        self.assertEqual((r.old_frames, r.new_frames), (300, 290))
        self.assertTrue(any("組にならない字幕" in n for n in r.notes))
        self.assertIn("5.00 秒 → 4.83 秒", build.render(r))

    def test_long_caption_shrinks(self):
        # 幅 1080 の 9 割 = 972。拡大率は動く値の大きいほう（120%）
        r = build.build(self.script([{"text": "あ" * 20}, {"text": "ABCDE"}]))
        o = {x.id: x for x in aup2.load(r.out).objects(1)}
        self.assertEqual(o[2].effects[0].get("サイズ"), f"{972 / (20 * 1.2):.2f}")
        self.assertEqual(o[4].effects[0].get("サイズ"), "80.00")  # 短い字幕は変えない
        self.assertTrue(any("サイズを 80 から 40.5 に縮めた" in n for n in r.notes))

    def test_caption_as_wide_as_the_parent_is_kept(self):
        # 見積もりでは 9 割（972）を超えるが、手で仕上げた親の幅（12 文字 × 80 × 1.2 = 1152）までは収まるとみなす
        wide = aup2.loads(parent_text().replace("テキスト=いち", "テキスト=" + "あ" * 12))
        cap = {o.id: o for o in wide.objects(1)}[2]
        self.assertIsNone(build.fit_caption(cap, "あ" * 12, 1080, 1920, "あ" * 12))
        self.assertIsNone(build.fit_caption(cap, "い" * 11, 1080, 1920, "あ" * 12))
        self.assertEqual(cap.effects[0].get("サイズ"), "80.00")
        self.assertIn("80 から 40.0 に縮めた", build.fit_caption(cap, "あ" * 24, 1080, 1920, "あ" * 12))

    def test_vertical_caption_is_measured_by_height(self):
        doc = aup2.loads(parent_text().replace("サイズ=80.00", "サイズ=80.00\r\n文字揃え=縦書 中央[中]"))
        cap = {o.id: o for o in doc.objects(1)}[2]
        self.assertIsNone(build.fit_caption(cap, "あ" * 18, 1080, 1920, "いち"))  # 18 × 80 × 1.2 = 1728 = 高さの 9 割
        self.assertIn("高さに収まらないので、サイズを 80 から 72.0", build.fit_caption(cap, "あ" * 20, 1080, 1920, "いち"))

    def test_text_em(self):
        self.assertEqual(build.text_em("あいう\\nab"), 3)
        self.assertAlmostEqual(build.text_em("<#ff0000>ab<#>"), 1.2)

    def test_refuse_overwriting_parent(self):
        before = (self.root / "parent.aup2").read_bytes()
        with self.assertRaisesRegex(build.BuildError, "親を上書き"):
            build.build(self.script([{"text": "あ"}, {"text": "い"}]), self.root / "parent.aup2")
        self.assertEqual((self.root / "parent.aup2").read_bytes(), before)

    def test_count_mismatch(self):
        with self.assertRaisesRegex(build.BuildError, "台詞の数（2）"):
            build.build(self.script([{"text": "あ"}]))

    def test_missing_character(self):
        self.write_local_voices({"characters": {"れいむ": {"engine": "voicevox", "speaker": 1}}})
        with self.assertRaisesRegex(build.BuildError, "まりさ"):
            build.build(self.script([{"text": "あ"}, {"text": "い"}]))

    def test_captions_count(self):
        with self.assertRaisesRegex(build.BuildError, "captions"):
            build.build(self.script([{"text": "あ", "captions": ["a", "b"]}, {"text": "い"}]))

    def test_se_truncated_when_next_object_comes_closer(self):
        extra = obj(9, 9, 140, 160, [audio("C:\\se\\b.mp3"), PLAY])
        (self.root / "parent.aup2").write_bytes(parent_text(extra=extra).encode("utf-8"))
        # 2 つ目の声を縮めると、親で 100〜129 と 140〜160 の効果音が近づいて重なる
        r = build.build(self.script([{"text": "あいうえおかきくけこ"}, {"text": "あ"}]))
        o = {x.id: x for x in aup2.load(r.out).objects(1)}
        self.assertLess(o[5].end, o[9].start)
        self.assertTrue(any("切った" in n for n in r.notes))

    def test_lines_cli(self):
        import io
        from unittest import mock
        with mock.patch("sys.stdout", new=io.StringIO()) as out:
            self.assertEqual(lines.main([str(self.root / "parent.aup2")]), 0)
        self.assertIn("| 2 | まりさ | 1.33 | 0.67 | に⏎だよ |", out.getvalue())
