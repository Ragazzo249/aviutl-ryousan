"""写真・映像を探せるサービスの API を呼び、候補を同じ形にそろえる（決定 P43〜P45）。`python -m src.stock` が使う。

取り方:
  - User-Agent は Claude-User。ブラウザを装わない。同じ所へは続けて呼ばず、間を空ける。
  - 混雑（429・5xx・Commons の too-busy）だけ、待って取り直す。401・403 は回避せず止める。
  - 鍵は API の呼び出しにだけ付け、転送先やファイルの取得には付けない。エラーには URL の ? から後ろを出さない。
  - 検索の結果は 24 時間使い回す（Pixabay の規約。ほかも同じにする）。
"""
from __future__ import annotations

import hashlib
import html
import http.client
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import config
from .errors import RyousanError

USER_AGENT = "Claude-User"
TIMEOUT_SEC = 25
INTERVAL_SEC = 1.0
RETRY_WAITS = (2, 5, 10)
RETRY_AFTER_MAX = 30
CACHE_SEC = 24 * 3600
JSON_MAX = 64 * 1024 * 1024
DATA_ENV = "CLAUDE_PLUGIN_DATA"
KEY_NAMES = ("pexels", "pixabay", "coverr")
CLASSES = {"sa": "継承（SA。作品にも同じ条件が付くことがある）", "nc": "非営利だけ（NC）", "nd": "改変禁止（ND）", "unknown": "条件が分からない"}


class ServiceError(RyousanError):
    pass


class Busy(ServiceError):
    """待てば通るかもしれない失敗。"""


@dataclass
class Resp:
    status: int
    headers: dict
    stream: object


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # urllib は鍵のヘッダーを付けたまま別の所へ付いて行く
        return None


class _HttpsRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, newurl) if newurl.startswith("https://") else None


def urllib_open(url: str, headers: dict, follow: bool) -> Resp:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **headers})
    opener = urllib.request.build_opener(_HttpsRedirect if follow else _NoRedirect)
    try:
        r = opener.open(req, timeout=TIMEOUT_SEC)
        return Resp(r.status, dict(r.headers), r)
    except urllib.error.HTTPError as e:
        return Resp(e.code, dict(e.headers), e)


def where(url: str) -> str:
    u = urllib.parse.urlsplit(url)
    return f"{u.netloc}{u.path}"


