"""声のソフトを呼んで wav を作る。"""
from __future__ import annotations

import csv
import json
import os
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .. import config
from . import Voice, VoiceError

VOICEVOX_PARAMS = {"speed": "speedScale", "pitch": "pitchScale", "intonation": "intonationScale",
                   "volume": "volumeScale", "pre": "prePhonemeLength", "post": "postPhonemeLength"}
DEFAULT_TIMEOUT = 60


def _http(url: str, data: bytes | None, timeout: float, what: str) -> bytes:
    req = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET",
                                 headers={"Content-Type": "application/json"} if data is not None else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:200]
        raise VoiceError(f"{what}が失敗しました（HTTP {e.code}: {body}）") from e
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise VoiceError(f"{what}: {url.split('/')[2]} につながりません（{getattr(e, 'reason', e)}）。"
                         "声のソフトを起動してください") from e


def _base(engine: dict) -> str:
    return engine["url"].rstrip("/")


def _query(v: Voice, text: str) -> dict:
    q = urllib.parse.urlencode({"text": text, "speaker": v.spec["speaker"]})
    return json.loads(_http(f"{_base(v.engine)}/audio_query?{q}", b"", v.engine.get("timeout", DEFAULT_TIMEOUT),
                            f"{v.engine_name} の読み上げの下ごしらえ"))


def reading(v: Voice, text: str) -> str | None:
    """声のソフトが付けた読み（カナ）。読みを返さない声のソフトでは None。"""
    return _query(v, text).get("kana") if v.type == "voicevox" else None


def voicevox(v: Voice, text: str, out: Path) -> None:
    base, timeout = _base(v.engine), v.engine.get("timeout", DEFAULT_TIMEOUT)
    sp = v.spec["speaker"]
    query = _query(v, text)
    for k, api in VOICEVOX_PARAMS.items():
        if k in v.spec:
            query[api] = v.spec[k]
    wav = _http(f"{base}/synthesis?speaker={sp}", json.dumps(query).encode("utf-8"), timeout,
                f"{v.engine_name} の声の合成")
    out.write_bytes(wav)


def aquestalk_exe(engine: dict) -> Path | None:
    v = engine.get("exe")
    if v:
        return Path(v)
    return config.optional_path("aquestalk_player_exe")


def aquestalk(v: Voice, text: str, out: Path) -> None:
    exe = aquestalk_exe(v.engine)
    if exe is None or not exe.is_file():
        raise VoiceError("AquesTalkPlayer.exe が見つかりません。設定の aquestalk_player_exe に入れてください")
    # AquesTalkPlayer はコマンドの引数で読み上げて wav に書く（先行作で使えた形。readme に引数の説明は無い）
    _run([str(exe), "/P", v.spec["preset"], "/T", text, "/W", str(out)], out, "AquesTalkPlayer", DEFAULT_TIMEOUT)


def command(v: Voice, text: str, out: Path) -> None:
    fields = {k: str(x) for k, x in v.spec.items() if k != "engine"}
    fields.update(text=text, out=str(out))
    try:
        args = [a.format(**fields) for a in v.engine["command"]]
    except (KeyError, IndexError, ValueError) as e:
        raise VoiceError(f"{v.engine_name} のコマンドの雛形に入れる値がありません: {e}") from e
    _run(args, out, v.engine_name, v.engine.get("timeout", DEFAULT_TIMEOUT))


def _run(args: list[str], out: Path, what: str, timeout: float) -> None:
    try:
        r = subprocess.run(args, capture_output=True, timeout=timeout)
    except FileNotFoundError as e:
        raise VoiceError(f"{what} を起動できません: {args[0]}") from e
    except subprocess.TimeoutExpired as e:
        raise VoiceError(f"{what} が {timeout} 秒で終わりませんでした") from e
    if r.returncode != 0 or not out.is_file() or out.stat().st_size == 0:
        err = (r.stderr or r.stdout).decode("utf-8", "replace").strip()[:200]
        raise VoiceError(f"{what} が wav を作れませんでした（終了コード {r.returncode}{'、' + err if err else ''}）")


SYNTH = {"voicevox": voicevox, "aquestalk": aquestalk, "command": command}


def synthesize(v: Voice, text: str, out: Path) -> None:
    if not text.strip():
        raise VoiceError(f"{v.character} の読み上げる文が空です")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".part")
    tmp.unlink(missing_ok=True)
    try:
        SYNTH[v.type](v, text, tmp)
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)


def ping(name: str, engine: dict) -> tuple[bool, str]:
    """声のソフトが使えるか。(使えるか, 中身)。"""
    t = engine["type"]
    if t == "voicevox":
        try:
            ver = _http(f"{_base(engine)}/version", None, 3, f"{name} の版の確認").decode("utf-8").strip().strip('"')
        except VoiceError as e:
            return False, str(e)
        return True, f"{_base(engine)}（版 {ver}）"
    if t == "aquestalk":
        exe = aquestalk_exe(engine)
        if exe is None:
            return False, "AquesTalkPlayer.exe の場所が未設定（設定の aquestalk_player_exe）"
        return (True, str(exe)) if exe.is_file() else (False, f"見つからない: {exe}")
    head = engine["command"][0]
    found = shutil.which(head) or (head if Path(head).is_file() else None)
    return (True, found) if found else (False, f"見つからない: {head}")


def aquestalk_presets(engine: dict) -> list[str] | None:
    """AquesTalkPlayer.preset（CSV。1 列目がプリセット名）から名前を読む。読めなければ None。"""
    exe = aquestalk_exe(engine)
    if exe is None:
        return None
    f = exe.parent / "AquesTalkPlayer.preset"
    try:
        raw = f.read_bytes()
    except OSError:
        return None
    for enc in ("utf-8-sig", "cp932"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        return None
    rows = list(csv.reader(text.splitlines()))
    return [r[0] for r in rows[1:] if r]


def voicevox_speakers(engine: dict) -> list[dict]:
    data = json.loads(_http(f"{_base(engine)}/speakers", None, 10, "話者の一覧の取得"))
    return [{"speaker": s["name"], "style": st["name"], "id": st["id"]}
            for s in data for st in s.get("styles", [])]
