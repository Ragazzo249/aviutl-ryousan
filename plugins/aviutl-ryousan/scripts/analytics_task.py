"""再生数の記録を毎日動かすタスク（Windows のタスクスケジューラ）の登録・点検・実行・解除（setup の「再生数の記録」が呼ぶ。YMM4 版 P99）。

使い方:
  python analytics_task.py register --data <${CLAUDE_PLUGIN_DATA}> --workspace <作業フォルダ> --packs <素材パックのフォルダ> [--time 07:30]
  python analytics_task.py status --data <${CLAUDE_PLUGIN_DATA}>
  python analytics_task.py run --data <${CLAUDE_PLUGIN_DATA}>       タスクが毎日呼ぶ（手で 1 回流してもよい）
  python analytics_task.py unregister

- タスクは 1 つ（名前 aviutl-ryousan-analytics-snapshot）。ログオン中のこの利用者で、毎日決まった時刻に、逃したら次に起動したときに流す。
- タスクが呼ぶのは <data>/analytics_task.py（このファイルの写し。プラグインのキャッシュは版ごとに消えるため）で、
  流すたびに `claude plugin list --json` で入れ済みの版の場所を引き（引けなければ登録したときの場所）、
  venv の Python で `python -m src.analytics snapshot` を呼ぶ。出力は作業フォルダの analytics/snapshot.log に足す。
- Claude は呼ばない（費用はかからない）。認証の要らない yt-dlp が本線で、認証が生きていれば Data API・Analytics API で補う。
- 標準ライブラリだけで書く。
終了コード: 0 = 済み、1 = できない（理由と直し方を出す）、2 = status で、まだ登録していない。
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True

TASK_NAME = "aviutl-ryousan-analytics-snapshot"
PLUGIN_NAME = "aviutl-ryousan"
CONFIG = "analytics_task.json"
SCRIPT = "analytics_task.py"
LOG = "snapshot.log"
LOG_KEEP_LINES = 3000
CREATE_NO_WINDOW = 0x08000000
PLUGIN_ROOT = Path(__file__).resolve().parent.parent
HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")

# 値は環境変数で渡す（日本語のパスを PowerShell の文字列に埋めると、引用とコードページで壊れうる）
PS_REGISTER = r"""
$ErrorActionPreference = 'Stop'
$arg = '"' + $env:T_SCRIPT + '" run --data "' + $env:T_DATA + '"'
$a = New-ScheduledTaskAction -Execute $env:T_EXE -Argument $arg -WorkingDirectory $env:T_DATA
$t = New-ScheduledTaskTrigger -Daily -At $env:T_TIME
$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 30)
Register-ScheduledTask -TaskName $env:T_NAME -Action $a -Trigger $t -Settings $s -Description $env:T_DESC -Force | Out-Null
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::Out.Write('ok')
"""
PS_STATUS = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$t = Get-ScheduledTask -TaskName $env:T_NAME -ErrorAction SilentlyContinue
if (-not $t) { [Console]::Out.Write('{"registered": false}'); exit 0 }
$i = Get-ScheduledTaskInfo -TaskName $env:T_NAME
$o = [ordered]@{ registered = $true; state = [string]$t.State; execute = [string]$t.Actions[0].Execute;
  arguments = [string]$t.Actions[0].Arguments;
  last_run = $(if ($i.LastRunTime) { $i.LastRunTime.ToString('s') } else { '' });
  last_result = [int64]$i.LastTaskResult;
  next_run = $(if ($i.NextRunTime) { $i.NextRunTime.ToString('s') } else { '' }) }
[Console]::Out.Write(($o | ConvertTo-Json -Compress))
"""
PS_UNREGISTER = r"""
$ErrorActionPreference = 'Stop'
$t = Get-ScheduledTask -TaskName $env:T_NAME -ErrorAction SilentlyContinue
if ($t) { Unregister-ScheduledTask -TaskName $env:T_NAME -Confirm:$false; [Console]::Out.Write('removed') } else { [Console]::Out.Write('none') }
"""


class Fail(Exception):
    pass