class Http:
    def __init__(self, open_: Callable[[str, dict, bool], Resp] = urllib_open, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.time, cache: Path | None = None):
        self.open_, self.sleep, self.clock = open_, sleep, clock
        self.cache = cache if cache is not None else config.out_dir() / "stock" / "cache"
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    def _pace(self, host: str, interval: float) -> None:
        with self._lock:
            now = self.clock()
            at = max(now, self._last.get(host, 0) + interval)
            self._last[host] = at
        if at > now:
            self.sleep(at - now)

    def _once(self, url: str, headers: dict, follow: bool, interval: float, keyed: bool = False) -> Resp:
        if not url.startswith("https://"):
            raise ServiceError(f"https でない所からは取りません: {where(url)}")
        self._pace(urllib.parse.urlsplit(url).netloc, interval)
        try:
            r = self.open_(url, headers, follow)
        except (OSError, http.client.HTTPException) as e:
            raise Busy(f"{where(url)} につながりません（{type(e).__name__}）") from None
        if r.status == 200:
            return r
        if r.status == 429 or r.status >= 500:
            e = Busy(f"{where(url)} が混んでいます（{r.status}）。しばらく待ってから、もう一度流してください")
            ra = str({k.lower(): v for k, v in r.headers.items()}.get("retry-after") or "")
            e.after = int(ra) if ra.isdigit() else None
            raise e
        if r.status in (401, 403):
            raise ServiceError(f"{where(url)} に断られました（{r.status}）。"
                               + ("鍵が違うか、使えない状態です。`keys --open` で確かめてください" if keyed else "回避せずに止めます"))
        raise ServiceError(f"{where(url)} から取れません（{r.status}）")

    def retry(self, run: Callable[[], object]):
        for wait in (*RETRY_WAITS, None):
            try:
                return run()
            except Busy as e:
                after = getattr(e, "after", None)
                if wait is None or (after or 0) > RETRY_AFTER_MAX:
                    raise
                self.sleep(max(wait, after or 0))

    def json(self, url: str, headers: dict | None = None, keyed: bool = False, check: Callable[[object], None] | None = None,
             cache_as: str | None = None, max_age: float = CACHE_SEC):
        """cache_as: 使い回しの見出し（鍵の入った URL をファイル名の元にしないため）。無ければ url。"""
        p = self.cache / (hashlib.sha1((cache_as or url).encode()).hexdigest() + ".json")
        if p.is_file() and self.clock() - p.stat().st_mtime < max_age:
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except ValueError:
                pass

        def run():
            r = self._once(url, headers or {}, False, INTERVAL_SEC, keyed)
            try:
                body = r.stream.read(JSON_MAX + 1)
            except (OSError, http.client.HTTPException) as e:
                raise Busy(f"{where(url)} の応答が途中で切れました（{type(e).__name__}）") from None
            if len(body) > JSON_MAX:
                raise ServiceError(f"{where(url)} の応答が大きすぎます")
            try:
                data = json.loads(body.decode("utf-8-sig"))
            except ValueError:
                raise ServiceError(f"{where(url)} の応答が JSON ではありません（API の形が変わったかもしれません）") from None
            if check:
                check(data)
            return data
        data = self.retry(run)
        self.cache.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)
        return data

    def download(self, url: str, dest: Path, limit: int, interval: float = 0.3) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")

        def run():
            r = self._once(url, {}, True, interval)
            size = 0
            with part.open("wb") as f:
                while True:
                    try:
                        b = r.stream.read(1 << 20)
                    except (OSError, http.client.HTTPException) as e:
                        raise Busy(f"{where(url)} が途中で切れました（{type(e).__name__}）") from None
                    if not b:
                        break
                    size += len(b)
                    if size > limit:
                        raise ServiceError(f"{where(url)} が {limit // (1 << 20)} MB を超えるので止めました")
                    f.write(b)
            want = {k.lower(): v for k, v in r.headers.items()}.get("content-length")
            if want and str(want).isdigit() and int(want) != size:
                raise Busy(f"{where(url)} が途中で切れました")
            os.replace(part, dest)
            return dest
        try:
            return self.retry(run)
        finally:
            part.unlink(missing_ok=True)


# ---- 鍵 -------------------------------------------------------------------

def keys_path() -> Path:
    root = os.environ.get(DATA_ENV, "").strip()
    if not root or root.startswith("${"):
        raise RyousanError(f"{DATA_ENV} が渡されていません（鍵の置き場所が決まりません）。スキルの手順どおり ${{CLAUDE_PLUGIN_DATA}} を入れて呼んでください")
    return Path(root) / "stock" / "api_keys.json"


def keys() -> dict[str, str]:
    """入っている鍵だけ。値は表示しない。"""
    try:
        p = keys_path()
    except RyousanError:
        return {}
    if not p.is_file():
        return {}
    data, out = config.load_json(p, "素材の API の鍵のファイル "), {}
    for k in KEY_NAMES:
        v = data.get(k)
        if isinstance(v, str) and v.strip():
            if not re.fullmatch(r"[\x21-\x7e]+", v.strip()):
                raise RyousanError(f"{k} の鍵に、空白か英数字でない文字が混ざっています。`keys --open` で貼り直してください")
            out[k] = v.strip()
    return out


# ---- ライセンス -----------------------------------------------------------

def license_class(name: str) -> str:
    """pd / by / sa / nc / nd / unknown。いくつも当たるときは、きついほう。"""
    s = re.sub(r"[\s_/]+", "-", (name or "").strip().lower())
    if re.match(r"(cc-?)?by(-|$)|https?:-+creativecommons\.org-licenses-by", s):
        t = re.split(r"[-.]", s)
        return "nd" if "nd" in t else "nc" if "nc" in t else "sa" if "sa" in t else "by"
    if re.match(r"cc-?0|pdm|pd(-|$)|public-?domain|no-restrictions|https?:-+creativecommons\.org-(publicdomain|licenses-publicdomain)", s):
        return "pd"
    return "unknown"


