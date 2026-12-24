"""手で仕上げた親の .aup2 を、量産用のフォーマットとして登録する（format-register スキル。決定 P21・P22）。

使い方:
  python -m src.format_register list
  python -m src.format_register check <親>.aup2 [--scene <シーン名>]
  python -m src.format_register draft <親>.aup2 --name <名前> [--title <説明>] [--aliases a,b] [--max-sec <秒>] [--scene <シーン名>] [--replace]
      作業フォルダの formats/drafts/<名前>.format.json に下書きを作る（量産の一覧には出ないが、名前で使える）
  python -m src.format_register promote <名前> --pack <パック> [--answers <回答.json>] [--replace]
      下書きをパックに上げる: 親を <パック>/parents/<名前>.aup2 に、パックの外の素材を <パック>/materials/<名前>/ に写し、
      素材のパスを ${PACK} で書き直し、formats/<名前>.format.json・pack.json の formats・assets.json に書き足す。
      写す素材に出典（source・redistribute）が無ければ止め、尋ねる一覧（作業フォルダの _out/format_register/<名前>.answers.json）を出す
  python -m src.format_register materialize <名前> -o <出力>.aup2
      登録した親の素材のパスを展開した写し（AviUtl2 で開いて直すため）

終了コード: 0 = できた、1 = エラー、2 = 素材の出典を尋ねる必要がある（promote）
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from . import audio, aup2, bgm, config, credits, formats, parent as parent_mod
from .console import utf8_console
from .errors import RyousanError
from .voice import voices

RIGHTS = ("yes", "internal", "no")
VOICE_SOURCE = "親の声（量産のたびに差し替わる）"
MC_SOUNDS = Path("${MC_SOUNDS}")  # plan の写し先の印: パックに写さず ${MC_SOUNDS} で指す
FREE_BGM = Path("${WORKSPACE}")  # 同じく、登録済みのフリー BGM は ${WORKSPACE} で指す

LOCAL_BGM = Path("${BGM_DIRS}")  # 同じく、手持ちの曲は ${BGM_DIRS} で指す


class RegisterError(RyousanError):
    pass


class NeedAnswers(RyousanError):
    pass


def check(path: Path, scene: str | None = None, pack: config.Pack | None = None) -> tuple[parent_mod.Parent, list[str]]:
    """親が量産に使えるかを確かめる。(親, 注意)。使えなければ止める。"""
    doc = aup2.load(path)
    formats.expand_doc(doc, pack)
    p = parent_mod.read(doc, scene, where=f"親 {path.name}")
    notes = []
    vs = voices(config.packs(), config.local_voices())
    missing = sorted({ln.character for ln in p.lines} - set(vs))
    if missing:
        raise RegisterError(f"声のレイヤーのキャラ {', '.join(missing)} の声が決まっていません"
                            "（pack.json か作業フォルダの voices.json の characters に書く）")
    gone = [f for f in credits.files_of_doc(doc) if not Path(f).is_file()]
    if gone:
        raise RegisterError(f"親が参照する素材が {len(gone)} 件見つかりません: {gone[0]}" + (" ほか" if len(gone) > 1 else ""))
    audio.plan(doc, p.scene, p.fps)  # 書き出しで扱えない音声の設定があれば、ここで止める
    no_caption = [ln.index + 1 for ln in p.lines if not ln.captions]
    if no_caption:
        notes.append(f"字幕の無い台詞: {', '.join(map(str, no_caption))} 行目（声だけ差し替わる）")
    if p.loose_captions:
        notes.append(f"台詞と組にならない字幕が {len(p.loose_captions)} 個（文は変わらず、時刻だけ動く）")
    return p, notes


def draft(path: Path, name: str, title: str = "", aliases: list[str] | None = None, max_sec: float | None = None,
          scene: str | None = None, replace: bool = False) -> tuple[Path, list[str]]:
    p, notes = check(path, scene)
    out = formats.drafts_dir() / f"{name}{formats.SUFFIX}"
    if out.exists() and not replace:
        raise RegisterError(f"下書き {name} はもうあります（作り直すなら --replace）: {out}")
    try:
        formats.find(name, draft=False)
    except formats.FormatError:
        pass
    else:
        if not out.exists() and not replace:
            raise RegisterError(f"フォーマット {name} はもうあります。別の名前にするか、登録し直すなら --replace を付けてください")
    data = {"version": 1, "name": name, "title": title, "parent": str(path.resolve()),
            "aliases": aliases or [], "scene": p.scene_name,
            "lines": [{"id": f"L{ln.index + 1:02d}", "index": ln.index, "character": ln.character, "part": "",
                       "parent_text": "\n".join(ln.caption_texts()), "parent_reading": "", "fixed": False}
                      for ln in p.lines]}
    if max_sec:
        data["max_sec"] = max_sec
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return out, notes


def _answers(path: Path | None) -> dict:
    if path is None:
        return {}
    d = config.load_json(path, "素材の出典の回答 ")
    return d.get("answers") if isinstance(d.get("answers"), dict) else d


def promote(name: str, pack_name: str, answers: Path | None = None, replace: bool = False) -> tuple[Path, list[str]]:
    try:
        f = formats.find(name, draft=True)
    except formats.FormatError as e:
        raise RegisterError(f"下書き {name} がありません。先に draft で作ってください") from e
    pk = config.pack_named(pack_name)
    dest_fmt = pk.dir / formats.FORMATS_DIR / f"{name}{formats.SUFFIX}"
    dest_parent = pk.dir / "parents" / f"{name}.aup2"
    if (dest_fmt.exists() or dest_parent.exists()) and not replace:
        raise RegisterError(f"パック {pk.name} にフォーマット {name} がもうあります（入れ替えるなら --replace）")
    doc = aup2.load(f.parent)
    p, _ = check(f.parent, f.data.get("scene"))
    voice_ids = {ln.voice.id for ln in p.lines}
    entries = credits.manifest([pk])
    got = _answers(answers)
    mat_dir = pk.dir / "materials" / name
    plan: list[tuple[object, str, Path | None, dict | None]] = []  # (効果, 元のパス, 写し先, 目録に足す行)
    asks, used_names, seen = {}, set(), {}
    for o in doc.objects():
        for e in o.effects:
            src = e.get("ファイル")
            if not src:
                continue
            if credits.is_under(src, str(pk.dir)):
                plan.append((e, src, None, {"voice": True} if o.id in voice_ids else None))
                continue
            if credits.is_under(src, str(config.mc_sounds_dir())):
                # Minecraft の効果音はパックで配らない。各自が取り出したものを指す（決定 P26）
                plan.append((e, src, MC_SOUNDS, None))
                continue
            if credits.is_under(src, str(bgm.bgm_root())):
                # フリー BGM の規約は音源の再配布を禁じる。各自が落としたものを指す（決定 P28）
                if credits.entry_for(src, entries) is None:
                    raise RegisterError(f"親の BGM {Path(src).name} は、パック {pk.name} の目録に無いフリー BGM です。"
                                        f"先に python -m src.bgm register で {pk.name} に登録してください（音源はパックに写しません）")
                plan.append((e, src, FREE_BGM, None))
                continue
            if o.kind == audio.AUDIO_FILE and o.id not in voice_ids and config.local_root(src) is not None:
                # 手持ちの曲は配ってよいか分からないので、パックに写さない（決定 P29）
                plan.append((e, src, LOCAL_BGM, None))
                continue
            key = credits.norm(src)
            if key in seen:
                # 同じ素材は 1 回だけ写し、目録にも 1 行だけ足す
                plan.append((e, src, seen[key], None))
                continue
            base = Path(src).name
            stem, n = base, 1
            while stem.lower() in used_names:
                n += 1
                stem = f"{Path(base).stem}_{n}{Path(base).suffix}"
            used_names.add(stem.lower())
            to = mat_dir / stem
            seen[key] = to
            if o.id in voice_ids:
                row = {"kind": "voice", "source": VOICE_SOURCE, "redistribute": "internal"}
            else:
                a = got.get(src)
                if not (isinstance(a, dict) and (a.get("source") or "").strip() and a.get("redistribute") in RIGHTS):
                    asks[src] = {"credit": "", "source": "", "redistribute": ""}
                    continue
                row = {k: a[k] for k in ("credit", "source", "redistribute", "credit_required") if a.get(k) not in (None, "")}
            plan.append((e, src, to, row))
    if asks:
        req = config.out_dir() / "format_register" / f"{name}.answers.json"
        req.parent.mkdir(parents=True, exist_ok=True)
        req.write_text(json.dumps({"answers": {**{k: v for k, v in got.items() if k not in asks}, **asks}},
                                  ensure_ascii=False, indent=2), encoding="utf-8")
        raise NeedAnswers(f"パックの外の素材 {len(asks)} 件の出典が分かりません。{req} の source（どこから来たか）・"
                          f"redistribute（パックで配ってよいか: {' / '.join(RIGHTS)}）・credit（説明欄の表記。要らなければ空）を"
                          "埋めて、--answers で渡してください")
    notes = []
    rows = []
    for e, src, to, row in plan:
        if to is MC_SOUNDS:
            rel = Path(src).resolve().relative_to(config.mc_sounds_dir().resolve())
            e.set("ファイル", "${MC_SOUNDS}\\" + str(rel))
            continue
        if to is FREE_BGM:
            rel = Path(src).resolve().relative_to(config.workspace_dir().resolve())
            e.set("ファイル", "${WORKSPACE}\\" + str(rel))
            continue
        if to is LOCAL_BGM:
            rel = Path(src).resolve().relative_to(config.local_root(src).resolve())
            e.set("ファイル", "${BGM_DIRS}\\" + str(rel))
            notes.append(f"手持ちの曲 {Path(src).name} はパックに写していません。ほかの PC では、手持ちの BGM のフォルダに同じファイルが要ります")
            continue
        if to is None:
            # 親の声は量産のたびに差し替わるので、目録に無くてもよい
            if not row and credits.entry_for(src, entries) is None:
                notes.append(f"パックの中の素材 {Path(src).name} が素材の目録（assets.json）にありません")
            rel = Path(src).resolve().relative_to(pk.dir.resolve())
            e.set("ファイル", "${PACK}\\" + str(rel))
            continue
        rel = to.relative_to(pk.dir)
        e.set("ファイル", "${PACK}\\" + str(rel))
        if row is None:
            continue
        to.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, to)
        rows.append({"id": f"{name}/{to.name}", "path": "${PACK}/" + rel.as_posix(), **row})
    # 保存した場所と前の書き出し先は、作った人の PC のパス。配るパックに入れない（組み立てが書き直す）
    doc.section("project").set("file", "")
    for s in doc.scenes().values():
        s.items = [it for it in s.items if it[0] != "output.file"]
    dest_parent.parent.mkdir(parents=True, exist_ok=True)
    doc.renumber()
    dest_parent.write_bytes(doc.dumps().encode("utf-8"))
    data = dict(f.data)
    data["parent"] = f"../parents/{name}.aup2"
    dest_fmt.parent.mkdir(parents=True, exist_ok=True)
    dest_fmt.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    _add_to_pack(pk, f"{formats.FORMATS_DIR}/{name}{formats.SUFFIX}", rows)
    f.path.unlink()
    return dest_fmt, notes


def _add_to_pack(pk: config.Pack, fmt_rel: str, rows: list[dict]) -> None:
    pj = pk.dir / config.PACK_FILE
    data = config.load_json(pj, "パックの pack.json ")
    fl = data.setdefault("formats", [])
    if fmt_rel not in fl:
        fl.append(fmt_rel)
    pj.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if not rows:
        return
    am = pk.dir / (pk.data.get("assets_manifest") or "assets.json")
    man = config.load_json(am, "素材の目録 ") if am.is_file() else {"version": 1, "assets": []}
    ids = {r["id"] for r in rows}
    man["assets"] = [a for a in man.get("assets", []) if a.get("id") not in ids] + rows
    am.write_text(json.dumps(man, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def materialize(name: str, out: Path) -> Path:
    f = formats.find(name)
    doc = formats.load_parent(f)
    if out.resolve() == f.parent.resolve():
        raise RegisterError("出力が登録した親と同じファイルです")
    aup2.save(doc, out)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="親の .aup2 をフォーマットとして登録する")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    c = sub.add_parser("check")
    c.add_argument("aup2")
    c.add_argument("--scene")
    d = sub.add_parser("draft")
    d.add_argument("aup2")
    d.add_argument("--name", required=True)
    d.add_argument("--title", default="")
    d.add_argument("--aliases", default="")
    d.add_argument("--max-sec", type=float)
    d.add_argument("--scene")
    d.add_argument("--replace", action="store_true")
    pr = sub.add_parser("promote")
    pr.add_argument("name")
    pr.add_argument("--pack", required=True)
    pr.add_argument("--answers")
    pr.add_argument("--replace", action="store_true")
    m = sub.add_parser("materialize")
    m.add_argument("name")
    m.add_argument("-o", "--out", required=True)
    a = ap.parse_args(argv)
    utf8_console()
    try:
        if a.cmd == "list":
            fs = formats.all_formats(drafts=True)
            if not fs:
                print("登録したフォーマットはありません")
            print("| 名前 | 説明 | 別名 | 台詞 | 置き場所 |\n|---|---|---|---|---|")
            for f in fs:
                print(f"| {f.name} | {f.data.get('title') or ''} | {'・'.join(f.data.get('aliases') or [])} | "
                      f"{len(f.lines)} 行 | {f.where()} |")
        elif a.cmd == "check":
            p, notes = check(Path(a.aup2), a.scene)
            print(f"量産に使えます: シーン {p.scene_name}・台詞 {len(p.lines)} 行・キャラ {'・'.join(sorted({ln.character for ln in p.lines}))}")
            for n in notes:
                print(f"注意: {n}")
        elif a.cmd == "draft":
            out, notes = draft(Path(a.aup2), a.name, a.title, [x for x in a.aliases.split(",") if x.strip()],
                               a.max_sec, a.scene, a.replace)
            print(f"下書きを作りました: {out}")
            for n in notes:
                print(f"注意: {n}")
        elif a.cmd == "promote":
            out, notes = promote(a.name, a.pack, Path(a.answers) if a.answers else None, a.replace)
            print(f"パックに登録しました: {out}")
            for n in notes:
                print(f"注意: {n}")
        else:
            print(f"書きました: {materialize(a.name, Path(a.out))}")
    except NeedAnswers as e:
        print(f"尋ねる: {e}", file=sys.stderr)
        return 2
    except RyousanError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
