"""完成したショートと横の解説動画を YouTube に投稿する（upload スキル。YMM4 版 P44〜P49、決定 P54〜P56）。

使い方:
  python -m src.upload post <動画>.mp4 [--dry-run] [--title <T>] [--description-file <F>] [--tags a,b] [--at "YYYY-MM-DD HH:MM"]
                                       [--yes] [--again] [--aup2 <P>] [--pack <名前>] [--channel <ID か URL>]
                                       [--explain] [--thumbnail <画像>]
      投稿の設定に従って投稿する。--dry-run は YouTube に何も送らず、送るはずの中身を出す。
      .aup2 の隣に <名前>.scenes.json があれば（src.explain が書く）横の解説動画として扱う。無い解説動画は --explain を付ける
  python -m src.upload settings [<項目>=<値> ...]   投稿の設定を見る・変える（作業フォルダの youtube/投稿設定.json）
      チャンネルごとの値は channels.<UC…>.<項目>=<値>（項目は schedule_times・schedule_rule・cross_post・label。空の値で外す）
      横の解説動画だけの値は explain.<項目>=<値>（項目は destination・channel・privacy・metadata・category_id・tags・description_head。空の値で外す）
  python -m src.upload auth [--client <client_secret_*.json>]   ブラウザで 1 チャンネルを認証する（チャンネルごとに保存）
  python -m src.upload check                        保存した認証が生きているかを確かめる（チャンネルごとに 1 回問い合わせる）
  python -m src.upload reschedule <動画 ID か URL> --at "YYYY-MM-DD HH:MM" [--dry-run] [--channel <ID か URL>]
      予約済みの動画の公開予定時刻を変え、投稿の記録の行を書き換える（YMM4 版 P261〜P263）。
      終了コード: 0 = 変えた（--dry-run は中身を出した）、1 = エラー（変えていない）、2 = 認証が要る（予約を変える許可の無い前の認証を含む）、
      3 = 変えたが YouTube の応答が頼んだ値と違う
  python -m src.upload cleanup [<動画>.mp4 [--last]] [--dry-run]
      投稿の済んだ mp4 のうち、プラグインが量産して書き出したものを消す（src.mp4_cleanup。YMM4 版 P377〜P382）。
      投稿の設定の mp4_after_upload が delete のときだけ消す（post の終わりにも自動で流れる）。--last は「この mp4 は
      ほかのチャンネルに上げない」という利用者の答えを投稿の記録に残す。終了コード: 0 = 確かめ終えた（残したものの理由は出力）、1 = エラー

置き場所: 投稿の設定と記録は作業フォルダの youtube/。OAuth のクライアントとリフレッシュトークンは ${CLAUDE_PLUGIN_DATA}/youtube/
（リフレッシュトークンは tokens/<チャンネル ID>.json。作業フォルダにもリポジトリにも置かない。中身は出力しない）。

投稿先のチャンネル（YMM4 版 P51・P191）: --channel → --pack のパックの channel → 投稿の設定の channel（PC ごと）
→ 動画の .aup2 が素材を使うパックの channel（channel を持つパックだけを見る）→ channel を持つパックが全部で 1 つならそれ。
決まらなければ投稿しない。横の解説動画は --channel → --pack → 投稿の設定の explain.channel だけで決める（決定 P55）。
本番は投稿の前に、そのチャンネルの認証で YouTube にチャンネルを問い合わせ、投稿先と違えば投稿しない（終了コード 2）。

終了コード（post）:
  0 = 投稿した（--dry-run は中身を出した。投稿先が「投稿しない」なら何もしない）、1 = エラー（投稿していない）、
  2 = 認証が要る（未認証・切れ・権限不足・投稿先のチャンネルの認証が無い・認証のチャンネルが投稿先と違う）、3 = 投稿したが気になる点がある（非公開に固定された疑いなど）、
  4 = 確認・手入力を待つ（metadata が confirm か manual）、5 = 1 日の上限に達した
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import config, credits, export_log, filelock, titles, youtube
from .errors import RyousanError
from .console import utf8_console

SETTINGS_NAME = "投稿設定.json"
LOG_NAME = "投稿の記録.jsonl"
UTC = dt.timezone.utc
LONG_SEC = 15 * 60  # これより長い動画は、電話番号で確認したチャンネルだけが上げられる（YouTube ヘルプ 71673、2026-12-25 に確かめた）
THUMB_MAX = 50 * 1024 * 1024
THUMB_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}
SHORT_MAX_SEC = 180  # 2024-10-15 以降の規定: 正方形か縦長で 3 分以内（YouTube ヘルプ 15424877、2026-11-18 に確かめた）
TITLE_MAX = 100
DESC_MAX = 5000
TAGS_MAX = 500
AUDIT_FORM = "https://support.google.com/youtube/contact/yt_api_form"

DEFAULTS: dict = {
    "version": 1,
    "destination": "youtube",
    "channel": "",
    "privacy": "scheduled",
    "metadata": "auto",
    "schedule_rule": "next_free",
    "schedule_times": ["18:00"],
    "lead_minutes": 30,
    "category_id": "22",
    "made_for_kids": False,
    "notify_subscribers": True,
    "tags": [],
    "description_head": "",
    "audited": "unknown",
    "daily_upload_limit": 100,
    "cross_post": "ask",
    "mp4_after_upload": "keep",
    "channels": {},
    "explain": {},
}
# 横の解説動画だけの値。ここにある項目は、書いていなければショートの値を引き継がずこの既定にする（決定 P55）
EXPLAIN_DEFAULTS = {"channel": "", "metadata": "confirm", "category_id": "27", "tags": [], "description_head": ""}
EXPLAIN_KEYS = ("destination", "privacy", *EXPLAIN_DEFAULTS)
# 0.46.0 の settings はどの項目を変えても comments を書き出した。止めずに読み捨て、次の保存で消す（YMM4 版 P357）
RETIRED = ("comments",)
# 既定のままなら設定のファイルに書かない。知らない項目で止まる前の版（動いている session）を巻き込まないため
SPARSE = ("mp4_after_upload", "explain")
CHOICES = {
    "destination": {"youtube": "YouTube ショート", "none": "投稿しない"},
    "privacy": {"scheduled": "予約公開", "private": "非公開", "public": "即時公開"},
    "metadata": {"auto": "自動（確認なし）", "confirm": "投稿前に確認", "manual": "手入力"},
    "schedule_rule": {"next_free": "次の空き枠", "fixed": "毎日決まった時刻（重なってもよい）"},
    "audited": {"unknown": "分からない", "yes": "監査済み", "no": "未監査"},
    "cross_post": {"ask": "毎回確かめる（--again が要る）", "allow": "上げてよい", "forbid": "上げない（--again でも止める）"},
    "mp4_after_upload": {"keep": "残す", "delete": "消す（プラグインが量産して書き出し、上げ終わったものだけ）"},
}
# チャンネルごとに上書きできる項目。無い項目は上の段の値を使う（YMM4 版 P364）
CHANNEL_KEYS = ("label", "schedule_times", "schedule_rule", "cross_post")
LISTS = ("schedule_times", "tags")
INTS = {"lead_minutes": (0, 7 * 24 * 60), "daily_upload_limit": (1, 10000)}
BOOLS = ("made_for_kids", "notify_subscribers")
STRS = ("category_id", "description_head")
HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
HASHTAG = re.compile(r"[#＃]([^\s#＃]+)")


class Stop(RyousanError):
    def __init__(self, msg: str, code: int = 1):
        super().__init__(msg)
        self.code = code


# --- 設定 ---

def settings_path() -> Path:
    return config.workspace_dir() / "youtube" / SETTINGS_NAME


def log_path() -> Path:
    return config.workspace_dir() / "youtube" / LOG_NAME


def _check_value(key: str, v):
    if key == "version":
        if v != 1:
            raise RyousanError(f"投稿の設定の version は 1 だけです: {v!r}")
        return v
    if key in CHOICES:
        if v not in CHOICES[key]:
            raise RyousanError(f"投稿の設定の {key} は {list(CHOICES[key])} のどれかです: {v!r}")
        return v
    if key in LISTS:
        if not isinstance(v, list) or not all(isinstance(x, str) and x.strip() for x in v):
            raise RyousanError(f"投稿の設定の {key} は文字の配列です: {v!r}")
        if key == "schedule_times":
            if not v:
                raise RyousanError("投稿の設定の schedule_times が空です（例: 18:00）")
            for x in v:
                if not HHMM.match(x.strip()):
                    raise RyousanError(f"時刻は 24 時間の HH:MM で書いてください: {x!r}")
            return sorted({"%02d:%02d" % tuple(map(int, x.strip().split(":"))) for x in v})
        return [x.strip().lstrip("#＃") for x in v]
    if key in INTS:
        lo, hi = INTS[key]
        if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
            raise RyousanError(f"投稿の設定の {key} は {lo}〜{hi} の整数です: {v!r}")
        return v
    if key in BOOLS:
        if not isinstance(v, bool):
            raise RyousanError(f"投稿の設定の {key} は true か false です: {v!r}")
        return v
    if key == "channel":
        if not isinstance(v, str):
            raise RyousanError(f"投稿の設定の channel は文字です: {v!r}")
        return titles.parse_channel(v) if v.strip() else ""
    if key in STRS:
        if not isinstance(v, str):
            raise RyousanError(f"投稿の設定の {key} は文字です: {v!r}")
        if key == "category_id" and not v.isdigit():
            raise RyousanError(f"category_id は数字です（22 = ブログ、20 = ゲーム など）: {v!r}")
        return v
    if key == "channels":
        if not isinstance(v, dict):
            raise RyousanError(f"投稿の設定の channels はチャンネル ID ごとの設定です: {v!r}")
        out = {}
        for cid, d in v.items():
            own = _check_channel(_check_channel_id(cid), d)
            if own:
                out[cid] = own
        return out
    if key == "explain":
        if not isinstance(v, dict):
            raise RyousanError(f"投稿の設定の explain は項目の並びです: {v!r}")
        return {_explain_key(k): _check_value(k, x) for k, x in v.items()}
    raise RyousanError(f"投稿の設定に知らない項目があります: {key!r}（ある: {list(DEFAULTS)}）")


def _explain_key(k: str) -> str:
    if k not in EXPLAIN_KEYS:
        raise RyousanError(f"投稿の設定の explain に知らない項目があります: {k!r}（ある: {list(EXPLAIN_KEYS)}）")
    return k


def _check_channel_id(cid) -> str:
    if not isinstance(cid, str) or not youtube.CHANNEL_ID.match(cid):
        raise RyousanError(f"投稿の設定の channels のキーはチャンネル ID（UC で始まる 24 文字）です: {cid!r}")
    return cid


def _check_channel(cid: str, d) -> dict:
    if not isinstance(d, dict):
        raise RyousanError(f"投稿の設定の channels.{cid} は項目の並びです: {d!r}")
    out = {}
    for k, v in d.items():
        if k not in CHANNEL_KEYS:
            raise RyousanError(f"投稿の設定の channels.{cid} に知らない項目があります: {k!r}（ある: {list(CHANNEL_KEYS)}）")
        if k == "label":
            if not isinstance(v, str):
                raise RyousanError(f"投稿の設定の channels.{cid}.label は文字です: {v!r}")
            v = v.strip()
            if not v:
                continue
        else:
            v = _check_value(k, v)
        out[k] = v
    return out


def for_channel(s: dict, cid: str | None) -> dict:
    """投稿先のチャンネルに効く設定。channels.<cid> にある項目だけを上の段から差し替える。"""
    own = s["channels"].get(cid, {}) if cid else {}
    return {**s, **{k: v for k, v in own.items() if k != "label"}}


def for_explain(s: dict) -> dict:
    """横の解説動画に効く設定。"""
    return {**s, **EXPLAIN_DEFAULTS, **s["explain"]}


def channel_id_of(target: str) -> str | None:
    """投稿先（UC… か @ハンドル）のチャンネル ID。ハンドルは手元の認証で引く（ネットには出ない）。"""
    if youtube.CHANNEL_ID.match(target):
        return target
    try:
        hit = youtube.find_token(target)
    except RyousanError:
        return None
    return hit["channel_id"] if hit else None


def load_settings() -> tuple[dict, bool]:
    """(設定, ファイルがあるか)。無ければ既定（YouTube・予約公開・自動）。"""
    p = settings_path()
    s = dict(DEFAULTS)
    if not p.is_file():
        return s, False
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig"))
    except (ValueError, UnicodeDecodeError) as e:
        raise RyousanError(f"投稿の設定が壊れています: {p}（{e}）。消すと既定に戻ります") from e
    if not isinstance(d, dict):
        raise RyousanError(f"投稿の設定がオブジェクトではありません: {p}")
    for k, v in d.items():
        if k in RETIRED:
            continue
        s[k] = _check_value(k, v)
    return s, True


def _parse_pair(pair: str) -> tuple[str, object]:
    if "=" not in pair:
        raise RyousanError(f"<項目>=<値> の形で渡してください: {pair!r}")
    k, raw = (x.strip() for x in pair.split("=", 1))
    if k.startswith("channels."):
        if not raw:
            return k, None  # チャンネルの値を外して、上の段の値に戻す
        sub = _channel_path(k)[1]
        if sub == "label":
            return k, raw
        return k, _parse_pair(f"{sub}={raw}")[1]
    if k.startswith("explain."):
        sub = _explain_key(k.split(".", 1)[1])
        return k, _parse_pair(f"{sub}={raw}")[1] if raw else None
    if k in LISTS:
        return k, [x for x in re.split(r"[,、，]", raw) if x.strip()]
    if k in INTS:
        try:
            return k, int(raw)
        except ValueError:
            raise RyousanError(f"{k} は整数です: {raw!r}")
    if k in BOOLS:
        m = {"true": True, "yes": True, "はい": True, "false": False, "no": False, "いいえ": False}
        if raw.lower() not in m:
            raise RyousanError(f"{k} は true か false です: {raw!r}")
        return k, m[raw.lower()]
    if k == "description_head":
        return k, raw.replace("\\n", "\n")  # コマンドの引数に改行を渡しにくいので、\n で書けるようにする
    return k, raw


def _channel_path(k: str) -> tuple[str, str]:
    parts = k.split(".")
    if len(parts) != 3:
        raise RyousanError(f"チャンネルごとの設定は channels.<チャンネル ID>.<項目>=<値> の形で書いてください: {k!r}")
    cid, sub = _check_channel_id(parts[1]), parts[2]
    if sub not in CHANNEL_KEYS:
        raise RyousanError(f"投稿の設定の channels.{cid} に知らない項目があります: {sub!r}（ある: {list(CHANNEL_KEYS)}）")
    return cid, sub


def set_settings(pairs: list[str]) -> dict:
    s, _ = load_settings()
    for pair in pairs:
        k, v = _parse_pair(pair)
        if k == "version":
            raise RyousanError("version は変えられません")
        if k == "channels":
            raise RyousanError("チャンネルごとの設定は channels.<チャンネル ID>.<項目>=<値> の形で 1 つずつ書いてください")
        if k == "explain":
            raise RyousanError("横の解説動画の設定は explain.<項目>=<値> の形で 1 つずつ書いてください")
        if k.startswith("explain."):
            own = {x: y for x, y in s["explain"].items() if x != k.split(".", 1)[1]}
            s["explain"] = _check_value("explain", own if v is None else {**own, k.split(".", 1)[1]: v})
            continue
        if k.startswith("channels."):
            cid, sub = _channel_path(k)
            chs = {c: dict(d) for c, d in s["channels"].items()}
            if v is None:
                chs.get(cid, {}).pop(sub, None)
            else:
                chs.setdefault(cid, {})[sub] = v
            s["channels"] = _check_value("channels", chs)
            continue
        s[k] = _check_value(k, v)
    p = settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    doc = {k: v for k, v in s.items() if k not in SPARSE or v != DEFAULTS[k]}
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)
    return s


def describe(s: dict) -> str:
    if not s["explain"]:
        return _describe(s)
    es = for_explain(s)
    where = "投稿しない" if es["destination"] == "none" else "・".join([
        f"投稿先 {es['channel'] or '未設定'}", CHOICES["privacy"][es["privacy"]], CHOICES["metadata"][es["metadata"]]])
    return f"ショートは{_describe(s)}。横の解説動画は{where}"


def _describe(s: dict) -> str:
    if s["destination"] == "none":
        return "投稿しない"
    parts = [CHOICES["destination"][s["destination"]] + (f"（投稿先 {s['channel']}）" if s["channel"] else ""),
             CHOICES["privacy"][s["privacy"]]]
    if s["privacy"] == "scheduled":
        own = [f"{d.get('label') or cid} は {_slots(for_channel(s, cid))}" for cid, d in s["channels"].items()
               if "schedule_times" in d or "schedule_rule" in d]
        parts[-1] += f"（{_slots(s)}" + (f"。{'、'.join(own)}" if own else "") + "）"
    parts.append(f"タイトル・説明・タグは{CHOICES['metadata'][s['metadata']]}")
    rules = {s["cross_post"], *(d["cross_post"] for d in s["channels"].values() if "cross_post" in d)}
    if rules != {"ask"}:
        own = [f"{d.get('label') or cid} は{CHOICES['cross_post'][d['cross_post']]}" for cid, d in s["channels"].items()
               if "cross_post" in d]
        parts.append(f"同じ動画を別のチャンネルに{CHOICES['cross_post'][s['cross_post']]}" + (f"（{'、'.join(own)}）" if own else ""))
    if s["mp4_after_upload"] == "delete":
        parts.append("上げ終わった mp4 は消す")
    return "・".join(parts)


def _slots(s: dict) -> str:
    return f"{'・'.join(s['schedule_times'])}、{CHOICES['schedule_rule'][s['schedule_rule']]}"


# --- 時刻 ---

def _nth_sunday(year: int, month: int, n: int) -> dt.date:
    d = dt.date(year, month, 1)
    return d + dt.timedelta(days=(6 - d.weekday()) % 7 + 7 * (n - 1))


def _pacific_offset(t: dt.datetime) -> dt.timedelta:
    """米国太平洋時間のずれ（夏時間は 3 月の第 2 日曜 2 時〜11 月の第 1 日曜 2 時）。Windows の Python は tzdata が無いので自前で持つ。"""
    u = t.astimezone(UTC)
    start = dt.datetime.combine(_nth_sunday(u.year, 3, 2), dt.time(10), UTC)
    end = dt.datetime.combine(_nth_sunday(u.year, 11, 1), dt.time(9), UTC)
    return dt.timedelta(hours=-7 if start <= u < end else -8)


def quota_day(t: dt.datetime) -> str:
    """API の上限が戻る区切り（米国太平洋時間の日付）。"""
    return (t.astimezone(UTC) + _pacific_offset(t)).date().isoformat()


def quota_reset(now: dt.datetime) -> dt.datetime:
    day = dt.date.fromisoformat(quota_day(now)) + dt.timedelta(days=1)
    for hours in (8, 7):
        cand = dt.datetime.combine(day, dt.time(0), UTC) + dt.timedelta(hours=hours)
        if quota_day(cand) == day.isoformat() and quota_day(cand - dt.timedelta(minutes=1)) != day.isoformat():
            return cand
    return dt.datetime.combine(day, dt.time(0), UTC) + dt.timedelta(hours=8)


def _local(day: dt.date, hm: str, tz: dt.tzinfo | None) -> dt.datetime:
    h, m = map(int, hm.split(":"))
    naive = dt.datetime.combine(day, dt.time(h, m))
    return naive.replace(tzinfo=tz) if tz else naive.astimezone()  # tz が無ければ PC の時間帯（夏時間も PC に任せる）


def slot_key(t: dt.datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M")


def iso_utc(t: dt.datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def next_slot(now: dt.datetime, s: dict, taken: set[str], tz: dt.tzinfo | None = None) -> tuple[dt.datetime, list[str]]:
    """(予約の時刻, 飛ばした埋まっている枠)。枠は毎日の schedule_times。lead_minutes より先の枠だけを使う。"""
    earliest = now + dt.timedelta(minutes=s["lead_minutes"])
    skipped: list[str] = []
    day = (now.astimezone(tz) if tz else now.astimezone()).date()
    for i in range(400):
        for hm in s["schedule_times"]:
            t = _local(day + dt.timedelta(days=i), hm, tz)
            if t < earliest:
                continue
            if s["schedule_rule"] == "next_free" and slot_key(t) in taken:
                skipped.append(fmt_local(t, tz))
                continue
            return t, skipped
    raise Stop("400 日先まで予約の枠がすべて埋まっています。schedule_times を増やしてください")


def parse_local(raw: str, tz: dt.tzinfo | None = None) -> dt.datetime:
    """--at の書き方（"YYYY-MM-DD HH:MM"。時間帯が無ければこの PC の時刻）。"""
    txt = raw.strip().replace("/", "-").replace("T", " ")
    try:
        t = dt.datetime.fromisoformat(txt.replace("Z", "+00:00"))
    except ValueError:
        raise Stop(f"--at の時刻が読めません: {raw!r}（例: \"2026-11-20 18:00\"）")
    return t if t.tzinfo else t.replace(tzinfo=tz) if tz else t.astimezone()


def parse_at(raw: str, now: dt.datetime, s: dict, tz: dt.tzinfo | None = None) -> dt.datetime:
    t = parse_local(raw, tz)
    if t < now + dt.timedelta(minutes=s["lead_minutes"]):
        raise Stop(f"予約の時刻 {fmt_local(t, tz)} は過去か、今から {s['lead_minutes']} 分より近すぎます"
                   "（アップロードと YouTube の処理の時間が要るため）。先の時刻を指定してください")
    return t


def fmt_local(t: dt.datetime, tz: dt.tzinfo | None = None) -> str:
    x = t.astimezone(tz) if tz else t.astimezone()
    return x.strftime("%Y-%m-%d %H:%M (%z)")


# --- 記録 ---

def read_log() -> list[dict]:
    p = log_path()
    if not p.is_file():
        return []
    out = []
    for i, line in enumerate(p.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except ValueError as e:
            raise RyousanError(f"投稿の記録の {i} 行目が壊れています: {p}（{e}）") from e
        if isinstance(d, dict):
            out.append(d)
    return out


def _log_guard(p: Path):
    """投稿の記録の足し書きと書き直しを 1 つずつにする（並行する投稿の行を、書き直しで消さないように）。"""
    return filelock.guard(p, p.name + ".lock")


def append_log(rec: dict) -> None:
    p = log_path()
    p.parent.mkdir(parents=True, exist_ok=True)

    def write() -> None:
        with p.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    try:
        with _log_guard(p):
            write()
    except RyousanError:  # 順番が来なくても、投稿した記録は必ず残す
        write()


def used_today(log: list[dict], now: dt.datetime) -> int:
    day = quota_day(now)
    return sum(1 for r in log if r.get("quota_day") == day)


def taken_from_log(log: list[dict], now: dt.datetime, channel_id: str | None = None) -> set[str]:
    """先の予約の枠。channel_id を渡すと、ほかのチャンネルの予約は数えない（チャンネルの分からない記録は数える）。"""
    out = set()
    for r in log:
        if channel_id and r.get("channel_id") and r["channel_id"] != channel_id:
            continue
        if r.get("publish_at") and not r.get("locked"):
            t = parse_iso(r["publish_at"])
            if t > now:
                out.add(slot_key(t))
    return out


def last_lock(log: list[dict]) -> dict | None:
    locked = [r for r in log if r.get("locked")]
    return locked[-1] if locked else None


def work_format(name: str) -> str | None:
    """作業の記録（_out/<名前>/<名前>.build.json）のフォーマット名。フォーマットに登録していない親と、エンジンの外で作った動画には無い。"""
    p = config.out_dir() / name / f"{name}.{export_log.MAKERS[0]}.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    f = d.get("format") if isinstance(d, dict) else None
    return f if isinstance(f, str) and f.strip() else None


def record_name(r: dict) -> str | None:
    return r.get("name") or (Path(r["file"]).stem if r.get("file") else None)


def record_format(r: dict) -> str | None:
    """記録のフォーマット。0.18.0 までの記録には無いので、作業の記録から引く（YMM4 版 P157）。"""
    if r.get("format"):
        return r["format"]
    name = record_name(r)
    return work_format(name) if name else None


def goes_public_at(r: dict) -> dt.datetime | None:
    """記録の動画が公開される（された）時刻。非公開のまま・非公開に固定されたものは None。"""
    if r.get("locked"):
        return None
    if r.get("publish_at"):
        return parse_iso(r["publish_at"])
    if r.get("privacy") == "public" and r.get("at"):
        return parse_iso(r["at"])
    return None


def local_day(t: dt.datetime, tz: dt.tzinfo | None = None) -> dt.date:
    return (t.astimezone(tz) if tz else t.astimezone()).date()


def same_day(log: list[dict], channel_id: str, when: dt.datetime, digest: str, tz: dt.tzinfo | None = None,
             remote: list[str] = ()) -> tuple[list[tuple[dict, dt.datetime, str | None]], list[str]]:
    """同じチャンネル・同じ日（予約の時刻の時間帯）に公開される記録 (記録, 公開の時刻, フォーマット) と、
    YouTube の予約にあって手元の記録に無い時刻。同じ動画の前の投稿（--again の元）は除く（YMM4 版 P156）。"""
    day = local_day(when, tz)
    out, slots = [], set()
    for r in log:
        if r.get("channel_id") != channel_id:
            continue
        if r.get("publish_at"):
            slots.add(slot_key(parse_iso(r["publish_at"])))
        t = goes_public_at(r)
        if t is None or local_day(t, tz) != day or r.get("sha256") == digest:
            continue
        out.append((r, t, record_format(r)))
    stray = sorted(x for x in remote if local_day(parse_iso(x), tz) == day and slot_key(parse_iso(x)) not in slots)
    return out, stray


def same_format_check(log: list[dict], channel_id: str | None, fmt: str | None, when: dt.datetime | None,
                      digest: str, tz: dt.tzinfo | None = None, remote: list[str] = ()) -> tuple[list[str], list[str]]:
    """(警告, 注意)。同じチャンネル・同じ日に同じフォーマットの動画が予約・公開されていれば警告する。止めない（YMM4 版 P156）。
    フォーマットの分からない動画とは比べず、その本数を注意に出す（YMM4 版 P158）。"""
    if when is None:
        return [], []
    if fmt is None:
        return [], ["この動画のフォーマットが分からない（作業の記録に無い。フォーマットに登録していない親で作った動画など）ので、"
                    "同じ日の同じフォーマットを確かめていません"]
    if channel_id is None:
        return [], ["投稿先のチャンネル ID が分からない（@ハンドルで、手元の認証にも無い）ので、同じ日の同じフォーマットを確かめていません"]
    hits, stray = same_day(log, channel_id, when, digest, tz, remote)
    day = local_day(when, tz).isoformat()
    warns, notes = [], []

    def line(r: dict, t: dt.datetime, f: str | None) -> str:
        return f"{r.get('video_id') or '?'}・{fmt_local(t, tz)}・{f or 'フォーマット不明'}（{record_name(r) or '?'}）"

    same = [x for x in hits if x[2] == fmt]
    if same:
        warns.append(f"同じチャンネル・同じ日（{day}）に、同じフォーマット {fmt} の動画が予約・公開されています（投稿は止めません）: "
                     + "、".join(line(*x) for x in same))
    unknown = [x for x in hits if x[2] is None]
    if unknown:
        notes.append(f"同じ日（{day}）の動画 {len(unknown)} 本はフォーマットが分からないので、比べていません: "
                     + "、".join(line(*x) for x in unknown))
    if stray:
        notes.append(f"YouTube の予約に、手元の記録に無い動画が同じ日（{day}）に {len(stray)} 本あります（フォーマットが分からないので比べていません）: "
                     + "、".join(fmt_local(parse_iso(x), tz) for x in stray))
    return warns, notes


# --- 動画の検査 ---

def probe(path: Path) -> dict | None:
    exe = shutil.which("ffprobe")
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height:format=duration", "-of", "json", str(path)],
                           capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
        d = json.loads(r.stdout.decode("utf-8", errors="replace") or "{}")
        st = (d.get("streams") or [{}])[0]
        return {"width": int(st["width"]), "height": int(st["height"]), "duration": float(d["format"]["duration"])}
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, IndexError, TypeError):
        return {"error": "ffprobe で読めない"}


def short_problems(info: dict) -> list[str]:
    if "error" in info:
        return [f"動画が読めません（{info['error']}）。壊れた mp4 の可能性があります"]
    out = []
    if info["width"] > info["height"]:
        out.append(f"横長（{info['width']}x{info['height']}）なので、ショートではなく通常の動画として扱われます（ショートは正方形か縦長）")
    if info["duration"] > SHORT_MAX_SEC:
        out.append(f"{info['duration']:.1f} 秒あり、ショートの上限 {SHORT_MAX_SEC} 秒（3 分）を超えます")
    return out


def explain_problems(info: dict) -> list[str]:
    if "error" in info:
        return short_problems(info)
    if info["width"] <= info["height"]:
        return [f"横長ではない（{info['width']}x{info['height']}）ので、横の解説動画ではありません"]
    return []


def thumbnail_problem(p: Path) -> str | None:
    if p.suffix.lower() not in THUMB_TYPES:
        return f"サムネイルは jpg か png です: {p}"
    if not p.is_file():
        return f"サムネイルの画像がありません: {p}"
    if p.stat().st_size > THUMB_MAX:
        return f"サムネイルが {p.stat().st_size / 1e6:.1f} MB あります（YouTube の上限は 50 MiB）: {p}"
    from PIL import Image
    try:
        with Image.open(p) as im:
            im.verify()
    except Exception:
        return f"サムネイルの画像が読めません: {p}"
    return None


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def find_aup2(mp4: Path) -> Path | None:
    """mp4 と同じ名前の .aup2。mp4 を別のドライブに書き出したときは、書き出しの記録から引く（決定 P54）。"""
    here = mp4.with_suffix(".aup2")
    if here.is_file():
        return here
    entries = export_log.read()
    if not entries:
        return None
    digest = sha256(mp4)
    e = next((e for e in reversed(entries) if e["sha256"] == digest), None)
    return Path(e["aup2"]) if e and Path(e["aup2"]).is_file() else None


def has_scenes(aup2: Path | None) -> bool:
    from .explain import scenes_path
    return aup2 is not None and scenes_path(aup2).is_file()


# --- タイトル・説明・タグ ---

def _angle(text: str) -> tuple[str, bool]:
    """YouTube はタイトルと説明の < > を受け付けないので全角にする。"""
    fixed = text.replace("<", "＜").replace(">", "＞")
    return fixed, fixed != text


def video_record(mp4: Path) -> dict:
    """再生数の分析が投稿の記録から引く、動画の名前・カテゴリ・当てた試行（YMM4 版 P91・P95）と、
    同じ日の同じフォーマットの警告が引くフォーマット（YMM4 版 P157）。"""
    name = mp4.stem
    try:
        from . import analytics, tuning
    except ImportError:
        # 再生数の分析（段 C6b）を写すまでは、カテゴリと試行を記録しない
        return {"name": name, "kind": None, "trials": {"active": [], "applied": []}, "format": work_format(name)}
    t = tuning.trials_of(name)
    kind = t["kind"] or analytics.work_kind(name)[0]
    return {"name": name, "kind": kind, "trials": {"active": t["active"], "applied": t["applied"]},
            "format": work_format(name)}


def made_at(aup2: Path | None) -> float | None:
    """エンジンが最後にこの動画を組んだ時刻。.aup2 は AviUtl2 で手直しして保存すると新しくなるので、作業の記録（_out/<名前>/）を先に見る。"""
    if aup2 is None:
        return None
    work = config.out_dir() / aup2.stem
    times = [f.stat().st_mtime for f in work.glob("*.json")] if work.is_dir() else []
    if times:
        return max(times)
    return aup2.stat().st_mtime if aup2.is_file() else None


def recommended_title(aup2: Path | None) -> tuple[str, str]:
    """title スキルが最後に記録した 5 案の推奨。(タイトル, 出どころの説明)。"""
    p = config.workspace_dir() / "titles" / "案.json"
    if not p.is_file():
        raise Stop(f"タイトル案がありません（{p}）。先にタイトル案を出すか、--title で渡してください")
    d = titles.load_proposal(p)
    rec = d.get("recommended")
    if not rec:
        raise Stop(f"タイトル案に推奨（recommended）がありません: {p}。--title で渡してください")
    title = d["candidates"][rec - 1]["title"]
    recorded = any(r.get("title") == title for f in p.parent.glob(f"*/{titles.PAST_NAME}") for r in titles.read_past(f))
    if not recorded:
        raise Stop(f"タイトル案の推奨「{title}」が検査を通って記録されていません（{p}）。タイトル案の手順を最後まで流すか、--title で渡してください")
    made = made_at(aup2)
    if made is not None and p.stat().st_mtime < made:
        raise Stop(f"タイトル案（{p}）がこの動画を作るより前のものです（別の動画の案の可能性）。"
                   "この動画のタイトル案を出し直すか、--title で渡してください")
    return title, f"タイトル案の推奨（{p.name}、題材「{d.get('topic') or ''}」）"


def required_credits(aup2: Path | None) -> list[str]:
    if aup2 is None or not aup2.is_file():
        return []
    try:
        return credits.credits(aup2)["required"]
    except RyousanError:
        return []


def build_description(head: str, aup2: Path | None) -> tuple[str, list[str]]:
    notes: list[str] = []
    parts = [head.strip()] if head.strip() else []
    if aup2 is None or not aup2.is_file():
        notes.append("動画の .aup2 が見つからないので、説明欄にクレジットを入れていません（--aup2 で渡せます）")
    else:
        try:
            r = credits.credits(aup2)
        except RyousanError as e:
            notes.append(f"クレジットを読めませんでした（{e}）。説明欄にクレジットを入れていません")
        else:
            # 目録の source はパックの内部の記録（録画の置き場所・docs の名前など）なので、説明欄には credit と、
            # その素材の source の URL（フリー BGM の規約が求める配布ページ）だけを出す（YMM4 版 P193）
            if r["credits"]:
                parts.append("クレジット:\n" + "\n".join(
                    "\n".join([c, *r["credit_links"].get(c, [])]) for c in r["credits"]))
            unconfirmed = sum(1 for _, src, _red in r["sources"] if src.strip() and credits.unconfirmed(src))
            if unconfirmed:
                notes.append(f"出典未確認の素材が {unconfirmed} 件あります（クレジットの要否を確かめられていません。pack スキルで出典を確かめてください）")
            if r["not_in_manifest"]:
                notes.append(f"素材の目録に無い素材が {len(r['not_in_manifest'])} 件あります（クレジットの要否を確かめられていません）")
    text, changed = _angle("\n\n".join(parts))
    if changed:
        notes.append("説明の < > を全角にしました（YouTube が受け付けないため）")
    if len(text) > DESC_MAX:
        raise Stop(f"説明が {len(text)} 字あり、YouTube の上限 {DESC_MAX} 字を超えます")
    return text, notes


def explain_description(head: str, aup2: Path | None, seconds: float | None) -> tuple[str, list[str]]:
    """概要欄の文（目次・クレジット・出典）。目次の時刻は .aup2 の場面から出すので、mp4 と長さが違えば止める。"""
    from . import explain_check
    if not has_scenes(aup2):
        raise Stop("この解説動画には場面の時刻（<名前>.scenes.json）が無く、概要欄の文を作れません。"
                   "文のファイルを --description-file で渡すか、python -m src.explain で組み直してください")
    times = explain_check.timing(aup2)
    total = (times["scenes"][-1]["end"] + 1) / times["fps"]
    if seconds is not None and abs(total - seconds) > 1:
        raise Stop(f"mp4（{seconds:.1f} 秒）と .aup2（{total:.1f} 秒）の長さが違うので、目次の時刻がずれます。"
                   "書き出したあとに組み直したなら、もう一度書き出してください")
    text, notes = explain_check.describe(aup2)
    written = aup2.with_name(aup2.stem + "_概要欄.txt")
    if written.is_file() and written.read_text(encoding="utf-8-sig").strip() != text.strip():
        notes.append(f"{written.name} の文は、いま作った説明と違います。手で直した文を使うなら --description-file で渡してください")
    text, _ = _angle("\n\n".join(x for x in (head.strip(), text.strip()) if x))
    if len(text) > DESC_MAX:
        raise Stop(f"説明が {len(text)} 字あり、YouTube の上限 {DESC_MAX} 字を超えます。出典などを短くした文を --description-file で渡してください")
    return text, notes


def build_tags(title: str, base: list[str]) -> tuple[list[str], list[str]]:
    tags: list[str] = []
    for t in [*base, *HASHTAG.findall(title)]:
        t = t.strip().replace("<", "").replace(">", "")
        if t and t.lower() not in {x.lower() for x in tags}:
            tags.append(t)
    notes, out, total = [], [], 0
    for t in tags:
        n = len(t) + (2 if " " in t else 0) + (1 if out else 0)  # 空白を含むタグは引用符の分も数えられる
        if total + n > TAGS_MAX:
            notes.append(f"タグが合わせて {TAGS_MAX} 字を超えるので、{len(tags) - len(out)} 個を外しました")
            break
        out.append(t)
        total += n
    return out, notes


def check_title(title: str) -> tuple[str, list[str]]:
    t, changed = _angle(title.strip())
    if not t:
        raise Stop("タイトルが空です")
    if len(t) > TITLE_MAX:
        raise Stop(f"タイトルが {len(t)} 字あり、YouTube の上限 {TITLE_MAX} 字を超えます")
    return t, ["タイトルの < > を全角にしました（YouTube が受け付けないため）"] if changed else []


def request_body(title: str, desc: str, tags: list[str], s: dict, publish_at: dt.datetime | None) -> dict:
    status = {"privacyStatus": "public" if s["privacy"] == "public" else "private",
              "selfDeclaredMadeForKids": s["made_for_kids"]}
    if publish_at is not None:
        status["publishAt"] = iso_utc(publish_at)
    return {"snippet": {"title": title, "description": desc, "tags": tags, "categoryId": s["category_id"]},
            "status": status}


def lock_problem(sent: dict, got: dict) -> str | None:
    """未監査の API プロジェクトは、頼んだ公開範囲にかかわらず非公開に固定されることがある。応答で見分ける。"""
    want, have = sent.get("privacyStatus"), got.get("privacyStatus")
    if got.get("uploadStatus") in ("rejected", "failed"):
        why = got.get("rejectionReason") or got.get("failureReason") or "理由なし"
        return f"YouTube がこの動画を受け付けませんでした（{got['uploadStatus']}: {why}）"
    if want == "public" and have and have != "public":
        return f"即時公開を頼みましたが、YouTube は {have} にしました"
    if sent.get("publishAt") and have == "private" and not got.get("publishAt"):
        return "予約公開を頼みましたが、YouTube は予約を外して非公開にしました"
    return None


# --- 投稿先のチャンネル ---

def packs_used(aup2: Path, ps: list[config.Pack]) -> list[config.Pack]:
    return credits.packs_used(aup2, ps)


def target_channel(aup2: Path | None, pack_name: str | None = None, channel: str | None = None,
                   setting: str = "") -> tuple[str, str]:
    """(投稿先の UC… か @ハンドル, どこから決まったか)。決まらなければ止める（作業フォルダに覚えたチャンネルには倒さない）。
    setting は投稿の設定の channel。パックの channel はタイトル案の参考にも使うので、投稿先だけを PC ごとに替えられるようにする。"""
    if channel:
        return titles.parse_channel(channel), "--channel で指定"
    if pack_name:
        pk = config.pack_named(pack_name)
        c = titles._pack_channel(pk)
        if c is None:
            raise Stop(f"素材パック {pk.name} の pack.json に channel.youtube_channel_id がないので、投稿先のチャンネルが決まりません。"
                       f"pack.json に書くか（{pk.dir / config.PACK_FILE}）、--channel で投稿先を渡してください")
        return c.key, f"素材パック {pk.name} の設定"
    if setting:
        return setting, "投稿の設定の channel"
    allp = config.packs()
    ps = config.channel_packs(allp)
    used = packs_used(aup2, allp) if aup2 is not None and aup2.is_file() else []
    used = list({c.name: c for c in (config.channel_pack(pk, allp) for pk in used)}.values())  # YMM4 版 P257
    with_ch = [(pk, c) for pk, c in ((pk, titles._pack_channel(pk)) for pk in (used or ps)) if c]
    keys = sorted({c.key for _, c in with_ch})
    names = [pk.name for pk, _ in with_ch]
    if len(keys) == 1:
        how = "動画が素材を使うパック" if used else "channel を持つパック"
        return keys[0], f"素材パック {'・'.join(names)} の設定（{how}）"
    if len(keys) > 1:
        what = "動画が素材を使うパック" if used else "channel を持つパック"
        raise Stop(f"{what}が複数あり、投稿先のチャンネルが決まりません（{'、'.join(f'{pk.name}: {c.key}' for pk, c in with_ch)}）。"
                   "--pack <パック名> で選んでください")
    where = "・".join(pk.name for pk in used) if used else "・".join(pk.name for pk in ps)
    raise Stop(f"素材パック {where} の pack.json に channel.youtube_channel_id がないので、投稿先のチャンネルが決まりません"
               "（確認なしで別のチャンネルに上げないよう、推測はしません）。"
               "パックの pack.json の channel.youtube_channel_id に投稿先を書くか、--channel で投稿先を渡してください")


def explain_target(pack_name: str | None, channel: str | None, setting: str) -> tuple[str, str]:
    """横の解説動画の投稿先。素材パックのチャンネルはショートのものなので、黙って倒さない（決定 P55）。"""
    if channel or pack_name:
        return target_channel(None, pack_name, channel)
    if setting:
        return setting, "投稿の設定の explain.channel"
    raise Stop("横の解説動画の投稿先のチャンネルが決まっていません（素材パックのチャンネルには、推測で上げません）。"
               "--channel で渡すか、`python -m src.upload settings explain.channel=<ID か URL>` で決めてください")


def _missing_auth(key: str, chs: list[dict], legacy: str | None) -> str:
    have = "、".join(youtube.label(c) for c in chs) or "なし"
    msg = (f"投稿先のチャンネル {key} の認証がありません（認証済み: {have}）。投稿していません。"
           f"「setup して」の投稿の設定で、{key} のチャンネルのアカウントを選んで認証してください"
           "（ほかのチャンネルの認証はそのまま残ります）")
    return msg + (f"。{legacy}" if legacy else "")


def pick_auth(key: str, http=None, now=None) -> dict:
    """本番で使う投稿先の認証。前の版の認証は問い合わせてでも移す。無ければ止める。"""
    legacy = youtube.migrate_legacy(http, online=True, now=now)
    chs = youtube.tokens()
    found = youtube.find_token(key, chs)
    if found is None and key.startswith("@"):
        for c in chs:  # ハンドルを記録していない認証（前の版から移したもの）は、問い合わせて書き足してから引き直す
            if not c.get("channel_handle"):
                youtube.Api(http, now=now, channel_id=c["channel_id"]).my_channel()
        chs = youtube.tokens()
        found = youtube.find_token(key, chs)
    if found is None:
        raise youtube.ChannelMismatch(_missing_auth(key, chs, legacy))
    return found


# --- 投稿 ---

def long_check(state: str | None, ch: dict) -> list[str]:
    """15 分を超える動画を上げられるか。上げられないチャンネルでは、全部送ってから断られるので先に止める。"""
    who = f"チャンネル{youtube.label(ch)}"
    if state == "eligible":
        raise Stop(f"{who}は、まだ 15 分を超える動画を上げられません。https://www.youtube.com/verify で電話番号を確認してから流し直してください")
    if state == "disallowed":
        raise Stop(f"{who}は、YouTube に 15 分を超える動画を止められています（電話番号の確認では外れません）。YouTube Studio で理由を確かめてください")
    return [] if state == "allowed" else [f"{who}が 15 分を超える動画を上げられるかを、YouTube が答えませんでした"]


def _p(say, label: str, text: str) -> None:
    say(f"  {label}: {text}")


def rebuilt_from(log: list[dict], mp4: Path, digest: str, aup2: Path | None) -> set[str]:
    """投稿のあとに消した mp4 のうち、同じ中身の .aup2 から書き出したものの sha256。書き出し直した mp4 は sha256 が
    変わるので、これが無いと同じ動画の 2 回目の投稿を止められない（YMM4 版 P381）。"""
    gone = {r["sha256"] for r in log if r.get("mp4_deleted") and r.get("sha256")}
    if not gone:
        return set()
    entries = export_log.read()
    me = export_log.find(entries, mp4, digest)
    key = me.get("aup2_sha256") if me else sha256(aup2) if aup2 is not None and aup2.is_file() else None
    return {e["sha256"] for e in entries if key and e.get("aup2_sha256") == key and e["sha256"] in gone}


def dup_check(log: list[dict], digest: str, cid: str | None, rule: str, again: bool, rebuilt: set[str] = frozenset()) -> list[str]:
    """同じ mp4（sha256。rebuilt は、消したあとに同じ .aup2 から書き出し直した元の mp4）の前の投稿で止める。
    同じチャンネル（チャンネルの分からない記録・投稿先の分からないときも）は --again が要る。
    別のチャンネルは cross_post に従う（YMM4 版 P366）。返すのは注意。"""
    dup = [r for r in log if r.get("video_id") and (r.get("sha256") == digest or r.get("sha256") in rebuilt)]
    same = [r for r in dup if cid is None or not r.get("channel_id") or r["channel_id"] == cid]
    other = [r for r in dup if r not in same]
    if other and rule == "forbid":
        r = other[-1]
        raise Stop(f"この動画は別のチャンネル {r['channel_id']} に {r.get('at', '?')} に投稿済みです（{r.get('url')}）。"
                   "投稿の設定の cross_post が forbid（同じ動画を別のチャンネルに上げない）なので、--again があっても投稿しません。"
                   "上げるときは「setup して」の投稿の設定で変えてください")
    if (same or (other and rule == "ask")) and not again:
        r = dup[-1] if rule == "ask" else same[-1]
        raise Stop(f"この動画は {r.get('at', '?')} に投稿済みです（{r.get('url')}）。"
                   "もう一度上げるときは --again を付けてください")
    if other and rule == "allow":
        r = other[-1]
        return [f"この動画は別のチャンネル {r['channel_id']} に {r.get('at', '?')} に投稿済みです（{r.get('url')}）。"
                "投稿の設定の cross_post が allow なので、このチャンネルにも上げます"]
    return []


def post(mp4: Path, *, dry_run: bool, title: str | None = None, desc_file: Path | None = None,
         tags_arg: str | None = None, at: str | None = None, yes: bool = False, again: bool = False,
         aup2: Path | None = None, pack_name: str | None = None, channel: str | None = None, http=None,
         now: dt.datetime | None = None, tz: dt.tzinfo | None = None, say=print, explain: bool = False,
         thumbnail: Path | None = None) -> int:
    s, have_file = load_settings()
    if mp4.is_file():
        aup2 = aup2 or find_aup2(mp4)
    explain = explain or has_scenes(aup2 or mp4.with_suffix(".aup2"))
    if explain:
        s = for_explain(s)
    if s["destination"] == "none":
        say("投稿の設定が「投稿しない」なので、投稿しません（変えるときは「setup して」の投稿の設定で）")
        return 0
    now = now or dt.datetime.now(UTC)
    if not mp4.is_file():
        from . import mp4_cleanup
        gone = mp4_cleanup.deleted_note(mp4)
        raise Stop(f"動画のファイルがありません: {mp4}" + (f"。{gone}" if gone else "（export で mp4 に書き出してから流してください）"))
    if mp4.suffix.lower() != ".mp4":
        raise Stop(f"mp4 のファイルを渡してください: {mp4}")
    if thumbnail and (bad := "サムネイルを渡せるのは横の解説動画だけです" if not explain else thumbnail_problem(thumbnail)):
        raise Stop(bad)
    target, target_src = explain_target(pack_name, channel, s["channel"]) if explain else target_channel(aup2, pack_name, channel, s["channel"])
    notes: list[str] = []
    log = read_log()

    digest = sha256(mp4)
    rebuilt = rebuilt_from(log, mp4, digest, aup2)
    cid0 = channel_id_of(target)
    early = cid0 is not None or dry_run  # 本番でハンドルを引けないときは、YouTube に問い合わせたチャンネルで確かめる
    if early:
        notes += dup_check(log, digest, cid0, for_channel(s, cid0)["cross_post"], again, rebuilt)

    n_today = used_today(log, now)
    if n_today >= s["daily_upload_limit"]:
        raise Stop(f"今日（米国太平洋時間 {quota_day(now)}）はもう {n_today} 本投稿しました（上限 {s['daily_upload_limit']} 本）。"
                   f"上限は {fmt_local(quota_reset(now), tz)} に戻ります", 5)

    info = probe(mp4)
    seconds = (info or {}).get("duration")
    if info is None:
        notes.append("ffprobe が無いので、" + ("横長か・15 分を超えるか" if explain else "縦長か・3 分以内か（ショートの条件）") + "を確かめていません")
        short_text = "確かめていない（ffprobe が無い）"
    elif explain:
        if bad := explain_problems(info):
            raise Stop("投稿しません: " + " / ".join(bad))
        short_text = f"{info['width']}x{info['height']}・{int(seconds // 60)} 分 {seconds % 60:.0f} 秒（横の解説動画）"
    else:
        bad = short_problems(info)
        if bad:
            raise Stop("ショートの条件に合わないので投稿しません: " + " / ".join(bad))
        short_text = f"{info['width']}x{info['height']}・{info['duration']:.1f} 秒（ショートの条件を満たす）"

    if title:
        title_src = "--title で指定"
    elif s["metadata"] == "manual" and not dry_run:
        raise Stop("投稿の設定が「手入力」なので、タイトル・説明・タグを利用者に尋ねて --title・--description-file・--tags で渡してください", 4)
    elif explain:
        raise Stop("横の解説動画のタイトルがありません。タイトルを決めて --title で渡してください", 4)
    else:
        title, title_src = recommended_title(aup2)
    title, n = check_title(title)
    notes += n
    if desc_file:
        try:
            raw = desc_file.read_text(encoding="utf-8-sig")
        except OSError as e:
            raise Stop(f"説明のファイルが読めません: {desc_file}（{e}）")
        desc, changed = _angle(raw.strip())
        if changed:
            notes.append("説明の < > を全角にしました（YouTube が受け付けないため）")
        if len(desc) > DESC_MAX:
            raise Stop(f"説明が {len(desc)} 字あり、YouTube の上限 {DESC_MAX} 字を超えます")
        missing = [c for c in required_credits(aup2) if c not in desc]
        if missing:
            raise Stop("説明のファイルに、配布元の規約が表記を求めるクレジットがありません: " + "、".join(missing)
                       + "。説明に書き足すか、--description-file を外して自動の説明（設定の頭とクレジット）にしてください")
        if explain and (aup2 is None or not aup2.is_file()):
            notes.append("動画の .aup2 が見つからないので、表記の要るクレジットが説明にあるかを確かめていません（--aup2 で渡せます）")
    else:
        desc, n = explain_description(s["description_head"], aup2, seconds) if explain else build_description(s["description_head"], aup2)
        notes += n
    base_tags = [t for t in re.split(r"[,、，]", tags_arg) if t.strip()] if tags_arg is not None else s["tags"]
    tags, n = build_tags(title, [t.strip().lstrip("#＃") for t in base_tags])
    notes += n

    clock = now.timestamp
    remote: list[str] = []
    too_long = explain and seconds is not None and seconds > LONG_SEC
    if dry_run:
        if too_long:
            notes.append("15 分を超えるので、本番は投稿の前に、チャンネルが長い動画を上げられるか（電話番号の確認が済んでいるか）を YouTube に問い合わせます")
        cid = cid0
        try:
            st = youtube.auth_state()
        except config.ConfigError:
            st = None
        if st is None:
            match = "確かめられない（CLAUDE_PLUGIN_DATA が渡されていない）"
        elif st.get("error"):
            match = f"確かめられない（{st['error']}）"
        else:
            hit = youtube.find_token(target, st["channels"])
            cid = cid or (hit or {}).get("channel_id")
            have = "、".join(youtube.label(c) for c in st["channels"]) or "なし"
            match = (f"認証あり{youtube.label(hit)}。本番は投稿の前に YouTube に問い合わせ、この認証のチャンネルが {target} かを確かめる"
                     if hit else f"{target} の認証が無いので、本番は投稿せずに止まる（終了コード 2。認証済み: {have}）。"
                     f"{target} のアカウントで認証してください" + (f"。{st['legacy']}" if st.get("legacy") else ""))
    else:
        found = pick_auth(target, http, now=clock)
        api = youtube.Api(http, now=clock, channel_id=found["channel_id"])
        ch = api.verify(target)
        cid = ch["channel_id"]
        match = f"一致（YouTube に問い合わせた認証のチャンネル{youtube.label(ch)}）"
        if not early:
            notes += dup_check(log, digest, cid, for_channel(s, cid)["cross_post"], again, rebuilt)
        if too_long:
            notes += long_check(api.long_uploads(), ch)
        try:
            remote = api.scheduled()
        except youtube.AuthNeeded:
            raise
        except RyousanError as e:
            notes.append(f"YouTube の予約中の動画を読めなかったので、予約の枠は手元の記録だけで決めました（{e}）")
    es = for_channel(s, cid)
    taken = taken_from_log(log, now, cid) | {slot_key(parse_iso(x)) for x in remote if parse_iso(x) > now}

    publish_at, skipped = None, []
    if s["privacy"] == "scheduled":
        publish_at = parse_at(at, now, es, tz) if at else None
        if publish_at is None:
            publish_at, skipped = next_slot(now, es, taken, tz)
        elif slot_key(publish_at) in taken:
            notes.append(f"{fmt_local(publish_at, tz)} には別の動画が予約されています（指定どおりに重ねます）")
    elif at:
        notes.append(f"公開範囲が「{CHOICES['privacy'][s['privacy']]}」なので --at は使いません")
    fmt = None if explain else work_format(mp4.stem)
    warns, n = ([], []) if explain else same_format_check(log, cid, fmt, publish_at or (now if s["privacy"] == "public" else None), digest, tz, remote)
    notes += n

    body = request_body(title, desc, tags, s, publish_at)
    say("投稿の内容（dry-run: YouTube には何も送っていません）:" if dry_run else "投稿の内容:")
    _p(say, "投稿先のチャンネル", f"{target}（{target_src}）")
    _p(say, "チャンネルの照合", match)
    _p(say, "ファイル", f"{mp4}（{mp4.stat().st_size / 1e6:.1f} MB、{short_text}）")
    if explain:
        _p(say, "サムネイル", str(thumbnail) if thumbnail else "なし（YouTube が動画のコマから選ぶ）")
    else:
        _p(say, "フォーマット", fmt or "不明（作業の記録に無い）")
    _p(say, "タイトル", f"{title}（{title_src}）")
    say("  説明:")
    for line in (desc or "（なし）").splitlines() or [""]:
        say(f"    | {line}")
    _p(say, "タグ", "、".join(tags) or "（なし）")
    _p(say, "privacyStatus", body["status"]["privacyStatus"])
    if publish_at is not None:
        own = "schedule_times" in s["channels"].get(cid or "", {})
        rule = "--at で指定" if at else (f"毎日 {'・'.join(es['schedule_times'])} の{CHOICES['schedule_rule'][es['schedule_rule']]}"
                                          + ("。このチャンネルの枠" if own else ""))
        _p(say, "publishAt", f"{iso_utc(publish_at)}（{fmt_local(publish_at, tz)}。{rule}）")
        if skipped:
            _p(say, "埋まっていて飛ばした枠", "、".join(skipped))
        if dry_run:
            _p(say, "予約の埋まり", "手元の投稿の記録だけで見た（本番は YouTube の予約中の動画も見る）")
    else:
        _p(say, "publishAt", "なし")
    _p(say, "そのほか", f"カテゴリ {s['category_id']}・子ども向け {'はい' if s['made_for_kids'] else 'いいえ'}・"
                     f"登録者に通知 {'する' if s['notify_subscribers'] else 'しない'}")
    _p(say, "投稿の設定", (_describe({**s, "channel": "", "mp4_after_upload": "keep"}).replace("YouTube ショート", "YouTube の通常の動画", 1) if explain else _describe(s)) + ("" if have_file else "（既定。setup で変えられる）"))
    _p(say, "今日の投稿", f"{n_today} / {s['daily_upload_limit']} 本（米国太平洋時間 {quota_day(now)}）")
    for x in warns:
        say(f"  警告: {x}")
    for x in notes:
        say(f"  注意: {x}")
    say("送るリクエストの本文（videos.insert、part=snippet,status）:")
    say(json.dumps(body, ensure_ascii=False, indent=2))
    if dry_run:
        if s["metadata"] == "manual" and not title_src.startswith("--title"):
            say("（本番は「手入力」なので、タイトル・説明・タグを尋ねてから投稿します）")
        elif s["metadata"] == "confirm":
            say("（本番は「投稿前に確認」なので、この中身を見てもらってから投稿します）")
        return 0
    if s["metadata"] == "confirm" and not yes:
        say("投稿前の確認待ちです。この中身でよければ --yes を付けて流し直してください")
        return 4

    got = api.insert(mp4, body, s["notify_subscribers"], say=say)
    vid = got.get("id")
    gstatus = got.get("status") or {}
    problem = lock_problem(body["status"], gstatus)
    rec = {"at": now.astimezone().isoformat(timespec="seconds"), "quota_day": quota_day(now), "video_id": vid,
           "url": (f"https://www.youtube.com/watch?v={vid}" if explain else f"https://youtube.com/shorts/{vid}") if vid else None, "title": title, "file": str(mp4),
           "channel_id": ch["channel_id"],
           "sha256": digest, "privacy": s["privacy"], "publish_at": body["status"].get("publishAt"),
           "result_privacy": gstatus.get("privacyStatus"), "result_publish_at": gstatus.get("publishAt"),
           "locked": bool(problem),
           **({"name": (aup2 or mp4).stem, "kind": "explain", "trials": {"active": [], "applied": []}, "format": None} if explain
              else video_record(mp4))}
    append_log(rec)
    say(f"投稿しました: {rec['url']}（YouTube Studio: https://studio.youtube.com/video/{vid}/edit）")
    say(f"  YouTube の応答: privacyStatus={gstatus.get('privacyStatus')}・publishAt={gstatus.get('publishAt') or 'なし'}")
    thumb_failed = False
    if thumbnail and vid:
        try:
            api.set_thumbnail(vid, thumbnail, THUMB_TYPES[thumbnail.suffix.lower()])
            say(f"  サムネイルを付けました: {thumbnail}")
        except RyousanError as e:
            thumb_failed = True
            say(f"気になる点: 動画は投稿しましたが、サムネイルを付けられませんでした（{e}）。上の YouTube Studio のページで付けてください"
                "（サムネイルを付けるには、チャンネルの電話番号の確認 https://www.youtube.com/verify が要ります）")
    if problem:
        say(f"気になる点: {problem}")
        say("  未監査の API プロジェクトからのアップロードは、非公開に固定されることがあります。YouTube Studio で公開範囲を確かめ、"
            f"直らなければ Google に監査を申請してください（{AUDIT_FORM}）。それまでは公開範囲を Studio で手で変えます")
        if s["mp4_after_upload"] == "delete":
            say("mp4: 残しました: 投稿に気になる点がある（上げ直しに要ることがある）")
        return 3
    if s["mp4_after_upload"] == "delete":
        from . import mp4_cleanup
        mp4_cleanup.after_post(mp4, http=http, clock=clock, say=say)
    return 3 if thumb_failed else 0


# --- 予約の時刻の変更（YMM4 版 P261〜P263） ---

VIDEO_ID = re.compile(r"^[0-9A-Za-z_-]{11}$")
VIDEO_URL = re.compile(r"(?:youtu\.be/|/shorts/|/video/|[?&]v=)([0-9A-Za-z_-]{11})(?![0-9A-Za-z_-])")
STATUS_READ_ONLY = ("uploadStatus", "failureReason", "rejectionReason", "madeForKids")


def parse_video_id(raw: str) -> str:
    """動画 ID か、shorts・watch・youtu.be・Studio のアドレス。"""
    txt = raw.strip()
    if VIDEO_ID.match(txt):
        return txt
    m = VIDEO_URL.search(txt)
    if m:
        return m.group(1)
    raise Stop(f"動画 ID が読めません: {raw!r}（11 文字の ID か、https://youtube.com/shorts/<ID> の形で渡してください）")


def reschedule_status(status: dict, new: dt.datetime) -> tuple[dict, list[str]]:
    """videos.update に送る status。読めた項目は publishAt 以外そのまま返す（送らなかった項目は YouTube が既定に戻すため）。"""
    out = {k: v for k, v in status.items() if k not in STATUS_READ_ONLY}
    notes = []
    if "selfDeclaredMadeForKids" not in out and "madeForKids" in status:
        out["selfDeclaredMadeForKids"] = status["madeForKids"]
        notes.append("selfDeclaredMadeForKids が読めなかったので、madeForKids の値を送ります")
    out["publishAt"] = iso_utc(new)
    return out, notes


def rewrite_log(match, fix, done: str) -> int:
    """投稿の記録の match(行) の行を fix(行) で直して書き戻す（行は足さない。ほかの行はそのまま）。直した行の数。
    done は、記録を直せなかったときに伝える、もう済んだこと。"""
    p = log_path()
    if not p.is_file():
        return 0
    with _log_guard(p):
        lines = p.read_text(encoding="utf-8-sig").splitlines()
        n = 0
        for i, line in enumerate(lines):
            if not line.strip():
                continue
            try:
                d = json.loads(line)
            except ValueError as e:
                raise RyousanError(f"投稿の記録の {i + 1} 行目が壊れています: {p}（{e}）。{done}が、記録は直していません") from e
            if isinstance(d, dict) and match(d):
                fix(d)
                lines[i] = json.dumps(d, ensure_ascii=False)
                n += 1
        if n:
            tmp = p.with_name(p.name + ".tmp")
            tmp.write_text("".join(x + "\n" for x in lines), encoding="utf-8", newline="\n")
            _replace(tmp, p)
    return n


def _replace(tmp: Path, p: Path) -> None:
    """Windows は、ほかのプロセスが読んでいる間は置き換えを断るので、少し待ってやり直す。"""
    for i in range(20):
        try:
            tmp.replace(p)
            return
        except PermissionError:
            if i == 19:
                raise
            time.sleep(0.1)


def _owner(vid: str, cands: list[dict], key: str | None, http, clock) -> tuple[youtube.Api, dict]:
    """動画を持つチャンネルの認証と、その動画（snippet・status）。"""
    failed = []
    for c in cands:
        api = youtube.Api(http, now=clock, channel_id=c["channel_id"])
        try:
            item = api.video(vid)
        except youtube.AuthNeeded as e:
            if key:
                raise
            failed.append(f"{youtube.label(c)}: {e}")
            continue
        if item is None:
            continue
        owner = (item.get("snippet") or {}).get("channelId")
        if owner == c["channel_id"]:
            return api, item
        if key:
            raise Stop(f"動画 {vid} はチャンネル {owner} のもので、{key} のものではありません。予約は変えていません")
    where = f"チャンネル {key}" if key else f"認証済みのチャンネル（{'、'.join(youtube.label(c) for c in cands)}）"
    msg = f"動画 {vid} が {where}に見つかりません（ID の誤りか、削除された・ほかのチャンネルの非公開の動画）。予約は変えていません"
    if failed:
        msg += "。認証が使えず探せなかったチャンネル: " + " / ".join(failed)
    raise Stop(msg)


def _scope_problem(tok: dict) -> str:
    return (f"チャンネル{youtube.label(tok)}の認証には予約を変える許可（{youtube.MANAGE_SCOPE.rsplit('/', 1)[-1]}）がありません"
            "（この許可を足す前の認証）。予約は変えていません。「setup して」の投稿の設定で、このチャンネルのアカウントを選んで"
            "認証し直してください（python -m src.upload auth。ほかのチャンネルの認証はそのまま残ります）")


def reschedule(video: str, at: str, *, dry_run: bool, channel: str | None = None, http=None,
               now: dt.datetime | None = None, tz: dt.tzinfo | None = None, say=print) -> int:
    """予約済み（非公開で publishAt のある）動画の publishAt を at に変え、投稿の記録の行を書き換える。"""
    now = now or dt.datetime.now(UTC)
    clock = now.timestamp
    vid = parse_video_id(video)
    new = parse_local(at, tz)
    if new <= now:
        raise Stop(f"新しい予約の時刻 {fmt_local(new, tz)} は過去です。先の時刻を指定してください")
    log = read_log()
    recs = [r for r in log if r.get("video_id") == vid]
    key = titles.parse_channel(channel) if channel else (recs[-1].get("channel_id") if recs else None)
    chs = youtube.tokens()
    if key:
        found = youtube.find_token(key, chs)
        if found is None:
            raise youtube.ChannelMismatch(f"動画 {vid} のチャンネル {key} の認証がありません"
                                          f"（認証済み: {'、'.join(youtube.label(c) for c in chs) or 'なし'}）。予約は変えていません。"
                                          f"「setup して」の投稿の設定で、{key} のアカウントを選んで認証してください")
        if not dry_run and not youtube.has_scope(found, youtube.MANAGE_SCOPE):
            raise youtube.AuthNeeded(_scope_problem(found))
        cands = [found]
    elif chs:
        cands = chs
    else:
        raise youtube.AuthNeeded("認証したチャンネルがありません。「setup して」の投稿の設定で認証してください")

    api, item = _owner(vid, cands, key, http, clock)
    ch = api.verify(item["snippet"]["channelId"])
    tok = youtube.find_token(ch["channel_id"]) or {}
    status = item.get("status") or {}
    privacy, cur_raw = status.get("privacyStatus"), status.get("publishAt")
    what = f"動画 {vid}（{(item.get('snippet') or {}).get('title') or '?'}）"
    if privacy == "public":
        raise Stop(f"{what}は公開済みです。予約を変えられるのは、予約公開を待っている動画だけです")
    if privacy != "private":
        raise Stop(f"{what}の公開範囲は {privacy} で、予約公開ではありません。予約は変えていません")
    if not cur_raw:
        raise Stop(f"{what}は予約の無い非公開の動画です。予約は変えていません（予約を付けるのは YouTube Studio で）")
    try:
        cur = parse_iso(cur_raw)
    except ValueError:
        raise Stop(f"{what}の今の予約の時刻が読めません（{cur_raw!r}）。予約は変えていません")
    if cur <= now:
        raise Stop(f"{what}の予約の時刻 {fmt_local(cur, tz)} は過ぎています（公開の処理中）。YouTube Studio で確かめてください")
    stale = [r for r in recs if r.get("publish_at") and slot_key(parse_iso(r["publish_at"])) != slot_key(cur)]
    stale_note = (f"投稿の記録の予約は {fmt_local(parse_iso(stale[-1]['publish_at']), tz)} で、YouTube の今の予約と違います"
                  "（YouTube Studio で変えたなど）") if stale else None
    if slot_key(cur) == slot_key(new):
        say(f"{what}の予約はもう {fmt_local(new, tz)} です。変えていません")
        if stale_note:
            say(f"  注意: {stale_note}。記録は直していません")
        return 0

    sent, notes = reschedule_status(status, new)
    if stale_note:
        notes.append(stale_note + "。変更前は YouTube の今の予約で記録します")
    others = [r for r in log if r.get("video_id") != vid]
    if slot_key(new) in taken_from_log(others, now, ch["channel_id"]):
        notes.append(f"{fmt_local(new, tz)} には手元の記録で別の動画が予約されています（指定どおりに重ねます）")
    if recs:
        warns, n = same_format_check(others, ch["channel_id"], record_format(recs[-1]), new, "", tz)
        notes += n
    else:
        warns = []
        notes.append("投稿の記録にこの動画の行が無いので、記録は直しません（同じ日の同じフォーマットも確かめていません）")
    say("予約の変更（dry-run: YouTube には何も送っていません）:" if dry_run else "予約の変更:")
    _p(say, "動画", f"{what}・https://studio.youtube.com/video/{vid}/edit")
    _p(say, "チャンネル", f"{youtube.label(ch)}（YouTube に問い合わせた認証のチャンネル）")
    _p(say, "今の publishAt", f"{iso_utc(cur)}（{fmt_local(cur, tz)}）")
    _p(say, "新しい publishAt", f"{iso_utc(new)}（{fmt_local(new, tz)}）")
    _p(say, "投稿の記録", f"{len(recs)} 行を書き換える（行は足さない。reschedules に変更前・変更後・日時を足す）" if recs
       else "行が無い（直さない）")
    for x in warns:
        say(f"  警告: {x}")
    for x in notes:
        say(f"  注意: {x}")
    say("送るリクエストの本文（videos.update、part=status）:")
    say(json.dumps({"id": vid, "status": sent}, ensure_ascii=False, indent=2))
    if dry_run:
        if not youtube.has_scope(tok, youtube.MANAGE_SCOPE):
            say(f"（本番はここで止まります: {_scope_problem(tok)}）")
        return 0
    if not youtube.has_scope(tok, youtube.MANAGE_SCOPE):
        raise youtube.AuthNeeded(_scope_problem(tok))

    got = api.update_status(vid, sent).get("status") or {}
    got_at = got.get("publishAt")
    diff = [k for k in sent if k != "publishAt" and k in got and got[k] != sent[k]]  # 応答に無い項目は変わったと見なさない
    try:
        ok_at = bool(got_at) and parse_iso(got_at) == new
    except ValueError:
        ok_at = False
    stamp = now.astimezone(tz).isoformat(timespec="seconds") if tz else now.astimezone().isoformat(timespec="seconds")

    def fix(r: dict) -> None:
        r["publish_at"] = iso_utc(new)
        r["result_publish_at"] = got_at
        r["reschedules"] = [*(r.get("reschedules") or []), {"from": iso_utc(cur), "to": iso_utc(new), "at": stamp}]
    n = rewrite_log(lambda d: d.get("video_id") == vid, fix, "予約は変えました") if recs else 0
    say(f"予約を変えました: {what}は {fmt_local(new, tz)} に公開されます" + (f"（投稿の記録 {n} 行を直しました）" if n else ""))
    say(f"  YouTube の応答: privacyStatus={got.get('privacyStatus')}・publishAt={got_at or 'なし'}")
    if not ok_at or diff:
        bad = ([f"publishAt が頼んだ {iso_utc(new)} ではなく {got_at or 'なし'}"] if not ok_at else []) + \
              [f"{k} が {json.dumps(sent[k])} から {json.dumps(got.get(k))} に" for k in diff]
        say(f"気になる点: {'・'.join(bad)}。YouTube Studio で確かめてください（https://studio.youtube.com/video/{vid}/edit）")
        return 3
    return 0


# --- 入口 ---

def _setting_line(k: str, v) -> str:
    return f"  {k} = {json.dumps(v, ensure_ascii=False)}" + (f"（{CHOICES[k][v]}）" if k in CHOICES else "")


def _cmd_settings(pairs: list[str], say=print) -> int:
    if pairs:
        s = set_settings(pairs)
        say(f"投稿の設定を書きました: {settings_path()}")
    else:
        s, have = load_settings()
        say(f"投稿の設定: {settings_path()}" + ("" if have else "（まだ無いので既定）"))
    say(f"  まとめ: {describe(s)}")
    for k in DEFAULTS:
        if k not in ("version", "channels", "explain"):
            say(_setting_line(k, s[k]))
    say("  横の解説動画（explain.<項目>。destination・privacy は、書いていなければ上の値）:")
    es = for_explain(s)
    for k in EXPLAIN_KEYS:
        say("  " + _setting_line(k, es[k]) + ("" if k in s["explain"] else "（共通）" if k not in EXPLAIN_DEFAULTS else "（既定）"))
    rows = known_channels(s)
    undecided = [name for cid, name in rows if for_channel(s, cid)["cross_post"] == "ask"] if len(rows) > 1 else []
    if s["mp4_after_upload"] == "delete" and undecided:
        say(f"  注意: 同じ動画を上げるかを毎回確かめるチャンネル（cross_post が ask: {'、'.join(undecided)}）があると、ほかのチャンネルに"
            "上げた mp4 は「もう上げない」と答えるまで残ります（答えは upload cleanup <動画>.mp4 --last。上げないと決まっているなら cross_post=forbid）")
    if rows:
        say("  チャンネルごと（channels.<チャンネル ID>.<項目>。書いていない項目は上の値）:")
    for cid, name in rows:
        own, es = s["channels"].get(cid, {}), for_channel(s, cid)

        def mark(k: str) -> str:
            return "" if k in own else "（共通）"
        say(f"    {name}: 予約の枠 {'・'.join(es['schedule_times'])}{mark('schedule_times')}・"
            f"{CHOICES['schedule_rule'][es['schedule_rule']]}{mark('schedule_rule')}・"
            f"同じ動画を別のチャンネルに {CHOICES['cross_post'][es['cross_post']]}{mark('cross_post')}")
    return 0


def known_channels(s: dict) -> list[tuple[str, str]]:
    """(チャンネル ID, 見出し)。設定にあるチャンネルと、この PC で認証したチャンネル。"""
    try:
        toks = {c["channel_id"]: c for c in youtube.tokens()}
    except RyousanError:
        toks = {}  # CLAUDE_PLUGIN_DATA が無いときは、設定にあるチャンネルだけ
    out = []
    for cid in [*s["channels"], *(c for c in toks if c not in s["channels"])]:
        label = s["channels"].get(cid, {}).get("label")
        out.append((cid, f"{label}（{cid}）" if label else youtube.label(toks[cid]) if cid in toks else cid))
    return out


def pack_targets() -> list[tuple[str, str | None]]:
    """(パック名, そのパックの投稿先)。channel を書いていないパックは None。"""
    out = []
    for pk in config.channel_packs():
        try:
            c = titles._pack_channel(pk)
        except RyousanError:
            c = None
        out.append((pk.name, c.key if c else None))
    return out


def upload_targets() -> list[tuple[str, str | None]]:
    """(どこで決めた投稿先か, チャンネル)。投稿の設定に channel があれば、どのパックの動画もそこに出すのでそれだけ。"""
    s, _ = load_settings()
    es = for_explain(s)
    own = [("横の解説動画（投稿の設定）", es["channel"])] if es["channel"] and es["destination"] != "none" else []
    if s["destination"] == "none":
        return own
    if s["channel"]:
        return [("投稿の設定", s["channel"]), *own]
    return [*((f"パック {name}", key) for name, key in pack_targets()), *own]


def _say_packs(chs: list[dict], say) -> list[str]:
    """投稿先（投稿の設定か、パックごと）と認証の有無を出し、認証の無い投稿先を返す。"""
    try:
        targets = upload_targets()
    except RyousanError as e:
        say(f"  投稿先: 確かめられない（{e}）")
        return []
    missing: list[str] = []
    for label, key in targets:
        if key is None:
            say(f"  {label}: 投稿先のチャンネルを書いていない（このパックの動画は --channel が無いと投稿しない）")
            continue
        hit = youtube.find_token(key, chs)
        say(f"  {label}: 投稿先 {key} → " + (f"認証あり{youtube.label(hit)}" if hit else "認証が無い"))
        if not hit:
            missing.append(key)
    return sorted(set(missing))


def _cmd_auth(client: str | None, say=print) -> int:
    if client:
        youtube.save_client(Path(client))
        say(f"OAuth クライアントを保存しました（{youtube.client_path().parent}。中身は表示しません）")
    youtube.migrate_legacy()
    st = youtube.authorize(say=say)
    say(f"認証しました: チャンネル{youtube.label(st)}" +
        ("（このチャンネルの前の認証を置き換えました）" if st.get("replaced") else ""))
    if st.get("optional_missing"):
        say(f"注意: YouTube Analytics の許可（{'・'.join(st['optional_missing'])}）がありません。投稿はできます。"
            "再生数の分析は yt-dlp と Data API だけで動きます（過去の動画の投稿 7 日後の再生数はさかのぼれません）。"
            "使うときは、許可の画面ですべての項目に印を付けて認証し直してください")
    chs = youtube.tokens()
    say(f"認証済みのチャンネル（{len(chs)}）: " + "、".join(youtube.label(c) for c in chs))
    missing = _say_packs(chs, say)
    if missing:
        say(f"まだ認証の無い投稿先: {'、'.join(missing)}（そのチャンネルのアカウントを選んで、もう一度 auth を流してください）")
    return 0


def _cmd_check(say=print) -> int:
    legacy = youtube.migrate_legacy(online=True)
    chs = youtube.tokens()
    if legacy:
        say(f"注意: {legacy}")
    if not chs:
        raise youtube.AuthNeeded("認証したチャンネルがありません。「setup して」の投稿の設定で認証してください")
    dead = []
    for c in chs:
        try:
            ch = youtube.Api(channel_id=c["channel_id"]).my_channel()
            say(f"認証は生きています: チャンネル{youtube.label(ch)}")
        except youtube.AuthNeeded as e:
            dead.append(c["channel_id"])
            say(f"認証が使えません: チャンネル{youtube.label(c)}: {e}")
    chs = youtube.tokens()
    old = [youtube.label(c) for c in chs if not youtube.has_scope(c, youtube.MANAGE_SCOPE)]
    if old:
        say(f"注意: 予約を変える許可（{youtube.MANAGE_SCOPE.rsplit('/', 1)[-1]}）の無い認証: {'、'.join(old)}。投稿はできます。"
            "予約の時刻を reschedule で変えるには、そのチャンネルを auth で認証し直してください")
    need = _say_packs(chs, say)  # 認証の無い投稿先
    try:
        wanted = [k for _, k in upload_targets() if k]
    except RyousanError:
        wanted = []
    need += [c["channel_id"] for c in chs if c["channel_id"] in dead and any(youtube.matches(k, c) for k in wanted)]
    if not wanted and len(dead) == len(chs):
        need += dead  # どのパックにも投稿先が無いときは、全部が使えないときだけ止める
    if need:
        raise youtube.AuthNeeded(f"認証し直す・認証するチャンネル: {'、'.join(sorted(set(need)))}"
                                 "（そのチャンネルのアカウントを選んで auth を流してください）")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="完成したショートと横の解説動画を YouTube に投稿する")
    sub = ap.add_subparsers(dest="cmd", required=True)
    po = sub.add_parser("post", help="投稿する（--dry-run で送る中身だけ出す）")
    po.add_argument("mp4")
    po.add_argument("--dry-run", action="store_true", help="YouTube に何も送らず、送るはずの中身を出す")
    po.add_argument("--title", help="タイトル（無ければタイトル案の推奨）")
    po.add_argument("--description-file", help="説明のテキストファイル（無ければ設定の頭とクレジット）")
    po.add_argument("--tags", help="タグ（, 区切り。無ければ設定のタグとタイトルのハッシュタグ）")
    po.add_argument("--at", help="予約の時刻（\"YYYY-MM-DD HH:MM\"。この PC の時刻。無ければ設定の枠）")
    po.add_argument("--yes", action="store_true", help="「投稿前に確認」で確かめ終えた")
    po.add_argument("--again", action="store_true", help="投稿済みの動画をもう一度上げる")
    po.add_argument("--aup2", help="クレジットを読む .aup2（無ければ mp4 と同じ名前の .aup2）")
    po.add_argument("--pack", help="投稿先のチャンネルを読む素材パックの名前（動画のパックから決まらないとき）")
    po.add_argument("--channel", help="投稿先のチャンネルの ID か URL（パックに書いていないとき）")
    po.add_argument("--explain", action="store_true", help="横の解説動画として扱う（場面の時刻 <名前>.scenes.json が無いとき）")
    po.add_argument("--thumbnail", help="サムネイルの画像（jpg・png。横の解説動画だけ）")
    se = sub.add_parser("settings", help="投稿の設定を見る・変える")
    se.add_argument("pairs", nargs="*", help="<項目>=<値>")
    au = sub.add_parser("auth", help="ブラウザで認証する")
    au.add_argument("--client", help="Google Cloud で作った OAuth クライアント（デスクトップ アプリ）の JSON")
    sub.add_parser("check", help="認証が生きているかを確かめる")
    rs = sub.add_parser("reschedule", help="予約済みの動画の公開予定時刻を変える（--dry-run で送る中身だけ出す）")
    rs.add_argument("video", help="動画 ID か、https://youtube.com/shorts/<ID> などのアドレス")
    rs.add_argument("--at", required=True, help="新しい予約の時刻（\"YYYY-MM-DD HH:MM\"。この PC の時刻）")
    rs.add_argument("--dry-run", action="store_true", help="YouTube に何も送らず、送るはずの中身を出す（動画の読み取りはする）")
    rs.add_argument("--channel", help="動画のチャンネルの ID か URL（投稿の記録に無い動画で、探すチャンネルを絞るとき）")
    cl = sub.add_parser("cleanup", help="投稿の済んだ mp4 のうち、プラグインが量産して書き出したものを消す")
    cl.add_argument("mp4", nargs="?", help="この mp4 だけを見る（無ければ投稿の記録の全部）")
    cl.add_argument("--last", action="store_true", help="この mp4 はほかのチャンネルに上げない（投稿の記録に残す）")
    cl.add_argument("--dry-run", action="store_true", help="消さずに、消すものと残す理由を出す（YouTube の読み取りはする）")
    a = ap.parse_args(argv)
    utf8_console()
    try:
        if a.cmd == "cleanup":
            from . import mp4_cleanup
            return mp4_cleanup.run(Path(a.mp4) if a.mp4 else None, last=a.last, dry_run=a.dry_run)
        if a.cmd == "settings":
            return _cmd_settings(a.pairs)
        if a.cmd == "auth":
            return _cmd_auth(a.client)
        if a.cmd == "check":
            return _cmd_check()
        if a.cmd == "reschedule":
            return reschedule(a.video, a.at, dry_run=a.dry_run, channel=a.channel)
        return post(Path(a.mp4), dry_run=a.dry_run, title=a.title,
                    desc_file=Path(a.description_file) if a.description_file else None, tags_arg=a.tags, at=a.at,
                    yes=a.yes, again=a.again, aup2=Path(a.aup2) if a.aup2 else None, pack_name=a.pack,
                    channel=a.channel, explain=a.explain, thumbnail=Path(a.thumbnail) if a.thumbnail else None)
    except youtube.AuthNeeded as e:
        print(f"認証が要ります: {e}", file=sys.stderr)
        return 2
    except youtube.QuotaExceeded as e:
        print(f"上限です: {e}", file=sys.stderr)
        return 5
    except Stop as e:
        print(("上限です: " if e.code == 5 else "待っています: " if e.code == 4 else "エラー: ") + str(e),
              file=sys.stderr if e.code == 1 else sys.stdout)
        return e.code
    except RyousanError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
