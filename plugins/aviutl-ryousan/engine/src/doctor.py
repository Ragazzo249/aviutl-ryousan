"""点検。結果を `| 項目 | 結果 | 中身 | 直し方 |` の表で出し、NG があれば終了コード 1。

使い方: python -m src.doctor [--json]
"""
from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import os
import shutil
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from . import aviutl, config, titles, upload, youtube
from .voice import voices
from .voice.engines import aquestalk_presets, ping
from .errors import RyousanError

OK, WARN, NG = "OK", "注意", "NG"
MIN_PY = (3, 11)


@dataclass
class Row:
    item: str
    result: str
    detail: str = ""
    fix: str = ""


def check_python() -> Row:
    v = sys.version_info
    s = f"{v.major}.{v.minor}.{v.micro}"
    if (v.major, v.minor) < MIN_PY:
        return Row("Python", NG, s, "Python 3.12 を入れる（3.11 以上）")
    return Row("Python", OK, s)


def _writable(d: Path) -> bool:
    try:
        with tempfile.NamedTemporaryFile(dir=d, prefix=".ryousan-", delete=True):
            return True
    except OSError:
        return False


def _inside(a: Path, b: Path) -> bool:
    try:
        a.resolve().relative_to(b.resolve())
        return True
    except ValueError:
        return False


def check_dirs() -> tuple[list[Row], Path | None, Path | None]:
    rows: list[Row] = []
    found: dict[str, Path | None] = {}
    for key, label in config.KEYS.items():
        fix = f"/plugin で aviutl-ryousan の設定の「{label}」に入れる"
        try:
            p = config.required_dir(key)
        except config.ConfigError as e:
            rows.append(Row(f"{label}（{key}）", NG, str(e), fix))
            found[key] = None
            continue
        if key == "workspace_dir" and not _writable(p):
            rows.append(Row(f"{label}（{key}）", NG, f"書き込めない: {p}", "書き込めるフォルダにする"))
            found[key] = None
            continue
        rows.append(Row(f"{label}（{key}）", OK, str(p)))
        found[key] = p
    ws, pk = found.get("workspace_dir"), found.get("packs_dir")
    if ws and pk and (_inside(ws, pk) or _inside(pk, ws)):
        rows.append(Row("作業フォルダの置き場所", WARN, "作業フォルダと素材パックのフォルダが重なっている",
                        "台本と出力がパックに混ざらないよう、別のフォルダにする"))
    return rows, ws, pk


def check_packs(pk: Path | None) -> list[Row]:
    if pk is None:
        return [Row("素材パック", NG, "素材パックのフォルダが未設定", "上の設定を直す")]
    try:
        found = config.packs(pk)
    except RyousanError as e:
        return [Row("素材パック", NG, str(e), "pack.json を直す")]
    if not found:
        return [Row("素材パック", WARN, f"pack.json を持つフォルダが無い: {pk}",
                    "パックを受け取って、このフォルダの直下に置く")]
    names = ", ".join(pk.name for pk in found)
    return [Row("素材パック", OK, f"{len(found)} 個（{names}）")] + check_channels(found) + check_mc_sounds(found) + check_free_bgm(found)


def check_channels(found: list[config.Pack]) -> list[Row]:
    """チャンネルのパックごとの、分野・ブランド・聞き取りの答え・告知の中身と、聞き取りが済んでいるか（決定 P25）。"""
    from . import brand, domain, profile, promo
    try:
        chs = config.channel_packs(found)
    except RyousanError as e:
        return [Row("チャンネルの設定", NG, str(e), "pack.json の formats_of を直す")]
    rows = []
    for ch in chs:
        name = f"チャンネルの設定（{ch.name}）"
        probs = []
        try:
            domain.of_pack(ch)
        except RyousanError as e:
            probs.append(str(e))
        try:
            probs += promo.check_pack(ch).get("errors") or []
        except RyousanError as e:
            probs.append(str(e))
        probs += brand.check(ch, found) + profile.check(ch, found)
        if probs:
            rows.append(Row(name, NG, " / ".join(dict.fromkeys(probs)), "channel スキルで聞き取りをやり直す（パックは手で直さない）"))
        elif brand.is_legacy(ch):
            rows.append(Row(name, OK, "brand・domain・formats_of の無いパック（聞き取りは要らない）"))
        elif (raw := profile.of_pack(ch)) is None:
            rows.append(Row(name, WARN, "聞き取りがまだ（量産とタイトル案が始まらない）", "channel スキルで「聞き取りをして」"))
        else:
            rows.append(Row(name, OK, f"聞き取り済み（{raw['interviewed']}、目的 {raw['purpose']}）"))
    return rows