def resolve_data(raw: str) -> Path:
    if not (raw or "").strip() or "${" in raw:
        raise Fail(f"データの置き場所が渡されていません（{raw!r}）。スキルの本文の ${{CLAUDE_PLUGIN_DATA}} を渡してください")
    data = Path(raw).resolve()
    if not (PLUGIN_ROOT / "engine" / "src").is_dir():  # データの置き場所へ写した脚本（タスクが呼ぶもの）
        return data
    if data == PLUGIN_ROOT or PLUGIN_ROOT in data.parents:
        raise Fail(f"データの置き場所がプラグインのフォルダの中です（{data}）。更新のたびに消えるので使いません")
    return data


def _folder(raw: str, what: str) -> Path:
    if not (raw or "").strip() or "${" in raw:
        raise Fail(f"{what}が設定されていません（setup の 1 の案内で入れてください）")
    p = Path(raw)
    if not p.is_absolute() or not p.is_dir():
        raise Fail(f"{what}が見つかりません: {raw}")
    return p


def powershell(script: str, env: dict) -> str:
    if sys.platform != "win32":
        raise Fail("タスクスケジューラは Windows だけで使います")
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded], env={**os.environ, **env},
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=120, creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Fail(f"PowerShell を動かせませんでした（{e}）") from None
    out = r.stdout.decode("utf-8", "replace").strip()
    if r.returncode != 0:
        err = r.stderr.decode("utf-8", "replace").strip() or r.stderr.decode("cp932", "replace").strip()
        raise Fail(f"タスクスケジューラの操作に失敗しました: {err[-400:]}")
    return out


def task_env(data: Path, time: str = "07:30") -> dict:
    return {"T_NAME": TASK_NAME, "T_EXE": str(data / "venv" / "Scripts" / "pythonw.exe"), "T_SCRIPT": str(data / SCRIPT),
            "T_DATA": str(data), "T_TIME": time,
            "T_DESC": "ymm4-ryousan: YouTube のショートの再生数を毎日記録する（Claude は呼ばない。解除は setup で）"}


def register(data: Path, workspace: Path, packs: Path, time: str, plugin_root: Path = PLUGIN_ROOT) -> dict:
    if not HHMM.match(time):
        raise Fail(f"時刻は HH:MM で書いてください: {time!r}")
    exe = data / "venv" / "Scripts" / "pythonw.exe"
    if not exe.is_file():
        raise Fail(f"venv の pythonw.exe がありません: {exe}。先に setup の 3 で venv を作ってください")
    if not (plugin_root / "engine" / "src" / "analytics.py").is_file():
        raise Fail(f"このプラグインに再生数の分析がありません: {plugin_root}")
    shutil.copyfile(Path(__file__), data / SCRIPT)
    cfg = {"plugin_root": str(plugin_root), "workspace_dir": str(workspace), "packs_dir": str(packs), "time": time,
           "registered_at": dt.datetime.now().astimezone().isoformat(timespec="seconds")}
    (data / CONFIG).write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    h, m = HHMM.match(time).groups()
    powershell(PS_REGISTER, task_env(data, f"{int(h):02d}:{m}"))
    return cfg


def status(data: Path) -> dict:
    st = json.loads(powershell(PS_STATUS, task_env(data)) or "{}")
    cfg = read_config(data)
    st["config"] = cfg
    if cfg:
        log = Path(cfg["workspace_dir"]) / "analytics" / LOG
        st["log"] = str(log)
        st["last_log"] = _last_entry(log)
    return st


