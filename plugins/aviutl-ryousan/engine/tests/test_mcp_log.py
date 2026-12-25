from pathlib import Path

from src.mcp import McpClient


def test_server_does_not_log_the_images(monkeypatch):
    # 既定のログは描いた画像を全部書き、長い動画で数十 GB になる（決定 P49）
    got = {}
    monkeypatch.setattr(McpClient, "__init__", lambda self, cmd, env, timeout: got.update(env))
    McpClient.for_install(Path("C:/x/Run.ps1"), None)
    assert got["Logging__LogLevel__Default"] == got["Logging__LogLevel__ModelContextProtocol"] == "Warning"