def check_mc_sounds(found: list[config.Pack]) -> list[Row]:
    """パックの親が ${MC_SOUNDS}（各自が取り出す Minecraft の効果音）を使うときだけ、取り出してあるかを見る（決定 P26）。"""
    from . import mc_sounds
    users = sorted({pk.name for pk in found for a in pk.dir.rglob("*.aup2")
                    if "${MC_SOUNDS}" in a.read_text(encoding="utf-8", errors="replace")})
    if not users:
        return []
    name = "Minecraft の効果音"
    try:
        cat = mc_sounds.default_catalog()
    except RyousanError as e:
        return [Row(name, WARN, str(e), "上の設定を直す")]
    if cat.is_file():
        n = len(json.loads(cat.read_text(encoding="utf-8")).get("sounds") or {})
        return [Row(name, OK, f"取り出し済み（{n} 本、{cat.parent}）")]
    return [Row(name, WARN, f"パック {', '.join(users)} の親が使うが、まだ取り出していない（{cat.parent}）",
                "Minecraft Java 版を一度起動してから、setup の手順で取り出す（python -m src.mc_sounds）")]


def check_free_bgm(found: list[config.Pack]) -> list[Row]:
    """パックに登録したフリー BGM（音源は各自が落とす。決定 P28）。親が使う曲が手元に無いときだけ注意にする。"""
    from . import bgm
    name = "フリー BGM"
    try:
        tracks = bgm.free_catalog(found)
    except RyousanError as e:
        return [Row(name, NG, str(e), "パックの music.json を直す")]
    if not tracks:
        return []
    texts = [a.read_text(encoding="utf-8", errors="replace").replace("\\", "/") for pk in found for a in pk.dir.rglob("*.aup2")]
    missing = [t for t in tracks if not t["present"]]
    needed = [t for t in missing if any(f"${{WORKSPACE}}/{bgm.BGM_DIR}/{t['distributor']}/{t['file_name']}" in x for x in texts)]
    detail = f"{len(tracks)} 曲（手元に {len(tracks) - len(missing)} 曲）"
    if needed:
        t = needed[0]
        return [Row(name, WARN, f"{detail}。親が使う曲が手元に無い: {'、'.join(x['title'] for x in needed)}",
                    f"配布ページ（{t['page_url']}）から落として python -m src.bgm register {t['use']} <ファイル>")]
    return [Row(name, OK, detail)]


def check_local_audio(key: str = "bgm_dirs") -> list[dict]:
    """手持ちの BGM・効果音のフォルダ（この PC の設定。決定 P29・P38）。決めていなければ何も出さない。"""
    name = config.PC_KEYS[key].split("（")[0]
    fix = f"setup の「{name}」で入れ直す（python -m src.config set {key}=<フォルダ>）"
    try:
        raw = config.value(key)
        if raw is None:
            return []
        have = config.local_dirs(key)
        n = len(config.local_audio(key))
    except RyousanError as e:
        return [item(key, name, "ng", str(e), fix)]
    gone = [s.strip() for s in raw.split(";") if s.strip() and not Path(s.strip()).is_dir()]
    detail = f"音声 {n} 個（{'・'.join(str(d) for d in have) or '見つかったフォルダは無し'}）"
    if gone:
        return [item(key, name, "warn", f"{detail}。無いフォルダ: {'、'.join(gone)}", fix)]
    return [item(key, name, "ok", detail)]


def check_shazam() -> list[dict]:
    name = "指紋照合（shazamio。任意。参考の BGM の特定）"
    if importlib.util.find_spec("shazamio") is not None:
        return [item("shazamio", name, "ok", "あり（送るのは音声の指紋だけ）")]
    return [item("shazamio", name, "warn", "見つからない",
                 "無くても量産できます（参考の BGM はページの曲名表示だけで探す）。「setup して」と言うと venv に入ります")]


def check_copy_ref() -> list[dict]:
    name = "参考の測り（文字起こしと画面の測り。任意。フォーマットコピーで使う）"
    missing = [d for mod, d in (("faster_whisper", "faster-whisper"), ("cv2", "OpenCV")) if importlib.util.find_spec(mod) is None]
    if missing:
        return [item("copy_ref", name, "warn", f"{'・'.join(missing)} が見つからない",
                     "無くても量産できます。「setup して」と言うと venv に入ります")]
    from . import transcribe
    have = transcribe.cached()
    return [item("copy_ref", name, "ok", f"あり（文字起こしのモデル{'も落としてある' if have else f' 約 {transcribe.MODEL_GB:g} GB は、初めて使うときに落とす'}）")]


