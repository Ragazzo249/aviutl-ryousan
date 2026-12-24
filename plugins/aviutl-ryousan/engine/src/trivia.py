"""小ネタ（雑学）の差し替え: 台本の題材の検査・画像の差し替え・使った題材の記録（YMM4 版 P54〜P56、P107〜P110。写した: 決定 P26）。

使い方:
  python -m src.trivia slots --format <名前>    # 親の画像のオブジェクトの一覧（フォーマットの trivia.images を書くときに読む）
  python -m src.trivia list [--format <名前>]   # 使用済みの題材と、定番として外した事実を出す（台本を書く前に読む）
  python -m src.trivia forget <名前>            # 作るのをやめた台本の題材を記録から外す
  python -m src.trivia reject <subject> "<事実>" --keys "<言葉>,<言い換え>" [--keys …] --reason "<定番の理由>"
                                                # 定番として外した事実を記録し、同じ事実を台本に書けなくする

フォーマットの trivia（schemas/format_trivia.schema.json）が、小ネタの組（topics）と「替えてよい画像」（images。親の
画像ファイルのオブジェクトを frame・layer・ファイル名で指す）を持つ。台本の trivia に新しい題材、images に差し替える画像を
書くと、組み立て（src.build）が親の画像を差し替えてから声の長さに合わせ、組み立てられたら題材をチャンネルのパックの
trivia_log.json に記録する。
題材は主役のモブ・ブロックの Wiki のページ名（subject）で照合し、記録にあるもの（親の題材・ほかの台本）は使えない。
題材ごとに「よく知られている部分」「この動画の新しさ」「なぜ定番でないか」を書かせ、中身の無いものは止める。
定番として外した事実（source: rejected）はページではなく事実の単位（keys の言葉がすべて台詞に出るか）で照合する。
"""
from __future__ import annotations

import argparse
import datetime as dt
import difflib
import os
import re
import sys
import unicodedata
from pathlib import Path

from . import assets, config, formats, media, validate
from .aup2 import Object
from .config import load_json, save_json
from .console import utf8_console
from .errors import RyousanError

LOG_FILE = "trivia_log.json"
DEFAULT_IMAGE_DIR = "${PACK}/assets/image/wiki"
# 分野で minecraft.wiki の画像（wiki_image）を使わないパックの既定（YMM4 版 P256）
PLAIN_IMAGE_DIR = "${PACK}/assets/image/trivia"


def subject_key(s: str) -> str:
    """Goat・goat・"Dried Kelp"・Dried_Kelp を同じに扱う。"""
    s = unicodedata.normalize("NFKC", s).casefold()
    return re.sub(r"[\s_\-・()（）]+", "", s)


# --- 定番でない理由（YMM4 版 P107・P108） ---

REASON_FIELDS = {
    "known": "よく知られている部分（この題材で、攻略記事や小ネタ動画にもう載っていること）",
    "novelty": "この動画で言う新しさ（数字・条件・版の違いのどれか。台詞でも言う）",
    "novelty_type": "新しさの種類（number = 数字・condition = 条件・edition = 版の違い）",
    "why_not_classic": "なぜ定番でないか（どこに書かれていて、なぜ攻略記事や小ネタ動画に載らないか）",
}
NOVELTY_TYPES = {"number": "数字", "condition": "条件", "edition": "版の違い"}
MIN_CHARS = {"known": 5, "novelty": 8, "why_not_classic": 15}
WHY_MIN_CONCRETE = 6
REUSE_RATIO = 0.8

_FOLD_DROP = re.compile(r"[\s_\-・･()（）「」『』【】\[\]、。,.!！?？:：;；/／~〜…]+")
# 漢数字は「一番」なども拾う。誤検出は止めない側に倒す
_NUMBER = re.compile(r"[0-9]|[一二三四五六七八九十百千万]|半分|倍|割|%")
_EDITION = re.compile(r"統合版|java|ジャバ|bedrock|ベッドロック|(?<![a-z])(?:be|je|pe)(?![a-z])|版では|版だと|版だけ|版のみ")
_CONDITION = re.compile(
    r"[うくすつぬふむゆるぐずぶぷ]と|たら|だら|れば|けば|なら|とき|時|だけ|のみ|しか|場合|以上|以下|未満|以内|ながら|"
    r"中は|中に|中で|上で|の上|下で|の下|近く|ごと|ずつ|まで|ても|でも|には|限り|限定|ないと|確率|たまに")
