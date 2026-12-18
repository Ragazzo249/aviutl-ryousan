"""キャラごとの声の決め方（決定 P10）。

声の設定は 2 か所にあり、キャラの名前で引く。上が優先:
  1. 作業フォルダの voices.json の characters（この PC だけの差し替え）
  2. 素材パックの pack.json の characters（パックを使う人で共有する）

声のソフト（engine）は名前で選ぶ。組み込みは voicevox・aivisspeech・aquestalk。
voices.json の engines で、組み込みの URL などを変えたり、新しい名前の声のソフトを足したりできる。
type が command の声のソフト（任意のコマンドを流す）は voices.json にしか書けない。
共有のパックにコマンドを書けると、受け取った人の PC で作者の決めたコマンドが動くため。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..errors import RyousanError

TYPES = ("voicevox", "aquestalk", "command")
BUILTIN_ENGINES: dict[str, dict] = {
    "voicevox": {"type": "voicevox", "url": "http://127.0.0.1:50021"},
    "aivisspeech": {"type": "voicevox", "url": "http://127.0.0.1:10101"},
    "aquestalk": {"type": "aquestalk"},
}
ENGINE_KEYS = {"voicevox": {"type", "url", "timeout"},
               "aquestalk": {"type", "exe"},
               "command": {"type", "command", "timeout"}}
SPEC_KEYS = {"voicevox": {"engine", "speaker", "speed", "pitch", "intonation", "volume", "pre", "post"},
             "aquestalk": {"engine", "preset"},
             "command": None}  # command はコマンドの雛形の {名前} に入れるので、何でも受ける
REQUIRED = {"voicevox": ("speaker",), "aquestalk": ("preset",), "command": ()}


class VoiceError(RyousanError):
    pass


@dataclass
class Voice:
    character: str
    engine_name: str
    engine: dict
    spec: dict
    source: str
    credit: str | None = None

    @property
    def type(self) -> str:
        return self.engine["type"]


def engine_table(local: dict) -> dict[str, dict]:
    merged = {k: dict(v) for k, v in BUILTIN_ENGINES.items()}
    for name, e in (local.get("engines") or {}).items():
        if not isinstance(e, dict):
            raise VoiceError(f"voices.json の engines.{name} がオブジェクトではありません")
        base = merged.get(name, {})
        e = {**base, **e}
        t = e.get("type")
        if t not in TYPES:
            raise VoiceError(f"voices.json の engines.{name} の type が不正です: {t!r}（{' / '.join(TYPES)}）")
        unknown = set(e) - ENGINE_KEYS[t]
        if unknown:
            raise VoiceError(f"voices.json の engines.{name} に知らない項目があります: {', '.join(sorted(unknown))}")
        if t == "command":
            cmd = e.get("command")
            if not (isinstance(cmd, list) and cmd and all(isinstance(c, str) for c in cmd)):
                raise VoiceError(f"voices.json の engines.{name}.command は文字列の配列にしてください")
            if not any("{out}" in c for c in cmd):
                raise VoiceError(f"voices.json の engines.{name}.command に出力先の {{out}} がありません")
        merged[name] = e
    return merged


def _check_spec(where: str, spec: dict, all_engines: dict[str, dict]) -> tuple[str, dict]:
    if not isinstance(spec, dict):
        raise VoiceError(f"{where} の voice がオブジェクトではありません")
    name = spec.get("engine")
    if name not in all_engines:
        raise VoiceError(f"{where} の engine {name!r} を知りません（使えるもの: {', '.join(all_engines)}）")
    e = all_engines[name]
    t = e["type"]
    allowed = SPEC_KEYS[t]
    if allowed is not None:
        unknown = set(spec) - allowed
        if unknown:
            raise VoiceError(f"{where} に {name} では使えない項目があります: {', '.join(sorted(unknown))}")
    for k in REQUIRED[t]:
        if k not in spec:
            raise VoiceError(f"{where} に {k} がありません（{name} では必須）")
    if t == "voicevox" and not isinstance(spec["speaker"], int):
        raise VoiceError(f"{where} の speaker は整数にしてください（VOICEVOX のスタイルの ID）")
    return name, e


def _entries(characters, where: str):
    if characters is None:
        return []
    if not isinstance(characters, dict):
        raise VoiceError(f"{where} の characters がオブジェクトではありません")
    return characters.items()


def voices(packs: list[tuple[Path, dict]], local: dict) -> dict[str, Voice]:
    all_engines = engine_table(local)
    out: dict[str, Voice] = {}
    for d, meta in packs:
        pack = meta.get("name") or d.name
        for ch, entry in _entries(meta.get("characters"), f"パック {pack} の pack.json"):
            where = f"パック {pack} の characters.{ch}"
            if not isinstance(entry, dict) or "voice" not in entry:
                raise VoiceError(f"{where} に voice がありません")
            name, e = _check_spec(where, entry["voice"], all_engines)
            if ch in out and out[ch].spec != entry["voice"]:
                raise VoiceError(f"キャラ {ch} の声が、{out[ch].source} と パック {pack} で食い違っています。"
                                 "作業フォルダの voices.json の characters で、どちらにするか決めてください")
            out[ch] = Voice(ch, name, e, dict(entry["voice"]), f"パック {pack}", entry.get("credit"))
    for ch, spec in _entries(local.get("characters"), "voices.json"):
        where = f"voices.json の characters.{ch}"
        # 差し替えた声にパックのクレジットは当てはまらないので、引き継がない
        credit = None
        if isinstance(spec, dict) and "voice" in spec:
            credit, spec = spec.get("credit"), spec["voice"]
        name, e = _check_spec(where, spec, all_engines)
        out[ch] = Voice(ch, name, e, dict(spec), "この PC（voices.json）", credit)
    return out