def check_stock() -> list[dict]:
    from . import stock_api
    name = "素材の API の鍵（任意。写真・映像を探す）"
    try:
        have = stock_api.keys()
    except RyousanError as e:
        return [item("stock_keys", name, "warn", str(e), "stock スキルで「素材の API の鍵を入れて」")]
    label = lambda ks: "・".join(stock_api.SERVICES[k].label for k in ks) or "無し"
    missing = [k for k in stock_api.KEY_NAMES if k not in have]
    if not have:
        return [item("stock_keys", name, "warn", "まだ 1 つも無い（鍵の要らないサービスは使える）", "無くても量産できます。stock スキルで「素材の API の鍵を入れて」")]
    return [item("stock_keys", name, "ok", f"あり: {label(have)}。まだ: {label(missing)}")]


def check_aviutl() -> list[Row]:
    exe = aviutl.find_exe()
    if exe is None:
        tried = " / ".join(str(p) for p in aviutl.exe_candidates())
        return [Row("AviUtl ExEdit2 の本体", NG, f"見つからない（{tried}）",
                    "AviUtl ExEdit2 を入れる。別の場所なら設定の aviutl2_exe に入れる")]
    ver = aviutl.exe_version(exe)
    return [Row("AviUtl ExEdit2 の本体", OK, f"{exe}（版 {ver or '不明'}）")]


def check_mcp() -> list[Row]:
    m = aviutl.mcp_install()
    rows = []
    fix = "AviUtl2 MCP（gomi1124/Aviutl2MCP）を入れる。setup スキルの案内を見る"
    if m.server_script is None:
        rows.append(Row("AviUtl2 MCP のサーバー", NG, "見つからない（%LOCALAPPDATA%\\AviUtl2MCP）", fix))
    else:
        rows.append(Row("AviUtl2 MCP のサーバー", OK, f"版 {m.server_version or '不明'}"))
    if m.bridge_version is None:
        rows.append(Row("AviUtl2 MCP のブリッジ", NG,
                        "AviUtl2 のプラグインのフォルダに無い（%ProgramData%\\aviutl2\\Plugin\\AviUtl2MCP）", fix))
    else:
        rows.append(Row("AviUtl2 MCP のブリッジ", OK, f"版 {m.bridge_version}"))
    return rows


def check_tools() -> list[Row]:
    rows = []
    for name in ("ffmpeg", "ffprobe"):
        p = shutil.which(name)
        rows.append(Row(name, OK, p) if p else
                    Row(name, NG, "PATH に無い", "winget install Gyan.FFmpeg のあと Claude Code を開き直す"))
    return rows


def check_voices(ws: Path | None, pk: Path | None) -> list[Row]:
    if ws is None or pk is None:
        return [Row("キャラの声", NG, "作業フォルダか素材パックのフォルダが未設定", "上の設定を直す")]
    try:
        vs = voices(config.packs(pk), config.local_voices(ws))
    except RyousanError as e:
        return [Row("キャラの声", NG, str(e), "pack.json か作業フォルダの voices.json を直す")]
    if not vs:
        return [Row("キャラの声", WARN, "声の決まったキャラがいない",
                    "パックの pack.json か作業フォルダの voices.json の characters に書く")]
    rows = []
    used: dict[str, list] = {}
    for v in vs.values():
        used.setdefault(v.engine_name, []).append(v)
    for name, vlist in used.items():
        e = vlist[0].engine
        chars = "・".join(v.character for v in vlist)
        ok, detail = ping(name, e)
        if not ok:
            fix = {"voicevox": f"{name} を起動する（URL を変えたなら voices.json の engines.{name}.url）",
                   "aquestalk": "設定の aquestalk_player_exe に AquesTalkPlayer.exe の場所を入れる",
                   "command": f"voices.json の engines.{name}.command を直す"}[e["type"]]
            rows.append(Row(f"声のソフト（{name}）", NG, f"{chars} が使う。{detail}", fix))
            continue
        if e["type"] == "aquestalk":
            presets = aquestalk_presets(e)
            missing = [v.spec["preset"] for v in vlist if presets is not None and v.spec["preset"] not in presets]
            if missing:
                rows.append(Row(f"声のソフト（{name}）", NG, f"プリセットが無い: {', '.join(missing)}",
                                "AquesTalkPlayer でプリセットを作るか、名前を直す"))
                continue
            detail += "。収益化・団体での利用には AquesTalk の商用ライセンスが要る"
        rows.append(Row(f"声のソフト（{name}）", OK, f"{chars} が使う。{detail}"))
    no_credit = [v.character for v in vs.values() if v.type == "voicevox" and not v.credit]
    if no_credit:
        rows.append(Row("声のクレジット", WARN, f"クレジットが無い: {'・'.join(no_credit)}",
                        "characters の credit に表記を書く（例: VOICEVOX:ずんだもん）"))
    return rows


