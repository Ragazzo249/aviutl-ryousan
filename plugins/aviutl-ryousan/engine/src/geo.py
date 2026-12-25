"""衛星写真（NASA GIBS）・国境線（Natural Earth）・統計（世界銀行）を取る（決定 P46）。`python -m src.stock map / borders / data` が使う。

地図は緯度経度をそのまま縦横にした図で、真ん中の緯度で横の縮みを直す。map と borders は同じ計算なので、同じ bbox・size なら重なる。
"""
from __future__ import annotations

import datetime as dt
import math
import re
import urllib.parse
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance

from . import config, stock_api as api
from .errors import RyousanError

LAYERS = {"day": ("BlueMarble_ShadedRelief_Bathymetry", ""), "night": ("VIIRS_Black_Marble", "2016-01-01")}
NE = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/"
VIEWS = {"jpn": "ne_10m_admin_0_countries_jpn.geojson", "defacto": "ne_50m_admin_0_countries.geojson"}
NE_KEEP_SEC = 90 * 24 * 3600
GIBS_CREDIT = "衛星画像: NASA's Global Imagery Browse Services (GIBS), part of NASA's Earth Science Data and Information System (ESDIS)"
INDICATORS = {
    "gdp": ("NY.GDP.MKTP.CD", "GDP（今の米ドル）"), "gdp_growth": ("NY.GDP.MKTP.KD.ZG", "GDP の成長率（%）"),
    "gdp_per_capita": ("NY.GDP.PCAP.CD", "1 人あたり GDP（今の米ドル）"), "gdp_ppp": ("NY.GDP.MKTP.PP.CD", "GDP（購買力平価）"),
    "population": ("SP.POP.TOTL", "人口"), "fertility": ("SP.DYN.TFRT.IN", "合計特殊出生率"), "elderly": ("SP.POP.65UP.TO.ZS", "65 歳以上の割合（%）"),
    "life": ("SP.DYN.LE00.IN", "平均寿命"), "inflation": ("FP.CPI.TOTL.ZG", "物価の上昇率（%）"), "unemployment": ("SL.UEM.TOTL.ZS", "失業率（%）"),
    "exports": ("NE.EXP.GNFS.CD", "輸出（今の米ドル）"), "imports": ("NE.IMP.GNFS.CD", "輸入（今の米ドル）"),
    "military": ("MS.MIL.XPND.GD.ZS", "軍事費（GDP に占める %）"),
}


def parse_bbox(s: str) -> tuple[float, float, float, float]:
    try:
        w, b, e, n = (float(v) for v in s.split(","))
    except ValueError:
        raise RyousanError("--bbox は「西,南,東,北」の 4 つの数字で書いてください（例: 日本のまわり 122,24,150,46）") from None
    if not (-180 <= w < e <= 180 and -90 <= b < n <= 90):
        raise RyousanError("--bbox は西 < 東（-180〜180）・南 < 北（-90〜90）にしてください（日付変更線をまたぐ範囲は取れません）")
    return w, b, e, n


def parse_size(s: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d+)[x×](\d+)", s)
    if not m or not all(64 <= int(v) <= 3840 for v in m.groups()):
        raise RyousanError("--size は 1920x1080 の形で、どちらも 64〜3840 にしてください")
    return int(m[1]), int(m[2])


def fit(box, size) -> tuple[float, float, float, float]:
    """画面の縦横の比に合わせて、足りない向きの範囲を広げる。"""
    w, s, e, n = box
    c = max(0.2, math.cos(math.radians((s + n) / 2)))
    want = size[0] / size[1]
    dx, dy = e - w, n - s
    if dx * c / dy < want:
        dx = dy * want / c
    else:
        dy = dx * c / want
    if dx > 360 + 1e-6 or dy > 180 + 1e-6:
        raise RyousanError("この範囲は画面の縦横の比に合いません。範囲を狭めるか、世界全体なら --bbox -180,-90,180,90 --size 1920x960 にしてください")
    dx, dy = min(dx, 360), min(dy, 180)
    x0 = min(max((w + e) / 2 - dx / 2, -180), 180 - dx)
    y0 = min(max((s + n) / 2 - dy / 2, -90), 90 - dy)
    return x0, y0, x0 + dx, y0 + dy


