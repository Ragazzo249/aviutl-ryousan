"""Minecraft Java 版のゲームファイルから効果音を取り出し、効果音のカタログを作る（YMM4 版から写した。決定 P26）。

- 取り出し元: `%APPDATA%\\.minecraft\\assets`。index（`indexes/<id>.json`）が `minecraft/sounds/...ogg` と
  ハッシュの対応を持ち、実体は `objects/<先頭2桁>/<ハッシュ>` にある。手元にある index のうち、
  一番新しい版（`versions/*/*.json` の releaseTime）が使うものを選ぶ。
- 音楽（`music/`）とレコード（`records/`）はゲーム外での使用に制限があるので取り出さない。
- 取り出した音は作業フォルダの `minecraft_sounds/`（src.config）に、`sounds/` 以下の構成のまま置く。
  2 回目以降は、同じ中身（sha1）のファイルを飛ばして差分だけ写す。
- カタログ（同じフォルダの `minecraft_sounds.json`）は名前・パス・長さ・分類・日本語の説明を持つ。説明はゲームの
  字幕（`sounds.json` の subtitle → `lang/ja_jp.json`）から作る。find で探し、出たファイルを親の `.aup2` に置く。
- Mojang の音なので、素材パックには写さない。親に置いた音は、フォーマットの登録（src.format_register promote）で
  `${MC_SOUNDS}\…` に書き直り、受け取った人が各自で取り出したものを指す。

使い方: python -m src.mc_sounds                 （取り出してカタログを書く）
        python -m src.mc_sounds find ゾンビ      （カタログから説明・名前で探す）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import sys
from pathlib import Path

from . import config
from .console import utf8_console
from .errors import RyousanError

CATALOG_NAME = "minecraft_sounds.json"
EXCLUDED = ("music", "records")
PREFIX = "minecraft/sounds/"

# 字幕が無い音の説明に使う、分類（sounds/ の 1 段目）の日本語
CATEGORY_JA = {
    "ambient": "環境音", "block": "ブロック", "damage": "ダメージ", "dig": "採掘", "enchant": "エンチャント",
    "entity": "エンティティ", "event": "イベント", "fire": "火", "fireworks": "花火", "item": "アイテム",
    "liquid": "液体", "minecart": "トロッコ", "mob": "モブ", "note": "音符ブロック", "portal": "ポータル",
    "random": "その他", "step": "足音", "tile": "ブロック", "ui": "UI",
}


def find_minecraft(path: str | Path | None = None) -> Path:
    if path:
        mc = Path(path)
    else:
        appdata = os.environ.get("APPDATA")
        if not appdata:
            raise RyousanError("APPDATA が設定されていないので .minecraft の場所が分かりません（--minecraft で指定）")
        mc = Path(appdata) / ".minecraft"
    if not (mc / "assets" / "indexes").is_dir():
        raise RyousanError(f"Minecraft Java 版のゲームファイルが見つかりません: {mc}\\assets\\indexes"
                             "（ランチャーで一度ゲームを起動するか、--minecraft で .minecraft の場所を指定）")
    return mc


def pick_index(mc: Path) -> tuple[str, str | None]:
    """手元にある index のうち、一番新しい版が使うもの。(index の id, その index を使う一番新しい版)。"""
    have = {p.stem for p in (mc / "assets" / "indexes").glob("*.json")}
    if not have:
        raise RyousanError(f"index がありません: {mc}\\assets\\indexes")
    newest: dict[str, tuple[str, str]] = {}
    for p in (mc / "versions").glob("*/*.json"):
        try:
            v = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        idx, rt = (v.get("assetIndex") or {}).get("id") or v.get("assets"), v.get("releaseTime") or ""
        if idx in have and (idx not in newest or rt > newest[idx][0]):
            newest[idx] = (rt, v.get("id"))
    if newest:
        idx = max(newest, key=lambda k: newest[k][0])
        return idx, newest[idx][1]
    # 版の情報が無ければ id の数の大きい方（数でない id は後回し）
    idx = max(have, key=lambda k: (k.isdigit(), int(k) if k.isdigit() else 0, k))
    return idx, None


def load_index(mc: Path, index_id: str) -> dict:
    return json.loads((mc / "assets" / "indexes" / f"{index_id}.json").read_text(encoding="utf-8"))["objects"]


def object_path(mc: Path, h: str) -> Path:
    return mc / "assets" / "objects" / h[:2] / h


def sound_entries(objects: dict) -> dict[str, dict]:
    """{sounds/ 以下の相対パス: index の項目}。音楽とレコードは除く。"""
    out = {}
    for k, v in objects.items():
        if k.startswith(PREFIX) and k.endswith(".ogg"):
            rel = k[len(PREFIX):]
            if rel.split("/", 1)[0] not in EXCLUDED:
                out[rel] = v
    return dict(sorted(out.items()))


def _sha1(p: Path) -> str:
    return hashlib.sha1(p.read_bytes()).hexdigest()


def extract(mc: Path, entries: dict[str, dict], out_dir: Path) -> dict:
    """差分だけ写す。中身が同じファイルは飛ばし、違うファイルは書き直す。"""
    stat = {"copied": [], "skipped": 0, "missing": [], "bytes": 0}
    for rel, v in entries.items():
        src, dst = object_path(mc, v["hash"]), out_dir / rel
        if not src.exists():
            stat["missing"].append(rel)
            continue
        stat["bytes"] += v["size"]
        if dst.exists() and dst.stat().st_size == v["size"] and _sha1(dst) == v["hash"]:
            stat["skipped"] += 1
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_suffix(".ogg.part")
        shutil.copyfile(src, tmp)
        os.replace(tmp, dst)
        stat["copied"].append(rel)
    return stat


# --- 長さ ---
def ogg_sec(path: str | Path) -> float:
    """Ogg Vorbis の長さ（最後のページの granule position ÷ サンプルレート）。"""
    data = Path(path).read_bytes()
    if data[:4] != b"OggS":
        raise RyousanError(f"Ogg ではありません: {path}")
    head = data[27 + data[26]:]  # 最初のページの本体（Vorbis の識別ヘッダ）
    if head[:7] != b"\x01vorbis":
        raise RyousanError(f"Ogg Vorbis ではありません: {path}")
    rate = struct.unpack_from("<I", head, 12)[0]
    last = data.rfind(b"OggS")
    granule = struct.unpack_from("<q", data, last + 6)[0]
    if rate <= 0 or granule < 0:
        raise RyousanError(f"Ogg の長さが読めません: {path}")
    return round(granule / rate, 6)


# --- 説明 ---
def _tokens(s: str) -> set[str]:
    return {t for t in (re.sub(r"\d+$", "", x) for x in re.split(r"[./_]", s)) if t}


def sound_events(sounds_json: dict) -> dict[str, list[tuple[str, str | None]]]:
    """{音のパス（.ogg なし）: [(イベント名, 字幕のキー)]}。"""
    out: dict[str, list] = {}
    for ev, v in sounds_json.items():
        for s in v.get("sounds", []):
            if isinstance(s, dict):
                if s.get("type") == "event":
                    continue
                s = s["name"]
            s = s.split(":", 1)[-1]
            out.setdefault(s, []).append((ev, v.get("subtitle")))
    return out


def _object_name(event: str, lang: dict) -> str | None:
    """イベント名（block.grass.step）から、対象の日本語名（草）。"""
    parts = event.split(".")
    if len(parts) < 3:
        return None
    for kind in (parts[0], "block", "entity", "item"):
        name = lang.get(f"{kind}.minecraft.{parts[1]}")
        if name:
            return name
    return None


def describe(rel: str, events: list[tuple[str, str | None]], lang: dict) -> tuple[str, str, list[str]]:
    """(日本語の説明, 出どころ "subtitle" / "path", ほかのイベントの字幕)。

    字幕のあるイベントのうち、名前が音のパスと一番重なるもの（同点なら短い名前）の字幕を使う。
    「足音」のような汎用の字幕（subtitles.*.generic.*）には対象の名前を添える。
    """
    stem = rel[:-4] if rel.endswith(".ogg") else rel
    toks = _tokens(stem)
    subs = [(ev, sub) for ev, sub in events if sub and lang.get(sub)]
    if subs:
        def text_of(ev, sub):
            obj = _object_name(ev, lang) if ".generic." in sub else None
            return f"{lang[sub]}（{obj}）" if obj else lang[sub]

        ranked = sorted(subs, key=lambda es: (-len(toks & _tokens(es[0])), len(es[0]), es[0]))
        texts = list(dict.fromkeys(text_of(ev, sub) for ev, sub in ranked))
        return texts[0], "subtitle", texts[1:]
    parts = stem.split("/")
    names = [lang.get(f"{k}.minecraft.{p}") for p in parts[1:-1] for k in ("block", "entity", "item", "biome")]
    name = next((n for n in names if n), None) or "/".join(parts[1:-1])
    label = f"{name}・{parts[-1]}" if name else parts[-1]
    return f"{CATEGORY_JA.get(parts[0], parts[0])}の音（{label}）", "path", []


def build_catalog(mc: Path, index_id: str, version: str | None, objects: dict, entries: dict[str, dict],
                  out_dir: Path, missing: set[str]) -> dict:
    def read_obj(key):
        v = objects.get(key)
        p = object_path(mc, v["hash"]) if v else None
        return json.loads(p.read_text(encoding="utf-8")) if p and p.exists() else {}

    events = sound_events(read_obj("minecraft/sounds.json"))
    lang = read_obj("minecraft/lang/ja_jp.json")
    sounds = {}
    for rel, v in entries.items():
        if rel in missing:
            continue
        name = rel[:-4]
        evs = events.get(name, [])
        desc, src, alt = describe(rel, evs, lang)
        sounds[name] = {"path": rel, "sec": ogg_sec(out_dir / rel), "category": rel.split("/", 1)[0],
                        "desc": desc, "desc_from": src, **({"desc_alt": alt} if alt else {}),
                        "events": sorted({e for e, _ in evs}), "sha1": v["hash"]}
    return {"version": 1, "game": "minecraft_java", "minecraft_version": version, "asset_index": index_id,
            "root": out_dir.as_posix(), "excluded": list(EXCLUDED), "count": len(sounds), "sounds": sounds}


def dump_catalog(cat: dict) -> str:
    """1 音 1 行で書く（差分を読みやすくするため）。"""
    head = {k: v for k, v in cat.items() if k != "sounds"}
    lines = [json.dumps(head, ensure_ascii=False, indent=2)[:-2] + ',\n  "sounds": {']
    body = [f"    {json.dumps(k, ensure_ascii=False)}: {json.dumps(v, ensure_ascii=False)}" for k, v in cat["sounds"].items()]
    return lines[0] + "\n" + ",\n".join(body) + "\n  }\n}\n"


# --- 探す ---
def load_catalog(path: str | Path) -> dict:
    p = Path(path)
    if not p.exists():
        raise RyousanError(f"効果音カタログがありません: {p}（python -m src.mc_sounds で作る）")
    return json.loads(p.read_text(encoding="utf-8"))


def find(cat: dict, words: list[str], limit: int = 40) -> list[tuple[str, dict]]:
    hits = [(k, v) for k, v in cat["sounds"].items()
            if all(w.lower() in f"{k} {v['desc']} {' '.join(v.get('desc_alt', []))} {' '.join(v['events'])}".lower()
                   for w in words)]
    return hits[:limit] if limit else hits


def default_catalog(out_dir: str | Path | None = None) -> Path:
    return Path(out_dir or config.mc_sounds_dir()) / CATALOG_NAME


def run(minecraft=None, out_dir=None, catalog=None) -> dict:
    """out_dir を省くと作業フォルダの minecraft_sounds/、catalog を省くと out_dir の minecraft_sounds.json。"""
    mc = find_minecraft(minecraft)
    index_id, version = pick_index(mc)
    objects = load_index(mc, index_id)
    entries = sound_entries(objects)
    out_dir = Path(out_dir or config.mc_sounds_dir())
    catalog = catalog or default_catalog(out_dir)
    stat = extract(mc, entries, out_dir)
    cat = build_catalog(mc, index_id, version, objects, entries, out_dir, set(stat["missing"]))
    Path(catalog).write_text(dump_catalog(cat), encoding="utf-8", newline="\n")
    return {"minecraft": str(mc), "index": index_id, "version": version, "total": len(entries),
            "written": cat["count"], **stat}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Minecraft Java 版の効果音を取り出し、効果音のカタログを作る")
    ap.add_argument("command", nargs="?", default="extract", choices=["extract", "find"])
    ap.add_argument("words", nargs="*", help="find: 探す語（説明・名前・イベント名。複数はすべて含むもの）")
    ap.add_argument("--minecraft", help="既定は %%APPDATA%%\\.minecraft")
    ap.add_argument("--out", help="取り出し先（既定は作業フォルダの minecraft_sounds）")
    ap.add_argument("--catalog", help=f"カタログ（既定は取り出し先の {CATALOG_NAME}）")
    a = ap.parse_args(argv)
    utf8_console()
    try:
        for opt in ("out", "catalog"):
            if getattr(a, opt) is not None and not str(getattr(a, opt)).strip():
                raise RyousanError(f"--{opt} のパスが空です")
        a.catalog = a.catalog or str(default_catalog(a.out))
        if a.command == "extract":
            a.out = a.out or str(config.mc_sounds_dir())
        if a.command == "find":
            cat = load_catalog(a.catalog)
            hits = find(cat, a.words)
            for k, v in hits:
                print(f"{v['sec']:.3f}s\t{v['desc']}\t{Path(cat['root']) / v['path']}")
            if not hits:
                print(f"{' '.join(a.words)!r} を含む音はカタログにありません")
            return 0
        r = run(a.minecraft, a.out, a.catalog)
    except RyousanError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    print(f"Minecraft Java 版 {r['version'] or '（版は不明）'}（index {r['index']}）: {r['minecraft']}")
    print(f"効果音 {r['total']} 件（music・records を除く）、合計 {r['bytes'] / 1e6:.1f} MB")
    print(f"新しく写した {len(r['copied'])} 件、同じ中身で飛ばした {r['skipped']} 件 → {a.out}")
    if r["missing"]:
        print(f"注意: 実体が無い {len(r['missing'])} 件はカタログに載せません（例: {r['missing'][:3]}）。"
              "ランチャーでその版を起動すると揃います")
    print(f"カタログ {r['written']} 件: {a.catalog}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