def cc_name(url: str) -> str:
    m = re.search(r"creativecommons\.org/licenses/(by[a-z-]*)/([\d.]+)", url or "", re.I)
    if m:
        return f"CC {m.group(1).upper()} {m.group(2)}"
    if re.search(r"creativecommons\.org/publicdomain/zero", url or "", re.I):
        return "CC0"
    return "Public domain" if re.search(r"creativecommons\.org/(publicdomain|licenses/publicdomain)", url or "", re.I) else (url or "")


@dataclass
class Hit:
    service: str
    id: str
    kind: str
    title: str
    author: str
    license: str
    klass: str                 # license_class の値か "service"（サービス独自の、商用に使える条件）
    page: str
    preview: str
    license_url: str = ""
    width: int = 0
    height: int = 0
    seconds: float = 0
    files: list = field(default_factory=list)  # [{url, width, height}]。空なら get のときに取りに行く
    credit_required: bool = False
    notes: list = field(default_factory=list)


@dataclass
class Query:
    text: str
    kind: str                  # image / video
    n: int
    tall: bool = False
    allow: frozenset = frozenset()

    @property
    def ja(self) -> bool:
        return bool(re.search(r"[぀-ヿ㐀-鿿]", self.text))

    def ok(self, klass: str) -> bool:
        return klass in ("pd", "by", "service") or klass in self.allow


def plain(s: str | None) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def _url(base: str, **q) -> str:
    return base + "?" + urllib.parse.urlencode({k: v for k, v in q.items() if v not in (None, "")})


def _int(v) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


# ---- 各サービス: (Http, Query, 鍵) -> (候補, 除いた数) ----------------------

def pexels(h: Http, q: Query, key: str):
    video = q.kind == "video"
    url = _url("https://api.pexels.com/v1/videos/search" if video else "https://api.pexels.com/v1/search",
               query=q.text, per_page=q.n, orientation="portrait" if q.tall else "landscape", locale="ja-JP" if q.ja else "en-US")
    d = h.json(url, {"Authorization": key}, keyed=True)
    out = []
    for x in d["videos" if video else "photos"]:
        base = dict(service="pexels", id=str(x["id"]), kind=q.kind, license="Pexels License", klass="service",
                    license_url="https://www.pexels.com/license/", page=x["url"], width=x["width"], height=x["height"])
        if video:
            name = x["url"].rstrip("/").rsplit("/", 1)[-1].replace("-", " ")
            out.append(Hit(title=name, author=x["user"]["name"], preview=x["image"], seconds=x["duration"],
                           files=[{"url": f["link"], "width": f.get("width") or 0, "height": f.get("height") or 0}
                                  for f in x["video_files"] if f.get("file_type") == "video/mp4"], **base))
        else:
            out.append(Hit(title=x.get("alt") or "", author=x["photographer"], preview=x["src"]["medium"],
                           files=[{"url": x["src"]["original"], "width": x["width"], "height": x["height"]}], **base))
    return out, 0


def pixabay(h: Http, q: Query, key: str):
    video = q.kind == "video"
    base = "https://pixabay.com/api/videos/" if video else "https://pixabay.com/api/"
    p = dict(q=q.text[:100], lang="ja" if q.ja else "en", per_page=max(3, q.n), safesearch="true",
             **({} if video else {"image_type": "photo", "orientation": "vertical" if q.tall else "horizontal"}))
    d = h.json(_url(base, key=key, **p), keyed=True, cache_as=_url(base, **p))
    out = []
    for x in d["hits"][:q.n]:
        c = dict(service="pixabay", id=str(x["id"]), kind=q.kind, title=x.get("tags") or "", author=x["user"], license="Pixabay Content License",
                 klass="service", license_url="https://pixabay.com/service/license-summary/", page=x["pageURL"])
        if video:
            fs = [{"url": v["url"], "width": v["width"], "height": v["height"]} for v in x["videos"].values() if v.get("url")]
            big = max(fs, key=lambda f: f["width"])
            out.append(Hit(preview=x["videos"]["tiny"]["thumbnail"], seconds=x["duration"], width=big["width"], height=big["height"], files=fs, **c))
        else:
            # 承認前の鍵で取れるのは長い辺 1280 まで
            s = min(1, 1280 / max(x["imageWidth"], x["imageHeight"]))
            w, t = round(x["imageWidth"] * s), round(x["imageHeight"] * s)
            out.append(Hit(preview=x["webformatURL"], width=w, height=t, files=[{"url": x["largeImageURL"], "width": w, "height": t}], **c))
    return out, 0


