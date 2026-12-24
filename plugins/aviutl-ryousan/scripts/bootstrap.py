"""量産エンジンの venv を作り、依存を入れる（setup スキルが PC に入っている Python で呼ぶ。YMM4 版 P21）。

使い方: python bootstrap.py --data <${CLAUDE_PLUGIN_DATA}>

- venv は <data>/venv に作る。プラグインのフォルダ（版ごとに消えるキャッシュ）の中は断る。
- 印（<data>/venv/aviutl-ryousan-venv.json）に lock の sha256 と Python の版を持ち、同じで依存が import できれば作り直さない。
- yt-dlp（タイトル案で使う）は lock に入れず、流すたびに venv へ最新を入れる（YMM4 版 P42）。入らなくても注意にとどめる。
- 標準ライブラリだけで書く（venv を作る前に動かすため）。
終了コード: 0 = 使える（yt-dlp だけ入らないときも 0）、1 = 使えない（理由と直し方を出す）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
LOCK = PLUGIN_ROOT / "engine" / "requirements.lock.txt"
STAMP = "aviutl-ryousan-venv.json"
MIN_PY = (3, 11)
CHECKED_PY = (3, 12)
IMPORTS = "import jsonschema, referencing, PIL, numpy, cv2, faster_whisper"  # 部品が増えたら、その import をここに足す（入っているかの確かめ）
YTDLP_SPEC = "yt-dlp"


class Fail(Exception):
    pass


def venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def lock_sha(lock: Path) -> str:
    return hashlib.sha256(lock.read_bytes()).hexdigest()


def check_python(ver: tuple[int, int, int] = tuple(sys.version_info[:3])) -> str | None:
    """使えない版なら Fail。3.12 以外なら注意の文を返す。"""
    if tuple(ver[:2]) < MIN_PY:
        raise Fail(f"Python {'.'.join(map(str, ver))} は古すぎます（{MIN_PY[0]}.{MIN_PY[1]} 以上が要る）。"
                   f"https://www.python.org/downloads/ から 3.12 を入れてください")
    if tuple(ver[:2]) != CHECKED_PY:
        return f"Python {'.'.join(map(str, ver))} は確かめていない版です（確かめたのは 3.12）"
    return None


def resolve_data(raw: str, plugin_root: Path = PLUGIN_ROOT) -> Path:
    if not raw.strip() or "${" in raw:
        raise Fail(f"データの置き場所が渡されていません（{raw!r}）。スキルの本文の ${{CLAUDE_PLUGIN_DATA}} を渡してください")
    data = Path(raw).resolve()
    root = plugin_root.resolve()
    if data == root or root in data.parents:
        raise Fail(f"venv をプラグインのフォルダの中（{data}）には作りません。更新のたびに消えるためです")
    return data


def read_stamp(venv: Path) -> dict | None:
    try:
        return json.loads((venv / STAMP).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def imports_ok(py: Path) -> bool:
    if not py.is_file():
        return False
    r = subprocess.run([str(py), "-c", IMPORTS], capture_output=True)
    return r.returncode == 0


def is_current(venv: Path, sha: str) -> bool:
    st = read_stamp(venv)
    return bool(st) and st.get("lock_sha256") == sha and st.get("python") == sys.version.split()[0] \
        and imports_ok(venv_python(venv))


def _run(cmd: list[str], what: str) -> None:
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        tail = "\n".join(ln[:300] for ln in (r.stdout + r.stderr).strip().splitlines()[-15:])
        raise Fail(f"{what}に失敗しました（終了コード {r.returncode}）:\n{tail}")


def ensure(data: Path, lock: Path = LOCK, python: str = sys.executable) -> tuple[str, Path]:
    """("既にある" | "作った" | "入れ直した", venv の python)。"""
    if not lock.is_file():
        raise Fail(f"依存の一覧がありません: {lock}")
    venv = data / "venv"
    sha = lock_sha(lock)
    if is_current(venv, sha):
        return "既にある", venv_python(venv)
    if venv.exists() and not (venv / "pyvenv.cfg").is_file():
        raise Fail(f"{venv} は venv ではないフォルダです。消さずに止めました（中を確かめて、要らなければ消してください）")
    how = "入れ直した" if (venv / "pyvenv.cfg").is_file() else "作った"
    data.mkdir(parents=True, exist_ok=True)
    if not venv_python(venv).is_file():
        _run([python, "-m", "venv", str(venv)], "venv の作成")
    py = venv_python(venv)
    if not py.is_file():
        raise Fail(f"venv に python がありません: {py}")
    _run([str(py), "-m", "pip", "install", "--disable-pip-version-check", "--no-input", "-r", str(lock)], "依存の導入")
    if not imports_ok(py):
        raise Fail(f"依存を入れましたが import できません（{IMPORTS}）")
    (venv / STAMP).write_text(json.dumps({"lock_sha256": sha, "python": sys.version.split()[0]}, indent=2) + "\n",
                              encoding="utf-8")
    return how, py


def installed_version(py: Path, dist: str) -> str | None:
    r = subprocess.run([str(py), "-c", f"import importlib.metadata as m; print(m.version({dist!r}))"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def ensure_ytdlp(py: Path) -> str:
    """venv の yt-dlp を最新に上げ、結果の 1 文を返す。失敗は Fail（venv の残りには触れない）。

    YouTube の変更で古い版はすぐ取れなくなるので版は固定しない。依存は持たない（lock の部品を動かさない）ので
    --no-deps を付ける。ネットが無いときに pip が長く粘らないよう、待ちと取り直しを短くする。"""
    before = installed_version(py, "yt-dlp")
    _run([str(py), "-m", "pip", "install", "--disable-pip-version-check", "--no-input", "--upgrade", "--no-deps",
          "--timeout", "20", "--retries", "1", YTDLP_SPEC], "yt-dlp の導入")
    after = installed_version(py, "yt-dlp")
    if not after:
        raise Fail("yt-dlp を入れましたが版が読めません")
    if before is None:
        return f"yt-dlp {after} を入れた"
    return f"yt-dlp {after} は最新のまま" if before == after else f"yt-dlp を {before} → {after} に上げた"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="量産エンジンの venv を作り、依存を入れる")
    ap.add_argument("--data", required=True, help="${CLAUDE_PLUGIN_DATA}（更新しても消えないプラグインのデータの場所）")
    a = ap.parse_args(argv)
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    try:
        note = check_python()
        data = resolve_data(a.data)
        how, py = ensure(data)
    except Fail as e:
        print(f"NG: {e}", file=sys.stderr)
        return 1
    print(f"OK: Python {sys.version.split()[0]}（{sys.executable}）")
    if note:
        print(f"注意: {note}")
    print(f"OK: venv は{how}: {py}")
    try:
        print(f"OK: {ensure_ytdlp(py)}（venv。タイトル案で使う）")
    except Fail as e:
        print(f"注意: yt-dlp を入れられませんでした。量産はできますが、タイトル案の参考が取れません。"
              f"ネットにつながってから、もう一度 setup してください。\n{e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