STATUS = {"ok": OK, "warn": WARN, "ng": NG, "skip": "対象外"}


def item(id_: str, name: str, status: str, detail: str, fix: str = "") -> dict:
    """YMM4 版の点検の行の形（投稿の行は YMM4 版から写した）。表に出すときに Row にする。"""
    return {"id": id_, "name": name, "status": status, "detail": detail, "fix": fix}


def check_targets(chs: list[dict]) -> list[dict]:
    """投稿先（投稿の設定の channel か、パックごとの pack.json の channel）と、その認証の有無（YMM4 版 P50・P51・P191）。"""
    try:
        s, _ = upload.load_settings()
    except RyousanError:
        return []  # 作業フォルダ・投稿の設定の行で NG にしてある

    def fixed(id_: str, name: str, key: str) -> dict:
        hit = youtube.find_token(key, chs)
        return item(id_, name, "ok" if hit else "warn",
                    f"{key} → 認証あり{youtube.label(hit)}" if hit else f"{key} の認証が無い（投稿の前に止まる）",
                    "" if hit else f"setup の投稿の設定で、{key} のチャンネルのアカウントを選んで認証してください")
    es = upload.for_explain(s)
    own = [fixed("upload.explain", "投稿先のチャンネル（横の解説動画）", es["channel"])] if es["channel"] and es["destination"] != "none" else []
    if s["destination"] == "none":
        return own
    if s["channel"]:
        return [fixed("upload.channel", "投稿先のチャンネル（投稿の設定）", s["channel"]), *own]
    try:
        targets = upload.pack_targets()
    except config.ConfigError:
        return []  # 素材パックの行で NG にしてある
    out = []
    some = any(k for _, k in targets)
    for name, key in targets:
        row = f"upload.channel.{name}"
        title = f"投稿先のチャンネル（{name}）"
        if key is None:
            out.append(item(row, title, "skip" if some else "warn",
                            "pack.json に channel.youtube_channel_id が無い（このパックの素材だけの動画は、投稿の前に止まる）",
                            "" if some else "投稿先を pack.json の channel.youtube_channel_id に書いてください（pack スキルでパックを返す）"))
            continue
        hit = youtube.find_token(key, chs)
        out.append(item(row, title, "ok" if hit else "warn",
                        f"{key} → 認証あり{youtube.label(hit)}" if hit else f"{key} の認証が無い（このパックの動画は投稿の前に止まる）",
                        "" if hit else f"setup の投稿の設定で、{key} のチャンネルのアカウントを選んで認証してください"))
    return out + own