def coverr(h: Http, q: Query, key: str):
    d = h.json(_url("https://api.coverr.co/videos", query=q.text, page_size=q.n, urls="true",
                    filter=f"is_premium:false,is_vertical:{'true' if q.tall else 'false'}"), {"x-api-key": key}, keyed=True)
    return [Hit(service="coverr", id=str(x["id"]), kind="video", title=x.get("title") or "", author="Coverr", license="Coverr License", klass="service",
                license_url="https://coverr.co/license", page="https://coverr.co", preview=x.get("thumbnail") or "",
                width=_int(x.get("max_width")), height=_int(x.get("max_height")), seconds=float(x.get("duration") or 0), credit_required=True,
                files=[{"url": x["urls"]["mp4_download"].replace(" ", "%20"), "width": _int(x.get("max_width")), "height": _int(x.get("max_height"))}])
            for x in d["hits"] if (x.get("urls") or {}).get("mp4_download")], 0


THIRD_PARTY = re.compile(r"copyright|©|\(c\)|courtesy|getty|all rights reserved", re.I)


def nasa(h: Http, q: Query, key: str = ""):
    d = h.json(_url("https://images-api.nasa.gov/search", q=q.text, media_type=q.kind, page_size=q.n))
    out = []
    for it in d["collection"]["items"][:q.n]:
        x = it["data"][0]
        links = [ln for ln in it.get("links") or [] if ln.get("render") == "image" and ln.get("href")]
        small = [ln for ln in links if "~small" in ln["href"]] or [ln for ln in links if ln.get("rel") == "preview"] or links
        big = max(links, key=lambda ln: ln.get("width") or 0, default={}) if q.kind == "image" else {}
        who = x.get("photographer") or x.get("secondary_creator") or ""
        notes = ["説明に第三者の権利らしい言葉がある。ページで確かめる"] if THIRD_PARTY.search(f"{x.get('description', '')} {who}") else []
        out.append(Hit(service="nasa", id=x["nasa_id"], kind=q.kind, title=x.get("title") or "",
                       author="/".join(["NASA", *[s for s in (x.get("center"), who.removeprefix("NASA/")) if s]]), license="NASA の素材（ふつうは著作権なし。推薦に見せない）",
                       klass="service", license_url="https://www.nasa.gov/nasa-brand-center/images-and-media/",
                       page="https://images.nasa.gov/details/" + urllib.parse.quote(x["nasa_id"]), preview=_https(small[0]["href"]) if small else "",
                       width=big.get("width") or 0, height=big.get("height") or 0, credit_required=True, notes=notes))
    return out, 0


def _https(url: str) -> str:
    url = re.sub(r"^http://", "https://", url)
    return urllib.parse.quote(url, safe="%/:?&=~+,;@!$'()*#")


def _commons_check(d) -> None:
    if isinstance(d, dict) and d.get("error"):
        code = str(d["error"].get("code"))
        if "busy" in code or code in ("maxlag", "ratelimited"):
            raise Busy("Wikimedia Commons の検索が混んでいます。しばらく待ってから、もう一度流してください")
        raise ServiceError(f"Wikimedia Commons のエラー: {code}")


RESTRICTIONS = {"personality": "写っている人の肖像権", "trademarked": "商標", "insignia": "記章・国章の使い方の決まり", "currency": "通貨の複製の決まり"}