# 「定番でないから」のような、どの題材にも言える言葉。これを除いて具体的な言葉が残るかを見る
_GENERIC = re.compile(
    r"定番|一般的|一般|有名|知られて|知らない|知ら|あまり|ほとんど|意外|珍しい|めずらしい|マイナー|初心者|上級者|向け|"
    r"みんな|誰も|だれも|多くの|多い|少ない|人|ネタ|小ネタ|動画|記事|情報|話題|内容|部分|題材|事実|仕様|"
    r"でない|ではない|じゃない|ない|から|ため|なので|です|ます|だ|よく|あり|ある|いる")


def fold(s: str) -> str:
    """照合用: NFKC・大文字小文字・ひらがなとカタカナ・空白と記号を区別しない。"""
    s = unicodedata.normalize("NFKC", s or "").casefold()
    s = "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in s)
    return _FOLD_DROP.sub("", s)


def _plain(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "").casefold()


def novelty_types(edition: bool = True) -> dict[str, str]:
    """新しさの種類。版の違い（edition）は、分野で指定したときだけ（YMM4 版 P256。domain の無いパックは使う）。"""
    return NOVELTY_TYPES if edition else {k: v for k, v in NOVELTY_TYPES.items() if k != "edition"}


def has_kind(text: str, kind: str) -> bool:
    t = _plain(text)
    return bool({"number": _NUMBER, "condition": _CONDITION, "edition": _EDITION}[kind].search(t))


def concrete_chars(s: str) -> int:
    """ありきたりの言葉とひらがなを除いて残る字の数（漢字・カタカナ・英数字）。"""
    rest = _GENERIC.sub("", _plain(s))
    return len(re.sub(r"[\sぁ-ゖー、。,.!！?？・()（）「」]", "", rest))


def _similar(a: str, b: str) -> bool:
    a, b = fold(a), fold(b)
    if not a or not b:
        return False
    return a == b or difflib.SequenceMatcher(None, a, b).ratio() >= REUSE_RATIO


def missing_reason_fields(script: dict) -> list[str]:
    """台本の trivia の各題材に、理由の欄が書かれているか（中身は plan で見る）。スキーマより先に見て、何を足すかを示す。"""
    out = []
    for k, t in enumerate(script.get("trivia") or []):
        if not isinstance(t, dict):
            continue
        lack = [f for f in REASON_FIELDS if not isinstance(t.get(f), str)]
        if lack:
            out.append(f"trivia[{k}]（{t.get('topic', '?')}・{t.get('subject', '?')}）に " + "・".join(lack) + " がありません")
    return out


def missing_fields_message(problems: list[str]) -> str:
    return ("小ネタの題材に「定番でない理由」の欄がありません（YMM4 版 P107）。題材ごとに次の 4 つを書いてください:\n"
            + "\n".join(f"  - {p}" for p in problems) + "\n"
            + "\n".join(f"    {f}: {d}" for f, d in REASON_FIELDS.items()) + "\n"
            + '  例: {"topic": "T1", "subject": "Drowned", "title": "ドラウンドは 3.75% で釣り竿を持つ",\n'
              '        "known": "ドラウンドは水中のゾンビで、トライデントを落とす",\n'
              '        "novelty": "釣り竿を持って出る確率は 3.75%（統合版の behavior）", "novelty_type": "number",\n'
              '        "why_not_classic": "攻略記事はトライデント狙いの話だけで、釣り竿の確率は Wiki の Notes 節と behavior の数値にしか無い"}\n'
              "  作り直す古い台本も、この 4 つを足せば流せます")