def _tag(box) -> str:
    return "_".join(f"{v:g}" for v in box).replace("-", "m").replace(".", "p")


def _stock():
    from . import stock
    return stock


def map_image(asked, size, name: str = "day", day: str | None = None, reuse: bool = False) -> tuple[Path, tuple]:
    """衛星写真を取って (画像, 実際の範囲)。reuse なら、前に取った同じ画像を使う。"""
    st = _stock()
    box = fit(asked, size)
    layer, date = LAYERS.get(name, (name, ""))
    if day:
        try:
            date = dt.date.fromisoformat(day).isoformat()
        except ValueError:
            raise RyousanError("--date は 2024-05-01 の形で書いてください") from None
    url = "https://gibs.earthdata.nasa.gov/wms/epsg4326/best/wms.cgi?" + urllib.parse.urlencode(
        {"SERVICE": "WMS", "REQUEST": "GetMap", "VERSION": "1.1.1", "LAYERS": layer, "STYLES": "", "FORMAT": "image/jpeg", "SRS": "EPSG:4326",
         "BBOX": ",".join(f"{v:.6f}" for v in box), "WIDTH": size[0], "HEIGHT": size[1], **({"TIME": date} if date else {})})
    p = st.stock_dir() / "map" / f"{st.slug(name, 60)}{'_' + date if day else ''}_{_tag(asked)}_{size[0]}x{size[1]}.jpg"
    if reuse and p.is_file() and st.record_for(p):
        return p, box
    api.Http().download(url, p, st.IMAGE_LIMIT)
    try:
        with Image.open(p) as im:
            flat = all(lo == hi for lo, hi in im.convert("RGB").getextrema())
    except OSError:
        msg = api.plain(p.read_text(encoding="utf-8", errors="replace"))[:200]
        p.unlink()
        raise RyousanError(f"GIBS が画像を返しませんでした（層の名前か日付が違うかもしれません）: {msg}") from None
    if flat:
        p.unlink()
        raise RyousanError("GIBS の画像が 1 色でした（その日・その範囲のデータが無いようです。--date を変えてください）")
    st.record({"path": st.rel(p), "service": "gibs", "id": layer, "kind": "image", "title": layer, "author": "NASA", "license": "NASA の素材",
               "page": "https://www.earthdata.nasa.gov/gibs", "bbox": [round(v, 4) for v in box], "width": size[0], "height": size[1], "date": date,
               "notes": [], "credit": GIBS_CREDIT, "credit_required": True, "credit_links": [], "got": dt.date.today().isoformat()})
    return p, box


def cmd_map(a) -> int:
    size = parse_size(a.size)
    p, box = map_image(parse_bbox(a.bbox), size, a.layer, a.date)
    print(f"{p}（{size[0]}×{size[1]}）\n範囲: {', '.join(f'{v:.2f}' for v in box)}（西, 南, 東, 北）\n表記（必須）: {GIBS_CREDIT}")
    return 0


def clip(ring, x0, y0, x1, y1):
    """多角形を四角で切る（Sutherland–Hodgman）。"""
    for axis, lim, keep_low in ((0, x0, False), (0, x1, True), (1, y0, False), (1, y1, True)):
        if not ring:
            return []
        inside = (lambda p: p[axis] <= lim) if keep_low else (lambda p: p[axis] >= lim)
        out, prev = [], ring[-1]
        for cur in ring:
            if inside(cur) != inside(prev):
                t = (lim - prev[axis]) / (cur[axis] - prev[axis])
                out.append(tuple(lim if k == axis else prev[k] + t * (cur[k] - prev[k]) for k in (0, 1)))
            if inside(cur):
                out.append(cur)
            prev = cur
        ring = out
    return ring


