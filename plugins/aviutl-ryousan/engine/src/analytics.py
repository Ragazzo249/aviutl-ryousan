"""チャンネルの再生数の記録と分析（YMM4 版 P89〜P99）。決まりの自己修正は src.tuning。

使い方:
  python -m src.analytics snapshot [--channel <ID>]   全ショートの再生数を記録し、続けて分析する（タスクスケジューラが毎日流す）
  python -m src.analytics classify [--channel <ID>] [--set <動画 ID>=<型>|other|exclude]
                                                      手元の制作（分野の型ごと。domain の無いパックは小ネタ付き・鯖紹介）・別系統に仕分ける
  python -m src.analytics report [--channel <ID>]     分析: カテゴリ別・チャンネル別に、タイトルはエンゲージ率・小ネタは維持の相対値で比べ、
                                                      フォーマット別の登録者増と共有を並べる（決まりは書き換えない）。profile のあるパックは
                                                      型の目的で表の値と順を替え、目的が notice の型は判定しない（自動の修正を止める）
  python -m src.analytics auto [--no-snapshot] [--force]
                                                      title・ryousan の冒頭: 記録が古ければ取り、分析・判定・採用と戻しをして知らせる
  python -m src.analytics evaluate [--dry-run]        試行中の変更の判定（悪化なら戻す・改善なら採用）
  python -m src.analytics apply <変更案>.json          変更を試行中として決まりの文書に書く（守る線はエンジンが確かめる）
  python -m src.analytics assign <名前> (--format <フォーマット> | --kind <型>) [--channel <ID>]
                                                      作る動画に試行中の変更を当てるか（1 本おき）と、従う行を出す
  python -m src.analytics status                      記録・分析・試行の今の状態
  python -m src.analytics init-docs [--pack <名前>]    決まりの文書に「傾向」「試行中」の節を足す（無いときだけ）

置き場所: 記録と分析は作業フォルダの analytics/<チャンネル>/（snapshots.jsonl・videos.json・daily.json・分類.json・
report-YYYYMMDD.md・report.json・retention.json）と analytics/state.json。決まりの文書と変更履歴（analytics/変更履歴.jsonl）は素材パック。
比べるのは同じチャンネル・同じカテゴリ（型。パックの pack.json の domain.kinds。src.domain。domain の無いパックは
小ネタ付き trivia／鯖紹介単体 server）の手元の制作だけ。出どころの分からない動画
（別系統）は外す。認証の要らない yt-dlp が本線で、認証が生きていれば Data API・Analytics API で補う。
終了コード: 0 = 済み、1 = エラー、3 = apply が守る線に当たって書いていない。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import statistics
import sys
import tempfile
from pathlib import Path

from . import config, domain, formats, titles, upload, youtube
from .errors import RyousanError
from .console import utf8_console

# 型（カテゴリ）はチャンネルの分野（pack.json の domain。src.domain）から引く。これは domain の無いパックの型
KINDS = domain.DEFAULT.labels
# 直す決まりごとの判定の指標（7 日・28 日後の見直し。YMM4 版 P182）。再生数はタイトルで伸びたのか題材で伸びたのかを分けられないので使わない
TARGET_METRIC = {"title": ("engaged", "engaged28"), "trivia": ("rrp", "rrp28")}
METRIC_NAMES = {"engaged": "エンゲージ率", "rrp": "維持の相対値"}
METRIC_ABOUT = {"engaged": "engagedViews ÷ views、投稿 7 日まで",
                "rrp": "relativeRetentionPerformance の曲線 100 点の平均。0.5 が同じ長さの動画の平均"}
NO_FORMAT = "手作り／未登録"
# 型の目的（pack.json の profile の kind_purposes、無ければ purpose。YMM4 版 P345〜P347、docs/段B-B3.5-聞き取り.md 6.2 節）。
# 判定の指標は目的で変えない（完走の値は動画の長さに引きずられる。YMM4 版 P183）。変えるのは、notice で判定と自動の修正を
# 止めることと、フォーマット別の表に並べる値と順だけ。profile の無いパックは promote（今までの値）
DEFAULT_PURPOSE = "promote"
NO_TUNING = frozenset({"notice"})
STOPPED = "自動の修正は止めています"
PURPOSE_TABLE = {"promote": ("subs", "shares"), "knowledge": ("shares", "likes", "subs"), "explain": ("shares", "subs"),
                 "learn": ("shares", "subs"), "notice": ("views", "comments"), "other": ("shares", "likes", "subs")}
PURPOSE_LISTED = {"explain": ("avg_view_pct", "ret_end"), "learn": ("ret_start",)}
RETENTION_POINTS = {"ret_start": "start", "ret_end": "end"}  # retention_summary の値
TABLE_SUMS = {"subs": "subscribersGained", "shares": "shares", "likes": "likes", "comments": "comments"}
TABLE_NAMES = {"subs": "登録者の増加", "shares": "共有", "likes": "高評価", "comments": "コメント", "views": "再生数"}
TABLE_COLS = {"subs": "登録者増", "shares": "共有", "likes": "高評価", "comments": "コメント", "views": "1 本あたりの再生",
              "avg_view_pct": "平均視聴率", "ret_start": "維持の頭", "ret_end": "維持の終わり"}
LISTED_ABOUT = {"avg_view_pct": "平均視聴率", "ret_start": "維持の曲線の頭の値（100% を超えれば見返されている）",
                "ret_end": "維持の曲線の終わりの値"}
DEFAULTS = {
    "since": "2025-03-31",          # ショートの再生の数え方が変わった日。これより前は比べない
    "day": 7,                       # 比べる基準: 投稿 N 日後の再生数
    "confirm_day": 28,              # 確定の確かめ
    "baseline_window_days": 60,     # 順位の基準: 同じカテゴリの直近 60 日の中央値
    "min_videos": 8,                # カテゴリで傾向・変更を出す最低の本数（7 日後がそろった手元の動画）
    "channel_min_public": 20,       # チャンネルで傾向を出す最低の公開本数（7 日を超えたもの）
    "trial_min_videos": 8,          # 試行の判定に要る本数（当てた・当てない それぞれ）
    "trial_min_days": 14,
    "trial_max_days": 42,           # これを超えて保留なら「効果なし」で戻す
    "title_improve": 0.10,          # タイトルの決まり: エンゲージ率の対照比の中央値 +10% 以上で改善
    "title_worsen": -0.10,          # −10% 以下で悪化
    "trivia_improve": 0.12,         # 小ネタの決まり: 維持の相対値の対照比 +12% 以上で改善
    "trivia_worsen": -0.12,         # −12% 以下で悪化
    "above_baseline_improve": 0.5,  # 長期の中央値を上回った本数が過半数
    "above_baseline_worsen": 0.3,   # 3 割未満で悪化
    "before_videos": 20,
    "index_shift": 0.30,            # 週のチャンネル指数が前 4 週の平均から ±30% 動いたら「全体が動いた週」
    "outlier_factor": 3.0,
    "analyze_every_days": 7,
    "max_gap_days": 3,              # 記録が抜けたとき、前後の観測の間がこれ以内なら直線で補う
    "season_breaks": [],            # 休みの始まりと終わりの日（YYYY-MM-DD）。試行は切れ目をまたいで判定しない
    "local_description_prefixes": [],
    "file_name_kinds": [],          # [{"pattern": 正規表現, "kind": trivia|server|null}] 元のファイル名で手元の制作と分かる形
    "title_server_words": [],
    "forbidden": [],                # [{"pattern": 正規表現, "reason": 方針}] パック固有の、傾向に書かせない言い方
}
SNAP = "snapshots.jsonl"
META = "videos.json"
DAILY = "daily.json"
RETENTION = "retention.json"
CLASS = "分類.json"
STATE = "state.json"
SHORT_MAX = 180
ANALYTICS_LAG_DAYS = 3
ANALYTICS_CALLS_PER_RUN = 60
TITLE_FEATURES = {
    "N選": re.compile(r"[0-9０-９一二三四五六七八九十]+選"),
    "？を含む": re.compile(r"[？?]"),
    "！を重ねる": re.compile(r"[！!]{2,}"),
    "割合・数字の煽り": re.compile(r"[0-9０-９]+[%％]|9{2}|９{2}"),
    "知らない・知ってる": re.compile(r"知らな|知って"),
    "【】で始まる": re.compile(r"^\s*【"),
}


# --- 置き場所と読み書き ---

def root() -> Path:
    return config.workspace_dir() / "analytics"


def ch_dir(key: str) -> Path:
    if not re.fullmatch(r"(UC[0-9A-Za-z_-]{22}|@[0-9A-Za-z_.\-]{3,30})", key or ""):
        raise RyousanError(f"チャンネルの ID の形ではありません: {key!r}")
    return root() / key


def read_json(p: Path, default):
    if not p.is_file():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (ValueError, UnicodeDecodeError) as e:
        raise RyousanError(f"分析の記録が壊れています: {p}（{e}）") from e


def write_json(p: Path, d) -> None:
    """一時ファイルに書いて置き換える（タスクの途中で落ちても前の記録を壊さない）。"""
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix="." + p.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(d, ensure_ascii=False, indent=1) + "\n")
        os.replace(tmp, p)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def read_jsonl(p: Path) -> list[dict]:
    if not p.is_file():
        return []
    out = []
    for i, line in enumerate(p.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except ValueError as e:
            raise RyousanError(f"{p} の {i} 行目が壊れています（{e}）") from e
        if isinstance(d, dict):
            out.append(d)
    return out


def append_jsonl(p: Path, d: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(d, ensure_ascii=False) + "\n")


def parse_time(s) -> dt.datetime | None:
    if not isinstance(s, str) or not s:
        return None
    try:
        t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.astimezone()


def iso(t: dt.datetime) -> str:
    return t.astimezone().isoformat(timespec="seconds")


def local_now() -> dt.datetime:
    return dt.datetime.now().astimezone()


# --- 設定（パックの pack.json の analytics） ---

def _pack_channel_key(p: config.Pack) -> str | None:
    try:
        c = titles._pack_channel(p)
    except RyousanError:
        return None
    return c.key if c else None


def settings_pack(key: str | None = None) -> config.Pack | None:
    ps = config.channel_packs()
    if key:
        for p in ps:
            if _pack_channel_key(p) == key and isinstance(p.data.get("analytics"), dict):
                return p
    with_a = [p for p in ps if isinstance(p.data.get("analytics"), dict)]
    return with_a[0] if len(with_a) == 1 else None


def settings(key: str | None = None) -> dict:
    p = settings_pack(key)
    s = dict(DEFAULTS)
    if p is not None:
        s.update({k: v for k, v in p.data["analytics"].items() if k in DEFAULTS})
    return s


def channel_profile(key: str | None) -> dict | None:
    from . import profile  # 毎日の記録のタスクでは、聞き取りの無いパックのために素材の部品まで読み込まない
    return profile.for_channel(key)


def kind_purpose(prof: dict | None, kind: str) -> str:
    if prof is None:
        return DEFAULT_PURPOSE
    return (prof.get("kind_purposes") or {}).get(kind) or prof["purpose"]


def purpose_targets(dom: domain.Domain, kind: str, purpose: str) -> tuple[str, ...]:
    """型の直すもの（決まり）。目的が notice の型は判定しないので空。"""
    return () if purpose in NO_TUNING else dom.targets(kind)


def purpose_label(purpose: str) -> str:
    from . import profile
    return f"{purpose}（{profile.PURPOSES[purpose]}）"


def table_order_text(purpose: str) -> str:
    return " → ".join(TABLE_COLS[m] for m in PURPOSE_TABLE[purpose])


def channels() -> list[str]:
    """記録するチャンネル: パックの投稿先・認証済みのチャンネル・投稿の記録にあるチャンネル。"""
    keys: list[str] = []
    for p in config.channel_packs():
        k = _pack_channel_key(p)
        if k:
            keys.append(k)
    try:
        chs = youtube.tokens()
    except (config.ConfigError, RyousanError):
        chs = []
    keys += [c["channel_id"] for c in chs]
    keys += [r["channel_id"] for r in upload.read_log() if youtube.CHANNEL_ID.match(str(r.get("channel_id") or ""))]
    out = []
    for k in keys:
        if k.startswith("@"):  # ハンドルは、認証が同じチャンネルを持っていれば ID にそろえる
            hit = youtube.find_token(k, chs)
            k = hit["channel_id"] if hit else k
        if k not in out:
            out.append(k)
    return out


# --- 記録（snapshot） ---

def _ytdlp(key: str, fetch) -> tuple[dict[str, int], dict[str, str]]:
    base = f"https://www.youtube.com/{key}" if key.startswith("@") else f"https://www.youtube.com/channel/{key}"
    entries, _ = fetch(base + "/shorts")
    views, names = {}, {}
    for e in entries:
        vid = e.get("id")
        if not isinstance(vid, str):
            continue
        names[vid] = titles._clean(e.get("title") or "")
        v = e.get("view_count")
        if isinstance(v, int) and not isinstance(v, bool):
            views[vid] = v
    return views, names


def _token_for(key: str) -> dict | None:
    try:
        return youtube.find_token(key)
    except (config.ConfigError, RyousanError):
        return None


def iso_duration(s) -> int | None:
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", str(s or ""))
    if not m or not any(m.groups()):
        return None
    d, h, mi, se = (int(g or 0) for g in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + se


def snapshot_channel(key: str, now: dt.datetime, http=None, fetch=None, say=print) -> dict:
    """1 チャンネルの記録。どちらの取り方も失敗したら何も足さずに RyousanError。"""
    d = ch_dir(key)
    meta = read_json(d / META, {"version": 1, "videos": {}})
    vids = meta.setdefault("videos", {})
    notes: list[str] = []
    views: dict[str, int] = {}
    shorts: set[str] | None = None
    try:
        if fetch is None:
            titles.ytdlp_command()
        views, names = _ytdlp(key, fetch or titles.fetch_entries)
        shorts = set(names)
        for vid, t in names.items():
            m = vids.setdefault(vid, {"first_seen": iso(now)})
            m["title"] = t
    except RyousanError as e:
        notes.append(f"yt-dlp で取れませんでした（{e}）")

    sources = ["yt-dlp"] if shorts is not None else []
    tok = _token_for(key)
    api = None
    if tok is None:
        notes.append("認証が無いので、Data API の補い（投稿日・正確な再生数・元のファイル名）はしていません")
    else:
        api = youtube.Api(http, now=now.timestamp, channel_id=tok["channel_id"])
        try:
            got = api.uploads()
        except youtube.AuthNeeded as e:
            notes.append(f"認証が切れているので、yt-dlp だけで記録しました（{e}）")
            api = None
        except RyousanError as e:
            notes.append(f"Data API で補えませんでした（{e}）")
            api = None
        else:
            sources.append("data-api")
            for x in got:
                m = vids.setdefault(x["id"], {"first_seen": iso(now)})
                m.update({k: x[k] for k in ("title", "published_at", "privacy", "file_name", "publish_at") if x.get(k)})
                if not x.get("publish_at"):
                    m.pop("publish_at", None)  # 公開された・予約を外した動画に、前の予約の時刻を残さない
                m["description_head"] = x.get("description_head") or ""
                m.update({k: x[k] for k in ("likes", "comments") if x.get(k) is not None})
                sec = iso_duration(x.get("duration"))
                if sec is not None:
                    m["duration"] = sec
                if x.get("privacy") == "public" and x.get("views") is not None:
                    views[x["id"]] = x["views"]
    if not sources:
        raise RyousanError(f"{key}: 再生数を取れませんでした（{' / '.join(notes)}）。記録は足していません")
    for vid, m in vids.items():
        if vid in views:
            m["last_seen"] = iso(now)
            m.pop("gone_since", None)
        elif shorts is not None and m.get("last_seen") and vid not in shorts and m.get("privacy") in (None, "public"):
            m.setdefault("gone_since", iso(now))  # 削除・非公開にされた（ショートタブから消えた）
    append_jsonl(d / SNAP, {"at": iso(now), "source": "+".join(sources), "views": views})
    meta["updated_at"] = iso(now)
    write_json(d / META, meta)
    if api is not None:
        notes += fill_daily(key, api, now)
    return {"channel": key, "count": len(views), "source": "+".join(sources), "notes": notes}


def pt_day(t: dt.datetime) -> dt.date:
    """YouTube Analytics の日付（米国太平洋時間。夏時間は見ない）。"""
    return (t.astimezone(dt.timezone.utc) - dt.timedelta(hours=8)).date()


def _daily_complete(have: dict, start: dt.date, last: dt.date) -> bool:
    return (have.get("through", "") >= last.isoformat() and have.get("from", "9999") <= start.isoformat()
            and set(youtube.DAILY_METRICS) <= set(have.get("metrics") or []))


def fill_daily(key: str, api, now: dt.datetime, limit: int = ANALYTICS_CALLS_PER_RUN) -> list[str]:
    """手元の動画の日ごとの値（youtube.DAILY_METRICS）と視聴維持率の曲線を Analytics API で取る。1 回 limit 件まで、
    新しい日（判定に要る）→ 前の版の記録の埋め直し（指標が足りない・始まりの日が違う）と維持率（新しい動画から、
    1 本ずつ両方）の順。使えなければ状態だけ残す。"""
    s = settings(key)
    d = ch_dir(key)
    daily = read_json(d / DAILY, {"version": 1, "videos": {}})
    ret = read_json(d / RETENTION, {"version": 1, "videos": {}})
    cls = classify(key, now, save=False)
    kinds = domain.for_channel(key).kinds
    meta = read_json(d / META, {"videos": {}})["videos"]
    log = log_by_video()
    end = (now - dt.timedelta(days=ANALYTICS_LAG_DAYS)).date()
    jobs = []
    for vid, c in cls.items():
        if c["origin"] != "local" or c["kind"] not in kinds:
            continue
        pub, _ = publish_time(vid, meta.get(vid, {}), log)
        if pub is None or pub.date().isoformat() < s["since"]:
            continue
        start = pt_day(pub)
        last = min(start + dt.timedelta(days=s["confirm_day"]), end)
        if last < start:
            continue
        have = daily["videos"].get(vid, {})
        if not _daily_complete(have, start, last):
            jobs.append((0 if have.get("through", "") < last.isoformat() else 1, start, vid, "daily", last))
        reach = [start + dt.timedelta(days=n - 1) for n in (s["day"], s["confirm_day"])]
        target = max((r for r in reach if r <= end), default=None)
        h = ret["videos"].get(vid, {})
        if target is not None and (h.get("through", "") < target.isoformat() or h.get("from", "9999") > start.isoformat()):
            jobs.append((1, start, vid, "retention", target))
    jobs.sort(key=lambda j: (j[0], -j[1].toordinal(), j[3]))
    status, detail, skipped = "ok", "", []
    calls, handled = {"daily": 0, "retention": 0}, {"daily": 0, "retention": 0}
    for _, start, vid, what, last in jobs[:limit]:
        try:
            if what == "daily":
                got = api.analytics_daily(vid, start.isoformat(), last.isoformat())
                daily["videos"][vid] = {"from": start.isoformat(), "through": last.isoformat(),
                                        "metrics": list(youtube.DAILY_METRICS), "days": got}
            else:
                pts = api.analytics_retention(vid, start.isoformat(), last.isoformat())
                ret["videos"][vid] = {"from": start.isoformat(), "through": last.isoformat(),
                                      "days": (last - start).days + 1, "points": pts}
        except youtube.AnalyticsUnavailable as e:
            if e.http == 400:  # その動画だけ通らない。止めると毎回そこで詰まるので、印を付けて次へ
                skipped.append(f"{vid}（{e}）")
                rec = {"from": start.isoformat(), "through": last.isoformat(), "error": str(e)}
                (daily if what == "daily" else ret)["videos"][vid] = {
                    **rec, **({"metrics": list(youtube.DAILY_METRICS), "days": {}} if what == "daily" else {"points": []})}
                handled[what] += 1
                continue
            status, detail = e.reason, str(e)
            break
        except youtube.AuthNeeded as e:
            status, detail = "auth", str(e)
            break
        except RyousanError as e:
            status, detail = "error", str(e)
            break
        calls[what] += 1
        handled[what] += 1
    if handled["daily"]:
        write_json(d / DAILY, daily)
    if handled["retention"]:
        write_json(d / RETENTION, ret)
    done = sum(handled.values())
    left = {w: sum(1 for j in jobs if j[3] == w) - handled[w] for w in handled}
    if not jobs:  # 補う動画が無くても、許可の有無は残す（点検が「使える」と取り違えないように）
        ok = youtube.has_scope(api._load(), youtube.ANALYTICS_SCOPE)
        status, detail = ("unused", "補う動画が無かった") if ok else ("no_scope", "認証に YouTube Analytics の許可が無い")
    st = read_json(root() / STATE, {"version": 1})
    st.setdefault("analytics_api", {})[key] = {"status": status, "at": iso(now), "detail": detail, "videos": calls["daily"],
                                               "retention": calls["retention"], "left": left, "skipped": skipped}
    write_json(root() / STATE, st)
    notes = []
    if jobs and status != "ok":
        notes.append(f"YouTube Analytics API は使えませんでした（{detail}）。" +
                     (f"それまでに取れた {done} 件は残し、" if done else "") +
                     "残りは次の記録で続きを取ります。7 日後の再生数は、取れていない動画は毎日の記録で出します")
    elif done:
        notes.append(f"YouTube Analytics API で {calls['daily']} 本の日ごとの値と {calls['retention']} 本の視聴維持率を取りました"
                     + (f"（残り 日ごと {left['daily']}・維持率 {left['retention']} 本は次の記録で）" if any(left.values()) else ""))
    if skipped:
        notes.append(f"YouTube Analytics が受け付けなかった動画 {len(skipped)} 本: " + "、".join(skipped[:5]))
    return notes


def snapshot(keys: list[str] | None = None, now: dt.datetime | None = None, http=None, fetch=None, say=print) -> int:
    now = now or local_now()
    keys = keys or channels()
    if not keys:
        raise RyousanError("記録するチャンネルがありません（パックの pack.json の channel.youtube_channel_id か、投稿の認証が要ります）")
    ok = 0
    st = read_json(root() / STATE, {"version": 1})
    for key in keys:
        try:
            r = snapshot_channel(key, now, http, fetch, say)
        except RyousanError as e:
            say(f"記録できませんでした: {e}")
            continue
        ok += 1
        st = read_json(root() / STATE, {"version": 1})
        st.setdefault("last_snapshot", {})[key] = iso(now)
        write_json(root() / STATE, st)
        say(f"記録しました: {key}（{r['count']} 本、{r['source']}）: {ch_dir(key) / SNAP}")
        for n in r["notes"]:
            say(f"  注意: {n}")
    for key, (rep, md) in analyze(keys, now, say).items():
        _say_report(rep, md, lambda m: say(f"分析しました: {m}"))
    return 0 if ok else 1


# --- 時刻と N 日後の再生数 ---

def log_by_video() -> dict[str, dict]:
    out = {}
    for r in upload.read_log():
        if r.get("video_id"):
            out[r["video_id"]] = r
    return out


def publish_time(vid: str, m: dict, log: dict[str, dict]) -> tuple[dt.datetime | None, str]:
    """公開の時刻。YouTube の今の値（Data API）を投稿の記録より先に見る（投稿のあとに予約の時刻を変えられるため）。"""
    if m.get("privacy") == "public" and (t := parse_time(m.get("published_at"))):
        return t, "Data API（公開の時刻）"  # 予約の動画も、公開されると publishedAt が公開の時刻になる
    if m.get("privacy") and m["privacy"] != "public" and (t := parse_time(m.get("publish_at"))):
        return t, "Data API（予約の時刻）"
    r = log.get(vid)
    if r:
        t = parse_time(r.get("result_publish_at") or r.get("publish_at")) if r.get("privacy") == "scheduled" else None
        t = t or parse_time(r.get("at"))
        if t:
            return t, "投稿の記録"
    t = parse_time(m.get("published_at"))
    if t:
        return t, "Data API"
    t = parse_time(m.get("first_seen"))
    return (t, "記録に初めて現れた時刻") if t else (None, "")


def series(snaps: list[dict]) -> dict[str, list[tuple[dt.datetime, int]]]:
    out: dict[str, list] = {}
    for s in snaps:
        t = parse_time(s.get("at"))
        if t is None:
            continue
        for vid, v in (s.get("views") or {}).items():
            if isinstance(v, int):
                out.setdefault(vid, []).append((t, v))
    for v in out.values():
        v.sort(key=lambda x: x[0])
    return out


def _analytics_day(daily: dict | None, published: dt.datetime, days: int) -> int | None:
    if not daily or not daily.get("through"):
        return None
    start = pt_day(published)
    last = start + dt.timedelta(days=days - 1)
    if daily["through"] < last.isoformat():
        return None
    total = 0
    for k in range(days):
        day = (start + dt.timedelta(days=k)).isoformat()
        total += int((daily.get("days") or {}).get(day, {}).get("views") or 0)  # 再生の無い日は行が返らない
    return total


ENGAGE_SUMS = ("views", "engagedViews", "likes", "comments", "shares", "subscribersGained")


def engagement(rec: dict | None, published: dt.datetime, days: int) -> dict | None:
    """投稿から days 日（Analytics の日付）の、エンゲージメントの合計と率。前の版の記録（指標が足りない）は None。"""
    if not rec or not set(youtube.DAILY_METRICS) <= set(rec.get("metrics") or []) or rec.get("error"):
        return None
    start = pt_day(published)
    last = start + dt.timedelta(days=days - 1)
    through = dt.date.fromisoformat(min(rec.get("through") or start.isoformat(), last.isoformat()))
    n = (through - start).days + 1
    if n <= 0:
        return None
    rows = [rec["days"][k] for k in ((start + dt.timedelta(days=i)).isoformat() for i in range(n)) if k in (rec.get("days") or {})]
    out: dict = {"days": n, "complete": n >= days, **{m: sum(int(r.get(m) or 0) for r in rows) for m in ENGAGE_SUMS}}
    v = out["views"]
    weighted = sum(float(r.get("averageViewPercentage") or 0) * int(r.get("views") or 0) for r in rows)
    out["engaged_rate"] = round(out["engagedViews"] / v, 3) if v else None
    out["avg_view_pct"] = round(weighted / v, 1) if v else None
    return out


def retention_summary(h: dict | None) -> dict | None:
    """視聴維持率の曲線（audienceWatchRatio。繰り返し見られると 1 を超える）の要約。relative_mean が小ネタの決まりの判定に使う値。"""
    if not h:
        return None
    pts = h.get("points") or []
    if len(pts) < 2:
        return {"days": h.get("days"), "note": h.get("error") or "YouTube が返さなかった（再生が少ない）"}

    def at(x: float) -> float:
        return min(pts, key=lambda p: abs(p[0] - x))[1]
    drop, where = max((pts[i - 1][1] - pts[i][1], pts[i][0]) for i in range(1, len(pts)))
    return {"days": h.get("days"), "start": pts[0][1], "p25": at(0.25), "p50": at(0.5), "p75": at(0.75), "end": pts[-1][1],
            "max_drop_at": where, "max_drop": round(drop, 4), "relative_median": round(statistics.median(p[2] for p in pts), 3),
            "relative_mean": round(statistics.mean(p[2] for p in pts), 4)}


def metrics_of(drec: dict | None, hrec: dict | None, pub: dt.datetime, age_days: float, s: dict) -> dict:
    """判定に使う指標（TARGET_METRIC）と、値が無いときの訳（metric_state）。
    訳: 済み・まだ（投稿から日が浅い）・記録待ち（取れるはずの日数がたったが、まだ記録に無い。前の版の記録の埋め直し待ちも）・
    取れない（YouTube が返さなかった・受け付けなかった・再生 0）。"""
    e7 = engagement(drec, pub, s["day"])
    e28 = engagement(drec, pub, s["confirm_day"])
    rs = retention_summary(hrec) or {}
    ready = age_days >= s["day"] + ANALYTICS_LAG_DAYS + 1  # 太平洋時間の日付で 1 日ずれる分
    has_e = bool(e7 and e7["complete"] and e7["engaged_rate"] is not None)
    gone_e = bool(drec and drec.get("error")) or bool(e7 and e7["complete"] and e7["engaged_rate"] is None)
    has_r = rs.get("relative_mean") is not None and (rs.get("days") or 0) >= s["day"]
    gone_r = bool(hrec) and not has_r and rs.get("relative_mean") is None

    def state(have: bool, gone: bool) -> str:
        return "済み" if have else "取れない" if gone else "記録待ち" if ready else "まだ"
    return {"engaged": e7["engaged_rate"] if has_e else None,
            "engaged28": e28["engaged_rate"] if e28 and e28["complete"] and e28["engaged_rate"] is not None else None,
            "rrp": rs["relative_mean"] if has_r else None,
            "rrp28": rs["relative_mean"] if has_r and (rs.get("days") or 0) >= s["confirm_day"] else None,
            "metric_state": {"engaged": state(has_e, gone_e), "rrp": state(has_r, gone_r)}}


def video_format(c: dict, log_rec: dict | None) -> str:
    """フォーマットの名前: 組み立ての記録（_out/<名前>/<名前>.build.json）→ 投稿の記録の format。無ければ手作り／未登録。"""
    name = c.get("name")
    if name:
        r = read_json(config.out_dir() / name / f"{name}.build.json", {})
        if isinstance(r, dict) and r.get("format"):
            return str(r["format"])
    if log_rec and log_rec.get("format"):
        return str(log_rec["format"])
    return NO_FORMAT


def trivia_end(name: str | None) -> float | None:
    """量産した小ネタ付きの、小ネタの部分が終わる位置（動画の長さとの比）。フォーマットの小ネタの行の最後の声の終わり ÷ 出力の長さ。
    手作りの本・出力の .aup2 が残っていない本は None（境目不明）。"""
    if not name:
        return None
    r = read_json(config.out_dir() / name / f"{name}.build.json", {})
    if not isinstance(r, dict) or not (r.get("format") and r.get("out") and r.get("length")):
        return None
    try:
        from . import aup2, parent
        fp, _ = formats.find_format(str(r["format"]))
        fmt = json.loads(fp.read_text(encoding="utf-8-sig"))
        ids = {lid for t in (fmt.get("trivia") or {}).get("topics") or [] for lid in t.get("lines") or []}
        idx = [ln["index"] for ln in fmt.get("lines") or [] if ln.get("id") in ids and isinstance(ln.get("index"), int)]
        length = int(r["length"])
        if not idx or length <= 0 or not Path(r["out"]).is_file():
            return None
        ln = parent.read(aup2.load(Path(r["out"]))).lines[max(idx)]
        return round(min(1.0, (ln.end + 1) / length), 3)
    except (RyousanError, config.ConfigError, OSError, ValueError, KeyError, IndexError, TypeError):
        return None


def drop_part(rs: dict | None, end: float | None) -> str:
    if not rs or rs.get("max_drop_at") is None:
        return "—"
    if end is None:
        return "境目不明"
    return "小ネタ" if rs["max_drop_at"] <= end else "紹介"


def views_at(obs: list[tuple[dt.datetime, int]], published: dt.datetime, days: int, max_gap_days: float = 3,
             daily: dict | None = None) -> tuple[int | None, str]:
    """投稿 days 日後の再生数と、その出し方。出せないときは (None, 理由)。"""
    a = _analytics_day(daily, published, days)
    if a is not None:
        return a, "Analytics API"
    t = published + dt.timedelta(days=days)
    half = dt.timedelta(hours=12)
    before = [o for o in obs if o[0] <= t]
    after = [o for o in obs if o[0] >= t]
    if not after:
        return None, f"まだ {days} 日たっていない" if not obs or obs[-1][0] < t else "記録が無い"
    b = before[-1] if before else None
    n = after[0]
    if b is not None and b[0] == n[0]:
        return n[1], "記録"
    if b is not None and (n[0] - b[0]) <= dt.timedelta(days=max_gap_days):
        frac = (t - b[0]) / (n[0] - b[0])
        return round(b[1] + (n[1] - b[1]) * frac), "前後の記録から直線で補った"
    if n[0] - t <= half:
        return n[1], "記録"
    if b is not None and t - b[0] <= half:
        return b[1], "記録"
    if b is None:
        return None, f"記録を始める前に {days} 日を過ぎた"
    return None, f"記録が {(n[0] - b[0]).days} 日抜けていて補えない（{max_gap_days:g} 日まで）"


# --- 仕分け（classify） ---

def title_kind(title: str, sec: int | None, extra_server: list[str] = (), dom: domain.Domain | None = None) -> str:
    """タイトルからの型の推定。別系統の語 → 型の語（書いた順。extra_server は小ネタの無い最初の型の語に足す）→
    分野の語があれば fallback_kind → 分野の外（unrelated）。"""
    dom = dom or domain.DEFAULT
    if sec is not None and sec > SHORT_MAX:
        return "long"
    if dom.other_re and dom.other_re.search(title):
        return "other"
    extra = dom.extra_kind()
    for k in dom.kinds.values():
        if (k.title_re and k.title_re.search(title)) or (k.key == extra and any(w and w in title for w in extra_server)):
            return f"{k.key}_short" if k.short_sec and sec is not None and sec < k.short_sec else k.key
    if dom.fallback_kind and dom.words_re and dom.words_re.search(title):
        return dom.fallback_kind
    return "unrelated"


def format_kind(fmt: dict, dom: domain.Domain | None = None, script: dict | None = None) -> str | None:
    """動画の型: 台本の kind → フォーマットの kind（分野の型にあるとき）→ 小ネタの区間（trivia）の有無（YMM4 版 P91）。
    分野に合う型が無ければ None。台本の kind が分野に無ければ止める（題材ファイルの kind は台本に移してある）。"""
    dom = dom or domain.for_format(fmt)
    if script and script.get("kind"):
        dom.require_kind(script["kind"], "台本（か題材ファイル）の kind")
        return script["kind"]
    k = fmt.get("kind")
    if k in dom.kinds:
        return k
    return dom.kind_for_trivia(bool(fmt.get("trivia")))


def work_kind(name: str, kinds=None) -> tuple[str | None, str]:
    """作業の記録（_out/<名前>/）からカテゴリ: 割り当ての記録 → 組み立ての記録の kind → そのフォーマット。
    kinds（チャンネルの分野の型）を省くと既定の型（trivia・server）で見る。"""
    kinds = KINDS if kinds is None else kinds
    work = config.out_dir() / name
    a = read_json(work / "analytics.json", {})
    if a.get("kind") in kinds:
        return a["kind"], "作業の記録"
    r = read_json(work / f"{name}.build.json", {})
    if r.get("kind") in kinds:
        return r["kind"], "量産の記録"
    if r.get("format"):
        try:
            fp, _ = formats.find_format(r["format"])
            k = format_kind(json.loads(fp.read_text(encoding="utf-8-sig")))
            if k in kinds:
                return k, "量産の記録のフォーマット"
        except (config.ConfigError, ValueError, OSError):
            pass
    return None, "kind の記録が無い"


def classify(key: str, now: dt.datetime | None = None, save: bool = True) -> dict[str, dict]:
    now = now or local_now()
    s = settings(key)
    dom = domain.for_channel(key)
    kinds = dom.kinds
    extra = dom.extra_kind()
    d = ch_dir(key)
    meta = read_json(d / META, {"videos": {}}).get("videos", {})
    old = read_json(d / CLASS, {"version": 1, "overrides": {}, "videos": {}})
    overrides = old.get("overrides") or {}
    log = log_by_video()
    pats = [(re.compile(x["pattern"]), x.get("kind")) for x in s["file_name_kinds"] if isinstance(x, dict) and x.get("pattern")]
    out: dict[str, dict] = {}
    for vid, m in meta.items():
        t = m.get("title") or ""
        tk = title_kind(t, m.get("duration"), s["title_server_words"], dom)
        c = {"title": t, "title_kind": tk}
        r = log.get(vid)
        fname = Path(m.get("file_name") or "").stem
        if vid in overrides:
            o = overrides[vid]
            c.update(origin="local" if o in kinds else "excluded", kind=o if o in kinds else o, by="確かめた値",
                     confirmed=True)
        elif r and r.get("file"):
            name = Path(r["file"]).stem
            k, how = work_kind(name, kinds)
            c.update(origin="local", name=name, kind=k or (tk if tk in kinds else "unknown"), by=how,
                     confirmed=k is not None)
        elif fname and any(p.search(fname) for p, _ in pats):
            k = next(k for p, k in pats if p.search(fname))
            c.update(origin="local", name=fname, kind=k if k in kinds else (tk if tk in kinds else "unknown"),
                     by="元のファイル名" if k in kinds else "元のファイル名（カテゴリはタイトルから推定）",
                     confirmed=k in kinds)
        elif any(p and (m.get("description_head") or "").startswith(p) for p in s["local_description_prefixes"]):
            c.update(origin="local", kind=tk if tk in kinds else "unknown", by="説明欄の定型（カテゴリはタイトルから推定）",
                     confirmed=False)
        else:
            desc = m.get("description_head") or ""
            ek = dom.kinds.get(extra)
            if tk == "unrelated" and ek and ((ek.title_re and ek.title_re.search(desc))
                                             or any(w and w in desc for w in s["title_server_words"])):
                tk = extra  # タイトルにサーバーの語が無くても、説明欄がサーバーの宣伝なら鯖紹介
            c.update(origin="other" if tk not in ("long", "unrelated") else "unrelated", kind=tk,
                     by="出どころが分からない（タイトルと説明欄から推定）", confirmed=False)
        pub, how = publish_time(vid, m, log)
        c["published"] = iso(pub) if pub else None
        c["published_by"] = how
        c["exclude"] = _exclusion(m, c, s, pub, dom)
        out[vid] = c
    snaps = read_jsonl(d / SNAP)
    _mark_duplicates(out, snaps[-1].get("views", {}) if snaps else {})
    if save:
        write_json(d / CLASS, {"version": 1, "updated_at": iso(now), "overrides": overrides, "videos": out})
    return out


def _exclusion(m: dict, c: dict, s: dict, pub: dt.datetime | None, dom: domain.Domain = domain.DEFAULT) -> str | None:
    if m.get("gone_since"):
        return "削除か非公開になった"
    if m.get("privacy") not in (None, "public"):
        return f"公開されていない（{m['privacy']}）"
    if m.get("duration") is not None and m["duration"] > SHORT_MAX:
        return "180 秒を超える"
    if pub is not None and pub.date().isoformat() < s["since"]:
        return f"{s['since']} より前（数え方が違う）"
    if c["origin"] != "local":
        return "別系統（手元の制作でない）" if c["origin"] == "other" else dom.outside_reason if c["origin"] == "unrelated" else "外すと確かめた"
    if c["kind"] not in dom.kinds:
        return "カテゴリが分からない"
    return None


def _mark_duplicates(out: dict[str, dict], latest: dict[str, int]) -> None:
    """同じ動画の重複投稿（同じ名前・同じタイトル）は、再生の多い 1 本だけを残す。"""
    groups: dict[str, list[str]] = {}
    for vid, c in out.items():
        if c["origin"] != "local" or c.get("exclude"):
            continue
        groups.setdefault(c.get("name") or "t:" + c["title"], []).append(vid)
    for ids in groups.values():
        if len(ids) < 2:
            continue
        ids.sort(key=lambda v: -(latest.get(v) or 0))
        for v in ids[1:]:
            out[v]["exclude"] = f"重複投稿（{ids[0]} を残した）"


def set_override(key: str, pairs: list[str]) -> dict:
    d = ch_dir(key)
    doc = read_json(d / CLASS, {"version": 1, "overrides": {}, "videos": {}})
    ov = doc.setdefault("overrides", {})
    kinds = domain.for_channel(key).kinds
    for p in pairs:
        vid, _, val = p.partition("=")
        if val not in (*kinds, "other", "exclude") or not re.fullmatch(r"[0-9A-Za-z_-]{11}", vid):
            raise RyousanError(f"--set は <動画 ID>={'|'.join((*kinds, 'other', 'exclude'))} で書いてください: {p!r}")
        ov[vid] = val
    write_json(d / CLASS, doc)
    return ov


# --- 集計（report） ---

def _q(vals: list[float]) -> dict:
    v = sorted(vals)
    if not v:
        return {}
    if len(v) < 4:
        return {"n": len(v), "p25": v[0], "p50": statistics.median(v), "p75": v[-1]}
    q = statistics.quantiles(v, n=4)
    return {"n": len(v), "p25": q[0], "p50": q[1], "p75": q[2]}


def video_rows(key: str, now: dt.datetime | None = None, cls: dict | None = None) -> list[dict]:
    """手元の制作の、比べられる動画の行（7 日後・28 日後の再生数と出し方、判定の指標、フォーマット）。"""
    now = now or local_now()
    s = settings(key)
    d = ch_dir(key)
    cls = cls if cls is not None else classify(key, now)
    kinds = domain.for_channel(key).kinds
    obs = series(read_jsonl(d / SNAP))
    daily = read_json(d / DAILY, {"videos": {}}).get("videos", {})
    ret = read_json(d / RETENTION, {"videos": {}}).get("videos", {})
    log = log_by_video()
    rows = []
    for vid, c in cls.items():
        if c.get("exclude") or c["origin"] != "local" or c["kind"] not in kinds:
            continue
        pub = parse_time(c.get("published"))
        if pub is None:
            continue
        o = obs.get(vid, [])
        v7, how7 = views_at(o, pub, s["day"], s["max_gap_days"], daily.get(vid))
        v28, how28 = views_at(o, pub, s["confirm_day"], s["max_gap_days"], daily.get(vid))
        rec = read_json(config.out_dir() / c["name"] / "analytics.json", {}) if c.get("name") else {}
        age = round((now - pub).total_seconds() / 86400, 1)
        rs = retention_summary(ret.get(vid))
        has_trivia = kinds[c["kind"]].trivia
        end = trivia_end(c.get("name")) if has_trivia else None
        rows.append({"id": vid, "kind": c["kind"], "title": c["title"], "name": c.get("name"), "published": iso(pub),
                     "age_days": age, "views_now": o[-1][1] if o else None,
                     "day": v7, "day_how": how7, "day28": v28, "day28_how": how28, "by": c["by"],
                     "confirmed": c.get("confirmed", False), "applied": rec.get("applied") or [],
                     "engagement": engagement(daily.get(vid), pub, s["day"]), "retention": rs,
                     **metrics_of(daily.get(vid), ret.get(vid), pub, age, s),
                     "format": video_format(c, log.get(vid)), "trivia_end": end,
                     "drop_part": drop_part(rs, end) if has_trivia else "—"})
    rows.sort(key=lambda r: r["published"])
    return rows


def _ratio(rows: list[dict], i: int, window: int) -> float | None:
    r = rows[i]
    t = parse_time(r["published"])
    pool = [x["day"] for x in rows if x is not r and x["day"] is not None
            and t - dt.timedelta(days=window) <= parse_time(x["published"]) <= t]
    if len(pool) < 3:
        pool = [x["day"] for x in rows if x is not r and x["day"] is not None]
    if not pool or r["day"] is None:
        return None
    m = statistics.median(pool)
    return round(r["day"] / m, 3) if m > 0 else None


def weekly_index(rows: list[dict], day: int) -> list[dict]:
    """試行を当てた動画は外す（当てた効果でチャンネル全体が動いたように見えないように）。"""
    weeks: dict[str, list[int]] = {}
    for r in rows:
        if r["day"] is None or r.get("applied"):
            continue
        reach = parse_time(r["published"]) + dt.timedelta(days=day)
        y, w, _ = reach.isocalendar()
        weeks.setdefault(f"{y}-W{w:02d}", []).append(r["day"])
    out = []
    keys = sorted(weeks)
    for i, k in enumerate(keys):
        med = statistics.median(weeks[k])
        prev = [statistics.median(weeks[p]) for p in keys[max(0, i - 4):i]]
        base = statistics.mean(prev) if prev else None
        out.append({"week": k, "n": len(weeks[k]), "median": med,
                    "shift": round(med / base - 1, 3) if base else None})
    return out


def _features(rows: list[dict], key: str = "engaged") -> list[dict]:
    """上位と下位の 4 分の 1 で、タイトルの型の割合を比べる（相関で因果ではない）。"""
    ranked = sorted([r for r in rows if r.get(key) is not None], key=lambda r: -r[key])
    if len(ranked) < 8:
        return []
    k = max(2, len(ranked) // 4)
    top, bottom = ranked[:k], ranked[-k:]
    out = []
    for name, rx in TITLE_FEATURES.items():
        a = sum(1 for r in top if rx.search(titles.body(r["title"])))
        b = sum(1 for r in bottom if rx.search(titles.body(r["title"])))
        out.append({"feature": name, "top": f"{a}/{len(top)}", "bottom": f"{b}/{len(bottom)}"})
    ln = lambda g: statistics.median(len(titles.body(r["title"])) for r in g)  # noqa: E731
    out.append({"feature": "本文の字数（中央値）", "top": f"{ln(top):g}", "bottom": f"{ln(bottom):g}"})
    return out


def format_table(rows: list[dict], purpose: str = DEFAULT_PURPOSE) -> dict:
    """フォーマットごとの、投稿 7 日までの値の合計を 1,000 再生あたりで（1 本ずつでは数が少なすぎるので足し合わせる）。
    並べる値と順は型の目的（PURPOSE_TABLE。promote は登録者増 → 共有）。再生数は 1 本あたり。PURPOSE_LISTED の値は並べるだけで、
    順位に使わない。7 日分そろった本だけを足す（日数をそろえないと古い本ほど多くなる）。人が決めるための表で、自動の修正には使わない。"""
    order = PURPOSE_TABLE[purpose]
    sums = [m for m in order if m in TABLE_SUMS]
    listed = PURPOSE_LISTED.get(purpose, ())
    groups: dict[str, dict] = {}
    extra: dict[str, dict[str, list]] = {}
    left = 0
    for r in rows:
        e = r.get("engagement")
        if not (e and e["complete"] and e["views"]):
            left += 1
            continue
        g = groups.setdefault(r["format"], {"format": r["format"], "n": 0, "views": 0, **{m: 0 for m in sums}})
        g["n"] += 1
        g["views"] += e["views"]
        for m in sums:
            g[m] += e[TABLE_SUMS[m]]
        x = extra.setdefault(r["format"], {m: [] for m in listed})
        t = r.get("retention") or {}
        for m in listed:
            if m == "avg_view_pct" and e.get("avg_view_pct") is not None:
                x[m].append((e["avg_view_pct"], e["views"]))
            elif m in RETENTION_POINTS and t.get(RETENTION_POINTS[m]) is not None:
                x[m].append(t[RETENTION_POINTS[m]])
    out = []
    for g in groups.values():
        for m in sums:
            g[f"{m}_per_k"] = round(g[m] * 1000 / g["views"], 2)
        if "views" in order:
            g["views_per_video"] = round(g["views"] / g["n"])
        for m, v in extra[g["format"]].items():
            if m == "avg_view_pct":
                g[m] = round(sum(p * w for p, w in v) / sum(w for _, w in v), 1) if v else None
            else:
                g[m] = round(statistics.median(v), 3) if v else None
        out.append(g)
    out.sort(key=lambda g: (*(-g["views_per_video" if m == "views" else f"{m}_per_k"] for m in order), g["format"]))
    return {"rows": out, "left": left}


def target_status(rs: list[dict], target: str, channel_ok: bool, aged: int, s: dict) -> dict:
    key = TARGET_METRIC[target][0]
    vals = [r[key] for r in rs if r.get(key) is not None]
    states: dict[str, int] = {}
    for r in rs:
        st = r["metric_state"][key]
        if st != "済み":
            states[st] = states.get(st, 0) + 1
    rest = "".join(f"・{k} {v} 本" for k, v in sorted(states.items()))
    name = METRIC_NAMES[key]
    if not channel_ok:
        status = "傾向なし（本数不足）"
        why = f"チャンネルの公開ショートで {s['day']} 日を超えたものが {aged} 本（{s['channel_min_public']} 本から傾向を出す）"
    elif len(vals) < s["min_videos"]:
        status = "判定保留"
        why = f"{name}がそろった手元の動画が {len(vals)} 本（{s['min_videos']} 本から{rest}）"
    else:
        status = "比べられる"
        why = f"{name}がそろった {len(vals)} 本" + (f"（{rest[1:]}）" if rest else "")
    return {"metric": key, "status": status, "why": why, "n": len(vals), "states": states, "baseline": _q(vals)}


def trivia_subjects() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    try:
        from . import trivia  # 小ネタ（段 C6c）
    except ImportError:
        return out
    try:
        for t in trivia.used_topics(config.packs()):
            if t.get("name"):
                out.setdefault(t["name"], []).append(t.get("subject") or "")
    except RyousanError:
        pass
    return out


TARGET_NAMES = {"title": "タイトルの決まり", "trivia": "小ネタの決まり"}


def target_label(t: str) -> str:
    return f"{TARGET_NAMES[t]}（{METRIC_NAMES[TARGET_METRIC[t][0]]}）"


def build_report(key: str, now: dt.datetime | None = None) -> dict:
    now = now or local_now()
    s = settings(key)
    dom = domain.for_channel(key)
    cls = classify(key, now)
    rows = video_rows(key, now, cls)
    meta = read_json(ch_dir(key) / META, {"videos": {}}).get("videos", {})
    public = [v for v, m in meta.items() if not m.get("gone_since") and m.get("privacy") in (None, "public")]
    aged = [v for v in public if (p := parse_time(cls.get(v, {}).get("published"))) and (now - p).days >= s["day"]]
    channel_ok = len(aged) >= s["channel_min_public"]
    counts = {**{f"local_{k}": 0 for k in dom.kinds}, "local_unknown": 0, "other": 0, "unrelated": 0, "estimated": 0}
    excluded: dict[str, int] = {}
    for c in cls.values():
        if c["origin"] == "local":
            counts["local_" + (c["kind"] if c["kind"] in dom.kinds else "unknown")] += 1
            counts["estimated"] += 0 if c.get("confirmed") else 1
        elif c["origin"] in ("other", "excluded"):
            counts["other"] += 1
        else:
            counts["unrelated"] += 1
        if c.get("exclude"):
            excluded[c["exclude"]] = excluded.get(c["exclude"], 0) + 1
    subjects = trivia_subjects()
    prof = channel_profile(key)
    cats = {}
    for kind in dom.kinds:
        rs = [r for r in rows if r["kind"] == kind]
        for i, r in enumerate(rs):
            r["ratio"] = _ratio(rs, i, s["baseline_window_days"])
            if dom.kinds[kind].trivia and r.get("name"):
                r["subjects"] = subjects.get(r["name"], [])
        with_day = [r for r in rs if r["day"] is not None]
        purpose = kind_purpose(prof, kind)
        targets = {t: target_status(rs, t, channel_ok, len(aged), s) for t in purpose_targets(dom, kind, purpose)}
        if purpose in NO_TUNING:
            status = STOPPED
            why = (f"目的が {purpose_label(purpose)}なので、タイトル・小ネタの決まりは判定しない。"
                   f"フォーマット別の表（{table_order_text(purpose)}）を人が読む")
        else:
            if not channel_ok:
                status = "傾向なし（本数不足）"
            elif any(t["status"] == "比べられる" for t in targets.values()):
                status = "比べられる"
            else:
                status = "判定保留"
            why = "・".join(f"{target_label(t)}: {x['status']}（{x['why']}）" for t, x in targets.items()) \
                if channel_ok else targets["title"]["why"]
        cats[kind] = {"status": status, "why": why, "targets": targets, "n_local": len(rs), "n_day": len(with_day),
                      "baseline_day": _q([r["day"] for r in with_day]),
                      "baseline_day28": _q([r["day28"] for r in rs if r["day28"] is not None]),
                      "cumulative_28plus": _q([r["views_now"] for r in rs if r["age_days"] >= s["confirm_day"]
                                               and r["views_now"] is not None]),
                      "features": _features(rs, "engaged") if targets.get("title", {}).get("status") == "比べられる" else [],
                      "formats": format_table(rs, purpose), "rows": rs}
        if prof is not None:
            cats[kind]["purpose"] = purpose
            cats[kind]["purpose_from"] = "kind_purposes" if kind in (prof.get("kind_purposes") or {}) else "purpose"
            if purpose == "other" and prof.get("purpose_note"):
                cats[kind]["purpose_note"] = prof["purpose_note"]
    return {"version": 1, "channel": key, "at": iso(now), "settings": {k: s[k] for k in
            ("since", "day", "confirm_day", "min_videos", "channel_min_public", "baseline_window_days",
             "title_improve", "title_worsen", "trivia_improve", "trivia_worsen")},
            "public": len(public), "aged": len(aged), "channel_ok": channel_ok, "counts": counts, "excluded": excluded,
            "kinds": {k: {"label": v.label, "short": v.short, "trivia": v.trivia} for k, v in dom.kinds.items()},
            "outside": dom.outside,
            "categories": cats, "index": weekly_index(rows, s["day"])}


def _shift(v) -> str:
    return "—" if v is None else f"{v:+.0%}"


def _fmt(v) -> str:
    return "—" if v is None else f"{v:,.0f}" if isinstance(v, (int, float)) else str(v)


def _pct(v, digits: int = 0) -> str:
    return "—" if v is None else f"{v * 100:.{digits}f}%"


def engagement_md(rows: list[dict], day: int) -> list[str]:
    rs = sorted((r for r in rows if r.get("engagement") or r.get("retention")), key=lambda r: r["published"], reverse=True)
    if not rs:
        return []
    L = ["", "### エンゲージメントと視聴維持率（1 本ずつ）", "",
         f"- 日数は投稿から {day} 日まで（YouTube Analytics の日付）で数えた日数。途中は「途中」。エンゲージ率 = engagedViews ÷ views、"
         "平均視聴率は日ごとの averageViewPercentage を再生数で重み付けした平均。",
         "- 維持は audienceWatchRatio（その位置を見た回数 ÷ 再生数。繰り返し見られると 100% を超える）の 25%・50%・75% の位置の値と、"
         "隣の点からいちばん落ちた位置。相対は relativeRetentionPerformance の中央値（0.5 が同じ長さの動画の平均）。維持の日数は曲線の範囲。",
         "", "| 動画 | 投稿 | 日数 | エンゲージ率 | 平均視聴率 | 高評価 | コメント | 共有 | 登録者増 | 維持 25/50/75% | 最も落ちた位置 | 相対 | 維持の日数 |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rs:
        e, t = r.get("engagement") or {}, r.get("retention") or {}
        days = "—" if not e else f"{e['days']}" + ("" if e["complete"] else "（途中）")
        if t.get("p25") is not None:
            keep = f"{_pct(t['p25'])}/{_pct(t['p50'])}/{_pct(t['p75'])}"
            drop = f"{_pct(t['max_drop_at'])}（−{t['max_drop'] * 100:.0f} 点）"
            rel = f"{t['relative_median']:.2f}"
        else:
            keep, drop, rel = (t.get("note") or "—"), "—", "—"
        avg = "—" if e.get("avg_view_pct") is None else f"{e['avg_view_pct']:.1f}%"
        L.append(f"| {r['id']} | {r['published'][:10]} | {days} | {_pct(e.get('engaged_rate'))} | {avg} | "
                 f"{_fmt(e.get('likes'))} | {_fmt(e.get('comments'))} | {_fmt(e.get('shares'))} | {_fmt(e.get('subscribersGained'))} | "
                 f"{keep} | {drop} | {rel} | {_fmt(t.get('days'))} |")
    return L


def _metric(key: str, v) -> str:
    return "—" if v is None else _pct(v, 1) if key == "engaged" else f"{v:.3f}"


def _waiting_md(rows: list[dict], key: str) -> list[str]:
    out = []
    for st in ("記録待ち", "取れない", "まだ"):
        ids = [r["id"] for r in rows if r["metric_state"][key] == st]
        if ids:
            out.append(f"- {st} {len(ids)} 本: " + "、".join(ids[:12]) + (" ほか" if len(ids) > 12 else ""))
    return out


def target_md(cat: dict, target: str, s: dict) -> list[str]:
    t = cat["targets"][target]
    key = t["metric"]
    name = METRIC_NAMES[key]
    b = t["baseline"]
    L = ["", f"### {TARGET_NAMES[target]}の判定の基準: {name}（{METRIC_ABOUT[key]}）", "",
         f"- {t['status']}: {t['why']}。試行はこの値で、当てた動画を当てない同じ時期の動画・変更前・長期の基準線と比べる"
         f"（改善 {s[target + '_improve']:+.0%}・悪化 {s[target + '_worsen']:+.0%}。{s['confirm_day']} 日後の見直しも同じ値の "
         f"{s['confirm_day']} 日分）。値の無い本は判定に入れない（記録待ちの本は、42 日で効果なしにする前に待つ）"]
    if b:
        L.append(f"- 長期の基準線: 25% {_metric(key, b['p25'])}・中央値 {_metric(key, b['p50'])}・75% {_metric(key, b['p75'])}（{b['n']} 本）")
    L += _waiting_md(cat["rows"], key)
    if target == "title" and cat["features"]:
        L += ["", f"| タイトルの型（{name}の順） | 上位 4 分の 1 | 下位 4 分の 1 |", "|---|---|---|"]
        L += [f"| {f['feature']} | {f['top']} | {f['bottom']} |" for f in cat["features"]]
    rs = sorted((r for r in cat["rows"] if r.get(key) is not None), key=lambda r: -r[key])
    if not rs:
        return L
    med = b.get("p50") if b else None

    def ratio(r: dict) -> str:
        return "—" if not med else f"{r[key] / med:.2f}"
    if target == "title":
        L += ["", f"| 動画 | 投稿 | {name} | 基準線との比 | {s['day']} 日後の再生数 | タイトル |", "|---|---|---|---|---|---|"]
        L += [f"| {r['id']} | {r['published'][:10]} | {_metric(key, r[key])} | {ratio(r)} | {_fmt(r['day'])} | "
              f"{r['title'].replace('|', '／')} |" for r in rs]
        return L
    parts = [r["drop_part"] for r in cat["rows"] if r["drop_part"] != "—"]
    if parts:
        L.append("- いちばん落ちた位置（診断用。判定には使わない）: " +
                 "・".join(f"{p} {parts.count(p)} 本" for p in ("小ネタ", "紹介", "境目不明") if parts.count(p)) +
                 "。境目は量産の記録（フォーマットの小ネタの行の最後の声の終わり）から取る。手作りの本は境目不明")
    L += ["", f"| 動画 | 投稿 | {name} | 基準線との比 | 最も落ちた位置 | 落ちた所 | 小ネタの終わり | 題材 |",
          "|---|---|---|---|---|---|---|---|"]
    for r in rs:
        t2 = r.get("retention") or {}
        L.append(f"| {r['id']} | {r['published'][:10]} | {_metric(key, r[key])} | {ratio(r)} | {_pct(t2.get('max_drop_at'))} | "
                 f"{r['drop_part']} | {_pct(r.get('trivia_end'))} | {'・'.join(r.get('subjects') or []) or '—'} |")
    return L


def _table_cell(g: dict, m: str) -> str:
    if m == "views":
        return _fmt(g["views_per_video"])
    if m in TABLE_SUMS:
        return f"{_fmt(g[m])} | {g[m + '_per_k']:.2f}"
    if m == "avg_view_pct":
        return "—" if g[m] is None else f"{g[m]:.1f}%"
    return _pct(g[m])


def formats_md(cat: dict, day: int) -> list[str]:
    f = cat["formats"]
    if not f["rows"]:
        return []
    purpose = cat.get("purpose", DEFAULT_PURPOSE)
    order = PURPOSE_TABLE[purpose]
    listed = PURPOSE_LISTED.get(purpose, ())
    unit = "再生は 1 本あたり・ほかは 1,000 再生あたり" if "views" in order else "1,000 再生あたり"
    cols = ["順位", "フォーマット", "本数", "再生"]
    for m in order:
        cols += [TABLE_COLS[m]] if m == "views" else [TABLE_COLS[m], "1,000 再生あたり"]
    cols += [f"{TABLE_COLS[m]}（並べるだけ）" for m in listed]
    L = ["", f"### フォーマット別の{'と'.join(TABLE_NAMES[m] for m in order)}（投稿 {day} 日まで・{unit}。"
             "人が決めるための表で、自動の修正には使わない）", "",
         f"- {day} 日分そろった本だけを足した。量産の記録・投稿の記録にフォーマットが無い本（量産前の手作り・retime）は「{NO_FORMAT}」。"
         "5 本未満の行は数が少なく、順位はぶれる" + (f"。{day} 日分そろっていない {f['left']} 本は入れていない" if f["left"] else "")]
    if listed:
        L.append(f"- {'・'.join(LISTED_ABOUT[m] for m in listed)}は並べるだけで、順位には使わない（完走の値は動画の長さに"
                 "引きずられる。YMM4 版 P183）。平均視聴率は再生数で重み付けした平均、維持は本ごとの曲線の値の中央値")
    L += ["", "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    L += [f"| {i} | {g['format']} | {g['n']}{'（少ない）' if g['n'] < 5 else ''} | {_fmt(g['views'])} | "
          + " | ".join(_table_cell(g, m) for m in (*order, *listed)) + " |" for i, g in enumerate(f["rows"], 1)]
    return L


def purpose_md(cat: dict) -> list[str]:
    """profile のあるパックの、型の目的の行（profile の無いパックのレポートは今までのまま）。"""
    p = cat.get("purpose")
    if p is None:
        return []
    from . import profile
    note = f"。{cat['purpose_note']}" if cat.get("purpose_note") else ""
    head = f"- 目的: {p}（{profile.PURPOSES[p]}{note}。profile の {cat['purpose_from']}）。"
    order = f"フォーマット別の表の並び: {table_order_text(p)}"
    if p in NO_TUNING:
        return [head + f"タイトル・小ネタの決まりは判定せず、{STOPPED}。{order}"]
    listed = PURPOSE_LISTED.get(p, ())
    return [head + "判定の指標は目的で変えない（タイトルの決まりはエンゲージ率・小ネタの決まりは維持の相対値）。" + order
            + (f"（{'・'.join(TABLE_COLS[m] for m in listed)}は並べるだけ）" if listed else "")]


def purpose_suffix(cat: dict) -> str:
    """分析の 1 行に足す目的（profile の無いパックと、理由に目的が出る notice は足さない）。"""
    p = cat.get("purpose")
    if p is None or p in NO_TUNING:
        return ""
    return f"。目的 {purpose_label(p)}・フォーマット別の表の並び {table_order_text(p)}"


def _rep_kinds(rep: dict) -> dict:
    """レポートの型（前の版の report.json には無いので、そのときは既定の型）。"""
    return rep.get("kinds") or {k: {"label": v.label, "short": v.short, "trivia": v.trivia}
                                 for k, v in domain.DEFAULT.kinds.items()}


def kind_labels(rep: dict) -> dict[str, str]:
    return {k: v["label"] for k, v in _rep_kinds(rep).items()}


def counts_text(rep: dict, other: bool = True) -> str:
    c = rep["counts"]
    parts = [f"手元の{v['short']} {c.get('local_' + k, 0)}" for k, v in _rep_kinds(rep).items()]
    if other:
        parts.append(f"手元でカテゴリ不明 {c['local_unknown']}")
    parts += [f"外した別系統 {c['other']}", f"{rep.get('outside') or domain.DEFAULT.outside} {c['unrelated']}"]
    return "・".join(parts)


def report_md(rep: dict) -> str:
    c = rep["counts"]
    s = {**DEFAULTS, **rep["settings"]}
    by_purpose = any(cat.get("purpose") for cat in rep["categories"].values())
    L = [f"# 再生数の分析（{rep['channel']}、{rep['at'][:10]}）", "",
         f"- 比べるのは同じチャンネル・同じカテゴリの手元の制作だけ（{s['since']} 以降）。直すものごとに判定の指標を分ける: "
         f"タイトルの決まりは{METRIC_NAMES['engaged']}（{METRIC_ABOUT['engaged']}）、小ネタの決まりは{METRIC_NAMES['rrp']}"
         f"（{METRIC_ABOUT['rrp']}）。投稿 {s['day']} 日後の再生数は参考に並べるだけで、判定には使わない。"
         + ("フォーマットの良し悪しは、型の目的（聞き取りの profile）で決めた値をフォーマットごとに足して並べる（自動の修正には使わない）。"
            f"目的が notice（内向けのお知らせ）の型は判定せず、{STOPPED}。" if by_purpose else
            "フォーマットの良し悪しは登録者の増加と共有をフォーマットごとに足して並べる（自動の修正には使わない）。")
         + "傾向は相関で、因果ではない。",
         f"- 公開ショート {rep['public']} 本（{s['day']} 日を超えたもの {rep['aged']} 本）。"
         f"{counts_text(rep)}（手元のうちタイトルから推定 {c['estimated']}）",
         "- 外した理由: " + ("、".join(f"{k} {v}" for k, v in sorted(rep["excluded"].items(), key=lambda x: -x[1])) or "なし"), ""]
    for kind, cat in rep["categories"].items():
        L += [f"## {kind_labels(rep)[kind]}: {cat['status']}", "", f"- {cat['why']}", *purpose_md(cat)]
        for target in cat["targets"]:
            L += target_md(cat, target, s)
        L += formats_md(cat, s["day"])
        L += ["", "### 再生数（参考。判定には使わない）", ""]
        b, b28, cum = cat["baseline_day"], cat["baseline_day28"], cat["cumulative_28plus"]
        if b:
            L.append(f"- 長期の基準線（{s['day']} 日後）: 25% {_fmt(b['p25'])}・中央値 {_fmt(b['p50'])}・75% {_fmt(b['p75'])}（{b['n']} 本）")
        if b28:
            L.append(f"- {s['confirm_day']} 日後: 中央値 {_fmt(b28['p50'])}（{b28['n']} 本）")
        if cum:
            L.append(f"- {s['confirm_day']} 日以上たった動画の累計（{s['day']} 日後が無いあいだの別の線）: 25% {_fmt(cum['p25'])}・"
                     f"中央値 {_fmt(cum['p50'])}・75% {_fmt(cum['p75'])}（{cum['n']} 本）")
        rs = [r for r in cat["rows"] if r["day"] is not None]
        if rs:
            L += ["", f"| 動画 | 投稿 | {s['day']} 日後 | 直近の中央値との比 | 題材 | タイトル |", "|---|---|---|---|---|---|"]
            for r in sorted(rs, key=lambda r: -(r.get("ratio") or 0)):
                L.append(f"| {r['id']} | {r['published'][:10]} | {_fmt(r['day'])} | {r.get('ratio') or '—'} | "
                         f"{'・'.join(r.get('subjects') or []) or '—'} | {r['title'].replace('|', '／')} |")
        pend = [r for r in cat["rows"] if r["day"] is None]
        if pend:
            L += ["", f"{s['day']} 日後がまだ出ない動画 {len(pend)} 本: " +
                  "、".join(f"{r['id']}（{r['day_how']}）" for r in pend[:12]) + (" ほか" if len(pend) > 12 else "")]
        L += engagement_md(cat["rows"], s["day"])
        L.append("")
    est = [r for cat in rep["categories"].values() for r in cat["rows"] if not r["confirmed"]]
    if est:
        L += ["## カテゴリをタイトルから推定した手元の動画", "",
              f"確かめた値は `python -m src.analytics classify --set <動画 ID>={'|'.join([*_rep_kinds(rep), 'other', 'exclude'])}` で残せる。", ""]
        L += [f"- {r['id']}（{r['kind']}、{r['by']}）{r['title']}" for r in est[:30]]
        L.append("")
    if rep["index"]:
        L += ["## チャンネル指数（その週に 7 日を迎えた手元の動画の中央値）", "", "| 週 | 本数 | 中央値 | 前 4 週の平均との差 |",
              "|---|---|---|---|"]
        L += [f"| {w['week']} | {w['n']} | {_fmt(w['median'])} | {_shift(w['shift'])} |" for w in rep["index"][-8:]]
    return "\n".join(L) + "\n"


def write_report(key: str, now: dt.datetime | None = None) -> tuple[dict, Path]:
    now = now or local_now()
    rep = build_report(key, now)
    d = ch_dir(key)
    md = d / f"report-{now.strftime('%Y%m%d')}.md"
    md.write_text(report_md(rep), encoding="utf-8", newline="\n")
    write_json(d / "report.json", rep)
    return rep, md


def analyze(keys: list[str], now: dt.datetime | None = None, say=print) -> dict[str, tuple[dict, Path]]:
    """分析: チャンネルごとにレポートを書き、state.json の last_analysis を進める。決まりは書き換えない（それは tuning.auto）。
    1 チャンネルの失敗で他を止めず、理由を出す。"""
    now = now or local_now()
    out = {}
    for key in keys:
        try:
            out[key] = write_report(key, now)
        except (RyousanError, OSError) as e:
            say(f"分析できませんでした: {key}（{e}）")
    if out:
        st = read_json(root() / STATE, {"version": 1})
        if "last_proposal" not in st and st.get("last_analysis"):  # 0.20.0 までは分析した日 = 変更を作る機会の日
            st["last_proposal"] = st["last_analysis"]
        st["last_analysis"] = iso(now)
        write_json(root() / STATE, st)
    return out


def comparable_counts(reps: dict[str, dict]) -> dict:
    """変更の機会の「比べられる動画が増えた」に使う、チャンネル・カテゴリ・直すものごとの、判定の指標がそろった本数。"""
    return {k: {kind: {t: x["n"] for t, x in c["targets"].items()} for kind, c in r["categories"].items()}
            for k, r in reps.items()}


# --- 入口 ---

def _keys(a) -> list[str]:
    if getattr(a, "channel", None):
        return [titles.parse_channel(a.channel)]
    ks = channels()
    if not ks:
        raise RyousanError("記録するチャンネルがありません（パックの pack.json の channel.youtube_channel_id か、投稿の認証が要ります）")
    return ks


def _say_report(rep: dict, md: Path, say=print) -> None:
    say(f"チャンネル {rep['channel']}: 公開 {rep['public']} 本・{counts_text(rep, other=False)}（{md}）")
    for kind, cat in rep["categories"].items():
        say(f"  {kind_labels(rep)[kind]}: {cat['status']}（{cat['why']}）{purpose_suffix(cat)}")


def main(argv=None) -> int:
    from . import tuning
    ap = argparse.ArgumentParser(description="チャンネルの再生数の記録と分析、決まりの自己修正")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("snapshot", "classify", "report"):
        s = sub.add_parser(name)
        s.add_argument("--channel", help="チャンネルの ID（無ければ記録するチャンネルすべて）")
        if name == "classify":
            s.add_argument("--set", action="append", default=[],
                           help="<動画 ID>=<型>|other|exclude（確かめた値を残す。型は分野の型。domain の無いパックは trivia・server）")
    au = sub.add_parser("auto")
    au.add_argument("--no-snapshot", action="store_true", help="記録が古くても取らない")
    au.add_argument("--force", action="store_true", help="前回の分析から日がたっていなくても分析する")
    ev = sub.add_parser("evaluate")
    ev.add_argument("--dry-run", action="store_true", help="判定だけして、採用・戻しをしない")
    apl = sub.add_parser("apply")
    apl.add_argument("file", help="変更案の JSON")
    asg = sub.add_parser("assign")
    asg.add_argument("name", help="作る動画の名前（scripts/<名前>.json の名前）")
    asg.add_argument("--format", help="フォーマットの名前（カテゴリを決める）")
    asg.add_argument("--kind", help="カテゴリ（フォーマットに登録していない親など、フォーマットが無いとき）。分野の型（domain の無いパックは trivia・server）")
    asg.add_argument("--channel", help="投稿先のチャンネル（無ければ投稿の設定の channel、それも無ければフォーマットのパックの channel）")
    sub.add_parser("status")
    ini = sub.add_parser("init-docs")
    ini.add_argument("--pack", help="素材パックの名前（無ければ analytics の設定を持つパック）")
    a = ap.parse_args(argv)
    utf8_console()
    try:
        if a.cmd == "snapshot":
            return snapshot(_keys(a))
        if a.cmd == "classify":
            for key in _keys(a):
                if a.set:
                    set_override(key, a.set)
                rep = build_report(key)
                print(f"チャンネル {key}: {counts_text(rep)}"
                      f"（手元のうちタイトルから推定 {rep['counts']['estimated']}）: {ch_dir(key) / CLASS}")
            return 0
        if a.cmd == "report":
            keys = _keys(a)
            got = analyze(keys)
            for rep, md in got.values():
                _say_report(rep, md)
            return 0 if len(got) == len(keys) else 1
        if a.cmd == "auto":
            return tuning.auto(snapshot_first=not a.no_snapshot, force=a.force)
        if a.cmd == "evaluate":
            return tuning.evaluate_all(act=not a.dry_run)
        if a.cmd == "apply":
            return tuning.apply_file(Path(a.file))
        if a.cmd == "assign":
            return tuning.assign_cli(a.name, a.format, a.kind, a.channel)
        if a.cmd == "status":
            return tuning.status()
        return tuning.init_docs_cli(a.pack)
    except RyousanError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
