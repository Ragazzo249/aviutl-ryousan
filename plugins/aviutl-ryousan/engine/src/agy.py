"""Gemini（agy）を呼ぶ。任意の依存（参考ショートの判定）。

YMM4 版では bgm_similar の中にあった部分を、参考ショート探しと BGM で共に使うので分けた（決定 P27）。BGM は使わなくなった（決定 P30）。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

AGY_MODEL = "gemini-4-neon-high"
AGY_TIMEOUT_SEC = 600
AGY_MODELS_TIMEOUT_SEC = 60


def find_agy() -> str | None:
    p = shutil.which("agy")
    if p:
        return p
    base = os.environ.get("LOCALAPPDATA")
    for name in ("agy.exe", "agy.cmd", "agy"):
        q = Path(base or "") / "agy" / "bin" / name
        if base and q.is_file():
            return str(q)
    return None


def agy_availability(model: str = AGY_MODEL) -> tuple[str | None, str]:
    """(agy のパス, 理由)。使えないときパスは None。agy の出力は理由に入れない（認証の情報が混ざりうる）。"""
    agy = find_agy()
    if not agy:
        return None, "agy が見つからない（PATH にも %LOCALAPPDATA%\\agy\\bin にも無い）"
    try:
        r = subprocess.run([agy, "models"], capture_output=True, timeout=AGY_MODELS_TIMEOUT_SEC, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return None, f"agy models が {AGY_MODELS_TIMEOUT_SEC} 秒で終わらない"
    except OSError as e:
        return None, f"agy を起動できない（{e.__class__.__name__}）"
    if r.returncode != 0:
        return None, f"agy models が失敗（終了コード {r.returncode}。認証が切れていれば agy を一度起動してログイン）"
    names = {ln.split("\t")[0].strip() for ln in r.stdout.decode("utf-8", "replace").splitlines()}
    if model not in names:
        return None, f"agy models に {model} が無い（契約か認証を確かめる）"
    return agy, "使える"


def run_agy(agy: str, folder: Path, text: str, model: str = AGY_MODEL) -> tuple[str | None, str]:
    """(応答の本文, 失敗の理由)。成功なら理由は空。"""
    cmd = [agy, "-p", text, "--model", model, "--print-timeout", f"{AGY_TIMEOUT_SEC}s", "--output-format", "stream-json"]
    try:
        r = subprocess.run(cmd, cwd=folder, capture_output=True, timeout=AGY_TIMEOUT_SEC + 60, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return None, "時間切れ"
    except OSError as e:
        return None, f"agy を起動できない（{e.__class__.__name__}）"
    result, deltas = None, []
    for ln in r.stdout.decode("utf-8", "replace").splitlines():
        try:
            x = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(x, dict):
            continue
        if x.get("event") == "result":
            result = x.get("result") or {}
        d = (x.get("step_update") or {}).get("text_delta")
        if d:
            deltas.append(d)
    if r.returncode != 0:
        return None, f"agy が失敗（終了コード {r.returncode}）"
    if result is None:
        return None, "agy の結果が無い"
    if result.get("status") != "SUCCESS":
        return None, f"agy の結果が {result.get('status')}"
    return result.get("response") or "".join(deltas), ""