def commons(h: Http, q: Query, key: str = ""):
    d = h.json(_url("https://commons.wikimedia.org/w/api.php", action="query", format="json", generator="search", gsrnamespace=6,
                    gsrlimit=min(50, q.n * 3), gsrsearch=f"{q.text} filetype:{'video' if q.kind == 'video' else 'bitmap|drawing'}", prop="imageinfo",
                    iiprop="url|size|mime|extmetadata", iiurlwidth=330,
                    iiextmetadatafilter="LicenseShortName|LicenseUrl|Artist|ObjectName|Restrictions"), check=_commons_check)
    out, dropped = [], 0
    for pg in sorted((d.get("query") or {}).get("pages", {}).values(), key=lambda p: p.get("index", 0)):
        ii = (pg.get("imageinfo") or [None])[0]
        if not ii:
            continue
        m = {k: plain(str(v.get("value") or "")) for k, v in (ii.get("extmetadata") or {}).items()}
        lic, w, t = m.get("LicenseShortName", ""), ii.get("width") or 0, ii.get("height") or 0
        klass = license_class(lic)
        if not q.ok(klass):
            dropped += 1
            continue
        thumb, url = ii.get("thumburl") or "", ii["url"]
        # 大きすぎる絵と、AviUtl2 で開けない形式（svg・tiff）は、Commons の作る縮小版を取る
        svg = ii.get("mime") == "image/svg+xml"
        side = 3840 if w > 3840 and not svg else 1920
        if q.kind == "image" and "330px-" in thumb and w and (svg or w > 3840 or (w > side and ii.get("mime") not in ("image/jpeg", "image/png", "image/webp"))):
            url, t, w = thumb.replace("330px-", f"{side}px-"), round(t * side / w), side
        name = m.get("ObjectName") or re.sub(r"^File:|\.\w+$", "", pg["title"])
        out.append(Hit(service="commons", id=str(pg["pageid"]), kind=q.kind, title=name, author=m.get("Artist") or "作者不明", license=lic or "不明",
                       klass=klass, license_url=m.get("LicenseUrl", ""), page=ii["descriptionurl"], preview=thumb, width=w, height=t,
                       seconds=float(ii.get("duration") or 0), files=[{"url": url, "width": w, "height": t}], credit_required=klass != "pd",
                       notes=[f"{v}に注意" for k, v in RESTRICTIONS.items() if k in m.get("Restrictions", "")]))
    return out[:q.n], dropped


def openverse(h: Http, q: Query, key: str = ""):
    lic = ["by", "cc0", "pdm"] + (["by-sa"] if "sa" in q.allow else []) + (["by-nd"] if "nd" in q.allow else []) + \
          (["by-nc"] if "nc" in q.allow else []) + (["by-nc-sa"] if {"nc", "sa"} <= q.allow else []) + (["by-nc-nd"] if {"nc", "nd"} <= q.allow else [])
    d = h.json(_url("https://api.openverse.org/v1/images/", q=q.text, license=",".join(lic), page_size=min(20, q.n),
                    aspect_ratio="tall" if q.tall else "wide"))
    out = []
    for x in d["results"][:q.n]:
        name = {"cc0": "CC0", "pdm": "Public domain"}.get(x["license"], f"CC {x['license'].upper()} {x.get('license_version') or ''}".strip())
        klass = license_class(name)
        out.append(Hit(service="openverse", id=x["id"], kind="image", title=x.get("title") or "", author=x.get("creator") or "作者不明", license=name,
                       klass=klass, license_url=x.get("license_url") or "", page=x.get("foreign_landing_url") or "", preview=x.get("thumbnail") or "",
                       width=x.get("width") or 0, height=x.get("height") or 0, credit_required=klass != "pd",
                       files=[{"url": _https(x["url"]), "width": x.get("width") or 0, "height": x.get("height") or 0}],
                       notes=[f"元の置き場所: {x.get('source') or '不明'}"]))
    return out, 0


