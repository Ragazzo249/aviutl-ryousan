"""YouTube Data API v3 の OAuth（インストール型アプリのループバック＋PKCE）とアップロード（YMM4 版 P44〜P47）。

標準ライブラリだけで書く（google-api-python-client を足さない）。通信は Http を差し替えられるようにし、テストではネットに出ない。
クライアントシークレットとリフレッシュトークンは ${CLAUDE_PLUGIN_DATA}/youtube/ に置き、標準出力・エラーには出さない。
リフレッシュトークンはチャンネルごとに tokens/<チャンネル ID>.json に持つ（YMM4 版 P50）。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from . import config
from .errors import RyousanError

DATA_ENV = "CLAUDE_PLUGIN_DATA"
MANAGE_SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"  # videos.update（予約の時刻の変更）に要る。YMM4 版 P261
SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly", MANAGE_SCOPE]
ANALYTICS_SCOPE = "https://www.googleapis.com/auth/yt-analytics.readonly"
OPTIONAL_SCOPES = [ANALYTICS_SCOPE]  # 許可されなくても認証は通す（再生数の分析が Data API と yt-dlp だけになる。YMM4 版 P92）
ANALYTICS_API = "https://youtubeanalytics.googleapis.com/v2/reports"
AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD_API = "https://www.googleapis.com/upload/youtube/v3/videos"
THUMB_API = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"
CLIENT_NAME = "client_secret.json"
LEGACY_TOKEN_NAME = "token.json"  # 0.4.0 の 1 個だけの保存。読むときに tokens/ へ移す
TOKENS_DIR = "tokens"
CHANNEL_ID = re.compile(r"^UC[0-9A-Za-z_-]{22}$")
CHUNK = 8 * 1024 * 1024  # 256 KiB の倍数でないと YouTube が断る
RETRIES = 3
AUTH_TIMEOUT_SEC = 300
QUOTA_REASONS = {"quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded", "userRateLimitExceeded"}
TESTING_HINT = ("OAuth 同意画面の公開ステータスが「テスト」のままだと、認証は 7 日で切れます。"
                "テストのままなら、7 日ごとに「setup して」で認証し直してください")


class AuthNeeded(RyousanError):
    """未認証・認証切れ・権限不足。もう一度 `auth` を流せば直る。"""


class ChannelMismatch(AuthNeeded):
    """投稿先のチャンネルの認証が無い・認証のチャンネルが投稿先と違う。投稿先のアカウントで認証すれば直る。"""


class QuotaExceeded(RyousanError):
    pass


class ApiError(RyousanError):
    pass


class AnalyticsUnavailable(RyousanError):
    """YouTube Analytics API が使えない。reason は no_scope（認証に許可が無い）・disabled（GCP で API が無効）・quota（上限）・
    forbidden・error。http は断られたときの HTTP の状態（400 なら、その動画の問い合わせだけが通らない）。"""

    def __init__(self, msg: str, reason: str, http: int | None = None):
        super().__init__(msg)
        self.reason = reason
        self.http = http


DAILY_METRICS = ("views", "engagedViews", "averageViewPercentage", "likes", "comments", "shares", "subscribersGained")
RETENTION_METRICS = ("audienceWatchRatio", "relativeRetentionPerformance")


ANALYTICS_GUIDE = ("Google Cloud の「API とサービス」→「ライブラリ」で YouTube Analytics API を有効にし、"
                   "「setup して」の投稿の設定でこのチャンネルを認証し直してください（許可の画面で、すべての項目に印を付ける）")


# --- 置き場所 ---

def data_dir() -> Path:
    raw = os.environ.get(DATA_ENV, "")
    if not raw.strip() or "${" in raw:
        raise config.ConfigError(f"認証の置き場所が決まりません（環境変数 {DATA_ENV} が渡されていません）。"
                                 "スキルの手順どおり ${CLAUDE_PLUGIN_DATA} を入れて呼んでください")
    p = Path(raw)
    if not p.is_absolute():
        raise config.ConfigError(f"{DATA_ENV} は絶対パスで渡してください: {raw}")
    return p / "youtube"


def client_path() -> Path:
    return data_dir() / CLIENT_NAME


def legacy_token_path() -> Path:
    return data_dir() / LEGACY_TOKEN_NAME


def token_path(channel_id: str) -> Path:
    if not CHANNEL_ID.match(channel_id or ""):
        raise RyousanError(f"チャンネル ID の形ではありません: {channel_id!r}")
    return data_dir() / TOKENS_DIR / f"{channel_id}.json"


def _write_private(p: Path, d: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, p)


def _read(p: Path, what: str) -> dict | None:
    if not p.is_file():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig"))
    except (ValueError, UnicodeDecodeError) as e:
        raise RyousanError(f"{what}が壊れています: {p}（{type(e).__name__}）") from e
    return d if isinstance(d, dict) else None


def parse_client(raw: dict) -> dict:
    """Google Cloud で落とした client_secret_*.json（デスクトップ アプリ）から要る値だけを取る。"""
    if "installed" not in raw:
        kind = next(iter(raw), "?") if raw else "?"
        raise RyousanError(f"OAuth クライアントの種類が「デスクトップ アプリ」ではありません（{kind}）。"
                             "Google Cloud の「認証情報」で、種類を「デスクトップ アプリ」にして作り直してください")
    c = raw["installed"]
    if not c.get("client_id") or not c.get("client_secret"):
        raise RyousanError("OAuth クライアントの JSON に client_id か client_secret がありません")
    return {"client_id": c["client_id"], "client_secret": c["client_secret"],
            "auth_uri": c.get("auth_uri") or AUTH_URI, "token_uri": c.get("token_uri") or TOKEN_URI}


def save_client(src: Path) -> dict:
    try:
        raw = json.loads(Path(src).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise RyousanError(f"OAuth クライアントの JSON がありません: {src}")
    except (ValueError, UnicodeDecodeError, IsADirectoryError, PermissionError) as e:
        raise RyousanError(f"OAuth クライアントの JSON が読めません: {src}（{type(e).__name__}）") from e
    c = parse_client(raw if isinstance(raw, dict) else {})
    _write_private(client_path(), c)
    return c


def load_client() -> dict | None:
    return _read(client_path(), "保存した OAuth クライアント")


def load_token(channel_id: str) -> dict | None:
    return _read(token_path(channel_id), "保存した認証")


def save_token(tok: dict) -> None:
    _write_private(token_path(tok["channel_id"]), tok)


def label(ch: dict) -> str:
    return f"「{ch.get('channel_title') or '?'}」（{ch.get('channel_id') or '?'}）"


def _public(tok: dict) -> dict:
    return {k: tok.get(k) for k in ("channel_id", "channel_title", "channel_handle", "authorized_at", "scope")}


def has_scope(tok: dict, scope: str) -> bool:
    return scope in str(tok.get("scope") or "").split()


def migrate_legacy(http=None, online: bool = False, now=time.time) -> str | None:
    """0.4.0 の token.json を tokens/<チャンネル ID>.json に移す。チャンネル ID が記録されていなければ、online のときだけ
    YouTube に問い合わせて特定する。返すのは移せなかった理由（移した・無いなら None）。"""
    p = legacy_token_path()
    tok = _read(p, "前の版で保存した認証")
    if tok is None:
        return None
    if not tok.get("refresh_token"):
        p.unlink()
        return None
    if not CHANNEL_ID.match(str(tok.get("channel_id") or "")):
        if not online:
            return ("前の版で保存した認証が 1 つあり、どのチャンネルのものかが記録されていません"
                    "（本番の投稿か check のときに YouTube に問い合わせて分けます）")
        try:
            tok.update(Api(http, now=now, token=tok).my_channel())
        except RyousanError as e:  # 前の版の認証が切れていても、新しい形の認証での投稿は止めない
            return f"前の版で保存した認証を YouTube に問い合わせられませんでした（{e}）。使うチャンネルを認証し直せば要りません"
    if not token_path(tok["channel_id"]).is_file():
        save_token(tok)
    p.unlink()  # 同じチャンネルを新しい形で認証し直してあれば、そちらが新しい
    return None


def tokens() -> list[dict]:
    """保存してある認証（チャンネルごと）。秘密の値は返さない。"""
    d = data_dir() / TOKENS_DIR
    out = []
    for f in sorted(d.glob("*.json")) if d.is_dir() else []:
        t = _read(f, "保存した認証")
        if t and t.get("refresh_token") and t.get("channel_id") == f.stem:
            out.append(_public(t))
    return out


def matches(key: str, ch: dict) -> bool:
    """投稿先（UC… の ID か @ハンドル）がこのチャンネルか。ハンドルは YouTube の customUrl と比べる。"""
    if key.startswith("@"):
        return (ch.get("channel_handle") or "").casefold() == key.casefold()
    return ch.get("channel_id") == key


def find_token(key: str, channels: list[dict] | None = None) -> dict | None:
    hit = [c for c in (tokens() if channels is None else channels) if matches(key, c)]
    return hit[0] if len(hit) == 1 else None


def auth_state() -> dict:
    """ネットに出ずに分かる認証の状態（点検用）。秘密の値は返さない。"""
    try:
        c = load_client()
        legacy = migrate_legacy()
        chs = tokens()
    except config.ConfigError:
        raise
    except RyousanError as e:
        return {"client": False, "channels": [], "legacy": None, "error": str(e)}
    return {"client": bool(c), "channels": chs, "legacy": legacy}


# --- 通信 ---

@dataclass
class Response:
    status: int
    headers: dict = field(default_factory=dict)
    body: bytes = b""

    def json(self) -> dict:
        try:
            d = json.loads(self.body.decode("utf-8") or "{}")
        except ValueError:
            return {}
        return d if isinstance(d, dict) else {}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # 再開可能なアップロードの 308 は転送ではない
        return None


class Http:
    def __init__(self, timeout: float = 120):
        self.timeout = timeout
        self.opener = urllib.request.build_opener(_NoRedirect)

    def request(self, method: str, url: str, headers: dict | None = None, body: bytes | None = None) -> Response:
        req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
        try:
            with self.opener.open(req, timeout=self.timeout) as r:
                return Response(r.status, {k.lower(): v for k, v in r.headers.items()}, r.read())
        except urllib.error.HTTPError as e:
            return Response(e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, e.read() or b"")


def _reasons(r: Response) -> list[str]:
    err = r.json().get("error")
    if isinstance(err, dict):
        return [x.get("reason", "") for x in err.get("errors") or [] if isinstance(x, dict)]
    return []


def _message(r: Response) -> str:
    err = r.json().get("error")
    if isinstance(err, dict):
        return str(err.get("message") or "")[:300]
    return r.body.decode("utf-8", errors="replace")[:300]


def raise_for(r: Response, what: str) -> None:
    if r.status < 400:
        return
    reasons = _reasons(r)
    if r.status == 401 or "authError" in reasons:
        raise AuthNeeded(f"{what}: 認証が切れています。もう一度認証してください。{TESTING_HINT}")
    if "insufficientPermissions" in reasons:
        raise AuthNeeded(f"{what}: 認証の権限が足りません（{', '.join(reasons)}）。もう一度認証して、すべての項目を許可してください")
    if QUOTA_REASONS & set(reasons):
        raise QuotaExceeded(f"{what}: YouTube の API の 1 日の上限に達しました（{', '.join(reasons)}）。"
                            "上限は米国太平洋時間の 0 時（日本時間の 16 時か 17 時）に戻ります")
    if "uploadLimitExceeded" in reasons:
        raise QuotaExceeded(f"{what}: このチャンネルの 1 日のアップロードの上限に達しました。時間をおいてください")
    if "youtubeSignupRequired" in reasons:
        raise ApiError(f"{what}: 認証した Google アカウントに YouTube チャンネルがありません。投稿先のチャンネルのアカウントで認証し直してください")
    if "invalidPublishAt" in reasons:
        raise ApiError(f"{what}: 予約の時刻を YouTube が受け付けません（過去・遠すぎるなど）。{_message(r)}")
    raise ApiError(f"{what}: YouTube が断りました（HTTP {r.status}、{', '.join(reasons) or '理由なし'}）。{_message(r)}")


# --- OAuth ---

def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def auth_url(client: dict, redirect: str, state: str, challenge: str) -> str:
    q = {"client_id": client["client_id"], "redirect_uri": redirect, "response_type": "code",
         "scope": " ".join(SCOPES + OPTIONAL_SCOPES), "access_type": "offline", "prompt": "consent", "state": state,
         "code_challenge": challenge, "code_challenge_method": "S256"}
    return client["auth_uri"] + "?" + urllib.parse.urlencode(q)


def _wait_for_code(server: HTTPServer, state: str, timeout: float) -> str:
    got: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if "code" not in q and "error" not in q:
                self.send_response(404)
                self.end_headers()
                return
            got.update({k: v[0] for k, v in q.items()})
            ok = "code" in q and q.get("state", [""])[0] == state
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = "認証が済みました。この画面を閉じて Claude Code に戻ってください。" if ok else \
                "認証できませんでした。Claude Code に戻って、出ている案内を見てください。"
            self.wfile.write(f"<!doctype html><meta charset='utf-8'><p>{msg}</p>".encode("utf-8"))

        def log_message(self, *a):  # 標準エラーにコードを含む URL を出さない
            pass

    server.RequestHandlerClass = Handler
    server.timeout = 1
    end = time.monotonic() + timeout
    while not got and time.monotonic() < end:
        server.handle_request()
    if not got:
        raise AuthNeeded(f"{int(timeout)} 秒待ちましたが、ブラウザでの許可が届きませんでした。もう一度認証してください")
    if got.get("error"):
        raise AuthNeeded(f"ブラウザで許可されませんでした（{got['error']}）。もう一度認証し、すべての項目を許可してください")
    if got.get("state") != state:
        raise AuthNeeded("ブラウザから届いた応答が、この認証のものではありません（state が違う）。もう一度認証してください")
    return got["code"]


def _token_request(http, client: dict, form: dict) -> dict:
    body = urllib.parse.urlencode({"client_id": client["client_id"], "client_secret": client["client_secret"],
                                   **form}).encode()
    try:
        r = http.request("POST", client["token_uri"], {"Content-Type": "application/x-www-form-urlencoded"}, body)
    except OSError as e:
        raise ApiError(f"Google につながりません（{type(e).__name__}）。ネットにつながっているかを確かめてください") from e
    d = r.json()
    if r.status >= 400 or "access_token" not in d:
        code = d.get("error") or f"HTTP {r.status}"
        if code == "invalid_grant":
            raise AuthNeeded(f"認証が切れているか、取り消されています（invalid_grant）。もう一度認証してください。{TESTING_HINT}")
        if code in ("invalid_client", "unauthorized_client"):
            raise AuthNeeded(f"OAuth クライアントが使えません（{code}）。Google Cloud でクライアントを確かめ、JSON を渡して認証し直してください")
        raise ApiError(f"Google がトークンを出しませんでした（{code}）")
    return d


def authorize(http=None, open_browser=webbrowser.open, timeout: float = AUTH_TIMEOUT_SEC,
              say=print, now=time.time) -> dict:
    """ブラウザで利用者に許可してもらい、リフレッシュトークンを保存する。返すのは秘密を除いた状態。"""
    http = http or Http()
    client = load_client()
    if not client:
        raise AuthNeeded("OAuth クライアントがまだありません。Google Cloud で作った JSON を --client で渡してください")
    verifier, challenge = _pkce()
    state = secrets.token_urlsafe(24)
    server = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    try:
        redirect = f"http://127.0.0.1:{server.server_port}/"
        url = auth_url(client, redirect, state, challenge)
        say("ブラウザで Google の許可の画面を開きます。投稿先のチャンネルのアカウントを選んで、すべて許可してください。")
        say("「このアプリは Google で確認されていません」と出たら、「詳細」→「（安全ではないページ）に移動」で進めます（自分で作ったクライアントのため）。")
        say(f"開かないときは、次のアドレスをブラウザに貼ってください:\n{url}")
        threading.Thread(target=open_browser, args=(url,), daemon=True).start()
        code = _wait_for_code(server, state, timeout)
    finally:
        server.server_close()
    d = _token_request(http, client, {"code": code, "grant_type": "authorization_code", "redirect_uri": redirect,
                                      "code_verifier": verifier})
    if not d.get("refresh_token"):
        raise AuthNeeded("Google がリフレッシュトークンを出しませんでした。https://myaccount.google.com/permissions で"
                         "このアプリの許可を外してから、もう一度認証してください")
    granted = set((d.get("scope") or "").split())
    missing = [s for s in SCOPES if s not in granted] if granted else []
    if missing:
        raise AuthNeeded(f"許可されなかった項目があります（{', '.join(s.rsplit('/', 1)[-1] for s in missing)}）。"
                         "もう一度認証して、すべての項目に印を付けてください")
    tok = {"refresh_token": d["refresh_token"], "access_token": d["access_token"],
           "expires_at": now() + int(d.get("expires_in") or 3600), "scope": d.get("scope") or " ".join(SCOPES),
           "authorized_at": time.strftime("%Y-%m-%d %H:%M:%S%z", time.localtime(now()))}
    tok.update(Api(http, now=now, token=tok).my_channel())
    replaced = token_path(tok["channel_id"]).is_file()
    save_token(tok)
    skipped = [s.rsplit("/", 1)[-1] for s in OPTIONAL_SCOPES if granted and s not in granted]
    return {**_public(tok), "replaced": replaced, "optional_missing": skipped}


# --- API ---

class Api:
    """1 つのチャンネルの認証で話す。channel_id なら保存した認証、token なら手元の認証（認証の途中・移行）を使う。"""

    def __init__(self, http=None, now=time.time, channel_id: str | None = None, token: dict | None = None):
        self.http = http or Http()
        self.now = now
        self.channel_id = channel_id
        self.token = token
        self.channel: dict | None = None
        self.calls: list[str] = []

    def _load(self) -> dict:
        tok = self.token if self.token is not None else load_token(self.channel_id) if self.channel_id else None
        if not tok or not tok.get("refresh_token"):
            raise AuthNeeded("YouTube の認証がまだです。「setup して」の投稿の設定で認証してください")
        return tok

    def _save(self, tok: dict) -> None:
        if self.token is None:
            save_token(tok)

    def access_token(self, force: bool = False) -> str:
        tok = self._load()
        if not force and tok.get("access_token") and float(tok.get("expires_at") or 0) > self.now() + 60:
            return tok["access_token"]
        client = load_client()
        if not client:
            raise AuthNeeded("保存した OAuth クライアントがありません。JSON を渡して認証し直してください")
        try:
            d = _token_request(self.http, client, {"refresh_token": tok["refresh_token"], "grant_type": "refresh_token"})
        except AuthNeeded as e:
            raise AuthNeeded(f"チャンネル{label(tok)}の認証: {e}") from e
        tok.update(access_token=d["access_token"], expires_at=self.now() + int(d.get("expires_in") or 3600))
        self._save(tok)
        return tok["access_token"]

    def _authed(self, method: str, url: str, what: str, headers: dict | None = None, body: bytes | None = None) -> Response:
        for attempt in (0, 1):
            h = {"Authorization": f"Bearer {self.access_token(force=attempt == 1)}", **(headers or {})}
            try:
                r = self.http.request(method, url, h, body)
            except OSError as e:
                raise ApiError(f"{what}: YouTube につながりません（{type(e).__name__}）") from e
            if r.status != 401:
                break
        self.calls.append(what)
        return r

    def _call(self, method: str, url: str, what: str, headers: dict | None = None, body: bytes | None = None) -> Response:
        r = self._authed(method, url, what, headers, body)
        raise_for(r, what)
        return r

    def get(self, path: str, params: dict, what: str) -> dict:
        return self._call("GET", f"{API}/{path}?{urllib.parse.urlencode(params)}", what).json()

    def my_channel(self) -> dict:
        """認証のチャンネル（YouTube に問い合わせる）。保存した認証なら、名前とハンドルを最新に書き直す。"""
        if self.channel is not None:
            return self.channel
        d = self.get("channels", {"part": "snippet,contentDetails", "mine": "true"}, "チャンネルの確認")
        items = d.get("items") or []
        if not items:
            raise ApiError("認証した Google アカウントに YouTube チャンネルがありません。投稿先のチャンネルのアカウントで認証し直してください")
        it = items[0]
        sn = it.get("snippet") or {}
        handle = str(sn.get("customUrl") or "").strip()
        ch = {"channel_id": it.get("id"), "channel_title": sn.get("title"),
              "channel_handle": ("@" + handle.lstrip("@")) if handle else None,
              "uploads_playlist": ((it.get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads")}
        if not CHANNEL_ID.match(str(ch["channel_id"] or "")):
            raise ApiError(f"チャンネルの確認: YouTube が返したチャンネル ID が読めません（{ch['channel_id']!r}）")
        if self.channel_id and ch["channel_id"] != self.channel_id:
            raise ChannelMismatch(f"チャンネル {self.channel_id} として保存した認証が、いまは別のチャンネル{label(ch)}を指しています。"
                                  f"{self.channel_id} のアカウントで認証し直してください")
        if self.token is None and self.channel_id:
            tok = self._load()
            if any(tok.get(k) != ch[k] for k in ch):
                tok.update(ch)
                self._save(tok)
        self.channel = ch
        return ch

    def verify(self, key: str) -> dict:
        """投稿の直前の照合: この認証のチャンネルが投稿先（UC… か @ハンドル）か。違えば投稿させない。"""
        ch = self.my_channel()
        if not matches(key, ch):
            raise ChannelMismatch(f"投稿先は {key} ですが、使う認証のチャンネルは{label(ch)}です。投稿していません。"
                                  f"{key} のチャンネルのアカウントで認証してください（「setup して」の投稿の設定）")
        return ch

    def uploads(self, max_pages: int = 40) -> list[dict]:
        """アップロードの全動画の公開状態・投稿日時・尺・正確な再生数・説明の頭・元のファイル名（所有者だけが読める）。"""
        uploads = self.my_channel().get("uploads_playlist")
        if not uploads:
            return []
        ids, page = [], ""
        for _ in range(max_pages):
            q = {"part": "contentDetails", "playlistId": uploads, "maxResults": "50", **({"pageToken": page} if page else {})}
            d = self.get("playlistItems", q, "アップロードの一覧")
            ids += [(i.get("contentDetails") or {}).get("videoId") for i in d.get("items") or []]
            page = d.get("nextPageToken") or ""
            if not page:
                break
        ids = [i for i in ids if i]
        out = []
        for k in range(0, len(ids), 50):
            chunk = ",".join(ids[k:k + 50])
            try:
                v = self.get("videos", {"part": "snippet,contentDetails,statistics,status,fileDetails", "id": chunk},
                             "動画の詳細")
            except ApiError:  # fileDetails は所有者でないと断られる
                v = self.get("videos", {"part": "snippet,contentDetails,statistics,status", "id": chunk}, "動画の詳細")
            for x in v.get("items") or []:
                sn, st = x.get("snippet") or {}, x.get("status") or {}
                stats = x.get("statistics") or {}
                count = {k: int(stats[k]) if str(stats.get(k) or "").isdigit() else None
                         for k in ("viewCount", "likeCount", "commentCount")}.get
                out.append({"id": x.get("id"), "title": sn.get("title") or "", "published_at": sn.get("publishedAt"),
                            "description_head": str(sn.get("description") or "")[:200],
                            "duration": (x.get("contentDetails") or {}).get("duration"),
                            "privacy": st.get("privacyStatus"), "publish_at": st.get("publishAt"),
                            "views": count("viewCount"), "likes": count("likeCount"), "comments": count("commentCount"),
                            "file_name": (x.get("fileDetails") or {}).get("fileName")})
        return out

    def _analytics(self, q: dict, what: str) -> tuple[list[str], list[list]]:
        tok = self._load()
        if not has_scope(tok, ANALYTICS_SCOPE):
            raise AnalyticsUnavailable("認証に YouTube Analytics の許可（yt-analytics.readonly）がありません", "no_scope")
        r = self._authed("GET", f"{ANALYTICS_API}?{urllib.parse.urlencode({'ids': 'channel==MINE', **q})}", what)
        if r.status == 401:
            raise AuthNeeded(f"YouTube Analytics: 認証が切れています。{TESTING_HINT}")
        err = r.json().get("error") if isinstance(r.json().get("error"), dict) else {}
        words = set(_reasons(r)) | {str(err.get("status") or "")}
        words |= {str(d.get("reason") or "") for d in err.get("details") or [] if isinstance(d, dict)}
        if r.status == 429 or (r.status == 403 and words & (QUOTA_REASONS | {"RESOURCE_EXHAUSTED"})):
            raise AnalyticsUnavailable("YouTube Analytics API の上限に達しました（米国太平洋時間の 0 時に戻ります。次の記録で続きを取ります）",
                                       "quota", r.status)
        if r.status == 403:
            if words & {"accessNotConfigured", "SERVICE_DISABLED"}:
                raise AnalyticsUnavailable("YouTube Analytics API が Google Cloud のプロジェクトで有効になっていません", "disabled", 403)
            if words & {"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}:
                raise AnalyticsUnavailable("認証に YouTube Analytics の許可がありません（認証し直すと付きます）", "no_scope", 403)
            raise AnalyticsUnavailable(f"YouTube Analytics に断られました（{', '.join(sorted(w for w in words if w)) or '理由なし'}）",
                                       "forbidden", 403)
        if r.status >= 400:
            raise AnalyticsUnavailable(f"YouTube Analytics の読み取りに失敗しました（HTTP {r.status}"
                                       f"{'、' + _message(r)[:120] if r.status < 500 and _message(r) else ''}）", "error", r.status)
        d = r.json()
        return [str(h.get("name")) for h in d.get("columnHeaders") or [] if isinstance(h, dict)], list(d.get("rows") or [])

    def analytics_daily(self, video_id: str, start: str, end: str) -> dict[str, dict]:
        """動画 1 本の日ごとの DAILY_METRICS（日付は YouTube Analytics の日付）。返らない指標・行は入れない。使えなければ AnalyticsUnavailable。"""
        names, rows = self._analytics({"startDate": start, "endDate": end, "dimensions": "day", "sort": "day",
                                       "metrics": ",".join(DAILY_METRICS), "filters": f"video=={video_id}"},
                                      "YouTube Analytics の日ごとの再生数")
        out: dict[str, dict] = {}
        for row in rows:
            rec = dict(zip(names, row))
            day = rec.pop("day", None)
            if isinstance(day, str):
                out[day] = {k: v for k, v in rec.items() if isinstance(v, (int, float))}
        return out

    def analytics_retention(self, video_id: str, start: str, end: str) -> list[list[float]]:
        """動画 1 本の視聴維持率の曲線（start〜end の累計）。[elapsedVideoTimeRatio, audienceWatchRatio,
        relativeRetentionPerformance] の並び（0.01〜1.0 の 100 点。再生が少ないと空）。"""
        names, rows = self._analytics({"startDate": start, "endDate": end, "dimensions": "elapsedVideoTimeRatio",
                                       "sort": "elapsedVideoTimeRatio", "metrics": ",".join(RETENTION_METRICS),
                                       "filters": f"video=={video_id}"}, "YouTube Analytics の視聴維持率")
        cols = ("elapsedVideoTimeRatio", *RETENTION_METRICS)
        out = []
        for row in rows:
            rec = dict(zip(names, row))
            if all(isinstance(rec.get(c), (int, float)) for c in cols):
                out.append([round(float(rec[c]), 5) for c in cols])
        return out

    def scheduled(self) -> list[str]:
        """予約中（非公開で publishAt のある）動画の publishAt。最近の 50 本から探す（3 回の呼び出し）。"""
        uploads = self.my_channel().get("uploads_playlist")
        if not uploads:
            return []
        d = self.get("playlistItems", {"part": "contentDetails", "playlistId": uploads, "maxResults": "50"}, "最近の動画")
        ids = [(i.get("contentDetails") or {}).get("videoId") for i in d.get("items") or []]
        ids = [i for i in ids if i]
        if not ids:
            return []
        v = self.get("videos", {"part": "status", "id": ",".join(ids)}, "最近の動画の公開範囲")
        return [s["publishAt"] for s in ((x.get("status") or {}) for x in v.get("items") or [])
                if s.get("privacyStatus") == "private" and s.get("publishAt")]

    def video(self, video_id: str) -> dict | None:
        """動画 1 本の snippet と status。無い・ほかのチャンネルの非公開の動画なら None。"""
        d = self.get("videos", {"part": "snippet,status", "id": video_id}, "動画の公開範囲")
        items = [x for x in d.get("items") or [] if x.get("id") == video_id]
        return items[0] if items else None

    def upload_states(self, ids: list[str]) -> dict[str, dict]:
        """動画ごとの取り込みの状態（uploadStatus・processingStatus・理由）。無い動画は入らない。50 本ごとに 1 単位。"""
        out = {}
        for k in range(0, len(ids), 50):
            chunk = ",".join(ids[k:k + 50])
            try:
                d = self.get("videos", {"part": "status,processingDetails", "id": chunk}, "動画の取り込みの状態")
            except ApiError:  # processingDetails は所有者でないと断られる
                d = self.get("videos", {"part": "status", "id": chunk}, "動画の取り込みの状態")
            for x in d.get("items") or []:
                st, pr = x.get("status") or {}, x.get("processingDetails") or {}
                out[x.get("id")] = {"upload": st.get("uploadStatus"), "processing": pr.get("processingStatus"),
                                    "why": st.get("failureReason") or st.get("rejectionReason") or pr.get("processingFailureReason")}
        return out

    def update_status(self, video_id: str, status: dict) -> dict:
        """videos.update（part=status）。YouTube は status を丸ごと置き換えるので、変えない項目も入れて渡す。"""
        body = json.dumps({"id": video_id, "status": status}, ensure_ascii=False).encode("utf-8")
        return self._call("PUT", f"{API}/videos?{urllib.parse.urlencode({'part': 'status'})}", "予約の時刻の変更",
                          {"Content-Type": "application/json; charset=UTF-8"}, body).json()

    def long_uploads(self) -> str | None:
        """15 分を超える動画を上げられるか（allowed・eligible・disallowed・longUploadsUnspecified）。"""
        items = self.get("channels", {"part": "status", "mine": "true"}, "長い動画を上げられるかの確認").get("items") or [{}]
        return (items[0].get("status") or {}).get("longUploadsStatus")

    def set_thumbnail(self, video_id: str, path: Path, mime: str) -> None:
        self._call("POST", f"{THUMB_API}?{urllib.parse.urlencode({'videoId': video_id, 'uploadType': 'media'})}", "サムネイル",
                   {"Content-Type": mime}, path.read_bytes())

    def insert(self, path: Path, body: dict, notify: bool, say=print) -> dict:
        size = path.stat().st_size
        q = urllib.parse.urlencode({"uploadType": "resumable", "part": "snippet,status",
                                    "notifySubscribers": "true" if notify else "false"})
        r = self._call("POST", f"{UPLOAD_API}?{q}", "アップロードの開始",
                       {"Content-Type": "application/json; charset=UTF-8", "X-Upload-Content-Length": str(size),
                        "X-Upload-Content-Type": "video/mp4"},
                       json.dumps(body, ensure_ascii=False).encode("utf-8"))
        session = r.headers.get("location")
        if not session:
            raise ApiError("アップロードの開始: YouTube がアップロード先を返しませんでした")
        return self._send(session, path, size, say)

    def _send(self, session: str, path: Path, size: int, say) -> dict:
        offset, fails, last_pct = 0, 0, -1
        with path.open("rb") as f:
            while True:
                f.seek(offset)
                chunk = f.read(CHUNK)
                end = offset + len(chunk) - 1
                h = {"Content-Length": str(len(chunk)), "Content-Range": f"bytes {offset}-{end}/{size}"} if chunk else \
                    {"Content-Length": "0", "Content-Range": f"bytes */{size}"}
                try:
                    r = self.http.request("PUT", session, h, chunk)
                except OSError as e:
                    r = Response(599, body=str(type(e).__name__).encode())
                if r.status in (200, 201):
                    return r.json()
                if r.status == 308:
                    if not chunk:
                        raise ApiError("アップロード: 全部送りましたが、YouTube が受け取り終わりを返しません。YouTube Studio で確かめてください")
                    rng = r.headers.get("range", "")
                    offset = int(rng.rsplit("-", 1)[1]) + 1 if rng else 0
                    fails = 0
                    pct = offset * 100 // max(size, 1) // 25 * 25
                    if pct != last_pct:
                        say(f"アップロード: {pct}%")
                        last_pct = pct
                    continue
                if r.status >= 500 or r.status == 599:
                    fails += 1
                    if fails > RETRIES:
                        raise ApiError(f"アップロードが途中で {RETRIES} 回続けて失敗しました（HTTP {r.status}）。時間をおいてやり直してください")
                    time.sleep(min(2 ** fails, 10))
                    offset = self._confirmed(session, size)
                    continue
                self.calls.append("アップロード")
                raise_for(r, "アップロード")
                raise ApiError(f"アップロード: 思わない応答です（HTTP {r.status}）")

    def _confirmed(self, session: str, size: int) -> int:
        try:
            r = self.http.request("PUT", session, {"Content-Length": "0", "Content-Range": f"bytes */{size}"}, b"")
        except OSError:
            return 0
        rng = r.headers.get("range", "") if r.status == 308 else ""
        return int(rng.rsplit("-", 1)[1]) + 1 if rng else 0
