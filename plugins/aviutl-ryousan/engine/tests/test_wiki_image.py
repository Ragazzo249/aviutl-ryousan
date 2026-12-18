"""Minecraft Wiki からの画像の取得（YMM4 版 P53）。ネットには出ず、応答を差し替えて試す。"""
import io
import json
import urllib.request

import pytest
from PIL import Image

from mini_env import ENVS, Env
from src import wiki_image as wi



@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENVS:
        monkeypatch.delenv(k, raising=False)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    pj = e.pack / "pack.json"
    pj.write_text(json.dumps({**json.loads(pj.read_text(encoding="utf-8")), "visibility": "internal"}, ensure_ascii=False),
                  encoding="utf-8")  # 内向けのパックは、取った画像を仲間に配ってよい（redistribute internal）
    return {"ws": e.ws, "pack": e.pack}


def png(size, mode="RGBA", fmt="PNG", frames=1) -> bytes:
    buf = io.BytesIO()
    ims = [Image.new(mode, size, (i * 40, 0, 0, 0 if mode == "RGBA" else 255) if mode == "RGBA" else i)
           for i in range(frames)]
    if frames > 1:
        ims[0].save(buf, fmt, save_all=True, append_images=ims[1:])
    else:
        ims[0].save(buf, fmt)
    return buf.getvalue()


class Fake:
    def __init__(self, responses: dict):
        self.responses, self.urls, self.sleeps, self.t = responses, [], [], 1000.0

    def http(self, url):
        self.urls.append(url)
        status, body = self.responses.get(url, (404, b""))
        return wi.Response(status, url, body)

    def client(self, state):
        return wi.Client(self.http, state, clock=lambda: self.t, sleep=self.sleeps.append)


PAGE_HTML = """<html><head><script>var x="/images/Script_Only.png";</script></head><body>
<div class="mw-parser-output"><p>Goats are <b>neutral</b> mobs.</p>
<img src="/images/thumb/Goat_%28two_horns%29_JE1_BE1.png/150px-Goat_%28two_horns%29_JE1_BE1.png?abc">
<a href="/w/File:Baby_Goat_JE1_BE1.png"><img src="/images/Baby_Goat_JE1_BE1.png?123"></a>
<img src="/images/Invicon_Goat_Horn.png"><p>Screaming goats &amp; more.</p></div></body></html>"""


