"""点検。結果を `| 項目 | 結果 | 中身 | 直し方 |` の表で出し、NG があれば終了コード 1。

使い方: python -m src.doctor [--json]
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from . import aviutl, config
from .voice import voices
from .voice.engines import aquestalk_presets, ping
from .errors import RyousanError

OK, WARN, NG = "OK", "注意", "NG"
MIN_PY = (3, 10)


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
        return Row("Python", NG, s, "Python 3.12 を入れる（3.10 以上）")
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
    names = ", ".join(meta.get("name") or d.name for d, meta in found)
    return [Row("素材パック", OK, f"{len(found)} 個（{names}）")]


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


def run() -> list[Row]:
    rows = [check_python()]
    dir_rows, ws, pk = check_dirs()
    rows += dir_rows
    rows += check_packs(pk)
    rows += check_voices(ws, pk)
    rows += check_aviutl()
    rows += check_mcp()
    rows += check_tools()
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
