"""素材の API（写真・映像・地図・統計）。ネットには出ず、応答を差し替えて試す（決定 P43〜P46）。"""
import io
import json
import threading
import urllib.parse

import pytest
from PIL import Image

from mini_env import ENVS, Env
from src import config, credits, doctor, geo, stock, stock_api as api
from src.errors import RyousanError

SECRET = "SECRET-key-123"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    for k in ENVS:
        monkeypatch.delenv(k, raising=False)
    e = Env(tmp_path, monkeypatch)
    monkeypatch.setenv(api.DATA_ENV, str(tmp_path / "pdata"))
    monkeypatch.setattr(api, "INTERVAL_SEC", 0)
    return e


def put_keys(**kv):
    config.save_json(api.keys_path(), {k: kv.get(k, "") for k in api.KEY_NAMES})


def img(size=(400, 300), fmt="JPEG", mode="RGB", **kw) -> bytes:
    b = io.BytesIO()
    Image.new(mode, size, (200, 40, 40) if mode == "RGB" else (200, 40, 40, 90)).save(b, fmt, **kw)
    return b.getvalue()


class Net:
    """URL の頭で応答を返す。値は bytes・dict・(status, headers, bytes) か、その列（呼ばれるたびに次へ）。"""

    def __init__(self, table):
        self.table, self.calls, self.slept = table, [], []

    def __call__(self, url, headers, follow):
        self.calls.append((url, headers, follow))
        hit = max((k for k in self.table if url.startswith(k)), key=len, default=None)
        if hit is None:
            return api.Resp(404, {}, io.BytesIO(b""))
        v = self.table[hit]
        if isinstance(v, list):
            v = v.pop(0) if len(v) > 1 else v[0]
        if isinstance(v, Exception):
            raise v
        if isinstance(v, tuple):
            return api.Resp(v[0], v[1], io.BytesIO(v[2]))
        body = v if isinstance(v, bytes) else json.dumps(v).encode()
        return api.Resp(200, {"Content-Length": str(len(body))}, io.BytesIO(body))

    def http(self):
        return api.Http(self, sleep=self.slept.append)


# 形は各サービスの公式の説明にある応答の例から
PEXELS_V = {"videos": [{"id": 2499611, "width": 3840, "height": 2160, "url": "https://www.pexels.com/video/ships-at-sea-2499611/", "image": "https://images.pexels.com/v.jpg",
                        "duration": 22, "user": {"name": "Joey"}, "video_files": [
                            {"file_type": "video/mp4", "width": w, "height": h, "link": f"https://player.vimeo.com/{h}.mp4"} for w, h in ((960, 540), (3840, 2160), (1920, 1080))]}]}
PEXELS_P = {"photos": [{"id": 1, "width": 4000, "height": 3000, "url": "https://www.pexels.com/photo/a-1/", "photographer": "Lukas", "alt": "海",
                        "src": {"original": "https://images.pexels.com/o.jpg", "medium": "https://images.pexels.com/m.jpg"}}]}
PIXABAY_P = {"hits": [{"id": 9, "pageURL": "https://pixabay.com/photos/id-9/", "tags": "flower", "user": "Ana", "imageWidth": 4000, "imageHeight": 2250,
                       "webformatURL": "https://pixabay.com/get/w.jpg", "largeImageURL": "https://pixabay.com/get/l.jpg"}]}
PIXABAY_V = {"hits": [{"id": 125, "pageURL": "https://pixabay.com/videos/id-125/", "tags": "f", "duration": 12, "user": "Bo", "videos": {
    "large": {"url": "", "width": 0, "height": 0, "thumbnail": ""}, "medium": {"url": "https://cdn.pixabay.com/m.mp4", "width": 1920, "height": 1080, "thumbnail": "https://cdn.pixabay.com/m.jpg"},
    "tiny": {"url": "https://cdn.pixabay.com/t.mp4", "width": 480, "height": 270, "thumbnail": "https://cdn.pixabay.com/t.jpg"}}}]}