def thin(ring, gap: float):
    out = []
    for p in ring:
        if not out or math.dist(p, out[-1]) >= gap:
            out.append(p)
    return out


def shapes(data: dict, box, size, gap: float = 1.0, margin: int = 40) -> list[dict]:
    """国ごとの多角形を、画面の左上を 0 とする px にする。画面の外へ margin まで残し、切り口の線が画面に出ないようにする。"""
    w, s, e, n = box
    kx, ky = size[0] / (e - w), size[1] / (n - s)
    out = []
    for f in data["features"]:
        g, pr = f.get("geometry") or {}, f["properties"]
        polys = [g["coordinates"]] if g.get("type") == "Polygon" else g.get("coordinates") or []
        got = []
        for poly in polys:
            rings = [thin(clip([((x - w) * kx, (n - y) * ky) for x, y, *_ in r], -margin, -margin, size[0] + margin, size[1] + margin), gap) for r in poly]
            if rings and len(rings[0]) >= 3 and all(min(v) < lim and max(v) > 0 for v, lim in zip(zip(*rings[0]), size)):
                got.append([rings[0], *[r for r in rings[1:] if len(r) >= 3]])
        if got:
            code = pr.get("ISO_A3_EH")
            out.append({"id": code if code and code != "-99" else pr.get("ADM0_A3"), "name": pr.get("NAME_JA") or pr.get("NAME"),
                        "name_en": pr.get("NAME_EN") or pr.get("NAME"), "polygons": got})
    return out


def _rgb(s: str) -> tuple[int, int, int]:
    if not re.fullmatch(r"[0-9a-fA-F]{6}", s):
        raise RyousanError(f"色 {s!r} は e4555a のように 6 桁で書いてください")
    return tuple(int(s[k:k + 2], 16) for k in (0, 2, 4))


def draw(rows: list[dict], size, line: str, width: float, fills: dict) -> Image.Image:
    z = 2  # 倍の大きさで描いて縮め、線のぎざぎざを消す
    big = (size[0] * z, size[1] * z)
    lines = Image.new("L", big, 0)
    im = Image.new("RGBA", size, (*_rgb(line), 0))
    up = lambda r: [(x * z, y * z) for x, y in r]
    for c in rows:
        if c["id"] in fills:
            rgb, op = fills[c["id"]]
            m = Image.new("L", big, 0)
            d = ImageDraw.Draw(m)
            for poly in c["polygons"]:
                d.polygon(up(poly[0]), fill=round(255 * op))
                for hole in poly[1:]:
                    d.polygon(up(hole), fill=0)
            m = m.resize(size, Image.LANCZOS)
            top = Image.new("RGBA", size, (*rgb, 0))
            top.putalpha(m)
            im = Image.alpha_composite(im, top)
    d = ImageDraw.Draw(lines)
    if width > 0:
        for c in rows:
            for poly in c["polygons"]:
                for r in poly:
                    d.line(up([*r, r[0]]), fill=255, width=max(1, round(width * z)), joint="curve")
    top = Image.new("RGBA", size, (*_rgb(line), 0))
    top.putalpha(lines.resize(size, Image.LANCZOS))
    return Image.alpha_composite(im, top)


def parse_fill(specs: list[str]) -> dict:
    out = {}
    for s in specs:
        m = re.fullmatch(r"([A-Za-z]{3})=([0-9a-fA-F]{6})(?:@(\d{1,3}))?", s)
        if not m or int(m[3] or 100) > 100:
            raise RyousanError(f"--fill {s!r} は「国の 3 文字=色@濃さ」で書いてください（例: JPN=e4555a@60）")
        out[m[1].upper()] = (_rgb(m[2]), int(m[3] or 100) / 100)
    return out


