"""素材パックの pack.json の promo（告知の中身。YMM4 版 P232・P247〜P250）。

使い方:
  python -m src.promo check [--pack <名前>]   # pack.json の promo のスキーマと、札でない口（画像・音・録画）のファイルがあるか

告知の中身はチャンネルごとに 1 つなので、チャンネルのパック（config.channel_pack）の pack.json の promo
（schemas/promo.schema.json）に置く。チャンネルの聞き取り（src.interview）が書く。
フォーマットの告知の枠に入れる運び（当て方の promo）は、小ネタの当て方と一緒に段 C6c-2 で写す。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path, PurePosixPath

from . import assets, config, validate
from .console import utf8_console
from .errors import RyousanError

KEY = "promo"
ITEM_KINDS = ("text", "image", "audio", "video")


def of_pack(pack: config.Pack) -> dict | None:
    """パックの promo（無ければ None）。あればスキーマで確かめる。"""
    raw = pack.data.get(KEY)
    if raw is None:
        return None
    validate.check(f"素材パック {pack.name} の {config.PACK_FILE} の {KEY}", raw, "promo")
    return raw


def slot_kind(slot: dict) -> str:
    return next(k for k in ITEM_KINDS if k in slot)


def slot_ref(value: str, where: str, var: str = "PACK") -> str:
    """pack.json からの相対パスは ${PACK}/…（チャンネルのパックが別なら ${CHANNEL}/…）に直す（別の PC でも開けるように）。"""
    if assets.has_var(value):
        return value
    p = value.replace("\\", "/")
    if PurePosixPath(p).is_absolute() or (len(p) > 1 and p[1] == ":"):
        raise RyousanError(f"{where}: ファイルは pack.json からの相対パスか、パスの変数（${{PACK}} など）で書いてください"
                           f"（別の PC で開けないので絶対パスは書けません）: {value}")
    return f"${{{var}}}/{p}"


def check_pack(pack: config.Pack) -> dict:
    promo = of_pack(pack)
    if promo is None:
        return {"ok": True, "pack": pack.name, "promo": None,
                "note": f"{config.PACK_FILE} に promo がありません（告知の枠は親のまま）"}
    ctx = assets.context(lambda: pack.dir)
    errors = []
    for name, slot in promo.get("slots", {}).items():
        kind = slot_kind(slot)
        if kind == "text":
            continue
        where = f"promo.slots.{name}"
        try:
            path = assets.expand(slot_ref(slot[kind], where), ctx, where)
        except (RyousanError, config.ConfigError) as x:
            errors.append(str(x))
            continue
        if not Path(path).is_file():
            errors.append(f"{where}: ファイルがありません: {path}")
    return {"ok": not errors, "pack": pack.name, "promo": promo["name"], "lines": sorted(promo["lines"]),
            "slots": {k: slot_kind(v) for k, v in promo["slots"].items()}, "errors": errors}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m src.promo", description="素材パックの pack.json の promo（告知の中身）を確かめて JSON で出す")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--pack", help="このパック（既定: promo を持つパックすべて）")
    a = ap.parse_args(argv)
    utf8_console()
    try:
        packs = [config.pack_named(a.pack)] if a.pack else [p for p in config.packs() if KEY in p.data]
        rs = [check_pack(p) for p in packs]
        r = {"ok": all(x["ok"] for x in rs), "packs": rs}
    except (RyousanError, config.ConfigError) as e:
        r = {"error": str(e)}
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 1 if "error" in r or not r["ok"] else 0


if __name__ == "__main__":
    sys.exit(main())