COVERR = {"hits": [{"id": "S1", "title": "Saw", "thumbnail": "https://storage.coverr.co/t/x", "duration": 11.6, "max_height": 1152, "max_width": 2048,
                    "urls": {"mp4_download": "https://storage.coverr.co/videos/x/download?token=t&filename=Cutting Wood"}}]}


def page(i, lic, mime="image/jpeg", w=1600, h=1200, **meta):
    return {"pageid": i, "index": i, "title": f"File:T{i}.jpg", "imageinfo": [{
        "url": f"https://upload.wikimedia.org/o{i}", "thumburl": f"https://upload.wikimedia.org/thumb/{i}/330px-T.png", "width": w, "height": h, "mime": mime,
        "descriptionurl": f"https://commons.wikimedia.org/wiki/File:T{i}.jpg",
        "extmetadata": {k: {"value": v} for k, v in {"LicenseShortName": lic, "Artist": "<a href='x'>Ian &amp; Co</a>", **meta}.items()}}]}


@pytest.mark.parametrize("name,want", [
    ("CC BY 4.0", "by"), ("CC BY-SA 3.0", "sa"), ("CC BY-NC-SA 2.0", "nc"), ("CC BY-NC-ND 4.0", "nd"), ("CC BY-SA 3.0-de", "sa"), ("CC0", "pd"), ("Public domain", "pd"),
    ("PD-USGov", "pd"), ("No restrictions", "pd"), ("GFDL", "unknown"), ("", "unknown"), ("Attribution", "unknown"), ("Copyrighted free use", "unknown"),
    ("https://creativecommons.org/licenses/by-nc-nd/4.0/", "nd"), ("http://creativecommons.org/licenses/publicdomain/", "pd"),
    ("https://creativecommons.org/publicdomain/mark/1.0/", "pd"), ("https://creativecommons.org/licenses/by/2.5/", "by")])
def test_ライセンスの名前を条件のきつさに直す(name, want):
    assert api.license_class(name) == want


def test_鍵の要るサービスはヘッダーで渡し転送先に付いて行かない(env):
    net = Net({"https://api.pexels.com/v1/videos/search": PEXELS_V, "https://api.coverr.co/videos": COVERR})
    api.pexels(net.http(), api.Query("船", "video", 3), SECRET)
    hits, _ = api.coverr(net.http(), api.Query("saw", "video", 3), SECRET)
    (u1, h1, f1), (u2, h2, f2) = net.calls
    assert h1 == {"Authorization": SECRET} and h2 == {"x-api-key": SECRET} and not f1 and not f2
    assert SECRET not in u1 + u2 and "locale=ja-JP" in u1 and "is_premium%3Afalse" in u2
    assert " " not in hits[0].files[0]["url"]


def test_鍵はどこにも残らない(env, capsys):
    put_keys(pexels=SECRET, pixabay=SECRET, coverr=SECRET)
    net = Net({"https://api.pexels.com/": PEXELS_P, "https://pixabay.com/api/": PIXABAY_P})
    res = stock.search("海", "image", 3, names="pexels,pixabay", http=net.http())
    assert [x["service"] for x in res["hits"]] == ["pexels", "pixabay"] and [x["no"] for x in res["hits"]] == [1, 2]
    config.save_json(config.out_dir() / "stock" / "x.json", res)
    assert stock.main(["list"]) == 0 and stock.main(["keys"]) == 0
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err and "入っている" in out.out
    for p in env.ws.rglob("*"):
        assert not p.is_file() or SECRET.encode() not in p.read_bytes()


@pytest.mark.parametrize("bad", [(401, {}, b""), (403, {}, b""), (429, {"Retry-After": "900"}, b""), OSError(f"https://pixabay.com/api/?key={SECRET}")])
def test_失敗のメッセージに鍵を出さない(env, bad):
    put_keys(pixabay=SECRET)
    with pytest.raises(RyousanError) as e:
        stock.search("海", "image", 3, names="pixabay", http=Net({"https://pixabay.com/": bad}).http())
    assert SECRET not in str(e.value) and "Pixabay" in str(e.value)


