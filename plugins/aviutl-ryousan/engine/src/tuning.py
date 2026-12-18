"""決まりの自己修正（YMM4 版 P93〜P99）。入口は python -m src.analytics（auto・evaluate・apply・assign・status・init-docs）。

流れ: 分析 → Claude が変更案を書く → apply が守る線を確かめて「試行中」の節に書く（パックの git に 1 コミット）→
作る動画に 1 本おきに当てる（assign）→ evaluate が 3 つの相手（変更前・長期の基準線・同じ時期の当てない動画）と、直す決まりの
指標（タイトルの決まり = エンゲージ率、小ネタの決まり = 維持の相対値。analytics.TARGET_METRIC）で比べ、
悪化・効果なしは戻し（revert）、改善は「傾向」の節に採用する。どれも変更履歴に 1 件 1 行で残し、1 件 1 コミットにする。
型の目的（profile。analytics.kind_purpose）が notice の型は、変更を作らず・当てず・採用済みを見直さない。試行の途中で型の目的が
変わったら、その試行は戻す。

エンジンが守る線（スキルの文言だけに頼らない）:
- 書き換えるのは決まりの文書の「傾向」「試行中」の節（目印の間）だけ。それ以外（方針の節）は書く前後で同じかを確かめる。
- 方針と逆を言う変更・禁止の言い方の変更は入れない。
- 最低本数・最低日数に届かないカテゴリでは変更を入れない。
- 同じチャンネル・同じカテゴリで試行中の変更は 1 件だけ。
- 試行の作成・判定・採用・戻し・割り当ては、パックの決まりを直す担当の PC だけがする（pack.json の analytics.tuner。
  無ければパックを配る PC。YMM4 版 P282〜P284）。ほかの PC は記録と分析だけ。
"""
from __future__ import annotations

import contextlib
import datetime as dt
import difflib
import json
import os
import platform
import re
import statistics
import subprocess
import unicodedata
from pathlib import Path

from . import analytics as an
from . import brand, config, domain, formats, titles
from .errors import RyousanError

HISTORY = Path("analytics") / "変更履歴.jsonl"
SECTIONS = {"trend": "傾向（自動で更新）", "trial": "試行中（自動で更新）"}
TARGETS = an.TARGET_NAMES
# パックの文書の自動の区間の印。同じパックを YMM4 版と並べて使うので、YMM4 版と同じ印にする（決定 P24）
BEGIN = "<!-- ymm4-ryousan:{} -->"
END = "<!-- /ymm4-ryousan:{} -->"
LINE = re.compile(r"^- \[(C\d{3,})｜([^｜\]]+)｜([^｜\]]+)｜([^｜\]]+)\] (.+)$")
TEXT_MAX = 80
PURPOSE_CHANGED = "目的の変更"
SIMILAR = 0.85
SNAPSHOT_STALE_HOURS = 20
RECORD = "analytics.json"
# エンジンの仕組みを守る言い方（どのチャンネルにも効く）。チャンネルの方針はチャンネルのパックの brand.policy
# （brand の無い今までのパックは legacy_brand.json）と analytics.forbidden から足す（YMM4 版 P258）
POLICY = [
    (r"(使い回|再利用|そのまま使|同じタイトル|過去の案|過去のタイトル|伸びたタイトルを)", "タイトル案を使い回さない（YMM4 版 P38）"),
    (r"(同じ題材|使用済み|もう一度|再び|伸びた題材)", "使用済みの題材を使わない（YMM4 版 P55）"),
    (r"(しない|避ける|避け|禁止|やめる|やめ|控える|控え|使わない|減らす|NG|ダメ|不可)",
     "傾向には禁止を書かない（足す・寄せる形だけ。禁止は方針の節にだけ書く）"),
]


class Refused(RyousanError):
    """守る線に当たったので書いていない（終了コード 3）。"""


# --- 決まりの文書の節 ---

def _span(text: str, name: str) -> tuple[int, int] | None:
    b, e = BEGIN.format(name), END.format(name)
    i = text.find(b)
    j = text.find(e)
    if i < 0 or j < 0 or j < i or text.count(b) != 1 or text.count(e) != 1:
        return None
    return i + len(b), j


def protected(text: str) -> str:
    """自動で書き換えてよい節の中身を外した残り（方針の節など）。書く前後でこれが同じでなければ書かない。"""
    out = text
    for name in SECTIONS:
        sp = _span(out, name)
        if sp:
            out = out[:sp[0]] + "\n" + out[sp[1]:]
    return out


def section_lines(text: str, name: str) -> list[str]:
    sp = _span(text, name)
    if sp is None:
        return []
    return [ln for ln in text[sp[0]:sp[1]].splitlines() if LINE.match(ln.strip())]


def replace_section(text: str, name: str, lines: list[str]) -> str:
    if name not in SECTIONS:
        raise Refused(f"自動で書き換えてよいのは「{'」「'.join(SECTIONS.values())}」の節だけです（{name!r} は書き換えません。"
                      "方針の節は人が決めたことなので、自動では触れません）")
    sp = _span(text, name)
    if sp is None:
        raise Refused(f"決まりの文書に「{SECTIONS[name]}」の節の目印がありません（python -m src.analytics init-docs で足す）")
    body = "\n" + "".join(ln + "\n" for ln in lines)
    new = text[:sp[0]] + body + text[sp[1]:]
    guard(text, new)
    return new


def guard(old: str, new: str) -> None:
    if protected(old) != protected(new):
        raise Refused("自動で書き換えてよい節の外（方針の節など）が変わるので、書いていません")


def read_doc(path: Path) -> tuple[str, str]:
    """(改行を LF にそろえた本文, ファイルの改行)。書き戻すときにファイルの改行の形を保つ（全行の差分にしない）。"""
    raw = path.read_bytes().decode("utf-8")
    crlf = raw.count("\r\n")
    return raw.replace("\r\n", "\n"), "\r\n" if crlf and crlf * 2 >= raw.count("\n") else "\n"


def write_doc(path: Path, text: str, nl: str) -> None:
    path.write_bytes(text.replace("\n", nl).encode("utf-8"))


def write_section(path: Path, name: str, lines: list[str]) -> None:
    old, nl = read_doc(path)
    write_doc(path, replace_section(old, name, lines), nl)


