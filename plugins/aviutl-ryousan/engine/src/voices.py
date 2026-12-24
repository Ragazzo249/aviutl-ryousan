"""キャラごとの声の一覧・試しの読み上げ・VOICEVOX 互換の話者の一覧（決定 P10）。

使い方:
  python -m src.voices list [--json]
  python -m src.voices say <キャラ> <文> [--out <wav>]
  python -m src.voices speakers [--engine voicevox]
  python -m src.voices presets [--engine aquestalk]
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from . import config
from .errors import RyousanError
from .voice import VoiceError, engine_table, voices
from .voice.engines import aquestalk_presets, ping, voicevox_speakers
from .voice.synth import line_wav

TRY_DIR = Path("_out") / "voices_try"


def load():
    ws = config.workspace_dir()
    local = config.local_voices(ws)
    return ws, local, voices(config.packs(), local)


def _engine(local: dict, name: str, want: str) -> dict:
    all_engines = engine_table(local)
    if name not in all_engines:
        raise VoiceError(f"声のソフト {name!r} を知りません（使えるもの: {', '.join(all_engines)}）")
    e = all_engines[name]
    if e["type"] != want:
        raise VoiceError(f"{name} は {want} の形の声のソフトではありません（{e['type']}）")
    return e


def cmd_list(a) -> int:
    _ws, local, vs = load()
    rows = []
    for ch, v in vs.items():
        ok, detail = ping(v.engine_name, v.engine)
        params = ", ".join(f"{k}={x}" for k, x in v.spec.items() if k != "engine")
        rows.append({"character": ch, "engine": v.engine_name, "params": params, "source": v.source,
                     "credit": v.credit or "", "ready": ok, "detail": detail})
    if a.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        print("声の決まったキャラがいません（パックの pack.json か作業フォルダの voices.json の characters に書く）")
        return 0
    print("| キャラ | 声のソフト | 設定 | 決めた場所 | クレジット | 使えるか |\n|---|---|---|---|---|---|")
    for r in rows:
        print(f"| {r['character']} | {r['engine']} | {r['params']} | {r['source']} | {r['credit']} | "
              f"{'OK' if r['ready'] else 'NG: ' + r['detail']} |")
    return 0


def cmd_say(a) -> int:
    ws, _local, vs = load()
    if a.character not in vs:
        raise VoiceError(f"キャラ {a.character!r} の声が決まっていません（いるキャラ: {', '.join(vs) or 'なし'}）")
    wav, sec, made = line_wav(vs[a.character], a.text, ws / TRY_DIR)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(wav, a.out)
        wav = Path(a.out)
    print(f"{wav}\t{sec:.3f} 秒\t{'作った' if made else '作り済みを使った'}")
    return 0


def cmd_speakers(a) -> int:
    _ws, local, _ = load()
    for s in voicevox_speakers(_engine(local, a.engine, "voicevox")):
        print(f"{s['id']}\t{s['speaker']}\t{s['style']}")
    return 0


def cmd_presets(a) -> int:
    _ws, local, _ = load()
    names = aquestalk_presets(_engine(local, a.engine, "aquestalk"))
    if names is None:
        raise VoiceError("AquesTalkPlayer.preset を読めません（AquesTalkPlayer.exe の場所を確かめてください）")
    print("\n".join(names))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="キャラごとの声")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("say")
    p.add_argument("character")
    p.add_argument("text")
    p.add_argument("--out")
    p = sub.add_parser("speakers")
    p.add_argument("--engine", default="voicevox")
    p = sub.add_parser("presets")
    p.add_argument("--engine", default="aquestalk")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        return {"list": cmd_list, "say": cmd_say, "speakers": cmd_speakers, "presets": cmd_presets}[a.cmd](a)
    except RyousanError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