def check_upload() -> list[dict]:
    """投稿の設定と認証。認証が生きているかはネットに出ないと分からないので、setup の手順で src.upload check を流す。"""
    try:
        s, have = upload.load_settings()
    except config.ConfigError:
        return []  # 作業フォルダの行で NG にしてある
    except RyousanError as e:
        return [item("upload.settings", "投稿の設定", "ng", str(e), "setup の投稿の設定で入れ直してください")]
    out = [item("upload.settings", "投稿の設定", "ok", upload.describe(s) + ("" if have else "（既定のまま。setup で変えられる）"))]
    if s["destination"] == upload.for_explain(s)["destination"] == "none":
        return out
    try:
        st = youtube.auth_state()
    except config.ConfigError as e:
        out.append(item("upload.auth", "YouTube の認証", "skip", str(e), "setup の手順どおりに流すと確かめられます"))
        st = None
    if st is not None:
        chs = st.get("channels") or []
        if st.get("error"):
            out.append(item("upload.auth", "YouTube の認証", "ng", st["error"], "setup の投稿の設定で認証し直してください"))
        elif not st["client"]:
            out.append(item("upload.auth", "YouTube の認証", "warn", "OAuth クライアントがまだ無い（未認証）",
                            "投稿するまでに、setup の投稿の設定で Google Cloud の OAuth クライアントを作って認証してください。"
                            "量産はこのままできます"))
        elif not chs:
            out.append(item("upload.auth", "YouTube の認証", "warn",
                            "OAuth クライアントはあるが、未認証" + (f"。{st['legacy']}" if st.get("legacy") else ""),
                            "setup の投稿の設定で認証してください（ブラウザで許可する）"))
        else:
            names = "、".join(youtube.label(c) + (f"（{c['authorized_at']} に認証）" if c.get("authorized_at") else "")
                             for c in chs)
            out.append(item("upload.auth", "YouTube の認証", "warn" if st.get("legacy") else "ok",
                            f"認証済みのチャンネル {len(chs)} 個: {names}" + (f"。{st['legacy']}" if st.get("legacy") else ""),
                            "切れていないかは setup の投稿の設定で確かめる（OAuth 同意画面が「テスト」のままだと 7 日で切れる）"))
            old = [youtube.label(c) for c in chs if not youtube.has_scope(c, youtube.MANAGE_SCOPE)]
            if old:
                out.append(item("upload.reschedule", "予約の変更の許可", "warn",
                                f"予約を変える許可（{youtube.MANAGE_SCOPE.rsplit('/', 1)[-1]}）の無い認証: {'、'.join(old)}。投稿はできる",
                                "予約の時刻を API で変える（upload の reschedule）には、そのチャンネルを setup の投稿の設定で認証し直してください"))
        out += check_targets(chs)
    if s["mp4_after_upload"] == "delete":
        from . import mp4_cleanup
        n, size = mp4_cleanup.waiting()
        out.append(item("upload.mp4", "上げ終わった mp4 の片づけ", "ok",
                        "消す。" + (f"投稿済みで残っているプラグインの mp4 {n} 本・{size / 1e6:.0f} MB（次の投稿の終わりに、もう一度確かめて消す）"
                                  if n else "投稿済みで残っているプラグインの mp4 は無い")))
    log = upload.read_log()
    lock = upload.last_lock(log)
    name = "API プロジェクトの監査（非公開ロック）"
    if lock:
        out.append(item("upload.audit", name, "warn",
                        f"{lock.get('at', '?')} の投稿で、頼んだ公開範囲が非公開に変えられた（{lock.get('url')}）",
                        f"未監査で非公開に固定されている可能性が高い。Google に監査を申請してください（{upload.AUDIT_FORM}）。"
                        "通るまでは公開範囲を YouTube Studio で手で変える。通ったら audited=yes にする"))
    elif s["audited"] == "yes":
        out.append(item("upload.audit", name, "ok", "監査済み（投稿の設定 audited=yes）"))
    else:
        out.append(item("upload.audit", name, "warn",
                        f"監査は{'まだ' if s['audited'] == 'no' else '分からない'}。未監査のプロジェクトからの投稿は、"
                        "予約公開・即時公開にしても非公開に固定されることがある（2026-11 の公式ドキュメントは「制限しない」と書く）",
                        "投稿のたびに YouTube の応答で確かめ、固定されたら知らせます。監査を通したら audited=yes にする"))
    now = dt.datetime.now(dt.timezone.utc)
    n = upload.used_today(log, now)
    lim = s["daily_upload_limit"]
    out.append(item("upload.quota", "1 日の投稿の上限", "ok" if n < lim else "warn",
                    f"今日 {n} / {lim} 本（米国太平洋時間 {upload.quota_day(now)}。"
                    f"戻るのは {upload.fmt_local(upload.quota_reset(now))}）",
                    "" if n < lim else "上限に達しています。戻る時刻のあとに投稿してください"))
    return out