def reason_problems(where: str, t: dict, spoken: str, others: list[tuple[str, dict]], edition: bool = True) -> list[str]:
    """題材 1 つの理由の欄と台詞。others は同じ台本の前の題材（使い回しを見る）。edition が False なら版の違いを見ない。"""
    out = []
    types = novelty_types(edition)
    for f, n in MIN_CHARS.items():
        v = (t.get(f) or "").strip()
        if not v:
            out.append(f"{where}: {f}（{REASON_FIELDS[f]}）が空です")
        elif len(v) < n:
            out.append(f"{where}: {f} が短すぎます（{len(v)} 字。{n} 字以上）: {v!r}。{REASON_FIELDS[f]}を書いてください")
    kind = t.get("novelty_type")
    if kind not in types:
        out.append(f"{where}: novelty_type は {'・'.join(f'{k}（{v}）' for k, v in types.items())}のどれかです: {kind!r}"
                   + ("（版の違い edition は、パックの pack.json の domain.minecraft に edition を書いたときだけ使えます）"
                      if kind == "edition" else ""))
        kind = None
    why, novelty, known = (t.get("why_not_classic") or "").strip(), (t.get("novelty") or "").strip(), (t.get("known") or "").strip()
    if len(why) >= MIN_CHARS["why_not_classic"] and concrete_chars(why) < WHY_MIN_CONCRETE:
        out.append(f"{where}: why_not_classic に中身がありません（{why!r}）。「定番でない」「知られていない」だけでなく、"
                   "その事実がどこに書かれていて（Wiki の Notes・Trivia 節、behavior の数値、版の違いなど）、"
                   "なぜ攻略記事や小ネタ動画に載らないかを書いてください")
    if why and (_similar(why, novelty) or _similar(why, known)):
        out.append(f"{where}: why_not_classic が known・novelty の言い直しになっています。なぜ定番でないかを別に書いてください")
    if novelty and known and _similar(novelty, known):
        out.append(f"{where}: novelty が known と同じです。よく知られている部分から先の、この動画で言う新しさを書いてください")
    if kind and novelty and not has_kind(novelty, kind):
        out.append(f"{where}: novelty_type は {kind}（{NOVELTY_TYPES[kind]}）なのに、novelty に{NOVELTY_TYPES[kind]}が見当たりません: {novelty!r}")
    if not any(has_kind(spoken, k) for k in types):
        if edition:
            out.append(f"{where}: 台詞（title と小ネタの行）に数字・具体的な条件・版の違いが出てきません。"
                       f"novelty（{novelty or '未記入'}）を台詞でも言ってください（例: 「3.75% で」「しゃがんでいる間だけ」「統合版では」）")
        else:
            out.append(f"{where}: 台詞（title と小ネタの行）に数字・具体的な条件が出てきません。"
                       f"novelty（{novelty or '未記入'}）を台詞でも言ってください（例: 「3 倍」「生のときだけ」）")
    elif kind and not has_kind(spoken, kind):
        out.append(f"{where}: novelty_type は {kind}（{NOVELTY_TYPES[kind]}）なのに、台詞（title と小ネタの行）に"
                   f"{NOVELTY_TYPES[kind]}が出てきません。この動画の新しさを台詞で言ってください")
    for f in ("why_not_classic", "novelty", "known"):
        v = (t.get(f) or "").strip()
        for ow, o in others:
            if v and _similar(v, o.get(f) or ""):
                out.append(f"{where}: {f} が {ow} と同じ文の使い回しです。題材ごとに書いてください")
                break
    return out


def rejected_hit(r: dict, text: str) -> bool:
    folded = fold(text)
    return bool(r.get("keys")) and all(any(fold(k) and fold(k) in folded for k in g) for g in r["keys"])


# --- 記録 ---

def log_path(pack: config.Pack) -> Path:
    return pack.dir / LOG_FILE


def load_log(pack: config.Pack) -> dict:
    p = log_path(pack)
    if not p.is_file():
        return {"version": 1, "topics": []}
    doc = load_json(p, f"素材パック {pack.name!r} の小ネタの記録")
    validate.check(f"小ネタの記録 {p}", doc, "trivia_log")
    return doc


REJECTED = "rejected"


def _all_topics(packs: list[config.Pack]) -> list[dict]:
    out = []
    for p in packs:
        out += [{**t, "pack": p.name} for t in load_log(p)["topics"]]
    return out


def used_topics(packs: list[config.Pack]) -> list[dict]:
    """使った題材（ページ単位で使えなくなる）。定番として外した事実は含めない。"""
    return [t for t in _all_topics(packs) if t.get("source") != REJECTED]


def rejected_topics(packs: list[config.Pack]) -> list[dict]:
    """定番として外した事実（事実の単位で使えなくなる。ページは使える）。"""
    return [t for t in _all_topics(packs) if t.get("source") == REJECTED]