def read_config(data: Path) -> dict | None:
    try:
        return json.loads((data / CONFIG).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _last_entry(log: Path) -> str | None:
    try:
        lines = log.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    heads = [ln for ln in lines if ln.startswith("== ")]
    return heads[-1][3:] if heads else None


def _claude() -> str | None:
    exe = shutil.which("claude")
    if exe:
        return exe
    home = Path.home() / ".local" / "bin" / "claude.exe"
    return str(home) if home.is_file() else None


def installed_root(command: list[str] | None = None) -> Path | None:
    if command is None:
        exe = _claude()
        if not exe:
            return None
        command = [exe]
    try:
        r = subprocess.run([*command, "plugin", "list", "--json"], capture_output=True, timeout=60, stdin=subprocess.DEVNULL,
                           creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        entries = json.loads(r.stdout.decode("utf-8", "replace"))
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    for e in entries if isinstance(entries, list) else []:
        if str(e.get("id", "")).split("@")[0] == PLUGIN_NAME and e.get("enabled", True):
            root = Path(str(e.get("installPath", "")))
            if (root / "engine" / "src" / "analytics.py").is_file():
                return root
    return None


def plugin_root_for(cfg: dict, command: list[str] | None = None) -> Path:
    root = installed_root(command)
    if root is None:
        recorded = Path(cfg.get("plugin_root") or "")
        if (recorded / "engine" / "src" / "analytics.py").is_file():
            root = recorded
    if root is None:
        raise Fail("入れ済みのプラグインが見つかりません。Claude Code で「setup して」と言って、タスクを登録し直してください")
    return root


def append_log(log: Path, text: str) -> None:
    log.parent.mkdir(parents=True, exist_ok=True)
    old = log.read_text(encoding="utf-8").splitlines() if log.is_file() else []
    lines = (old + text.rstrip("\n").splitlines())[-LOG_KEEP_LINES:]
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(data: Path, command: list[str] | None = None) -> int:
    cfg = read_config(data)
    if not cfg:
        raise Fail(f"タスクの設定がありません（{data / CONFIG}）。setup の「再生数の記録」で登録し直してください")
    log = Path(cfg["workspace_dir"]) / "analytics" / LOG
    now = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    try:
        root = plugin_root_for(cfg, command)
    except Fail as e:
        append_log(log, f"== {now} rc=1\n{e}")
        raise
    env = {**os.environ, "CLAUDE_PLUGIN_OPTION_WORKSPACE_DIR": cfg["workspace_dir"],
           "CLAUDE_PLUGIN_OPTION_PACKS_DIR": cfg["packs_dir"], "CLAUDE_PLUGIN_DATA": str(data),
           "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}
    for k in ("AVIUTL_RYOUSAN_CONFIG",):
        env.pop(k, None)
    py = data / "venv" / "Scripts" / "python.exe"
    try:
        r = subprocess.run([str(py), "-m", "src.analytics", "snapshot"], cwd=str(root / "engine"), env=env, capture_output=True,
                           stdin=subprocess.DEVNULL, timeout=1500, creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        out = (r.stdout + r.stderr).decode("utf-8", "replace")
        rc = r.returncode
    except (OSError, subprocess.TimeoutExpired) as e:
        out, rc = f"記録を流せませんでした（{e}）", 1
    append_log(log, f"== {now} rc={rc} 版の場所 {root}\n{out}")
    print(out.strip())
    return rc


def unregister() -> str:
    return powershell(PS_UNREGISTER, {"T_NAME": TASK_NAME})


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="再生数の記録を毎日動かすタスクの登録・点検・実行・解除")
    sub = ap.add_subparsers(dest="cmd", required=True)
    rg = sub.add_parser("register")
    rg.add_argument("--data", required=True)
    rg.add_argument("--workspace", required=True)
    rg.add_argument("--packs", required=True)
    rg.add_argument("--time", default="07:30")
    for name in ("status", "run"):
        sub.add_parser(name).add_argument("--data", required=True)
    sub.add_parser("unregister")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "unregister":
            print("OK: タスクを外しました" if unregister() == "removed" else "OK: タスクはもともとありません")
            return 0
        data = resolve_data(a.data)
        if a.cmd == "register":
            cfg = register(data, _folder(a.workspace, "作業フォルダ"), _folder(a.packs, "素材パックのフォルダ"), a.time)
            print(f"OK: タスク {TASK_NAME} を登録した（毎日 {cfg['time']}。逃したら次に PC を起動したときに流す）。"
                  f"記録の出力は {Path(cfg['workspace_dir']) / 'analytics' / LOG}")
            return 0
        if a.cmd == "status":
            st = status(data)
            print(json.dumps(st, ensure_ascii=False, indent=2))
            return 0 if st.get("registered") else 2
        return run(data)
    except Fail as e:
        print(f"NG: {e}")
        if a.cmd == "run":  # タスクは画面を出さないので、止まった理由を残す
            try:
                d = Path(a.data)
                cfg = read_config(d) or {}
                log = Path(cfg["workspace_dir"]) / "analytics" / LOG if cfg.get("workspace_dir") else d / LOG
                if not str(e).startswith("入れ済みのプラグインが見つかりません"):  # それは run の中で残した
                    when = dt.datetime.now().astimezone().isoformat(timespec="seconds")
                    append_log(log, f"== {when} rc=1\nNG: {e}")
            except OSError:
                pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