def test_壊れた鍵は通信の前に止める(env):
    put_keys(pexels="abc\ndef")
    with pytest.raises(RyousanError, match="貼り直して") as e:
        api.keys()
    assert "abc" not in str(e.value)


def test_鍵が無ければ飛ばして知らせ名指しなら止める(env):
    net = Net({"https://commons.wikimedia.org/": {"query": {"pages": {"1": page(1, "CC0")}}}})
    res = stock.search("ship", "image", 2, http=net.http())
    assert [x["service"] for x in res["hits"]] == ["commons"]
    assert any("Pexels・Pixabay" in n for n in res["notes"]) and any(n.startswith("Openverse:") for n in res["notes"])
    with pytest.raises(RyousanError, match="鍵がまだ"):
        stock.search("ship", "image", 2, names="pexels", http=net.http())


def test_混雑は待って取り直し断られたら止める(env):
    busy = {"error": {"code": "cirrussearch-too-busy-error"}}
    net = Net({"https://commons.wikimedia.org/": [busy, (503, {}, b""), {"query": {"pages": {"1": page(1, "CC BY 4.0")}}}]})
    hits, _ = api.commons(net.http(), api.Query("x", "image", 2))
    assert len(hits) == 1 and len(net.calls) == 3 and net.slept[:2] == [2, 5]
    net = Net({"https://commons.wikimedia.org/": (403, {}, b"")})
    with pytest.raises(RyousanError, match="回避せずに"):
        api.commons(net.http(), api.Query("y", "image", 2))
    assert len(net.calls) == 1


def test_検索の結果は使い回し壊れた応答は残さない(env):
    net = Net({"https://api.openverse.org/": {"results": []}})
    for _ in range(2):
        api.openverse(net.http(), api.Query("x", "image", 2))
    assert len(net.calls) == 1
    net = Net({"https://api.openverse.org/": [b"<html>", {"results": []}]})
    with pytest.raises(RyousanError, match="JSON ではありません"):
        api.openverse(net.http(), api.Query("z", "image", 2))
    api.openverse(net.http(), api.Query("z", "image", 2))


def test_Commonsは条件で外し許せば出す(env):
    pages = {str(i): page(i, lic) for i, lic in enumerate(("CC BY-SA 4.0", "CC BY 4.0", "GFDL", "Public domain"), 1)}
    net = Net({"https://commons.wikimedia.org/": {"query": {"pages": pages}}})
    hits, dropped = api.commons(net.http(), api.Query("x", "image", 9))
    assert [(x.license, x.credit_required) for x in hits] == [("CC BY 4.0", True), ("Public domain", False)] and dropped == 2
    assert hits[0].author == "Ian & Co"
    hits, dropped = api.commons(net.http(), api.Query("x", "image", 9, allow=frozenset({"sa"})))
    assert len(hits) == 3 and dropped == 1


@pytest.mark.parametrize("mime,w,want", [("image/jpeg", 1600, "o1"), ("image/jpeg", 9000, "3840px-T.png"), ("image/svg+xml", 500, "1920px-T.png"),
                                         ("image/tiff", 3000, "1920px-T.png"), ("image/tiff", 1000, "o1")])