def record(pack: config.Pack, fmt_name: str, name: str, topics: list[dict], today: str | None = None) -> Path:
    """name（出力の名前）ごとに置き換える。同じ台本の 1 回目と 2 回目で重ならない。"""
    today = today or dt.date.today().isoformat()
    doc = load_log(pack)
    doc["topics"] = [t for t in doc["topics"] if not (t.get("name") == name and t.get("source") == "ryousan")]
    for t in topics:
        doc["topics"].append({"subject": t["subject"], "title": t["title"], "format": fmt_name, "name": name,
                              "date": today, "source": "ryousan", "images": t.get("images", []),
                              **{f: t[f] for f in REASON_FIELDS if t.get(f)}})
    return _save_log(pack, doc)


def parse_keys(groups: list[str]) -> list[list[str]]:
    """--keys "ブタ,豚" の 1 つが 1 組（言い換えを , か 、 で並べる）。組はすべて台詞に出たら同じ事実とみなす。"""
    out = []
    for g in groups:
        words = [w.strip() for w in re.split(r"[,、，]", g) if w.strip()]
        if not words or not all(fold(w) for w in words):
            raise RyousanError(f"--keys {g!r} に照合の言葉がありません（言い換えを , で並べる。例: --keys \"雷,落雷,かみなり\"）")
        out.append(words)
    if not out:
        raise RyousanError("--keys が 1 つもありません。その事実を言うと必ず出る言葉を 1 組以上書いてください"
                             "（例: --keys \"ブタ,豚\" --keys \"雷,落雷\" --keys \"ゾンビピグリン\"）")
    return out


def reject(pack: config.Pack, subject: str, title: str, keys: list[list[str]], reason: str,
           name: str | None = None, today: str | None = None) -> tuple[Path, bool]:
    """定番として外した事実を記録する。同じ動画の名前・ページ・言葉の組なら置き換える（返す bool は置き換えたか）。"""
    if not subject.strip() or not title.strip():
        raise RyousanError("subject（Wiki のページ名）と事実（1 行）を書いてください")
    if len(reason.strip()) < 5:
        raise RyousanError(f"--reason（なぜ定番か。誰に言われた・どこに載っているなど）を書いてください: {reason!r}")
    row = {"subject": subject.strip(), "title": title.strip(), "keys": keys, "reason": reason.strip(),
           "date": today or dt.date.today().isoformat(), "source": REJECTED}
    if name:
        row["name"] = name

    def same(t: dict) -> bool:
        return (t.get("source") == REJECTED and t.get("name") == row.get("name")
                and subject_key(t["subject"]) == subject_key(row["subject"])
                and sorted(sorted(fold(w) for w in g) for g in t.get("keys", [])) == sorted(sorted(fold(w) for w in g) for g in keys))

    doc = load_log(pack)
    replaced = any(same(t) for t in doc["topics"])
    doc["topics"] = [t for t in doc["topics"] if not same(t)] + [row]
    return _save_log(pack, doc), replaced


def _save_log(pack: config.Pack, doc: dict) -> Path:
    validate.check(f"小ネタの記録 {log_path(pack)}", doc, "trivia_log")
    tmp = log_path(pack).with_suffix(".json.tmp")
    save_json(tmp, doc)
    os.replace(tmp, log_path(pack))
    return log_path(pack)


def forget(name: str, packs: list[config.Pack]) -> list[tuple[str, dict]]:
    """作るのをやめた台本の題材を記録から外す。外すのは量産（ryousan）の記録だけで、親・手作業の過去作は残す。"""
    removed = []
    for p in packs:
        if not log_path(p).is_file():
            continue
        doc = load_log(p)
        hit = [t for t in doc["topics"] if t.get("name") == name and t.get("source") == "ryousan"]
        if hit:
            doc["topics"] = [t for t in doc["topics"] if t not in hit]
            _save_log(p, doc)
            removed += [(p.name, t) for t in hit]
    return removed


# --- 台本の検査と差し替え ---

def check_format(fmt: dict) -> list[str]:
    """trivia がスキーマに合い、組・枠が行を正しく指しているか。"""
    tri = fmt.get("trivia")
    if not tri:
        return []
    try:
        validate.check(f"フォーマット {fmt.get('name')} の trivia", tri, "format_trivia")
    except RyousanError as e:
        return [str(e)]
    ids = {ln["id"] for ln in fmt.get("lines") or []}
    out, tids, owner = [], set(), {}
    for t in tri["topics"]:
        if t["id"] in tids:
            out.append(f"小ネタ {t['id']} が 2 回あります")
        tids.add(t["id"])
        for lid in t["lines"]:
            if lid not in ids:
                out.append(f"小ネタ {t['id']} の行 {lid} がフォーマットの lines にありません")
            elif lid in owner:
                out.append(f"行 {lid} が小ネタ {owner[lid]} と {t['id']} の両方にあります")
            owner[lid] = t["id"]
    slots = set()
    for s in tri["images"]:
        if s["slot"] in slots:
            out.append(f"画像の枠 {s['slot']} が 2 回あります")
        slots.add(s["slot"])
        if s["topic"] not in tids:
            out.append(f"画像の枠 {s['slot']} の小ネタ {s['topic']} が topics にありません")
        elif owner.get(s["line"]) != s["topic"]:
            out.append(f"画像の枠 {s['slot']} の行 {s['line']} が小ネタ {s['topic']} の行ではありません")
    return out