def check_analytics(now: dt.datetime | None = None) -> list[dict]:
    """再生数の記録のタスク（setup の「再生数の記録」）と、YouTube Analytics API の許可（YMM4 版 P92・P99）。ネットには出ない。"""
    from . import analytics
    now = now or dt.datetime.now().astimezone()
    try:
        st = analytics.read_json(analytics.root() / analytics.STATE, {})
    except config.ConfigError:
        return []
    except RyousanError as e:
        return [item("analytics.task", "再生数の記録（毎日）", "warn", str(e), "作業フォルダの analytics/state.json を消すと作り直します")]
    raw = os.environ.get(youtube.DATA_ENV, "")
    cfg = None
    if raw.strip() and "${" not in raw:
        try:
            cfg = json.loads((Path(raw) / "analytics_task.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cfg = None
    times = [t for t in (analytics.parse_time(v) for v in (st.get("last_snapshot") or {}).values()) if t]
    last = max(times) if times else None
    seen = f"最後の記録 {last.strftime('%Y-%m-%d %H:%M')}" if last else "記録はまだ無い"
    name = "再生数の記録（毎日）"
    if not cfg:
        out = [item("analytics.task", name, "warn", f"毎日の記録のタスクが登録されていない（{seen}）",
                    "setup の「再生数の記録」で登録すると、毎日 1 回ショートの再生数を記録します（Claude は呼ばない）。"
                    "無いと、量産やタイトル案を流した日にしか記録されず、投稿 7 日後の再生数がそろいにくい")]
    elif last is None or (now - last).total_seconds() > 36 * 3600:
        out = [item("analytics.task", name, "warn", f"登録済み（毎日 {cfg.get('time')}）・{seen}",
                    "1 日半より前から記録が増えていない。setup の「再生数の記録」でタスクの状態と作業フォルダの analytics/snapshot.log を確かめてください")]
    else:
        out = [item("analytics.task", name, "ok", f"登録済み（毎日 {cfg.get('time')}）・{seen}")]
    try:
        chs = youtube.tokens()
    except (config.ConfigError, RyousanError):
        chs = []
    if chs:
        api = st.get("analytics_api") or {}
        lacking = [youtube.label(c) for c in chs if not youtube.has_scope(c, youtube.ANALYTICS_SCOPE)]
        disabled = [k for k, v in api.items() if v.get("status") == "disabled"]
        if lacking or disabled:
            what = (f"認証に YouTube Analytics の許可が無い: {'、'.join(lacking)}" if lacking else
                    f"YouTube Analytics API が Google Cloud で有効になっていない（{'、'.join(disabled)}）")
            out.append(item("analytics.api", "YouTube Analytics API（任意）", "warn",
                            what + "。再生数の分析は yt-dlp と Data API だけで動く（過去の動画の 7 日後はさかのぼれない）",
                            youtube.ANALYTICS_GUIDE))
        else:
            out.append(item("analytics.api", "YouTube Analytics API（任意）", "ok",
                            "許可あり" + ("・使えた" if any(v.get("status") == "ok" for v in api.values()) else "（まだ使っていない）")))
    return out




def check_ytdlp() -> dict:
    name = "yt-dlp（任意。タイトル案で使う）"
    try:
        cmd = titles.ytdlp_command()
    except RyousanError:
        return item("yt-dlp", name, "warn", "見つからない",
                    "無くても量産できます（タイトル案の参考が取れない）。" + titles.YTDLP_GUIDE.split("。", 1)[1])
    ver = titles.ytdlp_version()
    where = titles.ytdlp_where(cmd)
    return item("yt-dlp", name, "ok" if ver else "warn", f"{ver}（{where}）" if ver else f"{where}（版が読めない）",
                "" if ver else f"壊れているかもしれません。{titles.YTDLP_UPDATE}")


def run() -> list[Row]:
    rows = [check_python()]
    dir_rows, ws, pk = check_dirs()
    rows += dir_rows
    rows += check_packs(pk)
    rows += check_voices(ws, pk)
    rows += check_aviutl()
    rows += check_mcp()
    rows += check_tools()
    y = check_ytdlp()
    rows.append(Row(y["name"], STATUS[y["status"]], y["detail"], y["fix"]))
    rows += [Row(i["name"], STATUS[i["status"]], i["detail"], i["fix"]) for i in check_shazam() + check_copy_ref() + check_stock()]
    if ws is not None:
        rows += [Row(i["name"], STATUS[i["status"]], i["detail"], i["fix"]) for i in check_local_audio() + check_local_audio("se_dirs") + check_upload() + check_analytics()]
    return rows


def render(rows: list[Row]) -> str:
    def cell(s: str) -> str:
        return s.replace("|", "／").replace("\n", " ")
    out = ["| 項目 | 結果 | 中身 | 直し方 |", "|---|---|---|---|"]
    out += [f"| {cell(r.item)} | {r.result} | {cell(r.detail)} | {cell(r.fix)} |" for r in rows]
    ng = sum(r.result == NG for r in rows)
    warn = sum(r.result == WARN for r in rows)
    out.append(f"\nNG {ng} 件・注意 {warn} 件")
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="aviutl-ryousan の点検")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        rows = run()
    except RyousanError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    if a.json:
        print(json.dumps([asdict(r) for r in rows], ensure_ascii=False, indent=2))
    else:
        print(render(rows))
    return 1 if any(r.result == NG for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