def test_Commonsの大きい絵と特殊な形式は縮小版を取る(env, mime, w, want):
    net = Net({"https://commons.wikimedia.org/": {"query": {"pages": {"1": page(1, "CC0", mime, w, w // 2, Restrictions="personality")}}}})
    x = api.commons(net.http(), api.Query("x", "image", 1))[0][0]
    assert x.files[0]["url"].endswith(want) and abs(x.width / x.height - 2) < 0.01 and "肖像権" in x.notes[0]


def test_Archiveは既定で集めた映画だけを探し転載を外す(env):
    docs = [{"identifier": i, "title": i, "licenseurl": u} for i, u in (
        ("youtube-abc", "https://creativecommons.org/licenses/by/4.0/"), ("film", "http://creativecommons.org/licenses/publicdomain/"),
        ("nc", "https://creativecommons.org/licenses/by-nc/4.0/"))]
    net = Net({"https://archive.org/advancedsearch.php": {"response": {"docs": docs}}})
    hits, dropped = api.archive(net.http(), api.Query('fac"tory) OR (x', "video", 5))
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(net.calls[0][0]).query)["q"][0]
    assert [x.id for x in hits] == ["film"] and dropped == 2 and "collection:prelinger" in q and q.count("(") == q.count(")")


def test_NASAは選ばれてからファイルの場所を調べる(env):
    item = {"data": [{"nasa_id": "A B", "title": "T", "center": "GSFC", "description": "Courtesy of X", "photographer": "NASA/Bill"}],
            "links": [{"href": "http://images-assets.nasa.gov/a~small.jpg", "render": "image", "width": 640, "height": 480}]}
    net = Net({"https://images-api.nasa.gov/search": {"collection": {"items": [item]}},
               "https://images-api.nasa.gov/asset/A%20B": {"collection": {"items": [{"href": f"http://images-assets.nasa.gov/A B~{s}"} for s in ("orig.jpg", "small.jpg", "orig.tif")]}}})
    x = api.nasa(net.http(), api.Query("t", "image", 1))[0][0]
    assert x.author == "NASA/GSFC/Bill" and x.notes and x.preview.startswith("https://")
    fs = api.resolve(net.http(), vars(x))
    assert stock.pick(fs, "image", 1080)["url"] == "https://images-assets.nasa.gov/A%20B~orig.jpg" and len(fs) == 2


def test_映像は足りる中で一番小さいものを選ぶ():
    fs = [{"url": str(h), "width": h * 16 // 9, "height": h} for h in (540, 2160, 1080)]
    assert stock.pick(fs, "video", 1080)["url"] == "1080" and stock.pick(fs, "video", 2160)["url"] == "2160"
    assert stock.pick(fs[:1], "video", 1080)["url"] == "540"


def hit(**kw):
    return {**vars(api.Hit(service="commons", id="7", kind="image", title="海の<写真>", author="Ian", license="CC BY 4.0", klass="by",
                           page="https://commons.wikimedia.org/wiki/File:7", preview="", license_url="https://creativecommons.org/licenses/by/4.0/",
                           files=[{"url": "https://upload.wikimedia.org/7", "width": 10, "height": 10}], credit_required=True)), "no": 1, **kw}


def test_落として記録し二度目は落とさない(env):
    net = Net({"https://upload.wikimedia.org/7": img(fmt="WEBP")})
    r, new = stock.fetch(hit(), net.http(), 1080)
    p = config.workspace_dir() / r["path"]
    assert new and p.suffix == ".jpg" and Image.open(p).size == (400, 300) and "形式を変更" in r["credit"] and "CC BY 4.0" in r["credit"]
    r2, new = stock.fetch(hit(), net.http(), 1080)
    assert not new and r2 == r and len(net.calls) == 1
    assert [q.name for q in p.parent.iterdir()] == [p.name]


@pytest.mark.parametrize("data,suffix,size,changed", [
    (img((5000, 2500)), ".jpg", (3840, 1920), ["縮小"]), (img(fmt="PNG", mode="RGBA"), ".png", (400, 300), []),
    (img(fmt="WEBP", mode="RGBA"), ".png", (400, 300), ["形式"])])
def test_画像はjpgかpngにそろえる(tmp_path, data, suffix, size, changed):
    src = tmp_path / "a.raw"
    src.write_bytes(data)
    p, c, s = stock.finish_image(src, tmp_path / "v1.5_b")
    assert (p.suffix, s, c) == (suffix, size, changed) and Image.open(p).size == size


def test_画像でないものと途中で切れたものは残さない(env):
    with pytest.raises(RyousanError, match="開けません"):
        stock.fetch(hit(), Net({"https://upload.wikimedia.org/7": b"<html>no</html>"}).http(), 1080)
    with pytest.raises(RyousanError, match="途中で切れました"):
        stock.fetch(hit(), Net({"https://upload.wikimedia.org/7": (200, {"content-length": "999"}, b"abc")}).http(), 1080)
    assert not [p for p in stock.stock_dir().rglob("*") if p.is_file()]


def test_httpの場所と大きすぎるものは取らない(env, tmp_path):
    with pytest.raises(RyousanError, match="https でない"):
        Net({}).http().download("http://x.example/a", tmp_path / "a", 10)
    with pytest.raises(RyousanError, match="MB を超える"):
        Net({"https://x.example/": b"x" * 100}).http().download("https://x.example/a", tmp_path / "a", 10)
    assert not list(tmp_path.glob("a*"))


def test_記録は同時に書いても消えない(env):
    ts = [threading.Thread(target=stock.record, args=({"path": f"stock/{i}.jpg"},)) for i in range(12)]
    [t.start() for t in ts], [t.join() for t in ts]
    assert len(stock.records()) == 12


def test_投稿の説明欄に表記が入る(env):
    r, _ = stock.fetch(hit(), Net({"https://upload.wikimedia.org/7": img()}).http(), 1080)
    p = env.ws / "a.aup2"
    p.write_text("[project]\nversion=2011801\n[scene.0]\nscene=0\nname=Root\n[0]\nlayer=1\nscene=0\nframe=0,29\n[0.0]\neffect.name=画像ファイル\n"
                 f"ファイル={config.workspace_dir() / r['path']}\n", encoding="utf-8")
    c = credits.credits(p)
    assert c["credits"] == [r["credit"]] == c["required"] and c["not_in_manifest"] == []
    assert c["credit_links"][r["credit"]] == ["https://commons.wikimedia.org/wiki/File:7", "https://creativecommons.org/licenses/by/4.0/"]


def test_範囲を画面の比に広げる():
    w, s, e, n = geo.fit((122, 24, 150, 46), (1920, 1080))
    assert (s, n) == (24, 46) and abs((e - w) * geo.math.cos(geo.math.radians(35)) / (n - s) - 16 / 9) < 1e-6
    assert geo.fit((-180, -90, 180, 90), (1920, 960)) == (-180, -90, 180, 90)
    w, s, e, n = geo.fit((170, 50, 180, 60), (1920, 1080))
    assert e == 180 and w < 170
    with pytest.raises(RyousanError):
        geo.fit((-180, -60, 180, 85), (1920, 1080))
    for bad in ("1,2,3", "150,24,122,46", "170,0,190,10"):
        with pytest.raises(RyousanError):
            geo.parse_bbox(bad)


def world():
    sq = lambda a, b, c, d: [[a, b], [c, b], [c, d], [a, d], [a, b]]
    f = lambda i, *polys: {"properties": {"ISO_A3_EH": i, "ADM0_A3": "X" + i[:2], "NAME_JA": i, "NAME_EN": i}, "geometry": {"type": "MultiPolygon", "coordinates": list(polys)}}
    return {"features": [f("AAA", [sq(0, 0, 10, 10), sq(4, 4, 6, 6)]), f("BBB", [sq(100, 0, 110, 10)]), f("-99", [sq(-50, -50, 5, -1)])]}


def test_国境線を画面の座標にして塗る(env):
    rows = geo.shapes(world(), (0, 0, 10, 10), (200, 200))
    assert [r["id"] for r in rows] == ["AAA"]
    rows = geo.shapes(world(), (-10, -10, 10, 10), (200, 200))
    assert [r["id"] for r in rows] == ["AAA", "X-9"]
    assert min(x for x, _ in rows[1]["polygons"][0][0]) == -40
    im = geo.draw(rows, (200, 200), "ffffff", 2, geo.parse_fill(["AAA=ff0000@50"]))
    assert im.getpixel((120, 80)) == (255, 0, 0, 128) and im.getpixel((150, 50))[3] == 0 and im.getpixel((100, 50))[3] > 200


def test_衛星写真でない応答は残さない(env, monkeypatch):
    make = api.Http
    for body, word in ((b"<ServiceException>no layer</ServiceException>", "no layer"), (img((1920, 1080)), "1 色")):
        monkeypatch.setattr(api, "Http", lambda: make(Net({"https://gibs.earthdata.nasa.gov/": body})))
        with pytest.raises(RyousanError, match=word):
            geo.cmd_map(type("A", (), {"bbox": "122,24,150,46", "size": "1920x1080", "layer": "day", "date": None}))
    assert not list(stock.stock_dir().rglob("*.jpg"))


def test_西経で始まる範囲も受け取る(env, monkeypatch, capsys):
    net = Net({geo.NE: world()})
    make = api.Http
    monkeypatch.setattr(api, "Http", lambda: make(net))
    assert stock.main(["borders", "--bbox", "-10,-10,10,10", "--size", "200x200", "--fill", "AAA=ff0000"]) == 0
    assert stock.main(["borders", "--bbox", "-10,-10,10,10", "--fill", "ZZZ=ff0000"]) == 1
    assert "ZZZ は、この範囲にありません" in capsys.readouterr().err


def test_台本の地図は一度だけ取り表記を引き継ぐ(env, monkeypatch):
    from src import explain
    noisy = io.BytesIO()
    Image.effect_noise((384, 216), 60).convert("RGB").save(noisy, "JPEG")
    net = Net({"https://gibs.earthdata.nasa.gov/": noisy.getvalue(), geo.NE: world()})
    make = api.Http
    monkeypatch.setattr(api, "Http", lambda: make(net))
    script = lambda: {"size": [192, 108], "scenes": [{"type": "map", "bbox": [-10, -10, 10, 10], "fills": [{"id": "AAA"}]}, {"type": "term"}]}
    first, again = script(), script()
    explain.prepare(first)
    monkeypatch.setattr(api, "Http", lambda: pytest.fail("同じ地図を取り直した"))
    explain.prepare(again)
    m = first["scenes"][0]["_map"]
    assert m == again["scenes"][0]["_map"] and m["zoom"] == 50 and "_map" not in first["scenes"][1]
    assert stock.record_for(m["base"])["credit"] == geo.GIBS_CREDIT and stock.record_for(m["base"])["credit_required"]
    assert all(p.is_file() for p in (m["base"], m["lines"], *m["fills"]))


def test_統計を国ごとに並べて表記を出す(env, monkeypatch, capsys):
    row = lambda c, y, v: {"country": {"id": c[:2], "value": c}, "countryiso3code": c, "date": y, "value": v}
    net = Net({"https://api.worldbank.org/v2/indicator/NY.GDP.MKTP.CD": [[{"pages": 1}, [{"name": "GDP (current US$)", "source": {"value": "WDI"}, "sourceOrganization": "OECD"}]]],
               "https://api.worldbank.org/v2/country/JPN;USA/": [[{"pages": 1}, [row("JPN", "2021", 5.0e12), row("JPN", "2020", None), row("USA", "2020", 2.1e13)]]],
               "https://api.worldbank.org/v2/country/ZZZ/": [[{"message": [{"value": "invalid"}]}]]})
    make = api.Http
    monkeypatch.setattr(api, "Http", lambda: make(net))
    assert stock.main(["data", "gdp", "--countries", "jpn,usa", "--years", "2020-2021"]) == 0
    out = capsys.readouterr().out
    assert "| 2020 | — | 21,000,000,000,000 |" in out and "CC BY 4.0" in out and "OECD" in out
    assert stock.main(["data", "gdp", "--countries", "ZZZ"]) == 1


def test_使い方の誤りを知らせる(env, capsys):
    p = env.ws / "s.json"
    config.save_json(p, {"hits": [hit()]})
    for argv, word in ((["get", str(p), "5"], "番号 5"), (["search", "x", "--allow", "zz"], "zz"), (["search", "x", "--from", "zz"], "zz"),
                       (["search", "x", "-n", "99"], "1〜15"), (["search", "x", "--kind", "video", "--from", "openverse"], "映像を探せません")):
        assert stock.main(argv) == 1
        assert word in capsys.readouterr().err


def test_点検は鍵の有無だけを出す(env):
    assert doctor.check_stock()[0]["status"] == "warn"
    put_keys(pexels=SECRET)
    row = doctor.check_stock()[0]
    assert row["status"] == "ok" and "Pexels" in row["detail"] and SECRET not in str(row)
