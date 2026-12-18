"""チャンネルの聞き取り（channel スキルの補助。YMM4 版 P333〜P339、docs/段B-B3.5-聞き取り.md 3 章・8 章）。

使い方:
  python -m src.interview start <パック名> [--redo]          # 下書きを始める（あれば続きを出す。--redo は済んだ聞き取りのやり直し）
  python -m src.interview status <パック名>                  # 下書き（作業フォルダの interview/<パック名>/draft.json）の済んだ段・目的で聞くこと・次の段・直すこと
  python -m src.interview copy <パック名> <出どころの id> <ファイルか URL>...   # 資料の写しを作業フォルダの sources/<パック名>/<id>/ に残す
  python -m src.interview write <パック名>                   # 下書きを素材パックに書く（pack.json・方針の文書・タイトルの決まり・資料の写し）
  python -m src.interview ready [--format <名前> | --pack <名前>]  # 量産・タイトル案の前: 聞き取りが済んでいるか

途中の答えは下書きにだけ書き、パックに書くのは write の 1 回だけ（半端な profile で量産が動かないように）。
ready の終了コード: 0 = 始めてよい（聞き取り済みか、brand・domain・formats_of の無い今までのパック）、2 = 聞き取りがまだ、1 = エラー。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import re
import shutil
import sys
import urllib.error
import urllib.request
from pathlib import Path

from . import brand, config, domain, profile, promo, validate
from .errors import RyousanError
from .config import load_json, save_json
from .console import utf8_console

SCHEMA = "interview"
DRAFT = "draft.json"
COPY_RECORD = "写し.json"
TITLE_GUIDE = "タイトルの決まり.md"
PACK_SOURCES = "sources"
TEMPLATE_DIR = Path(__file__).resolve().parent.parent.parent / "templates" / "pack"
PACK_NAME = re.compile(r"[a-z0-9][a-z0-9\-]*")
STEPS = (("purpose", "1 目的を聞く"), ("materials", "2 資料を集める"), ("draft", "3 下書きを作る"),
         ("rulings", "4 食い違いを選んでもらう"), ("confirm", "5 下書きを見せて直してもらう"),
         ("never_show", "6 映さないものを決める"))
WRITE_STEP = "7 パックに書く（python -m src.interview write）"
UA = "aviutl-ryousan-interview"
PAGE_EXT = {".html", ".htm", ".md", ".txt", ".json", ".pdf", ".xml"}

# 目的で聞くこと（設計 3.2 節）。宣伝が 1 つでもあれば核と行動を聞く（目的が複数なら和集合）
ALL = frozenset(profile.PURPOSES)
TELL = frozenset({"knowledge", "explain", "learn", "other"})
QUESTIONS = (("domain", "分野（名前・語・動画の型）", ALL),
             ("core", "核（毎日くり返すこと）とほかとの違い", frozenset({"promote"})),
             ("audience", "見る人", ALL - {"notice"}),
             ("action", "最後にしてほしい行動とその情報（告知の中身）", frozenset({"promote"})),
             ("ending", "終わり方（登録のお願い・次の動画の案内・何も言わない）", TELL),
             ("read_more", "どこで詳しく読めるか（告知の中身）", frozenset({"notice"})),
             ("sources", "事実の出どころ", ALL),
             ("never_show", "映してはいけないもの", ALL))
ENDINGS = {"subscribe": "チャンネル登録のお願い", "next": "次の動画・関連の案内", "none": "何も言わずに終わる",
           "other": "そのほか"}


def draft_path(pack_name: str) -> Path:
    return config.workspace_dir() / "interview" / pack_name / DRAFT


def copies_dir(pack_name: str, sid: str) -> Path:
    return config.workspace_dir() / "sources" / pack_name / sid


def pack_copy_at(sid: str) -> str:
    """files の出どころの写しを置く、チャンネルのパックの中の場所（パスの変数で）。"""
    return f"${{CHANNEL}}/{PACK_SOURCES}/{sid}"


def _check_name(pack_name: str) -> None:
    if not PACK_NAME.fullmatch(pack_name):
        raise RyousanError(f"パックの名前は英小文字・数字・- で書きます（素材パックのフォルダの名前にもなる）: {pack_name!r}")


def load_draft(pack_name: str) -> dict | None:
    p = draft_path(pack_name)
    if not p.is_file():
        return None
    d = load_json(p, "聞き取りの下書き")
    validate.check(f"聞き取りの下書き {p}", d, SCHEMA)
    if d["pack"] != pack_name:
        raise RyousanError(f"聞き取りの下書き {p} の pack が {d['pack']!r} です（フォルダの名前 {pack_name!r} と揃えてください）")
    return d


def purposes(d: dict) -> set[str]:
    pp = d.get("purpose") or {}
    return {pp["purpose"], *(pp.get("kind_purposes") or {}).values()} if pp else set()


# --- 目的で聞くこと ---

def asked(ps: set[str]) -> list[tuple[str, str]]:
    return [(k, label) for k, label, on in QUESTIONS if ps & on]


def not_asked(ps: set[str]) -> list[tuple[str, str]]:
    return [(k, label) for k, label, on in QUESTIONS if not ps & on]


def _answered(d: dict, key: str) -> bool:
    if key in ("action", "read_more"):
        return bool(d.get("promo"))
    return bool(d.get(key))


def writes_core(d: dict) -> bool:
    return "promote" in purposes(d) and bool(d.get("core"))


def unused(d: dict) -> list[str]:
    """目的を変えて、今の目的では使わなくなった答え（パックには書かない）。"""
    ps = purposes(d)
    out = []
    if d.get("core") and "promote" not in ps:
        out.append("核（core）: 目的に宣伝が無いので、パックに書きません")
    if d.get("ending") and not ps & TELL:
        out.append("終わり方（ending）: 今の目的では聞かないので使いません")
    return out


# --- 事実と出どころ ---

def facts(d: dict, every: bool = False) -> list[tuple[str, list | None]]:
    """出どころの要る事実（場所の名前, from）。every なら、パックに書かない事実（目的を変えた後の核）も入れる。"""
    fr = d.get("from") or {}
    out = []
    if (d.get("brand") or {}).get("name"):
        out.append(("brand.name", fr.get("brand.name")))
    if every or writes_core(d):
        out += [(f"core.{k}", fr.get(f"core.{k}")) for k in ("loop", "difference") if (d.get("core") or {}).get(k)]
    pr = d.get("promo") or {}
    out += [(f"promo.lines.{k}", fr.get(f"promo.lines.{k}")) for k in pr.get("lines") or {}]
    out += [(f"promo.slots.{k}", fr.get(f"promo.slots.{k}")) for k, v in (pr.get("slots") or {}).items() if "text" in v]
    for s in (d.get("policy") or {}).get("sections") or []:
        out += [(f"方針の文書の「{s['heading']}」の「{_short(p['text'])}」", p.get("from")) for p in s["points"]]
    out += [(f"タイトルの決まりの「{_short(p['text'])}」", p.get("from")) for p in d.get("title_policy") or []]
    return out


def _short(s: str, n: int = 24) -> str:
    s = s.replace("\n", " ")
    return s if len(s) <= n else s[:n] + "…"


def fact_problems(d: dict) -> list[str]:
    ids = {s["id"] for s in d.get("sources") or []}
    out = []
    for key, refs in facts(d):
        if not refs:
            out.append(f"出どころの無い事実: {key}（資料で確かめて出どころを書くか、利用者に聞いて利用者の言葉（kind user）の出どころで"
                       f"書くか、消して聞くことに回してください）")
            continue
        bad = sorted({r["source"] for r in refs} - ids)
        if bad:
            out.append(f"{key} の出どころ {bad} が sources の id {sorted(ids)} にありません")
    have = {k for k, _ in facts(d, every=True)}
    out += [f"from の {k} に当たる事実が下書きにありません（書き違いか、消した事実の出どころ）" for k in (d.get("from") or {})
            if k not in have]
    return out


# --- 段の進み ---

def step_problems(d: dict, step: str) -> list[str]:
    """済みの印がある段が、パックに書けるだけ揃っているか。"""
    if step == "purpose":
        return [] if d.get("purpose") else ["目的（purpose）がありません"]
    if step == "materials":
        return [] if d.get("sources") else ["事実の出どころ（sources）がありません（資料が無ければ利用者の言葉（kind user）の 1 件）"]
    if step == "rulings":
        return [] if "rulings" in d else ["食い違いの裁定（rulings）がありません（食い違いが無ければ空の配列）"]
    if step == "confirm":
        out = [f"聞くことが {len(d['asks'])} 件残っています: " + "、".join(a["key"] for a in d["asks"])] if d.get("asks") else []
        if not d.get("brand"):
            out.append("ブランド（brand。チャンネルの名前）がありません")
        ps = purposes(d)
        names = "・".join(sorted(ps))
        out += [f"{label}がありません（目的 {names} で聞くこと）" for k, label in asked(ps)
                if k not in ("sources", "never_show") and not _answered(d, k)]
        e = d.get("ending")
        if e and ps & TELL and e["kind"] != "none" and not d.get("promo"):
            out.append(f"終わり方が「{ENDINGS[e['kind']]}」なのに、締めの台詞を書く告知の中身（promo）がありません")
        return out
    if step == "never_show":
        ns = d.get("never_show")
        if not ns:
            return ["映さないもの（never_show）がありません"]
        lack = [r for r in profile.ALWAYS_NEVER_SHOW if r not in {x["reason"] for x in ns}]
        return [f"映さないものに reason {lack} の行がありません（聞かなくても必ず入れる）"] if lack else []
    return []


def progress(d: dict | None) -> tuple[list[tuple[str, str, str | None]], str | None, list[str]]:
    """段ごとの (key, 名前, 済んだ日)、次の段の名前（全部済めば WRITE_STEP、書いた後は None）、直すこと。"""
    steps = (d or {}).get("steps") or {}
    rows = [(k, label, steps.get(k)) for k, label in STEPS]
    if d is None:
        return rows, STEPS[0][1], []
    fp = fact_problems(d)
    probs, nxt = [], None
    for k, label, done in rows:
        bad = (step_problems(d, k) + (fp if k == "confirm" else [])) if done else []
        probs += [f"{label}: {p}" for p in bad]
        if nxt is None and (not done or bad):
            nxt = label
    if not steps.get("confirm"):
        probs += fp
    if nxt is None:
        nxt = None if d.get("written") and not d.get("redo") else WRITE_STEP
    return rows, nxt, probs


def remaining(pack_name: str) -> str:
    try:
        d = load_draft(pack_name)
    except RyousanError as e:
        return f"下書きが壊れています: {e}"
    if d is None:
        return "下書きがありません。残り: 1〜7 のすべて"
    rows, nxt, _ = progress(d)
    left = [label.split(" ", 1)[1] for _, label, done in rows if not done]
    return (f"{draft_path(pack_name)} から続き。次: {nxt}" + (f"。残り: {'・'.join(left)}・パックに書く" if left else ""))


def _interviewed(cur: config.Pack | None) -> str | None:
    return (cur.data.get(profile.KEY) or {}).get("interviewed") if cur is not None else None


def status_lines(pack_name: str) -> list[str]:
    p = draft_path(pack_name)
    d = load_draft(pack_name)
    done_at = _interviewed(_current(pack_name))
    L = []
    if done_at and not (d and d.get("redo")):
        L.append(f"素材パック {pack_name} の聞き取りは済んでいます（{done_at}）。やり直すのは利用者が頼んだときだけ"
                 f"（python -m src.interview start {pack_name} --redo）")
    if d is None:
        return L + [f"聞き取りの下書きはまだありません: {p}", f"次: {STEPS[0][1]}" if not done_at else "次: なし"]
    rows, nxt, probs = progress(d)
    L.append(f"聞き取りの下書き: {p}（素材パック {pack_name}" + ("。やり直し" if d.get("redo") else "") + "）")
    for k, label, done in rows:
        extra = ""
        if done and k == "purpose" and d.get("purpose"):
            pp = d["purpose"]
            extra = f" {pp['purpose']}（{profile.PURPOSES[pp['purpose']]}）" + "".join(
                f"、型 {t}: {v}" for t, v in (pp.get("kind_purposes") or {}).items())
        if done and k == "materials":
            extra = f" 出どころ {len(d.get('sources') or [])} 件"
        if done and k == "rulings":
            extra = f" 裁定 {len(d.get('rulings') or [])} 件"
        if done and k == "never_show":
            extra = f" {len(d.get('never_show') or [])} 件"
        L.append(f"  {label}: " + (f"済み（{done}）{extra}" if done else "まだ"))
    L.append(f"  {WRITE_STEP}: " + (f"済み（{d['written']}）" if d.get("written") else "まだ"))
    ps = purposes(d)
    if ps:
        L.append("目的で聞くこと: " + "・".join(label for _, label in asked(ps)))
        L.append("目的で聞かないこと: " + ("・".join(label for _, label in not_asked(ps)) or "なし"))
    if unused(d):
        L.append("目的で要らなくなった答え:")
        L += [f"  - {x}" for x in unused(d)]
    if d.get("asks"):
        L.append(f"聞くこと（{len(d['asks'])} 件）:")
        L += [f"  - {a['key']}: {a['ask']}" for a in d["asks"]]
    if probs:
        L.append("直すこと:")
        L += [f"  - {x}" for x in probs]
    L.append(f"次: {nxt}" if nxt else "次: なし（パックに書きました。python -m src.profile show で確かめる）")
    return L


# --- 始める・やり直す ---

def _seed(cur: config.Pack, pack_name: str, today: str) -> dict:
    """下書きの無い PC で、済んだ聞き取りをやり直すときの下書き（パックの今の値から）。"""
    data, pf = cur.data, cur.data[profile.KEY]
    d = {"version": 1, "pack": pack_name, "redo": True, "steps": {k: pf["interviewed"] for k, _ in STEPS},
         "purpose": {k: pf[k] for k in ("purpose", "purpose_note", "kind_purposes") if k in pf},
         "note": f"{today} に素材パックの値から作った。出どころの記録（from）はパックに無いので付け直す"}
    d.update({k: pf[k] for k in ("sources", "audience", "core", "rulings", "never_show", "formats_without_promo") if k in pf})
    d.update({k: data[k] for k in ("title", "brand", "domain", "promo", config.FORMATS_OF) if k in data})
    if data.get("channel"):
        d["channel"] = {k: v for k, v in data["channel"].items() if k in ("youtube_channel_id", "min_views", "title_guide")}
    return d


def start(pack_name: str, redo: bool = False, today: str | None = None) -> list[str]:
    _check_name(pack_name)
    today = today or dt.date.today().isoformat()
    d = load_draft(pack_name)
    cur = _current(pack_name)
    done_at = _interviewed(cur)
    if d is not None:
        if redo and not d.get("redo"):
            d["redo"] = True
            save_json(draft_path(pack_name), d)
            return ["前の下書きをやり直しに使います（済んだ段の答えは残っています。頼まれた段の答えだけを書き替える）"] + status_lines(pack_name)
        return status_lines(pack_name)
    if done_at and not redo:
        return status_lines(pack_name)
    if done_at:
        d = _seed(cur, pack_name, today)
        msg = "下書きが無いので、素材パックの今の値から下書きを作りました（やり直し）。事実の出どころは付け直してください"
    else:
        d = {"version": 1, "pack": pack_name, "steps": {}}
        msg = "聞き取りの下書きを始めました" + (f"（素材パック {pack_name} はもうあり、書くときは今の設定を残して足します）" if cur else "")
    save_json(draft_path(pack_name), d)
    return [msg] + status_lines(pack_name)


# --- 資料の写し ---

def _url_name(url: str) -> str:
    rest = re.sub(r"^https?://", "", url).rstrip("/")
    name = re.sub(r"[^A-Za-z0-9._\-]+", "_", rest).strip("_") or "page"
    return name if Path(name).suffix.lower() in PAGE_EXT else name + ".html"


def _fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read()
    except (urllib.error.URLError, OSError) as e:
        raise RyousanError(f"頁を読めません: {url}（{e}）") from e


def copy_sources(pack_name: str, sid: str, targets: list[str], today: str | None = None) -> tuple[Path, list[str]]:
    _check_name(pack_name)
    if not re.fullmatch(r"[A-Za-z0-9_\-]+", sid):
        raise RyousanError(f"出どころの id は英数字と _ - だけで書きます: {sid!r}")
    today = today or dt.date.today().isoformat()
    root = copies_dir(pack_name, sid)
    got = []
    for t in targets:
        if re.match(r"^https?://", t):
            name, data = _url_name(t), _fetch(t)
        else:
            src = Path(t)
            if not src.is_file():
                raise RyousanError(f"写す資料のファイルがありません（フォルダは中のファイルを 1 つずつ渡す）: {t}")
            name, data = src.name, src.read_bytes()
        if name == COPY_RECORD:
            raise RyousanError(f"{COPY_RECORD} は写しの記録の名前なので、資料に使えません: {t}")
        if not data.strip():
            raise RyousanError(f"資料が空です: {t}")
        got.append((t, name, data))
    root.mkdir(parents=True, exist_ok=True)
    rp = root / COPY_RECORD
    rec = load_json(rp, "写しの記録") if rp.is_file() else {"version": 1, "files": []}
    for t, name, data in got:
        (root / name).write_bytes(data)
        rec["files"] = [x for x in rec["files"] if x["name"] != name] + [
            {"name": name, "from": t, "sha1": hashlib.sha1(data).hexdigest(), "bytes": len(data), "date": today}]
    save_json(rp, rec)
    return root, [n for _, n, _ in got]


def _pack_copies(d: dict) -> list[dict]:
    """write でパックの sources/<id>/ に写す files の出どころ（at が pack_copy_at のもの）。"""
    return [s for s in d.get("sources") or [] if s["kind"] == "files" and s["at"] == pack_copy_at(s["id"])]


# --- パックに書く ---

def _packs() -> list[config.Pack]:
    """素材パックのフォルダのパック（空のフォルダなら空。config.packs は止める）。"""
    root = config.packs_dir()
    return config.packs() if any((x / config.PACK_FILE).is_file() for x in root.iterdir()) else []


def _current(pack_name: str) -> config.Pack | None:
    for p in _packs():
        if p.name == pack_name:
            return p
    return None


def profile_of(d: dict, today: str) -> dict:
    pp = d["purpose"]
    out = {"version": 1, "interviewed": today, "purpose": pp["purpose"]}
    out.update({k: pp[k] for k in ("purpose_note", "kind_purposes") if k in pp})
    if d.get("audience"):
        out["audience"] = d["audience"]
    elif purposes(d) == {"notice"}:
        out["audience"] = {"who": "inside"}
    if writes_core(d):
        out["core"] = d["core"]
    out["sources"] = d["sources"]
    if d.get("rulings"):
        out["rulings"] = d["rulings"]
    out["never_show"] = d["never_show"]
    if d.get("formats_without_promo"):
        out["formats_without_promo"] = d["formats_without_promo"]
    return out


def pack_data(d: dict, cur: dict | None, today: str) -> dict:
    name = d["pack"]
    data = dict(cur) if cur else {"version": 1, "name": name, "title": d.get("title") or (d.get("brand") or {}).get("name") or name,
                                  "visibility": "internal", "formats": [], "assets_manifest": "assets.json"}
    if d.get("title"):
        data["title"] = d["title"]
    if config.FORMATS_OF in d:
        data[config.FORMATS_OF] = d[config.FORMATS_OF]
    ch = dict(data.get("channel") or {})
    ch.update(d.get("channel") or {})
    if d.get("title_policy") and not ch.get("title_guide"):
        ch["title_guide"] = TITLE_GUIDE
    if ch:
        data["channel"] = ch
    for k in ("brand", "domain", "promo"):
        if k in d:
            data[k] = d[k]
    if d.get("policy"):
        pol = d["policy"]
        row = {"path": pol["file"], "about": pol["about"], **({"formats": pol["formats"]} if pol.get("formats") else {})}
        data["policies"] = [x for x in data.get("policies") or [] if x.get("path") != pol["file"]] + [row]
    data[profile.KEY] = profile_of(d, today)
    return data


def _refs(refs: list[dict]) -> str:
    return "（出どころ: " + "・".join(f"{r['source']} の {r['where']}" for r in refs) + "）"


def policy_md(d: dict, today: str) -> str:
    pol = d["policy"]
    L = [f"# {pol['title']}", "",
         f"**方針の文書**（人が決めたこと）。{pol['about']}。`pack.json` の `policies` がこの文書を指す。台本・題材・要素・タイトルを"
         f"作るときに、書く前に読んで従う。チャンネルの聞き取り（{today}。channel スキル）で書いた。再生数の分析はこの文書を書き換え"
         f"ない。直すのは人だけ。", "",
         "行の終わりの（出どころ: …）は、`pack.json` の `profile.sources` の id と、その資料の場所。"]
    for s in pol["sections"]:
        L += ["", f"## {s['heading']}", ""]
        L += [f"- {p['text']}{_refs(p['from'])}" for p in s["points"]]
    return "\n".join(L) + "\n"


def title_guide_md(d: dict) -> str:
    t = (TEMPLATE_DIR / TITLE_GUIDE).read_text(encoding="utf-8").replace("\r\n", "\n")
    name = (d.get("brand") or {}).get("name") or d.get("title") or d["pack"]
    head, rest = t.split("## 方針", 1)
    tail = rest[rest.index("## 傾向（自動で更新）"):]
    pts = [f"- {p['text']}{_refs(p['from'])}" for p in d.get("title_policy") or []]
    return (head.replace("<チャンネル名>", name) + "## 方針（人が決めたこと。自動では書き換えない）\n\n" + "\n".join(pts)
            + "\n\n" + tail)


def formats_of_problems(d: dict, others: list[config.Pack]) -> list[str]:
    """名指しするパックが今、自分のチャンネルの動画に使われていれば、利用者の確かめが要る（YMM4 版 P257 で設定が移るため）。"""
    if d.get("formats_of_confirmed"):
        return []
    out = []
    for n in d.get(config.FORMATS_OF) or []:
        hit = [p for p in others if p.name == n]
        if not hit or config.channel_pack(hit[0], others).name != n:
            continue
        cid = (hit[0].data.get("channel") or {}).get("youtube_channel_id")
        if cid:
            out.append(f"formats_of のパック {n} は今、自分のチャンネル（{cid}）の動画に使われています。書くと、そのパックのフォーマットで"
                       f"作る動画がすべてこのパックのチャンネルの設定（投稿先・告知・分野・方針）になります。別の素材パックのフォルダで"
                       f"使うか、利用者に確かめて下書きに \"formats_of_confirmed\": true を書いてください")
    return out


def write_problems(d: dict, cur: config.Pack | None) -> list[str]:
    _, nxt, probs = progress(d)
    out = list(probs)
    done_here = _interviewed(cur) and not d.get("redo")
    if nxt != WRITE_STEP and not (nxt is None and done_here):
        out.insert(0, f"まだ済んでいない段があります（次: {nxt}）" if nxt else "もう書きました（やり直すなら start --redo）")
    if done_here:
        out.append(f"素材パック {cur.name} の聞き取りは済んでいます（{_interviewed(cur)}）。やり直すのは利用者が頼んだときだけ"
                   f"（python -m src.interview start {cur.name} --redo）")
    for s in _pack_copies(d):
        src = copies_dir(d["pack"], s["id"])
        if not any(x.is_file() and x.name != COPY_RECORD for x in src.glob("*")):
            out.append(f"出どころ {s['id']} の資料の写しがありません（python -m src.interview copy {d['pack']} {s['id']} <ファイル>）: {src}")
    return out


def tentative_problems(pack: config.Pack, ps: list[config.Pack]) -> list[str]:
    """書く前に、書いた後の pack.json を brand・domain・promo・profile の確かめに通す。"""
    out = []
    for f in (lambda: domain.of_pack(pack), lambda: profile.of_pack(pack), lambda: promo.of_pack(pack)):
        try:
            f()
        except RyousanError as e:
            out.append(str(e))
    out += brand.check(pack, ps)
    out += profile.check(pack, ps)
    r = promo.check_pack(pack)
    out += r.get("errors") or []
    return list(dict.fromkeys(out))


def write(pack_name: str, today: str | None = None) -> list[str]:
    _check_name(pack_name)
    today = today or dt.date.today().isoformat()
    d = load_draft(pack_name)
    if d is None:
        raise RyousanError(f"聞き取りの下書きがありません: {draft_path(pack_name)}（python -m src.interview start {pack_name}）")
    cur = _current(pack_name)
    probs = write_problems(d, cur)
    if probs:
        raise RyousanError("パックに書けません（何も書いていません）:\n" + "\n".join(f"  - {p}" for p in probs))
    root = config.packs_dir()
    pdir = cur.dir if cur else root / pack_name
    if cur is None and pdir.exists():
        raise RyousanError(f"素材パックのフォルダ {pdir} はありますが pack.json がありません（ほかの物を置いたフォルダかもしれないので、"
                             f"書きません）")
    data = pack_data(d, cur.data if cur else None, today)
    tent = config.Pack(pack_name, pdir.resolve(), data)
    others = [p for p in _packs() if p.name != pack_name]
    probs = formats_of_problems(d, others) + tentative_problems(tent, others + [tent])
    pol = d.get("policy")
    if pol and (pdir / pol["file"]).exists() and not d.get("redo"):
        probs.append(f"方針の文書 {pdir / pol['file']} がもうあります（書き換えないので、別の名前にしてください）")
    if probs:
        raise RyousanError("パックに書けません（何も書いていません）:\n" + "\n".join(f"  - {p}" for p in probs))
    pdir.mkdir(parents=True, exist_ok=True)
    wrote, notes = [], []
    for s in _pack_copies(d):
        dst = pdir / PACK_SOURCES / s["id"]
        shutil.copytree(copies_dir(pack_name, s["id"]), dst, dirs_exist_ok=True)
        wrote.append(f"{PACK_SOURCES}/{s['id']}/")
    if pol:
        _write_text(pdir / pol["file"], policy_md(d, today))
        wrote.append(pol["file"])
    guide = (data.get("channel") or {}).get("title_guide")
    if guide and d.get("title_policy"):
        if (pdir / guide).exists():
            notes.append(f"タイトルの決まり {guide} はもうあるので書き換えていません。方針の行（{len(d['title_policy'])} 件）は人が足してください")
        else:
            _write_text(pdir / guide, title_guide_md(d))
            wrote.append(guide)
    manifest = pdir / (data.get("assets_manifest") or "assets.json")
    if not manifest.exists():
        save_json(manifest, {"assets": []})
        wrote.append(manifest.name)
    save_json(pdir / config.PACK_FILE, data)
    wrote.append(config.PACK_FILE)
    d["written"] = today
    d.pop("redo", None)
    save_json(draft_path(pack_name), d)
    notes += [f"目的で使わない答えは書いていません: {x}" for x in unused(d)]
    if all(s["kind"] == "user" for s in d["sources"]):
        notes.append("出どころが利用者の言葉だけです。資料（メモでよい）を渡してもらうと、量産で尋ねる数が減ります（設計の 8 章）")
    return [f"素材パック {pack_name} に書きました（{pdir}）: " + "・".join(wrote)] + notes


def _write_text(p: Path, s: str) -> None:
    with p.open("w", encoding="utf-8", newline="\n") as f:
        f.write(s)


# --- 量産・タイトル案の前 ---

def ready(fmt_name: str | None = None, pack_name: str | None = None) -> tuple[int, list[str]]:
    ps = config.packs()
    if fmt_name:
        chs = [config.channel_pack(brand._format_pack(fmt_name), ps)]
    elif pack_name:
        chs = [config.channel_pack(config.pack_named(pack_name), ps)]
    else:
        chs = config.channel_packs(ps)
    rc, L = 0, []
    for ch in chs:
        if brand.is_legacy(ch):
            L.append(f"{ch.name}: 聞き取りは要りません（brand・domain・formats_of の無いパック。今までどおり）")
            continue
        raw = profile.of_pack(ch)
        if raw:
            L.append(f"{ch.name}: 聞き取りは済んでいます（{raw['interviewed']}）。聞き取りの質問はしません")
            continue
        rc = 2
        L.append(f"{ch.name}: 聞き取りがまだです（{remaining(ch.name)}）。目的と事実の出どころが決まっていないので、量産・タイトル案を"
                 f"始めません。channel スキル（「聞き取りをして」）で済ませてください")
    return rc, L


def main(argv=None) -> int:
    utf8_console()
    ap = argparse.ArgumentParser(prog="python -m src.interview", description="チャンネルの聞き取り（channel スキルの補助）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    st = sub.add_parser("start")
    st.add_argument("pack")
    st.add_argument("--redo", action="store_true", help="済んだ聞き取りをやり直す（利用者が頼んだときだけ）")
    s = sub.add_parser("status")
    s.add_argument("pack")
    c = sub.add_parser("copy")
    c.add_argument("pack")
    c.add_argument("id")
    c.add_argument("targets", nargs="+")
    w = sub.add_parser("write")
    w.add_argument("pack")
    r = sub.add_parser("ready")
    g = r.add_mutually_exclusive_group()
    g.add_argument("--format")
    g.add_argument("--pack")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "start":
            print("\n".join(start(a.pack, a.redo)))
            return 0
        if a.cmd == "status":
            print("\n".join(status_lines(a.pack)))
            return 0
        if a.cmd == "copy":
            root, names = copy_sources(a.pack, a.id, a.targets)
            print(f"写しました（{root}）: " + "・".join(names))
            if all(re.match(r"^https?://", t) for t in a.targets):
                print("url の出どころの at は頁の URL のまま書く（写しはこのフォルダに残る）")
            else:
                print(f"files の出どころの at: {pack_copy_at(a.id)}（パックに書くとき、写しをパックの {PACK_SOURCES}/{a.id}/ にも置く）")
            return 0
        if a.cmd == "write":
            print("\n".join(write(a.pack)))
            return 0
        rc, lines = ready(a.format, a.pack)
        print("\n".join(lines))
        return rc
    except (RyousanError, config.ConfigError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