def init_text(text: str) -> str:
    """節の目印が無ければ文書の終わりに足す。前からある本文は 1 文字も変えない。"""
    add = ""
    for name, title in SECTIONS.items():
        if _span(text, name) is None:
            add += (f"\n## {title}\n\n分析（python -m src.analytics）が書き換える節。人は書き換えない。行の頭の [変更｜チャンネル｜カテゴリ｜決まり] が"
                    f"作る動画と合う行だけに従う。{'試行中の行は、assign が「当てる」と出した動画にだけ従う。' if name == 'trial' else ''}\n\n"
                    f"{BEGIN.format(name)}\n{END.format(name)}\n")
    if not add:
        return text
    new = text.rstrip("\n") + "\n" + add
    if not new.startswith(text.rstrip("\n")):
        raise Refused("決まりの文書の本文が変わるので、節を足していません")
    return new


# --- パックと文書と git ---

def tuning_pack(key: str | None = None) -> config.Pack:
    p = an.settings_pack(key)
    if p is None:
        raise RyousanError("決まりの自己修正に使う素材パックが決まりません（pack.json に analytics の設定を持つパックが 1 つ要る）")
    return p


def doc_path(pack: config.Pack, target: str) -> Path:
    p = _target_doc(pack, target)
    if p in config.policy_paths(pack):
        raise Refused(f"{TARGETS[target]}の文書 {p.name} は、パックの方針の文書（pack.json の policies）です。"
                      "方針は人が決めたことなので、分析は書きません（YMM4 版 P154）")
    return p