def declared_lines(fmt: dict, script: dict) -> set[str]:
    """台本が題材を替えた小ネタの行。"""
    tri = fmt.get("trivia") or {}
    declared = {t["topic"] for t in script.get("trivia") or []}
    return {lid for t in tri.get("topics", []) if t["id"] in declared for lid in t["lines"]}


def find_slot_items(fmt: dict, objects: list[Object]) -> dict[str, Object]:
    """trivia.images の各 slot が指す親の画像のオブジェクト。親が変わって見つからなければ止める。"""
    out, missing = {}, []
    for s in (fmt.get("trivia") or {}).get("images", []):
        hit = [o for o in objects if media.kind_of(o) == "image" and o.start == s["frame"] and o.layer == s["layer"]
               and media.file_name(o) == s["parent_file"]]
        if len(hit) != 1:
            missing.append(f"{s['slot']}（frame {s['frame']}・layer {s['layer']}・{s['parent_file']}）")
        else:
            out[s["slot"]] = hit[0]
    if missing:
        raise RyousanError("フォーマットの trivia.images が指す画像が親にありません（親を直したら trivia.images を合わせてください。"
                           "python -m src.trivia slots --format <名前> で親の画像の一覧が出る）: " + "、".join(missing))
    return out


def plan(fmt: dict, script: dict, said_lines: dict[str, str], name: str, used: list[dict],
         rejected: list[dict] | None = None, edition: bool = True) -> tuple[list[dict], list[str], list[dict]]:
    """台本の trivia・images を確かめる。said_lines は字幕が親と違う行（行の id → 字幕）。返すのは (題材, 問題, 画像の差し替え)。
    問題は組み立てがまとめて止める。rejected は定番として外した事実。台詞（title・novelty・小ネタの行）に keys の言葉が
    すべて出たら止める。"""
    tri = fmt.get("trivia")
    topics_in, images_in = script.get("trivia") or [], script.get("images") or []
    problems: list[str] = []
    if not tri:
        if topics_in or images_in:
            problems.append(f"このフォーマット（{fmt['name']}）には小ネタの区間（trivia）が無いので、trivia・images は書けません")
        return [], problems, []
    by_topic = {t["id"]: t for t in tri["topics"]}
    slots = {s["slot"]: s for s in tri["images"]}
    seen_t, seen_sub = set(), {}
    taken = {}
    for u in used:
        if u.get("source") == "ryousan" and u.get("name") == name:
            continue  # 同じ台本の前の実行の記録
        taken.setdefault(subject_key(u["subject"]), u)
    reasons_seen: list[tuple[str, dict]] = []
    out_topics = []
    for k, t in enumerate(topics_in):
        where = f"trivia[{k}]（{t['topic']}）"
        if t["topic"] not in by_topic:
            problems.append(f"{where}: フォーマットに無い小ネタです（ある: {', '.join(by_topic)}）")
            continue
        if t["topic"] in seen_t:
            problems.append(f"{where}: 同じ小ネタを 2 回書いています")
            continue
        seen_t.add(t["topic"])
        key = subject_key(t["subject"])
        if key in seen_sub:
            problems.append(f"{where}: 題材 {t['subject']!r} が {seen_sub[key]} と同じです")
        seen_sub[key] = t["topic"]
        if key in taken:
            u = taken[key]
            problems.append(f"{where}: 題材 {t['subject']!r} は使用済みです（{u.get('date', '')} {u.get('name', '')}「{u.get('title', '')}」、"
                            f"パック {u.get('pack', '')} の {LOG_FILE}）。別のモブ・ブロックにしてください")
        unchanged = sorted({s["line"] for s in slots.values() if s["topic"] == t["topic"] and s["line"] not in said_lines})
        if unchanged:
            problems.append(f"{where}: 題材を替えたのに、画像の出る行 {unchanged} の台詞が親のままです")
        said = "\n".join(said_lines.get(lid, "") for lid in by_topic[t["topic"]]["lines"])
        spoken = f"{t['title']}\n{said}"
        problems += reason_problems(where, t, spoken, reasons_seen, edition)
        reasons_seen.append((where, t))
        for r in rejected or []:
            if rejected_hit(r, f"{spoken}\n{t.get('novelty') or ''}"):
                keys = " ＋ ".join("／".join(g) for g in r["keys"])
                problems.append(f"{where}: 「{t['title']}」は定番として外した事実「{r['title']}」（{r['subject']}、"
                                f"{r.get('date', '')} {r.get('name', '')}。理由: {r.get('reason', '')}）と同じです"
                                f"（照合の言葉 {keys} がすべて台詞に出ています）。別の事実にしてください。"
                                f"同じページでも別の事実なら使えます")
        out_topics.append({"topic": t["topic"], "subject": t["subject"], "title": t["title"],
                           **{f: (t.get(f) or "").strip() for f in REASON_FIELDS}})
    swaps, seen_s = [], set()
    for k, im in enumerate(images_in):
        where = f"images[{k}]（{im['slot']}）"
        s = slots.get(im["slot"])
        if s is None:
            problems.append(f"{where}: フォーマットに無い画像の枠です（ある: {', '.join(slots)}）")
            continue
        if im["slot"] in seen_s:
            problems.append(f"{where}: 同じ枠を 2 回書いています")
            continue
        seen_s.add(im["slot"])
        if s["topic"] not in seen_t:
            problems.append(f"{where}: この枠は小ネタ {s['topic']} の画像です。替えるなら trivia に {s['topic']} の題材を書いてください")
        swaps.append({"slot": im["slot"], "file": im["file"], "zoom": im.get("zoom"), "topic": s["topic"]})
    for tid in seen_t:
        need = [sid for sid, s in slots.items() if s["topic"] == tid and sid not in seen_s]
        if need:
            problems.append(f"小ネタ {tid}: 題材を替えるなら、その画像の枠 {need} もすべて images に書いてください"
                            f"（{'、'.join(slots[x]['note'] or slots[x]['parent_file'] for x in need)}）")
    for t in out_topics:
        t["images"] = [w["file"] for w in swaps if w["topic"] == t["topic"]]
    return out_topics, problems, swaps


