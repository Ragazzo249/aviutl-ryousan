"""yt-dlp のプラグイン: Shorts の一覧の再生数と、チャンネルの登録者数を補う（決定 P32）。

YouTube が 2026-12 ごろ数字の置き場所を変え、yt-dlp 2026.12.12 でも None になる。yt-dlp が読む前のデータに、今までの
置き場所の形で書き足す。今までの場所に値があれば触らないので、yt-dlp か YouTube が元に戻れば何もしない。
中身の形が違っても yt-dlp を止めない（補えないだけにする）。
"""
from __future__ import annotations

import functools
import re

SUBS_RE = re.compile(r"([\d.,]+)\s*(thousand|million|billion|[KMB])?\s*subscribers?\b", re.I)
UNITS = {"thousand": "K", "million": "M", "billion": "B"}


def fill_views(renderer) -> None:
    """一覧の 1 本。secondRow の「5.3K views」を secondaryText に写す。"""
    meta = renderer["content"]["shortsLockupViewModel"]["overlayMetadata"]
    if (meta.get("secondaryText") or {}).get("content"):
        return
    for part in meta["secondRow"]["metadataParts"]:
        text = part["text"]["content"]
        if re.search(r"view|視聴", text):
            meta["secondaryText"] = {"content": text}
            return


def fill_subscribers(data) -> None:
    """チャンネルの見出し。読み上げの文（285 thousand subscribers, …）から「285K subscribers」を足す。"""
    header = data["header"]["pageHeaderRenderer"]["content"]["pageHeaderViewModel"]
    rows = header["metadata"]["contentMetadataViewModel"]["metadataRows"]
    parts = [p for r in rows for p in r.get("metadataParts") or []]
    if any("subscribers" in ((p.get("text") or {}).get("content") or "") for p in parts):
        return
    for p in parts:
        m = SUBS_RE.search(p.get("accessibilityLabel") or "")
        if m:
            unit = (m.group(2) or "").lower()
            rows.append({"metadataParts": [{"text": {"content": f"{m.group(1)}{UNITS.get(unit, unit.upper())} subscribers"}}]})
            return


def _before(original, fill, pick):
    @functools.wraps(original)
    def wrapper(self, *args, **kwargs):
        try:
            fill(pick(args, kwargs))
        except (KeyError, TypeError, AttributeError, IndexError):
            pass
        return original(self, *args, **kwargs)
    return wrapper


def install(tab) -> None:
    for name, fill, pick in (("_rich_entries", fill_views, lambda a, k: a[0]),
                             ("_extract_metadata_from_tabs", fill_subscribers, lambda a, k: a[1])):
        original = getattr(tab, name, None)
        if original is not None:
            setattr(tab, name, _before(original, fill, pick))


try:
    from yt_dlp.extractor.youtube._tab import YoutubeTabBaseInfoExtractor as _Tab
except ImportError:
    pass
else:
    install(_Tab)
