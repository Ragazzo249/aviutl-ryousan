"""チャンネルのパックの試験の材料: minipack を formats_of で名指しする利用者のパック mych と、見本の profile・promo・分野。
YMM4 版の test_brand・test_promo・test_profile の材料のうち、.ymmp に頼らないもの。"""
from __future__ import annotations

import copy
import json
from pathlib import Path

from src import config

OWN_CH = "UCcccccccccccccccccccccc"
PROMO = {"version": 1, "name": "ミニちゃんねる", "kind": "channel",
         "lines": {"name_lead": {"text": "ミニちゃんねるだよ", "reading": "みにちゃんねるだよ"}},
         "slots": {"logo": {"image": "promo/logo.png"}, "name_voice": {"audio": "promo/name.wav"},
                   "name_board": {"text": "ミニch"}, "footage": {"video": "promo/footage.mp4", "start_sec": 2}}}
GOOD = {"version": 1, "interviewed": "2026-11-27", "purpose": "promote",
        "audience": {"who": "outside", "note": "ボードゲームが好きな人"},
        "core": {"loop": "駒を挟んで取る → 盤を広げる → 相手を詰める", "difference": "リバーシの盤で駒が動く"},
        "sources": [{"id": "rules", "kind": "files", "at": "${CHANNEL}/sources/rules", "covers": "ルール", "rank": 1},
                    {"id": "site", "kind": "url", "at": "https://example.com/", "covers": "遊び方", "rank": 2,
                     "checked": "2026-11-27"},
                    {"id": "admin", "kind": "mcp", "at": "docs-server", "tools": ["search_docs"], "covers": "機能"},
                    {"id": "owner", "kind": "user", "covers": "資料に無いこと"}],
        "rulings": [{"id": "cpu_rate", "question": "CPU の勝率", "keys": [["勝率"]],
                     "values": [{"source": "rules", "value": "6割"}, {"source": "site", "value": "7割"}],
                     "say": None, "by": "利用者", "date": "2026-11-27"}],
        "never_show": [{"what": "ランキング（他人の名前）", "reason": "personal_info"},
                       {"what": "合言葉・招待リンク", "reason": "private_info", "where": "対戦の画面"}],
        "formats_without_promo": []}
# 試しの分野（YMM4 版の docs の「分野-食べ物の雑学」と同じ型の並び）
FOOD = {"version": 1, "name": "食べ物の雑学", "words": ["バナナ", "パイナップル", "冷蔵庫", "ゼリー"],
        "kinds": {"trivia": {"label": "小ネタ付き", "trivia": True, "title_words": ["末路", "理由"]},
                  "promo": {"label": "告知単体", "trivia": False, "title_words": ["紹介"]}},
        "fallback_kind": "trivia", "other_words": ["レシピ"]}


def good(**kw) -> dict:
    out = copy.deepcopy(GOOD)
    for k, v in kw.items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = v
    return out


def edit(p: Path, **kw) -> None:
    data = json.loads(p.read_text(encoding="utf-8"))
    for k, v in kw.items():
        if v is None:
            data.pop(k, None)
        else:
            data[k] = v
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def channel_pack(env, **data) -> Path:
    """フォーマットのパック minipack を名指しする利用者のパック mych。告知の部品は mych/promo に置く。"""
    d = env.packs / "mych"
    (d / "promo").mkdir(parents=True)
    for f in ("logo.png", "name.wav", "footage.mp4"):
        (d / "promo" / f).write_bytes(b"x")
    doc = {"version": 1, "name": "mych", "formats": [], "formats_of": ["minipack"],
           "channel": {"youtube_channel_id": OWN_CH}, "promo": PROMO, **data}
    (d / config.PACK_FILE).write_text(json.dumps({k: v for k, v in doc.items() if v is not None}, ensure_ascii=False),
                                      encoding="utf-8")
    return d
