"""src.export が書き出した mp4 の記録（作業フォルダの _out/書き出しの記録.jsonl。YMM4 版 P377）。

投稿のあとに消してよい mp4（src.mp4_cleanup）を、名前や置き場所ではなく、書き出したときの sha256 で見分けるために残す。
1 行 = 1 回の書き出し: at・by（src.export）・file・bytes・sha256・aup2・aup2_sha256・made_by。
made_by は書き出し元の .aup2 を組んだエンジン（build）で、量産の記録が無い .aup2（利用者が作ったもの・親など）は null。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path

from . import config, filelock
from .errors import RyousanError

LOG_NAME = "書き出しの記録.jsonl"
MAKERS = ("build",)


def log_path() -> Path:
    return config.out_dir() / LOG_NAME


def norm(p) -> str:
    return os.path.normcase(str(Path(p).resolve()))


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def made_by(aup2: Path) -> str | None:
    """.aup2 を組んだエンジン。作業の記録（_out/<名前>/<名前>.<エンジン>.json）の out がこの .aup2 のときだけ。"""
    for k in MAKERS:
        p = config.out_dir() / aup2.stem / f"{aup2.stem}.{k}.json"
        try:
            d = json.loads(p.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and isinstance(d.get("out"), str) and d["out"] and norm(d["out"]) == norm(aup2):
            return k
    return None


def append(mp4: Path, aup2: Path, aup2_sha: str, by: str) -> str | None:
    """書き出しを記録する。記録できなくても書き出しは止めず、理由を返す（記録の無い mp4 は投稿のあとも消えない）。"""
    try:
        p = log_path()
        rec = {"at": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "by": by, "file": str(mp4.resolve()),
               "bytes": mp4.stat().st_size, "sha256": sha256(mp4), "aup2": str(aup2.resolve()), "aup2_sha256": aup2_sha,
               "made_by": made_by(aup2)}
        p.parent.mkdir(parents=True, exist_ok=True)
        with filelock.guard(p, p.name + ".lock"):
            with p.open("a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except (RyousanError, OSError) as e:
        return f"書き出しの記録を残せませんでした（{e}）。この mp4 は、投稿のあとに自動では消しません"
    return None


def read() -> list[dict]:
    """読めない行は飛ばす（記録の無い mp4 と同じ扱いになり、消えない）。"""
    try:
        lines = log_path().read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict) and all(isinstance(d.get(k), str) and d[k] for k in ("at", "file", "sha256", "aup2")):
            out.append(d)
    return out


def find(entries: list[dict], file, digest: str) -> dict | None:
    key = norm(file)
    return next((e for e in reversed(entries) if e["sha256"] == digest and norm(e["file"]) == key), None)
