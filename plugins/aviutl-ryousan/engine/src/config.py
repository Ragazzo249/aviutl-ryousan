"""ユーザー設定の読み込み（決定 P9）。

キーごとに上が優先:
  1. 環境変数 CLAUDE_PLUGIN_OPTION_<KEY>。スキルが `${user_config.<key>}` をこれに入れてエンジンを呼ぶ
  2. 環境変数 AVIUTL_RYOUSAN_CONFIG が指す設定ファイル（templates/config.example.json の形）。手で動かすとき用
  3. 作業フォルダの この PC の設定.json（PC_FILE。PC_KEYS の項目だけ。決定 P29）。その PC にだけある物を書く

    python -m src.config show                      # この PC の設定
    python -m src.config set bgm_dirs=D:/曲;D:/曲2  # この PC の設定に書く（空の値で外す）
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from .errors import RyousanError

ENV_PREFIX = "CLAUDE_PLUGIN_OPTION_"
CONFIG_ENV = "AVIUTL_RYOUSAN_CONFIG"
KEYS = {"workspace_dir": "作業フォルダ", "packs_dir": "素材パックのフォルダ"}
OPTIONAL_KEYS = {"aviutl2_exe": "AviUtl ExEdit2 の本体（aviutl2.exe）",
                 "aquestalk_player_exe": "AquesTalkPlayer の本体（AquesTalkPlayer.exe）"}
PC_FILE = "この PC の設定.json"
PC_KEYS = {"bgm_dirs": "手持ちの BGM のフォルダ（; 区切り）", "bgm_gap_db": "BGM を声より下げる dB（既定 10）",
           "se_dirs": "手持ちの効果音のフォルダ（; 区切り）"}
DIR_KEYS = ("bgm_dirs", "se_dirs")
AUDIO_EXTS = (".mp3", ".wav", ".ogg", ".m4a", ".aac", ".flac", ".opus", ".wma")
PACK_FILE = "pack.json"
FORMATS_OF = "formats_of"
VOICES_FILE = "voices.json"
# スキル本文の置き換えが効かなかったとき、値がこの形のまま渡ってくる
UNSET_MARK = "${user_config."


class ConfigError(RyousanError):
    pass


def env_name(key: str) -> str:
    return ENV_PREFIX + key.upper()


def _file_values() -> dict:
    raw = os.environ.get(CONFIG_ENV, "")
    if not raw.strip():
        return {}
    p = Path(raw)
    if not p.is_file():
        raise ConfigError(f"設定ファイルが見つかりません（{CONFIG_ENV}={raw}）")
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ConfigError(f"設定ファイルの JSON が壊れています: {p}（{e}）") from e
    if not isinstance(data, dict):
        raise ConfigError(f"設定ファイルがオブジェクトではありません: {p}")
    return data


def value(key: str) -> str | None:
    """未設定（無い・空・置き換わっていない）なら None。"""
    v = os.environ.get(env_name(key))
    if v is None:
        v = _file_values().get(key)
    if v is None and key in PC_KEYS:
        v = pc_values().get(key)
    if v is None:
        return None
    if not isinstance(v, str):
        raise ConfigError(f"{(KEYS | OPTIONAL_KEYS | PC_KEYS)[key]}（{key}）が文字列ではありません: {v!r}")
    v = v.strip()
    if not v or v.startswith(UNSET_MARK):
        return None
    return v


def required_dir(key: str) -> Path:
    v = value(key)
    if v is None:
        raise ConfigError(f"{KEYS[key]}（{key}）が未設定です。/plugin で aviutl-ryousan の設定に入れてください")
    p = Path(v)
    if not p.is_dir():
        raise ConfigError(f"{KEYS[key]}（{key}）のフォルダがありません: {p}")
    return p


def workspace_dir() -> Path:
    return required_dir("workspace_dir")


def packs_dir() -> Path:
    return required_dir("packs_dir")


def optional_path(key: str) -> Path | None:
    v = value(key)
    return Path(v) if v else None


def load_json(path: Path, what: str) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as e:
        raise ConfigError(f"{what}が見つかりません: {path}") from e
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ConfigError(f"{what}の JSON が壊れています: {path}（{e}）") from e
    if not isinstance(data, dict):
        raise ConfigError(f"{what}がオブジェクトではありません: {path}")
    return data


def save_json(path: Path, data: dict) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=2))
        f.write("\n")


# --- この PC の設定と、手持ちの曲のフォルダ（YMM4 版 P358〜P370 のうち BGM の分。決定 P29） ---

def pc_path() -> Path:
    return workspace_dir() / PC_FILE


def pc_values() -> dict:
    """この PC の設定（作業フォルダが決まらない・ファイルが無いときは空）。"""
    try:
        p = pc_path()
    except ConfigError:
        return {}
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ConfigError(f"この PC の設定の JSON が壊れています: {p}（{e}）") from e
    from . import validate  # validate は config を読み込むので、使うときだけ
    validate.check(f"この PC の設定 {p}", data, "pc_settings")
    return data


def pc_setting(key: str, default=None):
    """この PC の設定の値（文字列でない項目）。"""
    v = _file_values().get(key)
    return pc_values().get(key, default) if v is None else v


def local_dirs(key: str = "bgm_dirs") -> list[Path]:
    """手持ちの BGM（key が se_dirs なら効果音）のフォルダのうち、ある物。"""
    v = value(key)
    return [Path(s.strip()) for s in (v or "").split(";") if s.strip() and Path(s.strip()).is_dir()]


def local_audio(key: str = "bgm_dirs") -> list[tuple[Path, Path]]:
    """手持ちの BGM（key が se_dirs なら効果音）のフォルダの下（下のフォルダも）の音声の (フォルダ, ファイル)。"""
    return [(d, f) for d in local_dirs(key) for f in sorted(d.rglob("*")) if f.suffix.lower() in AUDIO_EXTS and f.is_file()]


def local_root(path: str | Path) -> Path | None:
    """path を含む手持ちの BGM のフォルダ。無ければ None。"""
    q = os.path.normcase(os.path.abspath(path))
    for d in local_dirs():
        root = os.path.normcase(os.path.abspath(d))
        try:
            if os.path.commonpath([q, root]) == root:
                return d
        except ValueError:  # 別のドライブ
            continue
    return None


def local_path(rel: str) -> Path:
    """${BGM_DIRS} の続きのパスのファイル。どのフォルダにも無ければ、最初のフォルダの下のパス。"""
    dirs = local_dirs()
    if not dirs:
        raise ConfigError(f"手持ちの BGM のフォルダが決まっていないので、${{BGM_DIRS}} の {rel} を探せません。"
                          "setup スキルで「手持ちの BGM のフォルダを登録して」と言って決めてください")
    rel = rel.replace("\\", "/").lstrip("/")
    return next((d / rel for d in dirs if (d / rel).is_file()), dirs[0] / rel)


# --- 素材パック（YMM4 版と同じ形。決定 P18） ---

@dataclass(frozen=True)
class Pack:
    name: str
    dir: Path
    data: dict

    def _path(self, rel: str) -> Path:
        q = Path(rel)
        return q if q.is_absolute() else (self.dir / q).resolve()

    @property
    def format_paths(self) -> list[Path]:
        return [self._path(f) for f in self.data.get("formats") or []]


def _load_pack(p: Path) -> Pack:
    data = load_json(p, "素材パックの pack.json ")
    if not isinstance(data.get("name"), str) or not data["name"]:
        raise ConfigError(f"素材パックの {PACK_FILE} に name がありません: {p}")
    fo = data.get(FORMATS_OF, [])
    if not isinstance(fo, list) or not all(isinstance(x, str) and x for x in fo):
        raise ConfigError(f"素材パックの {PACK_FILE} の {FORMATS_OF} がパック名の配列ではありません: {p}")
    if data["name"] in fo:
        raise ConfigError(f"素材パックの {PACK_FILE} の {FORMATS_OF} に自分の名前 {data['name']!r} があります: {p}")
    return Pack(data["name"], p.parent.resolve(), data)


def packs(root: Path | None = None) -> list[Pack]:
    """packs_dir の直下で pack.json を持つフォルダをすべて有効なパックとする（YMM4 版 P10 と同じ）。無ければ空。"""
    root = root or packs_dir()
    found = [_load_pack(d / PACK_FILE) for d in sorted(p for p in root.iterdir() if p.is_dir())
             if (d / PACK_FILE).is_file()]
    names = [p.name for p in found]
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        raise ConfigError(f"素材パックの名前が重なっています: {dup}（{root}）")
    return found


def pack_named(name: str) -> Pack:
    ps = packs()
    for p in ps:
        if p.name == name:
            return p
    raise ConfigError(f"素材パック {name!r} がありません（ある: {[p.name for p in ps]}）")


# 利用者のパックが formats_of で別のパック（フォーマットのパック）を名指しすると、そのパックのフォーマットで作る動画の
# チャンネルの設定は利用者のパックから引く（YMM4 版 P257）

def _claimers(pack: Pack, ps: list[Pack]) -> list[Pack]:
    return [p for p in ps if pack.name in (p.data.get(FORMATS_OF) or [])]


def channel_pack(pack: Pack, ps: list[Pack] | None = None) -> Pack:
    ps = packs() if ps is None else ps
    hit = _claimers(pack, ps)
    if len(hit) > 1:
        raise ConfigError(f"素材パック {pack.name!r} を {FORMATS_OF} に書いたパックが複数あり、チャンネルの設定が決まりません"
                          f"（{[p.name for p in hit]}）。どれか 1 つの {PACK_FILE} から {pack.name!r} を外してください")
    return hit[0] if hit else pack


def channel_packs(ps: list[Pack] | None = None) -> list[Pack]:
    """チャンネルの設定を持ちうるパック: ほかのパックの formats_of に名指しされたパックを除く。"""
    ps = packs() if ps is None else ps
    return [p for p in ps if not _claimers(p, ps)]


def formats_of_problems(ps: list[Pack] | None = None) -> list[str]:
    """formats_of の名指し先が無い・同じパックを 2 つのパックが名指ししている（点検用）。"""
    ps = packs() if ps is None else ps
    names = {p.name for p in ps}
    out = []
    for p in ps:
        for n in p.data.get(FORMATS_OF) or []:
            if n not in names:
                out.append(f"素材パック {p.name} の {PACK_FILE} の {FORMATS_OF} にあるパック {n!r} が、素材パックのフォルダにありません")
    for p in ps:
        hit = _claimers(p, ps)
        if len(hit) > 1:
            out.append(f"素材パック {p.name} を {FORMATS_OF} に書いたパックが複数あります（{[x.name for x in hit]}）")
    return out


@dataclass(frozen=True)
class Policy:
    path: Path
    about: str
    formats: tuple[str, ...]

    def applies(self, fmt_name: str | None) -> bool:
        return not self.formats or fmt_name in self.formats


def policy_paths(pack: Pack) -> set[Path]:
    """壊れた行があっても読める分だけ返す（分析の書き先から外すのに使う。外し漏れを作らない）。"""
    raw = pack.data.get("policies")
    return {pack._path(x["path"]) for x in raw if isinstance(x, dict) and isinstance(x.get("path"), str)
            and x["path"].strip()} if isinstance(raw, list) else set()


def policies(pack: Pack) -> list[Policy]:
    """パックの方針の文書（pack.json の policies。YMM4 版 P153）。人が決めたことで、再生数の分析は書き換えない。"""
    raw = pack.data.get("policies", [])
    where = f"素材パック {pack.name} の {PACK_FILE} の policies"
    if not isinstance(raw, list):
        raise ConfigError(f"{where} が配列ではありません")
    out = []
    for i, x in enumerate(raw):
        if not isinstance(x, dict) or not isinstance(x.get("path"), str) or not x["path"].strip():
            raise ConfigError(f"{where}[{i}] に path（パックからの相対パス）がありません")
        fm = x.get("formats", [])
        if not isinstance(fm, list) or not all(isinstance(f, str) and f for f in fm):
            raise ConfigError(f"{where}[{i}] の formats がフォーマット名の配列ではありません")
        p = pack._path(x["path"])
        if not p.is_file():
            raise ConfigError(f"{where}[{i}] のファイルがありません: {p}")
        out.append(Policy(p, str(x.get("about") or "").strip(), tuple(fm)))
    return out


def out_dir() -> Path:
    return workspace_dir() / "_out"


def mc_sounds_dir() -> Path:
    """取り出した Minecraft の効果音（src.mc_sounds）。パックには写さず、親は ${MC_SOUNDS} で指す（決定 P26）。"""
    return workspace_dir() / "minecraft_sounds"


def local_voices(ws: Path | None = None) -> dict:
    """作業フォルダの voices.json（この PC だけの声の設定）。無ければ空。"""
    ws = ws or workspace_dir()
    f = ws / VOICES_FILE
    if not f.is_file():
        return {}
    return load_json(f, "作業フォルダの voices.json ")


def set_pc(assignments: list[str]) -> dict:
    """この PC の設定に <項目>=<値> を書く（空の値で外す）。YMM4 版が書いた、知らない項目は残す。"""
    from . import validate
    doc = dict(pc_values()) or {"version": 1}
    for a in assignments:
        key, sep, raw = (x.strip() for x in a.partition("="))
        if not sep or not key:
            raise ConfigError(f"<項目>=<値> の形で書いてください: {a}")
        if key not in PC_KEYS:
            raise ConfigError(f"この PC の設定に {key!r} は書けません（書けるのは {'・'.join(PC_KEYS)}）")
        if not raw:
            doc.pop(key, None)
        elif key in DIR_KEYS:
            gone = [s.strip() for s in raw.split(";") if s.strip() and not Path(s.strip()).is_dir()]
            if gone:
                raise ConfigError(f"{PC_KEYS[key].split('（')[0]}がありません: {'、'.join(gone)}")
            doc[key] = raw
        else:
            try:
                doc[key] = float(raw)
            except ValueError:
                raise ConfigError(f"{PC_KEYS[key]}（{key}）は数で書いてください: {raw}") from None
    validate.check("この PC の設定", doc, "pc_settings")
    save_json(pc_path(), doc)
    return doc


def main(argv=None) -> int:
    from .console import utf8_console
    ap = argparse.ArgumentParser(description="この PC の設定（作業フォルダの この PC の設定.json）を見る・書く")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show")
    st = sub.add_parser("set", help="<項目>=<値> を書く（空の値で外す）")
    st.add_argument("pairs", nargs="+")
    a = ap.parse_args(argv)
    utf8_console()
    try:
        if a.cmd == "set":
            set_pc(a.pairs)
            print(f"書きました: {pc_path()}")
        else:
            print(f"この PC の設定: {pc_path()}（{'ある' if pc_path().is_file() else '無い'}）")
        for key, label in PC_KEYS.items():
            v = value(key) if key in DIR_KEYS else pc_setting(key)
            print(f"  {key}（{label}）: {'未設定' if v is None else v}")
        print(f"  見つかったフォルダ: {'・'.join(str(d) for k in DIR_KEYS for d in local_dirs(k)) or '無し'}")
    except RyousanError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