def _target_doc(pack: config.Pack, target: str) -> Path:
    if target == "title":
        ch = pack.data.get("channel") or {}
        if not ch.get("title_guide"):
            raise Refused(f"素材パック {pack.name} の pack.json に channel.title_guide（タイトルの決まりの文書）がありません")
        return (pack.dir / ch["title_guide"]).resolve()
    if target == "trivia":
        a = pack.data.get("analytics") or {}
        if a.get("trivia_guide"):
            return (pack.dir / a["trivia_guide"]).resolve()
        guides = set()
        for fp in pack.format_paths:
            try:
                fmt = json.loads(fp.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            g = (fmt.get("trivia") or {}).get("guide")
            if g:
                guides.add((fp.parent / g).resolve())
        if len(guides) != 1:
            raise Refused(f"素材パック {pack.name} の小ネタの決まりの文書が 1 つに決まりません（{len(guides)} 件）。"
                          "pack.json の analytics.trivia_guide に書いてください")
        return guides.pop()
    raise Refused(f"target は title か trivia です: {target!r}")


def git(pack: config.Pack, *args: str, inp: bytes | None = None, check: bool = True) -> subprocess.CompletedProcess:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        r = subprocess.run(["git", "-c", "core.quotepath=false", "-C", str(pack.dir), *args], input=inp,
                           capture_output=True, env=env, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RyousanError(f"git を動かせません（{e}）") from e
    if check and r.returncode != 0:
        raise RyousanError(f"git {args[0]} が失敗しました: {r.stderr.decode('utf-8', 'replace').strip()[:300]}")
    return r


def ensure_git(pack: config.Pack) -> None:
    r = git(pack, "rev-parse", "--is-inside-work-tree", check=False)
    if r.returncode != 0 or r.stdout.strip() != b"true":
        raise Refused(f"素材パック {pack.name} が git の管理下に無いので、決まりの自己修正は止めています（変更を 1 件 1 コミットで残せないため）")


def _rel(pack: config.Pack, p: Path) -> str:
    return p.resolve().relative_to(pack.dir.resolve()).as_posix()


def dirty(pack: config.Pack, paths: list[Path]) -> list[str]:
    r = git(pack, "status", "--porcelain", "--", *[_rel(pack, p) for p in paths])
    return [ln for ln in r.stdout.decode("utf-8", "replace").splitlines() if ln.strip() and not ln.startswith("??")]


AUTO_IDENTITY = ("-c", "user.name=aviutl-ryousan（自動）", "-c", "user.email=aviutl-ryousan@invalid")


def commit(pack: config.Pack, paths: list[Path], msg: str) -> str:
    rels = [_rel(pack, p) for p in paths]
    git(pack, "add", "--", *rels)
    who = () if git(pack, "config", "user.email", check=False).stdout.strip() else AUTO_IDENTITY  # bundle から受け取ったパックなど
    git(pack, *who, "commit", "-q", "-m", msg, "--", *rels)
    return git(pack, "rev-parse", "HEAD").stdout.decode().strip()


@contextlib.contextmanager
def guarded(pack: config.Pack, paths: list[Path]):
    """書いてからコミットするまでの間に失敗したら、文書と変更履歴を書く前に戻す（コミットしていない変更を残さない）。"""
    old = {p: (p.read_bytes() if p.exists() else None) for p in paths}
    try:
        yield
    except BaseException:
        for p, b in old.items():
            if b is None:
                p.unlink(missing_ok=True)
            else:
                p.write_bytes(b)
        git(pack, "reset", "-q", "--", *[_rel(pack, p) for p in paths], check=False)
        raise


# --- 決まりを直す担当の PC（YMM4 版 P282〜P284） ---
# 直しはパックへのコミットで、配る側の PC のコミットだけが皆に届く。受け取る側の PC で直すと、パックが分かれて
# 次の受け取りでぶつかり、認証の無い PC では値の取れない試行を「効果なし」で戻してしまう

SHARED_REF = "refs/pack-share/shared"
RECEIVED_REF = "refs/pack-share/received"


def pc_name() -> str:
    return platform.node().strip()


def _has_ref(pack: config.Pack, ref: str) -> bool:
    try:
        r = git(pack, "rev-parse", "--verify", "--quiet", ref + "^{commit}", check=False)
    except RyousanError:
        return False
    return r.returncode == 0 and bool(r.stdout.strip())


def not_tuner(pack: config.Pack) -> str | None:
    """この PC がパックの決まりを直す担当でなければ、その理由。担当なら None。"""
    a = pack.data.get("analytics")
    who = a.get("tuner") if isinstance(a, dict) else None
    here = pc_name()
    if who is not None and not isinstance(who, str):
        return f"pack.json の analytics.tuner が PC の名前（文字列）ではありません: {who!r}"
    if who and who.strip():
        if here and who.strip().casefold() == here.casefold():
            return None
        return f"担当は pack.json の analytics.tuner の PC「{who.strip()}」。この PC は「{here or '名前が取れない'}」"
    if _has_ref(pack, RECEIVED_REF) and not _has_ref(pack, SHARED_REF):
        return ("このパックは受け取ったもので、担当はパックを配る PC。"
                f"この PC（{here}）を担当にするなら pack.json の analytics.tuner に書く")
    return None


def not_tuner_note(pack: config.Pack, why: str) -> str:
    return f"この PC は素材パック {pack.name} の決まりを直す担当ではないので、決まりは直しません（{why}）"


def head(pack: config.Pack) -> str | None:
    r = git(pack, "rev-parse", "--short", "HEAD", check=False)
    return r.stdout.decode().strip() or None if r.returncode == 0 else None


def commits_of(pack: config.Pack, cid: str) -> dict[str, str]:
    """変更の id ごとのコミット（試す・採用する）。履歴の行は自分のコミットを指せないので、件名から引く。"""
    r = git(pack, "log", "--format=%H%x09%s", check=False)
    out = {}
    for ln in r.stdout.decode("utf-8", "replace").splitlines():
        h, _, subj = ln.partition("\t")
        for what in ("試す", "採用する"):
            if subj.startswith(f"{cid} を{what}") and what not in out:
                out[what] = h
    return out


# --- 変更履歴 ---

def history_path(pack: config.Pack) -> Path:
    return pack.dir / HISTORY


def events(pack: config.Pack) -> list[dict]:
    return an.read_jsonl(history_path(pack))


def changes(pack: config.Pack) -> dict[str, dict]:
    """履歴（1 件 1 行の出来事）を畳んだ、変更ごとの今の状態。"""
    out: dict[str, dict] = {}
    for ev in events(pack):
        cid = ev.get("id")
        if not cid:
            continue
        kind = ev.get("event")
        if kind == "started":
            out[cid] = {**ev, "status": "試行中", "evaluations": []}
        elif cid in out:
            c = out[cid]
            if kind == "evaluated":
                c["evaluations"].append(ev)
            elif kind == "adopted":
                c.update(status="採用", adopted=ev)
            elif kind == "reverted":
                c.update(status="効果なし（戻した）" if ev.get("verdict") == "効果なし" else "戻した", reverted=ev)
            elif kind == "rechecked":
                c["recheck"] = ev
    return out


def next_id(pack: config.Pack) -> str:
    n = [int(c[1:]) for c in changes(pack) if re.fullmatch(r"C\d+", c)]
    return f"C{(max(n) + 1) if n else 1:03d}"


def append_event(pack: config.Pack, ev: dict) -> None:
    an.append_jsonl(history_path(pack), ev)


def active(pack: config.Pack, key: str, kind: str) -> dict | None:
    for c in changes(pack).values():
        if c["status"] == "試行中" and c["channel"] == key and c["kind"] == kind:
            return c
    return None


def kind_label(key: str | None, kind: str) -> str:
    """チャンネルの分野の型の表示名（domain の無いパックは小ネタ付き・鯖紹介単体）。"""
    return domain.for_channel(key).label(kind)


def line_for(c: dict, note: str) -> str:
    return f"- [{c['id']}｜{c['channel']}｜{kind_label(c['channel'], c['kind'])}｜{TARGETS[c['target']]}] {c['text']}（{note}）"


# --- 変更の言い方の検査 ---

def _norm(t: str) -> str:
    t = unicodedata.normalize("NFKC", t).lower()
    return "".join(ch for ch in t if unicodedata.category(ch)[0] in "LN")


def similar(a: str, b: str) -> float:
    x, y = _norm(a), _norm(b)
    return difflib.SequenceMatcher(None, x, y).ratio() if x and y else 0.0


def text_problems(text: str, s: dict, b: brand.Brand = brand.NONE) -> list[str]:
    out = []
    t = (text or "").strip()
    if not t:
        return ["変更の本文（text）が空です"]
    if "\n" in t or "\r" in t:
        out.append("変更は 1 行・1 つの言い方にしてください（改行がある）")
    if len(t) > TEXT_MAX:
        out.append(f"変更は 1 つの言い方にしてください（{len(t)} 字。{TEXT_MAX} 字まで）")
    if t.count("。") > 1 or re.search(r"[＋+]|かつ|および", t):
        out.append("1 件の変更は 1 つの言い方にとどめ、束ねないでください（「。」が 2 つ以上・＋・かつ・および）")
    if "<!--" in t or "-->" in t or "｜" in t or re.search(r"\[C\d+", t):
        out.append("変更の本文に節の目印・行の頭の形（<!-- -->・｜・[C…）は書けません")
    pats = list(b.policy) + POLICY + [(x["pattern"], x.get("reason") or "パックの方針")
                                          for x in s.get("forbidden") or [] if isinstance(x, dict) and x.get("pattern")]
    for p, reason in pats:
        if re.search(p, t):
            out.append(f"方針と食い違うので入れません: {reason}")
    return out


# --- 変更を試す（apply） ---

def _basis(rep: dict, kind: str, target: str, given: dict | None) -> dict:
    t = rep["categories"][kind]["targets"][target]
    key = t["metric"]
    rs = sorted([r for r in rep["categories"][kind]["rows"] if r.get(key) is not None], key=lambda r: -r[key])
    return {"report_at": rep["at"], "metric": key, "n": t["n"], "baseline_p50": (t["baseline"] or {}).get("p50"),
            "top": [r["id"] for r in rs[:5]], "bottom": [r["id"] for r in rs[-5:]],
            "note": str((given or {}).get("note") or "")[:300]}


def _season_near(s: dict, start: dt.date, end: dt.date) -> str | None:
    for d in s.get("season_breaks") or []:
        try:
            b = dt.date.fromisoformat(str(d))
        except ValueError:
            continue
        if start <= b <= end:
            return b.isoformat()
    return None


def _shifted(rep: dict, s: dict) -> dict | None:
    idx = [w for w in rep.get("index") or [] if w.get("shift") is not None]
    if idx and abs(idx[-1]["shift"]) >= s["index_shift"]:
        return idx[-1]
    return None


def start_change(d: dict, now: dt.datetime | None = None, rep: dict | None = None) -> dict:
    now = now or an.local_now()
    if not isinstance(d, dict):
        raise Refused("変更案は JSON のオブジェクトで書いてください")
    extra = set(d) - {"version", "channel", "kind", "target", "text", "hypothesis", "basis", "section"}
    if extra:
        raise Refused(f"変更案に知らない項目があります: {sorted(extra)}")
    if d.get("section", "trial") != "trial":
        raise Refused("変更案が書けるのは「試行中」の節だけです（方針・傾向の節は書けません。傾向へは判定の採用でだけ移る）")
    key = titles.parse_channel(str(d.get("channel") or ""))
    kind, target = d.get("kind"), d.get("target")
    dom = domain.for_channel(key)
    if kind not in dom.kinds:
        raise Refused(f"kind は {list(dom.kinds)} のどれかです: {kind!r}")
    if target not in TARGETS:
        raise Refused(f"target は {list(TARGETS)} のどれかです: {target!r}")
    if target == "trivia" and not dom.kinds[kind].trivia:
        raise Refused("小ネタの決まりの変更は、小ネタ付きのカテゴリにだけ試せます")
    prof = an.channel_profile(key)
    purpose = an.kind_purpose(prof, kind)
    if purpose in an.NO_TUNING:
        raise Refused(f"{key} の{dom.label(kind)}は目的が {an.purpose_label(purpose)}なので、{an.STOPPED}（変更は作りません）")
    s = an.settings(key)
    problems = text_problems(str(d.get("text") or ""), s, brand.for_channel(key))
    if problems:
        raise Refused("変更を入れません:\n" + "\n".join(f"  - {p}" for p in problems))
    rep = rep or an.build_report(key, now)
    tgt = rep["categories"][kind]["targets"][target]
    if tgt["status"] != "比べられる":
        raise Refused(f"{key} の{dom.label(kind)}の{an.target_label(target)}は{tgt['status']}です（{tgt['why']}）。"
                      "本数がそろうまで変更は作りません")
    pack = tuning_pack(key)
    ensure_git(pack)
    why = not_tuner(pack)
    if why:
        raise Refused(not_tuner_note(pack, why) + "。変更の試行も作りません")
    cur = active(pack, key, kind)
    if cur:
        raise Refused(f"{key} の{dom.label(kind)}には試行中の変更 {cur['id']}（{cur['text']}）があります。判定が出るまで次の変更は試しません")
    text = d["text"].strip()
    for c in changes(pack).values():
        if c["channel"] == key and c["kind"] == kind and c["status"] != "試行中" and c["status"] != "採用" \
                and similar(c["text"], text) >= SIMILAR and tgt["n"] <= 2 * int(c.get("basis", {}).get("n") or 0):
            raise Refused(f"戻した変更 {c['id']}（{c['text']}）とほぼ同じです。根拠の本数が前回（{c['basis'].get('n')} 本）の"
                          f"2 倍を超えるまで、同じ変更は試しません（今 {tgt['n']} 本）")
    near = _season_near(s, now.date(), now.date() + dt.timedelta(days=s["trial_min_days"]))
    if near:
        raise Refused(f"休みの切れ目（{near}）が近いので、今は試しません（切れ目をまたぐと季節の差を変更の効果と取り違える）")
    sh = _shifted(rep, s)
    if sh:
        raise Refused(f"直近の週（{sh['week']}）はチャンネル全体が {sh['shift']:+.0%} 動いたので、今は試しません")
    doc = doc_path(pack, target)
    hist = history_path(pack)
    busy = dirty(pack, [doc, hist])
    if busy:
        raise Refused(f"決まりの文書か変更履歴に、コミットしていない変更があります（{busy}）。先にコミットしてから")
    cid = next_id(pack)
    c = {"id": cid, "channel": key, "kind": kind, "target": target, "text": text}
    old, nl = read_doc(doc)
    lines = section_lines(old, "trial") + [line_for(c, f"試行 {now.date().isoformat()}〜。1 本おきに当てる")]
    new = replace_section(old, "trial", lines)
    ev = {"event": "started", **c, "date": now.date().isoformat(), "at": an.iso(now), "by": "auto",
          "doc": _rel(pack, doc), "section": "trial", "hypothesis": str(d.get("hypothesis") or "")[:200],
          "basis": _basis(rep, kind, target, d.get("basis"))}
    if prof is not None:  # 目的を途中で変えたら戻すため（evaluate）。profile の無いパックの履歴の行は今までのまま
        ev["purpose"] = purpose
    with guarded(pack, [doc, hist]):
        write_doc(doc, new, nl)
        append_event(pack, ev)
        h = commit(pack, [doc, hist], f"{cid} を試す: {text}（{key}・{dom.label(kind)}・{TARGETS[target]}）")
    return {**ev, "commit": h}


def apply_file(path: Path, now: dt.datetime | None = None, say=print) -> int:
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise RyousanError(f"変更案のファイルがありません: {path}")
    except (ValueError, UnicodeDecodeError) as e:
        raise RyousanError(f"変更案が JSON として読めません: {path}（{e}）") from e
    try:
        ev = start_change(d, now)
    except Refused as e:
        say(f"書いていません: {e}")
        return 3
    say(f"試行を始めました: {ev['id']}「{ev['text']}」（{ev['channel']}・{kind_label(ev['channel'], ev['kind'])}・{TARGETS[ev['target']]}）。"
        f"決まりの文書 {ev['doc']} の試行中の節に書き、パックにコミットしました（{ev['commit'][:7]}）。"
        "これから作る動画に 1 本おきに当てます")
    return 0


# --- 1 本おきの割り当て（assign） ---

def record_path(name: str) -> Path:
    return config.out_dir() / name / RECORD


def ensure_record(work: Path, name: str, kind: str | None, channel: str | None = None) -> None:
    """組み立て（ryousan）のたびに、カテゴリだけは残す（割り当てを流していない動画も、比べる群に入れられるように）。"""
    if not kind or not re.fullmatch(r"[a-z][a-z0-9]*", kind):
        return
    p = Path(work) / RECORD
    d = an.read_json(p, {})
    if d.get("kind") == kind:
        return
    d = {"version": 1, "name": name, "active": [], "applied": [], **d, "kind": kind}
    if channel and not d.get("channel"):
        d["channel"] = channel
    an.write_json(p, d)


def _records() -> list[dict]:
    out = []
    root = config.out_dir()
    for p in sorted(root.glob(f"*/{RECORD}")) if root.is_dir() else []:
        d = an.read_json(p, {})
        if isinstance(d, dict):
            out.append(d)
    return out


def follow_lines(pack: config.Pack, key: str, kind: str, applied: list[str]) -> tuple[list[str], list[str]]:
    """作る動画が従う行（採用した傾向＋当てる試行）と、当てない試行の行。"""
    follow, skip = [], []
    for target in TARGETS:
        try:
            text = read_doc(doc_path(pack, target))[0]
        except (Refused, OSError):
            continue
        for name in SECTIONS:
            for ln in section_lines(text, name):
                m = LINE.match(ln.strip())
                if m.group(2) != key or m.group(3) != kind_label(key, kind):
                    continue
                if name == "trend" or m.group(1) in applied:
                    follow.append(ln.strip())
                else:
                    skip.append(ln.strip())
    return follow, skip


def assign(name: str, kind: str, key: str | None, now: dt.datetime | None = None) -> dict:
    now = now or an.local_now()
    p = record_path(name)
    d = an.read_json(p, {})
    if d.get("assigned_at"):
        return {**d, "again": True}
    rec = {"version": 1, "name": name, "kind": kind, "channel": key, "active": [], "applied": [],
           "assigned_at": an.iso(now)}
    if key:
        try:
            pack = tuning_pack(key)
            ensure_git(pack)
        except RyousanError as e:
            rec["note"] = f"試行は当てていません（{e}）"
        else:
            rec["pack_commit"] = head(pack)
            c = active(pack, key, kind)
            why = not_tuner(pack) if c else None
            purpose = an.kind_purpose(an.channel_profile(key), kind) if c else an.DEFAULT_PURPOSE
            if purpose in an.NO_TUNING:  # 目的を notice に変えた後の、まだ戻していない試行
                rec["note"] = f"試行 {c['id']} は当てていません（目的が {an.purpose_label(purpose)}なので、{an.STOPPED}）"
                c = None
            elif why:
                # 判定は担当の PC の作業の記録で当てた・当てないを見るので、ここで当てると当てない側に数えられる
                rec["note"] = f"試行 {c['id']} は当てていません（{not_tuner_note(pack, why)}）"
                c = None
            if c:
                prev = sorted((r for r in _records() if c["id"] in (r.get("active") or []) and r.get("name") != name),
                              key=lambda r: r.get("assigned_at") or "")
                give = not prev or c["id"] not in (prev[-1].get("applied") or [])
                rec["active"] = [c["id"]]
                rec["applied"] = [c["id"]] if give else []
                rec["previous"] = prev[-1]["name"] if prev else None
    an.write_json(p, rec)
    return rec


def _quiet_pack(key: str | None) -> config.Pack | None:
    try:
        return an.settings_pack(key)
    except RyousanError:
        return None


def say_policies(pack: config.Pack | None, fmt_name: str | None, say=print) -> None:
    """作る動画が従う、パックの方針の文書（YMM4 版 P153）。フォーマットが分からなければ全部を、当たる先つきで出す。"""
    if pack is None:
        say("方針の文書: なし（パックが決まらない）")
        return
    try:
        ps = config.policies(pack)
    except RyousanError as e:
        say(f"方針の文書を読めません（{e}）。pack スキルで「パックを点検して」と言って直してください")
        return
    hit = [p for p in ps if p.applies(fmt_name)] if fmt_name else ps
    if not hit:
        say("方針の文書: なし")
        return
    if fmt_name:
        say("方針の文書（人が決めたこと。台本・題材・タイトルを作る前に読んで従う。従う行と食い違うときは方針が勝つ）:")
    else:
        say("方針の文書（フォーマットが分からないので全部。作る動画が当たるものだけを読んで従う）:")
    for p in hit:
        where = "" if fmt_name else f"。当たるフォーマット: {'・'.join(p.formats) if p.formats else 'パックの全部'}"
        say(f"  {p.path}（{p.about or '説明なし'}{where}）")


def _upload_channel() -> str | None:
    """投稿の設定の channel（YMM4 版 P191）。動画はそこに投稿されるので、試行もそのチャンネルの行で割り当てる。"""
    from . import upload  # upload は投稿の記録を書くときに tuning を読むので、使うときだけ
    try:
        return upload.load_settings()[0]["channel"] or None
    except RyousanError:
        return None


def assign_cli(name: str, fmt_name: str | None, kind: str | None, channel: str | None, say=print) -> int:
    if not re.fullmatch(r"[\w\-]+", name or ""):
        raise RyousanError(f"名前は文字・数字と _ - で書いてください: {name!r}")
    key = titles.parse_channel(channel) if channel else _upload_channel()
    fpack: config.Pack | None = None
    ch: config.Pack | None = None
    if fmt_name:
        fp, pack = formats.find_format(fmt_name)
        fmt = json.loads(fp.read_text(encoding="utf-8-sig"))
        kind = kind or an.format_kind(fmt, domain.for_format(fmt, pack))
        if pack is None and fmt.get("pack"):
            try:
                pack = config.pack_named(fmt["pack"])
            except config.ConfigError:
                if key is None:
                    raise
        fpack = pack
        ch = config.channel_pack(fpack) if fpack else None
        if key is None:
            key = an._pack_channel_key(ch) if ch else None
    dom = domain.for_format(fmt, fpack) if fmt_name else domain.for_channel(key)
    if not kind:
        raise RyousanError(f"カテゴリが決まりません（--format か --kind {'|'.join(dom.kinds)} を付けてください）")
    dom.require_kind(kind, "カテゴリ")
    rec = assign(name, kind, key)
    say(f"カテゴリ: {dom.label(kind)}・投稿先: {key or '決まらない（試行は当てない）'}" + ("（前に割り当て済み）" if rec.get("again") else ""))
    prof = an.channel_profile(key) if key else None
    if prof is not None:
        purpose = an.kind_purpose(prof, kind)
        say(f"目的: {an.purpose_label(purpose)}" + (f"。{an.STOPPED}（試行は当てない）" if purpose in an.NO_TUNING else ""))
    if rec.get("note"):
        say(f"  {rec['note']}")
    say_policies(ch if fmt_name else _quiet_pack(key), fmt_name, say)
    follow: list[str] = []
    skip: list[str] = []
    if key:
        try:
            pack = tuning_pack(key)
            follow, skip = follow_lines(pack, key, kind, rec.get("applied") or [])
        except RyousanError:
            pass
    if rec.get("active"):
        cid = rec["active"][0]
        say(f"試行中の変更 {cid}: この動画には" + ("当てる" if cid in rec["applied"] else "当てない（同じ時期の対照）") +
            f"（1 本おき。前の動画: {rec.get('previous') or 'なし'}）")
    else:
        say("試行中の変更: なし")
    say("従う行（決まりの文書の方針の節に加えて。方針と食い違うときは方針が勝つ）:" if follow else "従う行: なし（決まりの文書の方針の節だけ）")
    for ln in follow:
        say(f"  {ln}")
    for ln in skip:
        say(f"使わない行（この動画には当てない）: {ln}")
    say(f"記録: {record_path(name)}")
    return 0


def trials_of(name: str) -> dict:
    """upload が投稿の記録に残す、この動画のカテゴリと当てた試行。"""
    d = an.read_json(record_path(name), {})
    return {"kind": d.get("kind"), "active": d.get("active") or [], "applied": d.get("applied") or []}


# --- 判定（evaluate） ---

def _median(v: list[float]) -> float | None:
    return statistics.median(v) if v else None


def judge(c: dict, rows: list[dict], s: dict, now: dt.datetime, confirm: bool = False, rep: dict | None = None) -> dict:
    """当てた・当てない・変更前・長期の基準線で比べた判定（改善・悪化・保留・効果なし）。比べる値は直した決まりの指標
    （analytics.TARGET_METRIC。confirm なら 28 日分）。値の無い動画は入れず、取れるはずなのに記録待ちの動画は数えておく。"""
    metric = an.TARGET_METRIC[c["target"]][1 if confirm else 0]
    base_key = an.TARGET_METRIC[c["target"]][0]
    start = an.parse_time(c["at"])
    recs = {r.get("name"): r for r in _records()}
    treated, control, before, others = [], [], [], []  # others: 長期の基準線（当てた動画を除く全部）
    waiting = {"treated": 0, "control": 0}
    for r in rows:
        if r["kind"] != c["kind"]:
            continue
        a = recs.get(r.get("name")) or {}
        side = "treated" if c["id"] in (a.get("applied") or []) else "control" if c["id"] in (a.get("active") or []) else None
        if r.get(metric) is None:
            if side and (r.get("metric_state") or {}).get(base_key) == "記録待ち":
                waiting[side] += 1
            continue
        if side == "treated":
            treated.append(r)
            continue
        others.append(r)
        if side == "control":
            control.append(r)
        elif an.parse_time(r["published"]) < start:
            before.append(r)
    before = before[-s["before_videos"]:]
    tv = [r[metric] for r in treated]
    cv = [r[metric] for r in control]
    base = _median([r[metric] for r in others])
    out = {"metric": metric, "n_treated": len(tv), "n_control": len(cv), "n_before": len(before),
           "treated_median": _median(tv), "control_median": _median(cv), "before_median": _median([r[metric] for r in before]),
           "baseline_median": base, "age_days": round((now - start).total_seconds() / 86400, 1), "waiting": waiting,
           "notes": []}
    need = s["trial_min_videos"]
    lim = {"improve": s[f"{c['target']}_improve"], "worsen": s[f"{c['target']}_worsen"]}
    if len(tv) < need or len(cv) < need or out["age_days"] < s["trial_min_days"]:
        out["verdict"] = "保留"
        out["notes"].append(f"本数・日数がまだ足りない（当てた {len(tv)}／{need} 本・当てない {len(cv)}／{need} 本・"
                            f"{out['age_days']:g}／{s['trial_min_days']} 日）")
    else:
        out.update(_verdict(tv, cv, base, out["before_median"], s, lim))
        if out["verdict"] in ("改善", "悪化"):
            cut = s["outlier_factor"] * statistics.median(tv + cv)
            t2, c2 = [x for x in tv if x <= cut], [x for x in cv if x <= cut]
            if (len(t2), len(c2)) != (len(tv), len(cv)) and t2 and c2 and (
                    _verdict(t2, c2, base, out["before_median"], s, lim)["verdict"] != out["verdict"]):
                out["notes"].append(f"中央値の {s['outlier_factor']:g} 倍を超える動画を外すと結果が変わるので保留")
                out["verdict"] = "保留"
        if out["verdict"] == "改善":  # 採用は慎重に。戻す（元の決まりに戻る）側は季節・全体の動きでは待たない（YMM4 版 P97）
            br = _season_near(s, start.date(), now.date())
            if br:
                out["notes"].append(f"休みの切れ目（{br}）をまたぐので、改善でも採用は保留")
                out["verdict"] = "保留"
            shifted = [w for w in (rep or {}).get("index") or []
                       if w.get("shift") is not None and abs(w["shift"]) >= s["index_shift"] and w["week"] >= _week(start)]
            if shifted:
                out["notes"].append(f"チャンネル全体が動いた週（{shifted[-1]['week']} {shifted[-1]['shift']:+.0%}）があるので、"
                                    "改善でも採用は保留")
                out["verdict"] = "保留"
    if out["verdict"] == "保留" and out["age_days"] > s["trial_max_days"]:
        if not confirm and any(waiting.values()) and (
                len(tv) + waiting["treated"] >= need and len(cv) + waiting["control"] >= need):
            out["notes"].append(f"{s['trial_max_days']} 日たったが、{an.METRIC_NAMES[base_key]}の記録待ちが当てた "
                                f"{waiting['treated']} 本・当てない {waiting['control']} 本あり、そろえば本数に届くので待つ")
        else:
            out["verdict"] = "効果なし"
            out["notes"].append(f"{s['trial_max_days']} 日たっても判定が出ないので、決まりを増やさないよう戻す")
    return out


def _week(t: dt.datetime) -> str:
    y, w, _ = t.isocalendar()
    return f"{y}-W{w:02d}"


def _verdict(tv: list[float], cv: list[float], base: float | None, before: float | None, s: dict, lim: dict) -> dict:
    tm, cm = statistics.median(tv), statistics.median(cv)
    ratio = (tm / cm - 1) if cm > 0 else 0.0
    above = sum(1 for x in tv if base is not None and x > base) / len(tv)
    before_ok = before is None or tm >= before
    if ratio <= lim["worsen"] or above < s["above_baseline_worsen"]:
        v = "悪化"
    elif ratio >= lim["improve"] and above > s["above_baseline_improve"] and before_ok:
        v = "改善"
    else:
        v = "保留"
    return {"verdict": v, "control_ratio": round(ratio, 3), "above_baseline": round(above, 3), "before_ok": before_ok}


def summary(j: dict) -> str:
    key = j["metric"].removesuffix("28")
    days = "28 日分" if j["metric"].endswith("28") else "7 日分"
    parts = [f"{an.METRIC_NAMES.get(key, key)}（{days}）で 当てた {j['n_treated']} 本・当てない {j['n_control']} 本"]
    if "control_ratio" in j:
        parts.append(f"対照比 {j['control_ratio']:+.0%}")
        parts.append(f"長期の中央値超え {round(j['above_baseline'] * j['n_treated'])}/{j['n_treated']}")
        if not j.get("before_ok", True):
            parts.append("変更前より下")
    parts += j["notes"]
    return "、".join(parts)


def _remove_lines(text: str, cid: str) -> str:
    for name in SECTIONS:
        keep = [ln.strip() for ln in section_lines(text, name) if LINE.match(ln.strip()).group(1) != cid]
        text = replace_section(text, name, keep)
    return text


def revert(pack: config.Pack, c: dict, verdict: str, j: dict, now: dt.datetime) -> str:
    """変更のコミットを revert する（逆の差分を文書に当てる）。変更履歴は消さずに「戻した」を足す。"""
    doc = pack.dir / c["doc"]
    hist = history_path(pack)
    busy = dirty(pack, [doc, hist])
    if busy:
        raise Refused(f"決まりの文書か変更履歴にコミットしていない変更があるので、{c['id']} を戻していません（{busy}）")
    cs = commits_of(pack, c["id"])
    targets = [h for h in (cs.get("採用する"), cs.get("試す")) if h]
    how = "revert"
    before, nl = read_doc(doc)
    msg = f"{c['id']} を戻す（{verdict}）: {c['text']}\n\n{summary(j)}\n\n" + "\n".join(f"This reverts commit {h}." for h in targets)
    with guarded(pack, [doc, hist]):
        for h in targets:
            patch = git(pack, "diff", f"{h}^", h, "--", c["doc"]).stdout
            if patch.strip() and git(pack, "apply", "-R", "--", inp=patch, check=False).returncode != 0:
                how = "lines"
                break
        after = read_doc(doc)[0]
        if how == "lines" or not targets or f"[{c['id']}｜" in after:
            # 差分が当たらない（後の変更とぶつかる）・コミットが見つからないときは、その行だけを外す
            after = _remove_lines(before, c["id"])
            how = "lines"
        write_doc(doc, after, nl)  # git apply が改行を変えても、元の形に戻す
        guard(before, after)
        append_event(pack, {"event": "reverted", "id": c["id"], "date": now.date().isoformat(), "at": an.iso(now),
                            "verdict": verdict, "how": how, "reverts": targets, "evaluation": _ev_body(j)})
        return commit(pack, [doc, hist], msg)


def adopt(pack: config.Pack, c: dict, j: dict, now: dt.datetime) -> str:
    doc = pack.dir / c["doc"]
    hist = history_path(pack)
    busy = dirty(pack, [doc, hist])
    if busy:
        raise Refused(f"決まりの文書か変更履歴にコミットしていない変更があるので、{c['id']} を採用していません（{busy}）")
    text, nl = read_doc(doc)
    trial = [ln.strip() for ln in section_lines(text, "trial") if LINE.match(ln.strip()).group(1) != c["id"]]
    note = (f"採用 {now.date().isoformat()}・{summary(j)}")
    trend = [ln.strip() for ln in section_lines(text, "trend")] + [line_for(c, note)]
    new = replace_section(replace_section(text, "trial", trial), "trend", trend)
    with guarded(pack, [doc, hist]):
        write_doc(doc, new, nl)
        append_event(pack, {"event": "adopted", "id": c["id"], "date": now.date().isoformat(), "at": an.iso(now),
                            "evaluation": _ev_body(j)})
        return commit(pack, [doc, hist], f"{c['id']} を採用する: {c['text']}\n\n{summary(j)}")


def record_event(pack: config.Pack, ev: dict, msg: str) -> str:
    with guarded(pack, [history_path(pack)]):
        append_event(pack, ev)
        return commit(pack, [history_path(pack)], msg)


def _ev_body(j: dict) -> dict:
    return {k: j.get(k) for k in ("verdict", "metric", "n_treated", "n_control", "n_before", "treated_median",
                                  "control_median", "before_median", "baseline_median", "control_ratio",
                                  "above_baseline", "before_ok", "age_days", "waiting", "notes")}


def evaluate(now: dt.datetime | None = None, act: bool = True, say=print) -> list[str]:
    """試行中と採用済み（28 日後の見直し）の変更を判定し、知らせる文を返す。"""
    now = now or an.local_now()
    news: list[str] = []
    seen: set[str] = set()
    for key in an.channels():
        try:
            pack = tuning_pack(key)
        except RyousanError:
            continue
        if pack.dir in seen:
            continue
        seen.add(pack.dir)
        try:
            ensure_git(pack)
        except Refused as e:
            news.append(str(e))
            continue
        why = not_tuner(pack) if act else None
        if why:
            news.append(not_tuner_note(pack, why) + "。試行の判定・採用・戻しと新しい試行はしません（記録と分析は続けます）")
            continue
        for c in list(changes(pack).values()):
            if c["status"] not in ("試行中", "採用") or (c["status"] == "採用" and c.get("recheck")):
                continue
            s = an.settings(c["channel"])
            rep = an.build_report(c["channel"], now)
            rows = rep["categories"][c["kind"]]["rows"]
            label = f"{c['id']}「{c['text']}」（{c['channel']}・{kind_label(c['channel'], c['kind'])}・{TARGETS[c['target']]}）"
            purpose = an.kind_purpose(an.channel_profile(c["channel"]), c["kind"])
            if c["status"] == "採用" and purpose in an.NO_TUNING:
                continue
            was = c.get("purpose") or an.DEFAULT_PURPOSE
            if c["status"] == "試行中" and purpose != was:
                j = judge(c, rows, s, now, rep=rep)
                j["verdict"] = PURPOSE_CHANGED
                j["notes"].append(f"型の目的が {was} から {purpose} に変わったので、指標の読み方が変わる試行は戻す")
                if not act:
                    news.append(f"{label}: {PURPOSE_CHANGED}で戻す（{summary(j)}）")
                    continue
                try:
                    h = revert(pack, c, PURPOSE_CHANGED, j, now)
                    news.append(f"{label} を戻しました: {PURPOSE_CHANGED}（{summary(j)}。コミット {h[:7]}）")
                except RyousanError as e:
                    news.append(f"{label}: {PURPOSE_CHANGED}で戻せませんでした（{e}）。文書と変更履歴は前のまま")
                continue
            if c["status"] == "採用":
                j = judge(c, rows, s, now, confirm=True, rep=rep)
                if j["n_treated"] < s["trial_min_videos"] or j["n_control"] < s["trial_min_videos"]:
                    continue
                if not act:
                    news.append(f"{label}: {s['confirm_day']} 日後の見直し {j['verdict']}（{summary(j)}）")
                    continue
                if j["verdict"] == "悪化":
                    h = revert(pack, c, "28 日後の見直しで悪化", j, now)
                    news.append(f"{label} を戻しました: {s['confirm_day']} 日後の見直しで悪化（{summary(j)}。コミット {h[:7]}）")
                else:
                    record_event(pack, {"event": "rechecked", "id": c["id"], "date": now.date().isoformat(),
                                        "at": an.iso(now), "evaluation": _ev_body(j)},
                                 f"{c['id']} の {s['confirm_day']} 日後の見直し: {j['verdict']}")
                    news.append(f"{label}: {s['confirm_day']} 日後の見直しは{j['verdict']}なので残します（{summary(j)}）")
                continue
            j = judge(c, rows, s, now, rep=rep)
            last = c["evaluations"][-1]["evaluation"] if c["evaluations"] else None
            changed = last is None or (last.get("verdict"), last.get("n_treated"), last.get("n_control")) != \
                (j["verdict"], j["n_treated"], j["n_control"])
            if not act:
                news.append(f"{label}: {j['verdict']}（{summary(j)}）")
                continue
            try:
                if j["verdict"] in ("悪化", "効果なし"):
                    h = revert(pack, c, j["verdict"], j, now)
                    news.append(f"{label} を戻しました: {j['verdict']}（{summary(j)}。コミット {h[:7]}）")
                elif j["verdict"] == "改善":
                    h = adopt(pack, c, j, now)
                    news.append(f"{label} を採用しました: 改善（{summary(j)}。傾向の節に移した。コミット {h[:7]}）")
                elif changed:
                    record_event(pack, {"event": "evaluated", "id": c["id"], "date": now.date().isoformat(),
                                        "at": an.iso(now), "evaluation": _ev_body(j)},
                                 f"{c['id']} の判定: 保留（{summary(j)}）")
                    news.append(f"{label}: 保留（{summary(j)}）")
                else:
                    news.append(f"{label}: 保留のまま（{summary(j)}）")
            except RyousanError as e:  # 1 件の失敗で起動時の分析を止めない（書いたものは guarded が戻す）
                news.append(f"{label}: 判定 {j['verdict']} を反映できませんでした（{e}）。文書と変更履歴は前のまま")
    return news


def evaluate_all(act: bool = True, now: dt.datetime | None = None, say=print) -> int:
    news = evaluate(now, act, say)
    for n in news or ["試行中の変更はありません"]:
        say(f"- {n}")
    return 0


# --- 起動時（auto） ---

def auto(snapshot_first: bool = True, force: bool = False, now: dt.datetime | None = None, http=None, fetch=None,
         say=print) -> int:
    now = now or an.local_now()
    keys = an.channels()
    if not keys:
        say("再生数の分析: 記録するチャンネルがありません（パックの pack.json の channel.youtube_channel_id が要ります）")
        return 0
    st = an.read_json(an.root() / an.STATE, {"version": 1})
    notes: list[str] = []
    if snapshot_first:
        for key in keys:
            last = an.parse_time((st.get("last_snapshot") or {}).get(key))
            if last is None or (now - last).total_seconds() > SNAPSHOT_STALE_HOURS * 3600:
                try:
                    r = an.snapshot_channel(key, now, http, fetch)
                    st = an.read_json(an.root() / an.STATE, {"version": 1})
                    st.setdefault("last_snapshot", {})[key] = an.iso(now)
                    an.write_json(an.root() / an.STATE, st)
                    notes.append(f"{key} の再生数を記録した（{r['count']} 本、{r['source']}）" +
                                 "".join(f"。{n}" for n in r["notes"]))
                except RyousanError as e:
                    notes.append(f"{key} の再生数を記録できなかった（{e}）")
    fails: list[str] = []
    done = an.analyze(keys, now, say=fails.append)
    reps = {k: rep for k, (rep, _) in done.items()}
    paths = {k: p for k, (_, p) in done.items()}
    counts = an.comparable_counts(reps)
    st = an.read_json(an.root() / an.STATE, {"version": 1})
    last_p = an.parse_time(st.get("last_proposal"))
    s0 = an.settings(keys[0])
    every = s0["analyze_every_days"]
    grown = counts != st.get("comparable")
    due = bool(reps) and (force or last_p is None or ((now - last_p).days >= every and grown))
    if due:
        st.update(last_proposal=an.iso(now), comparable=counts)
        an.write_json(an.root() / an.STATE, st)
    news = evaluate(now, act=True, say=say)
    when = ("今回分析した" if reps else "分析できなかった") + "。変更を作る機会: " + (
        "今回" if due else f"前回 {last_p.date().isoformat()}。{every} 日ごと・比べられる動画が増えたら次" if last_p else "なし")
    say(f"再生数の分析（{when}）:")
    for n in notes:
        say(f"  記録: {n}")
    for n in fails:
        say(f"  {n}")
    can_make = []
    tuner: dict[Path, bool] = {}
    for k, rep in reps.items():
        for kind, cat in rep["categories"].items():
            line = f"  {k}・{an.kind_labels(rep)[kind]}: {cat['status']}（{cat['why']}）{an.purpose_suffix(cat)}"
            try:
                pack = tuning_pack(k)
                cur = active(pack, k, kind)
            except RyousanError:
                pack, cur = None, None
            if cur:
                line += f"。試行中: {cur['id']}「{cur['text']}」（{an.target_label(cur['target'])}で判定）"
            say(line)
            ok = [t for t, x in cat["targets"].items() if x["status"] == "比べられる"]
            if pack is not None and pack.dir not in tuner:
                tuner[pack.dir] = not_tuner(pack) is None
            if due and pack is not None and cur is None and ok and tuner[pack.dir]:
                can_make.append((k, kind, ok, paths.get(k)))
    for k, kind, ok, p in can_make:
        say(f"変更を作れる: channel={k} kind={kind} target={'|'.join(ok)}"
            f"（{'・'.join(an.target_label(t) for t in ok)}で判定。レポート {p}）")
    say("知らせること:" if news else "知らせること: なし")
    for n in news:
        say(f"  - {n}")
    return 0


def status(say=print) -> int:
    st = an.read_json(an.root() / an.STATE, {"version": 1})
    say(f"最後の分析: {st.get('last_analysis') or 'まだ'}")
    say(f"この PC の名前: {pc_name() or '取れない'}（pack.json の analytics.tuner に書くと、この PC が決まりを直す担当になる）")
    for k in an.channels():
        snaps = an.read_jsonl(an.ch_dir(k) / an.SNAP)
        api = (st.get("analytics_api") or {}).get(k) or {}
        say(f"{k}: 記録 {len(snaps)} 回（最後 {snaps[-1]['at'] if snaps else 'なし'}）・YouTube Analytics API {api.get('status', '未確認')}")
        try:
            pack = tuning_pack(k)
            why = not_tuner(pack)
            say(f"  決まりを直す担当: {'この PC' if why is None else 'ほかの PC（' + why + '）'}")
            for c in changes(pack).values():
                if c["channel"] == k:
                    say(f"  {c['id']} {c['status']}: {c['text']}（{kind_label(k, c['kind'])}・{TARGETS[c['target']]}）")
        except RyousanError:
            pass
    return 0


def init_docs_cli(pack_name: str | None, say=print) -> int:
    pack = config.pack_named(pack_name) if pack_name else tuning_pack()
    for target in TARGETS:
        try:
            p = doc_path(pack, target)
        except Refused as e:
            say(f"{TARGETS[target]}: {e}")
            continue
        old, nl = read_doc(p)
        new = init_text(old)
        if new == old:
            say(f"{TARGETS[target]}: 節はもうあります（{p}）")
        else:
            write_doc(p, new, nl)
            say(f"{TARGETS[target]}: 「傾向」「試行中」の節を足しました（{p}。コミットはしていません）")
    hp = history_path(pack)
    if not hp.exists():
        hp.parent.mkdir(parents=True, exist_ok=True)
        hp.write_text("", encoding="utf-8")
        say(f"変更履歴を作りました: {hp}")
    return 0