def image_path(file: str, fmt: dict, wiki: bool = True) -> str:
    """台本の file: ファイル名だけならフォーマットの trivia.image_dir（既定 ${PACK}/assets/image/wiki。
    分野で wiki_image を使わないパックは ${PACK}/assets/image/trivia）の下。"""
    if "/" in file or "\\" in file or assets.has_var(file):
        return file
    base = (fmt.get("trivia") or {}).get("image_dir") or (DEFAULT_IMAGE_DIR if wiki else PLAIN_IMAGE_DIR)
    return f"{base.rstrip('/')}/{file}"


def apply(objects: list[Object], fmt: dict, swaps: list[dict], ctx: assets.Context,
          wiki: bool = True, blocked=None) -> tuple[list[dict], list[str]]:
    """親の枠の画像を差し替える（objects をその場で書き換える）。表示の大きさは親の画像の長い辺に合わせる（zoom を書けば
    その値）。画像のファイルが無い・使わない印がある（blocked が理由を返す）ならまとめて止める（取ってから流す）。"""
    if not swaps:
        return [], []
    idx = find_slot_items(fmt, objects)
    done, notes, missing, denied = [], [], [], []
    for w in swaps:
        new_ref = image_path(w["file"], fmt, wiki)
        new_abs = assets.expand(new_ref, ctx, f"images の {w['slot']}")
        if not Path(new_abs).is_file():
            missing.append(f"{w['slot']}: {new_abs}")
            continue
        why = blocked(new_abs) if blocked else None
        if why:
            denied.append(f"{w['slot']}: {new_abs}（{why}）")
            continue
        o = idx[w["slot"]]
        old_abs = media.file_of(o)
        old_zoom = media.zoom_of(o)
        if w["zoom"] is not None:
            media.set_zoom(o, w["zoom"])
            how = "台本の指定"
        else:
            ps, ns = media.media_size(old_abs), media.media_size(new_abs)
            if ps and ns and media.scale_zoom(o, max(ps) / max(ns)):
                how = f"親の画像 {ps[0]}x{ps[1]} の長い辺に合わせた（{ns[0]}x{ns[1]}）"
            else:
                how = "親のまま（大きさを読めなかった）"
                notes.append(f"{w['slot']}: 画像の大きさを読めなかったので、拡大率は親のまま {old_zoom}")
        media.set_file(o, new_abs)
        done.append({"slot": w["slot"], "topic": w["topic"], "from": Path(old_abs.replace("\\", "/")).name,
                     "to": Path(new_abs).name, "path": new_ref, "zoom_from": old_zoom, "zoom_to": media.zoom_of(o),
                     "zoom_how": how})
    if missing or denied:
        fix = ("`python -m src.wiki_image get <ファイル名> --page <ページ名>` で取ってから流してください" if wiki else
               "題材の絵をパックのその場所に置き、assets.json に出典を書いてから流してください")
        msg = []
        if missing:
            msg.append(f"差し替える画像がまだありません（{fix}）:\n" + "\n".join(f"  - {m}" for m in missing))
        if denied:
            msg.append("差し替える画像に、素材の目録（contents.json）の使わない印があります（別の画像にしてください）:\n"
                       + "\n".join(f"  - {m}" for m in denied))
        raise RyousanError("\n".join(msg))
    return done, notes