def test_find_lists_images_saves_text_and_waits(env, tmp_path):
    f = Fake({"https://minecraft.wiki/w/Goat": (200, PAGE_HTML.encode())})
    c = f.client(tmp_path / "st")
    (tmp_path / "st").mkdir()
    (tmp_path / "st" / "last_request.txt").write_text(str(f.t - 1.0), encoding="utf-8")
    r = wi.find("Goat", c)
    assert f.urls == ["https://minecraft.wiki/w/Goat"]
    assert f.sleeps == [pytest.approx(2.0)]  # 前の取得から 1 秒しか経っていない → 3 秒まで待つ
    assert r["images"] == ["Goat_(two_horns)_JE1_BE1.png", "Baby_Goat_JE1_BE1.png", "Invicon_Goat_Horn.png"]
    text = open(r["text"], encoding="utf-8").read()
    assert "Goats are neutral mobs." in text and "Screaming goats & more." in text and "Script_Only" not in text
    log = [json.loads(x) for x in (tmp_path / "st" / "requests.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(x["url"], x["status"]) for x in log] == [("https://minecraft.wiki/w/Goat", 200)]


def test_get_scales_small_icon_and_registers_source(env, tmp_path, capsys):
    url = "https://minecraft.wiki/images/Invicon_Goat_Horn.png"
    f = Fake({url: (200, png((16, 16)))})
    r = wi.get("Invicon_Goat_Horn.png", page="Goat Horn", client=f.client(tmp_path / "st"), today="2026-11-18")
    assert f.urls == [url]
    assert r["name"] == "wiki_Invicon_Goat_Horn_x20.png" and r["size"] == [320, 320] and r["scale"] == 20
    saved = env["pack"] / "assets" / "image" / "wiki" / "wiki_Invicon_Goat_Horn_x20.png"
    assert Image.open(saved).size == (320, 320)
    rows = json.loads((env["pack"] / "assets.json").read_text(encoding="utf-8"))["assets"]
    row = next(a for a in rows if a["path"] == "${PACK}/assets/image/wiki/wiki_Invicon_Goat_Horn_x20.png")
    assert url in row["source"] and "https://minecraft.wiki/w/Goat_Horn" in row["source"] and "Claude-User" in row["source"]
    assert row["redistribute"] == "internal" and row["checked"] == "2026-11-18" and row["kind"] == "image"
    assert "元 16x16" in row["note"] and "最近傍で 20 倍" in row["note"] and "CC BY-NC-SA" in row["license"]


def test_get_gif_takes_first_frame(env, tmp_path):
    url = "https://minecraft.wiki/images/Invicon_Clock.gif"
    f = Fake({url: (200, png((16, 16), mode="P", fmt="GIF", frames=3))})
    r = wi.get("Invicon_Clock.gif", client=f.client(tmp_path / "st"))
    assert r["name"] == "wiki_Invicon_Clock_f0_x20.png" and r["first_frame"]


def test_large_image_is_not_scaled_and_name_drops_parentheses(env, tmp_path):
    url = "https://minecraft.wiki/images/Goat_%28two_horns%29_JE1_BE1.png"
    f = Fake({url: (200, png((612, 650)))})
    r = wi.get("Goat_(two_horns)_JE1_BE1.png", page="Goat", client=f.client(tmp_path / "st"))
    assert r["name"] == "wiki_Goat_two_horns_JE1_BE1.png" and r["scale"] == 1 and r["processing"] == "なし"


def test_404_does_not_try_special_filepath(env, tmp_path, capsys):
    f = Fake({})
    c = f.client(tmp_path / "st")
    with pytest.raises(wi.WikiNotFound, match="find Goat"):
        wi.get("Goat.png", page="Goat", client=c)
    assert f.urls == ["https://minecraft.wiki/images/Goat.png"]  # robots.txt が禁止する Special:FilePath へは行かない
    assert not (env["pack"] / "assets" / "image" / "wiki").exists()


@pytest.mark.parametrize("status", [403, 429])
def test_403_and_429_stop(env, tmp_path, monkeypatch, capsys, status):
    url = "https://minecraft.wiki/images/Goat.png"
    f = Fake({url: (status, b"")})
    monkeypatch.setattr(wi, "urllib_get", f.http)
    monkeypatch.setattr(wi.Client.__init__, "__defaults__", (f.http, None, lambda: f.t, f.sleeps.append))
    assert wi.main(["get", "Goat.png"]) == 3
    assert "回避・取り直しはしません" in capsys.readouterr().err
    assert f.urls == [url]


@pytest.mark.parametrize("page", ["File:Goat.png", "Special:FilePath/Goat.png", "user:Someone", "Goat?action=raw", ""])
def test_denied_pages_are_not_requested(env, tmp_path, page):
    f = Fake({})
    with pytest.raises(wi.RyousanError, match="取れません"):
        wi.find(page, f.client(tmp_path / "st"))
    assert f.urls == []


def test_existing_different_file_is_not_overwritten(env, tmp_path):
    url = "https://minecraft.wiki/images/Mud_JE1_BE1.png"
    dest = env["pack"] / "assets" / "image" / "wiki" / "wiki_Mud_JE1_BE1.png"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"other")
    f = Fake({url: (200, png((300, 300)))})
    with pytest.raises(wi.RyousanError, match="上書きしません"):
        wi.get("Mud_JE1_BE1.png", client=f.client(tmp_path / "st"))
    assert dest.read_bytes() == b"other"


def test_same_file_again_is_reused(env, tmp_path):
    url = "https://minecraft.wiki/images/Mud_JE1_BE1.png"
    f = Fake({url: (200, png((300, 300)))})
    assert not wi.get("Mud_JE1_BE1.png", client=f.client(tmp_path / "st"))["reused"]
    assert wi.get("Mud_JE1_BE1.png", client=f.client(tmp_path / "st"))["reused"]
    rows = json.loads((env["pack"] / "assets.json").read_text(encoding="utf-8"))["assets"]
    assert sum(a["path"].endswith("wiki_Mud_JE1_BE1.png") for a in rows) == 1


def test_urllib_get_sends_claude_user_and_does_not_follow_redirects(monkeypatch):
    seen = {}

    class Opener:
        def open(self, req, timeout):
            seen["ua"] = req.get_header("User-agent")
            raise urllib.error.HTTPError(req.full_url, 302, "Found", {"Location": "/w/Special:Foo"}, None)

    def build_opener(*handlers):
        seen["handlers"] = handlers
        return Opener()

    import urllib.error
    monkeypatch.setattr(urllib.request, "build_opener", build_opener)
    r = wi.urllib_get("https://minecraft.wiki/images/X.png")
    assert seen["ua"] == "Claude-User" and r.status == 302 and r.location == "/w/Special:Foo"
    assert wi._NoRedirect in seen["handlers"]


def test_get_follows_the_domain_of_the_channel_pack(env, tmp_path):
    """組み立てと同じく、そのパックのフォーマットで作る動画のチャンネルのパックの分野で決める（決定 P26）。"""
    d = env["pack"].parent / "mych"
    d.mkdir()
    dom = {"version": 1, "name": "食べ物", "words": ["バナナ"], "kinds": {"trivia": {"label": "小ネタ", "trivia": True}}}
    (d / "pack.json").write_text(json.dumps({"version": 1, "name": "mych", "formats_of": ["minipack"], "domain": dom},
                                            ensure_ascii=False), encoding="utf-8")
    f = Fake({})
    with pytest.raises(wi.RyousanError, match="素材パック mych の pack.json の domain.minecraft に wiki_image が無い"):
        wi.get("Goat.png", page="Goat", pack_name="minipack", client=f.client(tmp_path / "st"))
    assert f.urls == []
