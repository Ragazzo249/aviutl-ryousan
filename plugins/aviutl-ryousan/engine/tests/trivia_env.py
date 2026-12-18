"""小ネタと告知の試験の材料: minipack の親 mini.aup2 に、画像（layer 5、frame 40〜69、pic.png 64x32）と
札のテキスト（layer 6、frame 0〜29、「ミニ鯖」）を足した親 tri.aup2 と、その小ネタの欄のあるフォーマット tri。"""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image

from mini_env import Env, parent_text

TRIVIA = {"topics": [{"id": "T1", "lines": ["L02"]}],
          "images": [{"slot": "S1", "topic": "T1", "line": "L02", "frame": 40, "layer": 5, "parent_file": "pic.png",
                      "note": "題材のモブを大きく"}]}
REASONS = {"known": "ヤギは頭突きをしてヤギの角を落とす",
           "novelty": "叫ぶヤギが生まれる確率は 2%（behavior の数値）", "novelty_type": "number",
           "why_not_classic": "攻略記事は角の取り方だけで、叫ぶヤギの出る確率は Wiki の Notes 節にしか無い"}
GOAT = {"topic": "T1", "subject": "Goat", "title": "叫ぶヤギは 2% の確率で生まれる", **REASONS}
SAID = "ヤギは 2% でさけぶ"


def extra_objects(pack: Path) -> list[str]:
    return ["[6]", "layer=5", "scene=1", "frame=40,69",
            "[6.0]", "effect.name=画像ファイル", f"ファイル={pack / 'parent' / 'pic.png'}", "表示番号=0,0,再生範囲,0",
            "[6.1]", "effect.name=標準描画", "X=0.00", "Y=0.00", "拡大率=100.000,150.000,直線移動,0",
            "[7]", "layer=6", "scene=1", "frame=0,29",
            "[7.0]", "effect.name=テキスト", "サイズ=80.00", "テキスト=ミニ鯖",
            "[7.1]", "effect.name=標準描画", "拡大率=100.000"]


class TriEnv(Env):
    def __init__(self, root: Path, monkeypatch):
        super().__init__(root, monkeypatch)
        Image.new("RGBA", (64, 32), (0, 255, 0, 255)).save(self.pack / "parent" / "pic.png")
        text = parent_text(self.pack).rstrip("\r\n").split("\r\n")
        i = text.index("[layer.0]")
        text[i:i] = extra_objects(self.pack)
        self.tri_parent = self.pack / "parent" / "tri.aup2"
        self.tri_parent.write_bytes(("\r\n".join(text) + "\r\n").encode("utf-8"))
        self.wiki = self.pack / "assets" / "image" / "wiki"
        self.wiki.mkdir(parents=True)
        Image.new("RGBA", (128, 128), (255, 255, 0, 255)).save(self.wiki / "wiki_goat.png")
        f = self.add_format("tri", trivia=TRIVIA)
        data = json.loads(f.read_text(encoding="utf-8"))
        data["parent"] = "../parent/tri.aup2"
        f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.fmt_dir = f.parent

    def tri_script(self, name: str = "t_01", lines=None, **kw) -> Path:
        p = self.ws / f"{name}.json"
        p.write_text(json.dumps({"format": "tri", "name": name,
                                 "lines": lines if lines is not None else [{"text": "いち"}, {"text": SAID}], **kw},
                                ensure_ascii=False), encoding="utf-8")
        return p

    def fill(self, doc: dict) -> Path:
        p = self.fmt_dir / "tri.fill.json"
        p.write_text(json.dumps({"version": 1, "format": "tri", **doc}, ensure_ascii=False), encoding="utf-8")
        return p

    def out_objects(self, name: str = "t_01"):
        from src import aup2
        return aup2.load(self.ws / "out" / f"{name}.aup2").objects()