def borders_image(asked, size, line: str = "ffffff", width: float = 2, fill: list[str] = (), view: str = "jpn", reuse: bool = False):
    """国境線の透過 PNG を描いて (画像, 実際の範囲, 国の並び)。reuse で前の画像を使ったときの国の並びは空。"""
    st, fills = _stock(), parse_fill(fill)
    box = fit(asked, size)
    opt = "_".join([line, f"{width:g}", *sorted(s.replace("=", "").replace("@", "a") for s in fill)])
    p = st.stock_dir() / "map" / f"borders_{view}_{_tag(asked)}_{size[0]}x{size[1]}_{st.slug(opt, 60)}.png"
    if reuse and p.is_file() and st.record_for(p):
        return p, box, []
    rows = shapes(api.Http().json(NE + VIEWS[view], max_age=NE_KEEP_SEC), box, size)
    if gone := [k for k in fills if k not in {r["id"] for r in rows}]:
        raise RyousanError(f"{', '.join(gone)} は、この範囲にありません（ある国: {', '.join(sorted(r['id'] for r in rows))}）")
    p.parent.mkdir(parents=True, exist_ok=True)
    draw(rows, size, line, width, fills).save(p)
    # 点は AviUtl2 の座標（画面の真ん中が 0）で書く
    cx, cy = size[0] / 2, size[1] / 2
    config.save_json(p.with_suffix(".json"), {
        "bbox": [round(v, 4) for v in box], "size": list(size), "view": view, "source": NE + VIEWS[view],
        "countries": [{**c, "polygons": [[[[round(x - cx, 1), round(y - cy, 1)] for x, y in r] for r in poly] for poly in c["polygons"]]} for c in rows]})
    st.record({"path": st.rel(p), "service": "naturalearth", "id": VIEWS[view], "kind": "image", "title": "国境線", "author": "Natural Earth",
               "license": "Public domain", "page": "https://www.naturalearthdata.com/", "bbox": [round(v, 4) for v in box], "width": size[0],
               "height": size[1], "notes": [], "credit": "国境線: Made with Natural Earth", "credit_required": False, "credit_links": [],
               "got": dt.date.today().isoformat()})
    return p, box, rows


def cmd_borders(a) -> int:
    p, box, rows = borders_image(parse_bbox(a.bbox), parse_size(a.size), a.line, a.width, a.fill, a.view)
    print(f"{p}\n点の並び: {p.with_suffix('.json')}\n範囲: {', '.join(f'{v:.2f}' for v in box)}（西, 南, 東, 北）")
    print(f"国: {'・'.join(f'''{r['name']}（{r['id']}）''' for r in rows)}\n表記（任意）: 国境線: Made with Natural Earth")
    print("注意: 国境は Natural Earth の描き方。争いのある所は、出す前に目で確かめる")
    return 0


