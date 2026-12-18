"""親の `.aup2` の台詞の一覧（台本を書く前に見る）。

使い方: python -m src.lines <親>.aup2 [--scene <シーン名>] [--json]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import aup2, parent
from .errors import RyousanError


def listing(p: parent.Parent) -> list[dict]:
    return [{"line": ln.index + 1, "character": ln.character, "sec": round(ln.start / p.fps, 2),
             "seconds": round((ln.end - ln.start + 1) / p.fps, 2), "captions": ln.caption_texts()}
            for ln in p.lines]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="親の台詞の一覧")
    ap.add_argument("aup2")
    ap.add_argument("--scene")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        p = parent.read(aup2.load(Path(a.aup2)), a.scene)
    except RyousanError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    rows = listing(p)
    if a.json:
        print(json.dumps({"scene": p.scene_name, "fps": p.fps, "lines": rows}, ensure_ascii=False, indent=2))
        return 0
    print(f"シーン: {p.scene_name}（{p.fps:g} fps）\n")
    print("| 行 | キャラ | 始まり（秒） | 声の長さ（秒） | 字幕 |\n|---|---|---|---|---|")
    for r in rows:
        caps = " ／ ".join(c.replace("\n", "⏎").replace("|", "／") for c in r["captions"]) or "（字幕なし）"
        print(f"| {r['line']} | {r['character']} | {r['sec']:g} | {r['seconds']:g} | {caps} |")
    if p.loose_captions:
        print(f"\n台詞と組にならない字幕: {len(p.loose_captions)} 個（文は変わらない）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
