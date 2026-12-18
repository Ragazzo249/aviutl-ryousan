"""素材の中身の目録（YMM4 版 P214〜P216）。合成パック（media_pack の minipack）で確かめる。"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from mini_env import ENVS, Env
from src import contents

PIC = "${PACK}/assets/img/pic.png"
BG = "${PACK}/assets/video/bg.mp4"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENVS:
        monkeypatch.delenv(k, raising=False)


@pytest.fixture()
def pack(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    (e.pack / "assets" / "img").mkdir(parents=True)
    Image.new("RGBA", (8, 8), (255, 0, 0, 255)).save(e.pack / "assets" / "img" / "pic.png")
    Image.new("RGBA", (8, 8), (0, 0, 255, 255)).save(e.pack / "assets" / "img" / "pic2.png")
    (e.pack / "assets" / "video").mkdir(parents=True)
    (e.pack / "assets" / "video" / "bg.mp4").write_bytes(b"\x00" * 16)
    return e.pack


def row(path: str, kind: str = "image", **kw) -> dict:
    return {"path": path, "kind": kind, "summary": kw.pop("summary", "テストの絵"), **kw}


def write_draft(pack: Path, rows: list[dict], deny=None, name: str = "draft.json") -> Path:
    p = pack.parent.parent / name
    doc = {"version": 1, "contents": rows, **({"deny": deny} if deny else {})}
    p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return p


def test_merge_adds_and_replaces_and_lookup(pack, capsys):
    d = write_draft(pack, [row(PIC, shows=["緑の四角"]),
                           row(BG, "video", summary="夜の街", avoid_ranges=[
                               {"from_sec": 1, "to_sec": 2, "reason": "personal_info", "note": "名前が出る"}])],
                    deny=[{"match": "secret*.mp4", "reason": "private_info", "note": "アドレスが映る"}])
    assert contents.main(["merge", str(d)]) == 0
    assert "新しい行 2・置き換えた行 0" in capsys.readouterr().out
    doc = json.loads((pack / "contents.json").read_text(encoding="utf-8"))
    assert [r["path"] for r in doc["contents"]] == sorted([PIC, BG])
    assert all(r["checked"] for r in doc["contents"])
    cat = contents.load()
    pic = str(pack / "assets" / "img" / "pic.png")
    assert cat.lookup(pic).data["shows"] == ["緑の四角"]
    assert cat.lookup(str(pack / "assets" / "img" / "none.png")) is None
    bg = str(pack / "assets" / "video" / "bg.mp4")
    assert [r["note"] for r in cat.range_hits(bg, 0.5, 1.5)] == ["名前が出る"]
    assert cat.range_hits(bg, 2.0, 3.0) == []
    assert cat.blocked(str(pack / "x" / "Secret_01.mp4")).startswith("非公開の情報: アドレスが映る")
    d2 = write_draft(pack, [row(PIC, summary="書き直した", avoid={"reason": "personal_info", "note": "名札"})], name="d2.json")
    assert contents.main(["merge", str(d2)]) == 0
    assert "新しい行 0・置き換えた行 1" in capsys.readouterr().out
    cat = contents.load()
    assert cat.lookup(pic).data["summary"] == "書き直した" and cat.blocked(pic) == "個人が分かる情報: 名札"
    assert len(cat.entries) == 2 and len(cat.deny) == 1


@pytest.mark.parametrize("rows,words", [
    ([row("${PACK}/assets/img/none.png")], "ファイルがありません: ${PACK}/assets/img/none.png"),
    ([row(PIC, "video")], "pic.png は kind video ではありません"),
    ([row(BG, "video", segments=[{"from_sec": 3, "to_sec": 1, "summary": "逆"}])], "区間の終わりが頭より前です"),
    ([{"path": PIC, "kind": "image", "summary": " "}], "スキーマ contents.schema.json に合いません"),
])
def test_merge_rejects_bad_drafts_without_touching_catalog(pack, capsys, rows, words):
    assert contents.main(["merge", str(write_draft(pack, rows))]) == 1
    assert words in capsys.readouterr().err
    assert not (pack / "contents.json").exists()


def test_check_reports_missing_catalog_then_counts(pack, capsys):
    assert contents.main([]) == 0
    assert "素材の中身の目録（contents.json）がありません。録画 1 本・画像 2 枚" in capsys.readouterr().out
    contents.main(["merge", str(write_draft(pack, [row(PIC, avoid={"reason": "third_party", "note": "他の作品"})]))])
    capsys.readouterr()
    assert contents.main(["check"]) == 0
    out = capsys.readouterr().out
    assert "画像 2 件のうち説明あり 1 件" in out
    assert "録画 1 件のうち説明あり 0 件。説明の無いもの 1 件:\n    assets/video/bg.mp4" in out
    assert "使わない印 1 件: pic.png（他の作品）" in out


def test_list_shows_marks(pack, capsys):
    assert contents.main(["list"]) == 1
    assert "どのパックにもありません" in capsys.readouterr().err
    contents.main(["merge", str(write_draft(pack, [row(BG, "video", time="night", place="街", fits=["夜の街"],
                                                       caution="人が映る")]))])
    capsys.readouterr()
    assert contents.main(["list", "video"]) == 0
    out = capsys.readouterr().out
    assert "録画 1 件（使わない印 0 件）" in out and "（夜・街）テストの絵。合う台詞: 夜の街" in out and "気をつける: 人が映る" in out
    assert contents.main(["list", "audio"]) == 1


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg が無い")
def test_frames_makes_sheets(pack, tmp_path, capsys):
    v = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=10",
                    "-t", "2", "-pix_fmt", "yuv420p", "-y", str(v)], check=True)
    imgs = tmp_path / "imgs"
    imgs.mkdir()
    for k in range(17):
        Image.new("RGBA", (10 + k, 10), (k * 10, 0, 0, 255)).save(imgs / f"i{k:02d}.png")
    assert contents.main(["frames", str(v), str(imgs), "--count", "3"]) == 0
    out = capsys.readouterr().out
    assert "（0.33・1・1.67 秒）" in out and out.count("画像の見本の絵") == 2 and "#17 " in out
    sheets = sorted((tmp_path / "作業" / "contents" / "frames").glob("*.png"))
    assert len(sheets) == 3
    with Image.open(next(s for s in sheets if "clip" in s.name)) as im:
        assert im.size[0] == contents.SHEET_COLS * contents.VIDEO_TILE_W


def test_frames_rejects_non_media(pack, tmp_path, capsys):
    t = tmp_path / "a.txt"
    t.write_text("x", encoding="utf-8")
    assert contents.main(["frames", str(t)]) == 1
    assert "録画・画像のファイルかフォルダではありません" in capsys.readouterr().err
