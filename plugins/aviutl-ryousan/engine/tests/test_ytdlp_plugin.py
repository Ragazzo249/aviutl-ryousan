"""yt-dlp のプラグイン（決定 P32）のテスト。yt-dlp は入れず、読む側の形だけを確かめる。"""
import importlib.util
from pathlib import Path

import pytest

from src import titles

FILE = Path(titles.YTDLP_PLUGINS[1]) / "aviutl_ryousan/yt_dlp_plugins/extractor/aviutl_shorts_counts.py"


@pytest.fixture(scope="module")
def plugin():
    spec = importlib.util.spec_from_file_location("aviutl_shorts_counts", FILE)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def lockup(**meta):
    return {"content": {"shortsLockupViewModel": {"entityId": "x", "overlayMetadata": meta}}}


def header(*parts):
    return {"header": {"pageHeaderRenderer": {"content": {"pageHeaderViewModel": {"metadata": {
        "contentMetadataViewModel": {"metadataRows": [{"metadataParts": list(parts)}]}}}}}}}


class Tab:
    """yt-dlp の読み方のまね（2026.12.12 の _tab.py と同じ場所を読む）。"""

    def _rich_entries(self, renderer):
        meta = renderer["content"]["shortsLockupViewModel"].get("overlayMetadata") or {}
        yield (meta.get("secondaryText") or {}).get("content")

    def _extract_metadata_from_tabs(self, item_id, data):
        rows = data["header"]["pageHeaderRenderer"]["content"]["pageHeaderViewModel"]["metadata"]["contentMetadataViewModel"]["metadataRows"]
        return [p["text"]["content"] for r in rows for p in r["metadataParts"] if "subscribers" in p["text"]["content"]]


@pytest.fixture()
def tab(plugin):
    cls = type("T", (Tab,), dict(Tab.__dict__))
    plugin.install(cls)
    return cls()


NEW = {"metadataParts": [{"text": {"content": "5.3K views"}}]}


@pytest.mark.parametrize("meta,want", [
    ({"secondRow": NEW}, "5.3K views"),
    ({"secondRow": {"metadataParts": [{"text": {"content": "3 days ago"}}, {"text": {"content": "12 views"}}]}}, "12 views"),
    ({"secondRow": NEW, "secondaryText": {"content": "9 views"}}, "9 views"),  # 今までの場所にあれば触らない
    ({"secondRow": {"metadataParts": [{"text": {}}]}}, None),
    ({"primaryText": {"content": "題"}}, None),
])
def test_views(tab, meta, want):
    assert list(tab._rich_entries(lockup(**meta))) == [want]


@pytest.mark.parametrize("label,want", [
    ("285 thousand subscribers, 1.1K videos", ["285K subscribers"]), ("1.2 million subscribers", ["1.2M subscribers"]),
    ("950 subscribers, 3 videos", ["950 subscribers"]), ("1.1K videos", []), (None, [])])
def test_subscribers(tab, label, want):
    assert tab._extract_metadata_from_tabs("id", header({"text": {"content": "285K1.1K"}, "accessibilityLabel": label})) == want


def test_existing_subscribers_are_kept(tab):
    data = header({"text": {"content": "9K subscribers"}, "accessibilityLabel": "285 thousand subscribers"})
    assert tab._extract_metadata_from_tabs("id", data) == ["9K subscribers"]


def test_missing_methods_do_not_break_ytdlp(plugin):
    plugin.install(type("Empty", (), {}))  # yt-dlp の中の名前が変わっても止めない


def test_plugin_folder_has_the_layout_ytdlp_looks_for():
    # --plugin-dirs のフォルダの、1 つ下の各フォルダの yt_dlp_plugins/extractor/ を yt-dlp が探す
    assert titles.YTDLP_PLUGINS[0] == "--plugin-dirs" and FILE.is_file() and not FILE.name.startswith("_")