def archive(h: Http, q: Query, key: str = ""):
    words = re.sub(r'[^\w\s"-]', " ", q.text).strip()
    # 誰でも載せられ、テレビ番組まで「パブリックドメイン」と申告されている。既定は、専門家が集めた Prelinger Archives だけにする
    has = "" if "unknown" in q.allow else " AND collection:prelinger AND licenseurl:*"
    d = h.json("https://archive.org/advancedsearch.php?" + urllib.parse.urlencode(
        [("q", f"(title:({words}) OR subject:({words})) AND mediatype:movies{has}"),
         *[("fl[]", f) for f in ("identifier", "title", "creator", "licenseurl")], ("rows", q.n * 5), ("output", "json")]))
    if "response" not in d:
        raise ServiceError("Internet Archive の検索が通りません（検索語を短い英語にしてください）")
    out, dropped = [], 0
    for x in d["response"]["docs"]:
        one = lambda v: ", ".join(map(str, v)) if isinstance(v, list) else str(v or "")
        lic, klass = one(x.get("licenseurl")), license_class(one(x.get("licenseurl")))
        i = x["identifier"]
        if not q.ok(klass) or i.startswith(("youtube-", "yt-")):  # YouTube からの転載は、条件の印が元の権利者のものとは限らない
            dropped += 1
            continue
        out.append(Hit(service="archive", id=i, kind="video", title=one(x.get("title")), author=one(x.get("creator")) or "作者不明",
                       license=cc_name(lic) or "不明", klass=klass, license_url=lic, page=f"https://archive.org/details/{i}",
                       preview=f"https://archive.org/services/img/{i}", credit_required=klass != "pd", notes=["条件は投稿者の申告。ページで確かめる"]))
    return out[:q.n], dropped


def resolve(h: Http, x: dict) -> list[dict]:
    """検索の応答にファイルの場所が無いサービス（NASA・Internet Archive）は、選ばれてから取りに行く。"""
    i = urllib.parse.quote(x["id"], safe="")
    if x["service"] == "nasa":
        d = h.json(f"https://images-api.nasa.gov/asset/{i}")
        ext = (".mp4",) if x["kind"] == "video" else (".jpg", ".jpeg", ".png")
        size = {"~orig": (3840, 2160), "~large": (1920, 1080), "~medium": (1280, 720), "~small": (640, 360), "~mobile": (480, 270),
                "~preview": (320, 180), "~thumb": (320, 180)}
        out = []
        for a in d["collection"]["items"]:
            u = _https(a["href"])
            tag = next((k for k in size if k in u), None)
            if u.lower().endswith(ext) and tag:
                out.append({"url": u, "width": size[tag][0], "height": size[tag][1]})
        return out
    if x["service"] == "archive":
        d = h.json(f"https://archive.org/metadata/{i}")
        return [{"url": f"https://archive.org/download/{i}/{urllib.parse.quote(f['name'])}", "width": _int(f.get("width")), "height": _int(f.get("height"))}
                for f in d.get("files") or [] if f["name"].lower().endswith(".mp4")]
    return []


@dataclass(frozen=True)
class Service:
    name: str
    label: str
    kinds: tuple
    search: Callable
    key: bool
    lang: str                  # "ja": 日本語で探せる、"en": 英語で探す
    about: str
    signup: str = ""


SERVICES = {s.name: s for s in (
    Service("pexels", "Pexels", ("image", "video"), pexels, True, "ja", "写真・映像。商用可、表記は任意（作者とリンクを勧める）。200 回/時", "https://www.pexels.com/api/"),
    Service("pixabay", "Pixabay", ("image", "video"), pixabay, True, "ja", "写真・映像。商用可、表記は任意。写真は長い辺 1280 まで。100 回/分", "https://pixabay.com/api/docs/"),
    Service("coverr", "Coverr", ("video",), coverr, True, "en", "映像。説明欄に「Videos by Coverr (coverr.co)」が必須。50 回/時", "https://coverr.co/developers"),
    Service("commons", "Wikimedia Commons", ("image", "video"), commons, False, "en", "写真・図・映像。実在の人・場所・歴史に強い。条件は 1 つずつ違う"),
    Service("openverse", "Openverse", ("image",), openverse, False, "en", "Flickr などの CC の写真をまとめて探す。遅いことがある"),
    Service("nasa", "NASA Images", ("image", "video"), nasa, False, "en", "宇宙・地球・科学。出典に NASA を書く"),
    Service("archive", "Internet Archive", ("video",), archive, False, "en", "昔（おもに 1930〜60 年代の米国）の産業・教育映画。既定は Prelinger Archives だけ。条件は 1 本ずつ確かめる"),
)}