def slot_rows(f: formats.Format) -> list[dict]:
    """親の画像のオブジェクトと、それが出始める行（その時刻に鳴っている声の行。無ければ直前の行）。"""
    from . import parent as parent_mod
    doc = formats.load_parent(f)
    p = parent_mod.read(doc, f.data.get("scene"), where=f"親 {f.parent.name}")
    ids = [ln.get("id") for ln in f.lines] or [f"L{i + 1:02d}" for i in range(len(p.lines))]
    rows = []
    for o in doc.objects(p.scene):
        if media.kind_of(o) != "image":
            continue
        before = [k for k, ln in enumerate(p.lines) if ln.start <= o.start]
        line = ids[before[-1]] if before and before[-1] < len(ids) else None
        rows.append({"frame": o.start, "layer": o.layer, "parent_file": media.file_name(o), "line": line,
                     "seconds": round(o.start / p.fps, 2), "until": round((o.end + 1) / p.fps, 2)})
    return rows


REASONS_FILE_SUFFIX = ".trivia.md"


def _cell(s: str) -> str:
    return (s or "").replace("|", "｜").replace("\r", "").replace("\n", " ")


def reasons_table(topics: list[dict]) -> list[str]:
    """完了報告に載せる、題材ごとの理由の表（Markdown）。"""
    rows = ["| 小ネタ | 題材 | 台詞 | よく知られている部分 | 新しさ | なぜ定番でないか |", "|---|---|---|---|---|---|"]
    for t in topics:
        kind = NOVELTY_TYPES.get(t.get("novelty_type") or "", "")
        rows.append(f"| {t['topic']} | {_cell(t['subject'])} | {_cell(t['title'])} | {_cell(t.get('known', ''))} | "
                    f"{_cell(t.get('novelty', ''))}（{kind}） | {_cell(t.get('why_not_classic', ''))} |")
    return rows


def write_reasons(work: Path, name: str, topics: list[dict]) -> Path:
    p = work / f"{name}{REASONS_FILE_SUFFIX}"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"# {name} の小ネタの理由\n\n" + "\n".join(reasons_table(topics)) + "\n", encoding="utf-8")
    return p