def cmd_data(a) -> int:
    st = _stock()
    code, label = INDICATORS.get(a.indicator.lower(), (a.indicator, ""))
    if not re.fullmatch(r"[A-Za-z0-9_.]+", code):
        raise RyousanError(f"指標 {a.indicator!r} が分かりません（{', '.join(INDICATORS)} か、世界銀行のコード）")
    cs = [c.strip().upper() for c in a.countries.split(",") if c.strip()]
    if not cs or not all(re.fullmatch(r"[A-Z0-9]{2,3}", c) for c in cs):
        raise RyousanError("--countries は JPN,USA のように 3 文字のコードで書いてください（世界全体は WLD）")
    m = re.fullmatch(r"(\d{4})(?:-(\d{4}))?", a.years)
    if not m or int(m[2] or m[1]) < int(m[1]):
        raise RyousanError("--years は 2000-2024 の形で書いてください")
    y0, y1 = int(m[1]), int(m[2] or m[1])
    http, base = api.Http(), "https://api.worldbank.org/v2/"

    def ask(url: str) -> list:
        d = http.json(url)
        if not isinstance(d, list) or len(d) < 2:
            msg = (d[0].get("message") or [{}])[0].get("value", "") if isinstance(d, list) and d and isinstance(d[0], dict) else ""
            raise RyousanError(f"世界銀行にその指標か国がありません（{msg or code}）")
        if (d[0].get("pages") or 1) > 1:
            raise RyousanError("国か年が多すぎます。減らしてください")
        return d[1] or []
    info = (ask(f"{base}indicator/{code}?format=json") or [{}])[0]
    rows = ask(f"{base}country/{';'.join(cs)}/indicator/{code}?format=json&date={y0}:{y1}&per_page=1000")
    series: dict[str, dict] = {}
    for r in rows:
        s = series.setdefault(r["countryiso3code"] or r["country"]["id"], {"name_en": r["country"]["value"], "values": {}})
        if r["value"] is not None:
            s["values"][r["date"]] = r["value"]
    for s in series.values():
        s["values"] = dict(sorted(s["values"].items()))
    if not any(s["values"] for s in series.values()):
        raise RyousanError("その国・年の値がまだありません")
    credit = f"データ: World Bank, {(info.get('source') or {}).get('value') or 'Open Data'}「{info.get('name') or code}」（CC BY 4.0）"
    page = f"https://data.worldbank.org/indicator/{code}"
    p = st.stock_dir() / "data" / f"{code}_{'-'.join(cs)[:60]}_{y0}-{y1}.json"
    config.save_json(p, {"indicator": code, "label": label or info.get("name"), "name_en": info.get("name"), "note_en": info.get("sourceNote"),
                         "original_source": info.get("sourceOrganization"), "credit": credit, "page": page,
                         "got": dt.date.today().isoformat(), "series": series})
    years = sorted({y for s in series.values() for y in s["values"]})
    print(f"{label or info.get('name')}（{code}）\n\n| 年 | {' | '.join(series)} |\n|---|{'---|' * len(series)}")
    for y in years:
        print(f"| {y} | " + " | ".join(f"{v:,.4g}" if isinstance(v := s["values"].get(y), float) and abs(v) < 1e4 else f"{v:,.0f}" if v is not None else "—"
                                       for s in series.values()) + " |")
    print(f"\n記録: {p}\n元の出どころ: {api.plain(info.get('sourceOrganization'))[:300]}\n表記（必須。説明欄に自分で足す）: {credit} {page}")
    return 0


def toned(p: Path, light: float, color: float) -> Path:
    """文字を載せる地図のために、暗く・色を薄くした写し。表記は元の画像と同じものを引き継ぐ。"""
    st = _stock()
    out = p.with_name(f"{p.stem}_l{round(light * 100)}c{round(color * 100)}.jpg")
    if not out.is_file():
        with Image.open(p) as im:
            ImageEnhance.Brightness(ImageEnhance.Color(im.convert("RGB")).enhance(color)).enhance(light).save(out, quality=93)
    if not st.record_for(out):
        st.record({**st.record_for(p), "path": st.rel(out)})
    return out


def add_commands(sub) -> None:
    m = sub.add_parser("map")
    m.add_argument("--bbox", required=True)
    m.add_argument("--layer", default="day")
    m.add_argument("--date")
    m.add_argument("--size", default="1920x1080")
    m.set_defaults(run=cmd_map)
    b = sub.add_parser("borders")
    b.add_argument("--bbox", required=True)
    b.add_argument("--size", default="1920x1080")
    b.add_argument("--line", default="ffffff")
    b.add_argument("--width", type=float, default=2)
    b.add_argument("--fill", action="append", default=[])
    b.add_argument("--view", choices=tuple(VIEWS), default="jpn")
    b.set_defaults(run=cmd_borders)
    d = sub.add_parser("data")
    d.add_argument("indicator")
    d.add_argument("--countries", required=True)
    d.add_argument("--years", default=f"2000-{dt.date.today().year - 1}")
    d.set_defaults(run=cmd_data)