def _print_rejected(rej: list[dict]) -> None:
    print(f"\n定番として外した事実 {len(rej)} 件（この事実は台本に書けない。ページは使える。照合は keys の組の言葉が"
          f"すべて台詞・title・novelty に出るか。ひらがなとカタカナ・空白・記号は区別しない）:")
    print("subject\t事実\tkeys\t理由\t名前\t日付")
    for r in sorted(rej, key=lambda r: subject_key(r["subject"])):
        keys = " + ".join("/".join(g) for g in r.get("keys", []))
        print(f"{r['subject']}\t{r['title']}\t{keys}\t{r.get('reason', '')}\t{r.get('name', '')}\t{r.get('date', '')}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="パックに記録した使用済みの小ネタの題材・定番として外した事実を出す")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sl = sub.add_parser("slots", help="親の画像のオブジェクトの一覧（trivia.images の frame・layer・parent_file・line）")
    sl.add_argument("--format", required=True)
    ls = sub.add_parser("list")
    ls.add_argument("--format", help="このフォーマットのパックだけ（既定: 有効なパックすべて）")
    fg = sub.add_parser("forget", help="作るのをやめた台本（出力の名前）の題材を記録から外す")
    fg.add_argument("name")
    rj = sub.add_parser("reject", help="定番として外した事実を記録する（同じ事実を台本に書けなくする）")
    rj.add_argument("subject", help="主役の Minecraft Wiki（英語版）のページ名")
    rj.add_argument("title", help="外した事実（1 行）")
    rj.add_argument("--keys", action="append", default=[], required=True,
                    help="その事実を言うと必ず出る言葉の組（言い換えを , で並べる）。何組でも。すべての組が台詞に出たら止める")
    rj.add_argument("--reason", required=True, help="なぜ定番か（誰に言われた・どこに載っているなど）")
    rj.add_argument("--name", help="その事実を見つけた・使った動画の名前")
    rj.add_argument("--date", help="外した日（既定: 今日）")
    rj.add_argument("--pack", help="記録する素材パックの名前（パックが 1 つなら要らない）")
    a = ap.parse_args(argv)
    utf8_console()
    if a.cmd == "slots":
        try:
            rows = slot_rows(formats.find(a.format))
        except (RyousanError, config.ConfigError) as e:
            print(f"エラー: {e}", file=sys.stderr)
            return 1
        print("frame\tlayer\tparent_file\tline\t出る秒")
        for r in rows:
            print(f"{r['frame']}\t{r['layer']}\t{r['parent_file']}\t{r['line'] or '—'}\t{r['seconds']:g}〜{r['until']:g}")
        print(f"画像 {len(rows)} 件（frame・layer は .aup2 の値で 0 始まり。AviUtl2 の画面のレイヤーの番号は layer + 1）")
        return 0
    if a.cmd == "reject":
        try:
            keys = parse_keys(a.keys)
            if a.pack:
                pack = config.pack_named(a.pack)
            else:
                ps = config.packs()
                if len(ps) != 1:
                    raise config.ConfigError(f"素材パックが複数あります（{[p.name for p in ps]}）。--pack <名前> で記録するパックを指定してください")
                pack = ps[0]
            p, replaced = reject(pack, a.subject, a.title, keys, a.reason, a.name, a.date)
        except (RyousanError, config.ConfigError) as e:
            print(f"エラー: {e}", file=sys.stderr)
            return 1
        print(f"{'置き換えた' if replaced else '記録した'}: {a.subject}「{a.title}」（keys {' + '.join('/'.join(g) for g in keys)}）→ {p}")
        print("パックの中身が変わったので、パックの共有に戻してください")
        return 0
    if a.cmd == "forget":
        try:
            removed = forget(a.name, config.packs())
        except (RyousanError, config.ConfigError) as e:
            print(f"エラー: {e}", file=sys.stderr)
            return 1
        if not removed:
            print(f"{a.name} の題材は記録にありません（何も変えていません）")
            return 0
        for pk, t in removed:
            print(f"外した: {t['subject']}「{t['title']}」（パック {pk}）")
        print("パックの中身が変わったので、パックの共有に戻してください")
        return 0
    try:
        if a.format:
            f = formats.find(a.format)
            packs = [config.channel_pack(assets.pack_of_format(f.data, f.pack))]
        else:
            packs = config.packs()
        used = used_topics(packs)
        rej = rejected_topics(packs)
    except RyousanError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    if not used and not rej:
        print(f"使用済みの題材の記録はまだありません（{', '.join(str(log_path(p)) for p in packs)}）。初回なので、どの題材も使えます")
        return 0
    if used:
        print(f"使用済みの題材 {len(used)} 件（この subject は使えません。照合は大文字小文字・空白・_ を区別しない）:")
        print("subject\t題材\t名前\tフォーマット\t日付\t記録")
        for u in sorted(used, key=lambda u: subject_key(u["subject"])):
            print(f"{u['subject']}\t{u.get('title', '')}\t{u.get('name', '')}\t{u.get('format', '')}\t{u.get('date', '')}\t{u.get('source', '')}")
    else:
        print("使用済みの題材の記録はまだありません")
    if rej:
        _print_rejected(rej)
    return 0


if __name__ == "__main__":
    sys.exit(main())
