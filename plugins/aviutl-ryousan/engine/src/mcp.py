"""AviUtl2 MCP のサーバーを子プロセスで起こし、JSON-RPC（stdio）でツールを呼ぶ（決定 P8）。

Claude を通さずに何千回でも呼べる（全フレームの描画に使う）。
"""
from __future__ import annotations

import base64
import json
import os
import queue
import subprocess
import threading
from pathlib import Path

from .errors import RyousanError

PROTOCOL = "2025-06-18"


class McpError(RyousanError):
    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.code = code


class McpClient:
    def __init__(self, command: list[str], env: dict | None = None, timeout: float = 60):
        self.timeout = timeout
        self._id = 0
        try:
            self._p = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, env=env)
        except OSError as e:
            raise McpError(f"AviUtl2 MCP のサーバーを起動できません: {e}") from e
        self._q: queue.Queue = queue.Queue()
        threading.Thread(target=self._reader, daemon=True).start()
        self._request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                     "clientInfo": {"name": "aviutl-ryousan", "version": "1"}})
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    @classmethod
    def for_install(cls, server_script: Path, instance_dir: Path | None, timeout: float = 60) -> "McpClient":
        env = dict(os.environ)
        if instance_dir:
            env["AVIUTL2_MCP_INSTANCE_DIRECTORY"] = str(instance_dir)
        # 既定では、返した画像を全文でログに 2 回ずつ書く（1920×1080 で 1 コマ 10 MB ほど。17 分の書き出しで 80 GB になり、C ドライブが埋まった）
        for name in ("Default", "ModelContextProtocol"):
            env[f"Logging__LogLevel__{name}"] = "Warning"
        # 更新の確認は Claude Code が起こすサーバーに任せる（書き出しの途中で版が変わらないように）
        cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
               "-File", str(server_script), "-SkipUpdateCheck"]
        return cls(cmd, env, timeout)

    def _reader(self):
        for line in self._p.stdout:
            try:
                self._q.put(json.loads(line))
            except ValueError:
                continue
        self._q.put(None)

    def _send(self, msg: dict) -> None:
        try:
            self._p.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
            self._p.stdin.flush()
        except OSError as e:
            raise McpError("AviUtl2 MCP のサーバーが止まりました") from e

    def _request(self, method: str, params: dict) -> dict:
        self._id += 1
        rid = self._id
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        while True:
            try:
                msg = self._q.get(timeout=self.timeout)
            except queue.Empty as e:
                raise McpError(f"AviUtl2 MCP が {self.timeout:g} 秒で応えません（{method}）") from e
            if msg is None:
                raise McpError("AviUtl2 MCP のサーバーが止まりました")
            if msg.get("id") != rid:
                continue
            if "error" in msg:
                raise McpError(f"AviUtl2 MCP のエラー（{method}）: {msg['error'].get('message')}")
            return msg["result"]

    def call(self, tool: str, args: dict | None = None) -> tuple[dict, list[bytes]]:
        """(ツールの結果の data, 画像のバイト列の配列)。ok でなければ McpError。"""
        result = self._request("tools/call", {"name": tool, "arguments": args or {}})
        payload, images = None, []
        for c in result.get("content", []):
            if c.get("type") == "text" and payload is None:
                try:
                    payload = json.loads(c["text"])
                except ValueError:
                    payload = {"ok": not result.get("isError"), "message": c["text"]}
            elif c.get("type") == "image":
                images.append(base64.b64decode(c["data"]))
        payload = payload or {"ok": not result.get("isError")}
        if result.get("isError") or payload.get("ok") is False:
            err = payload.get("error") or {}
            raise McpError(f"{tool}: {err.get('message') or payload.get('message') or '失敗'}", err.get("code"))
        return payload.get("data") or {}, images

    def close(self) -> None:
        try:
            self._p.stdin.close()
        except OSError:
            pass
        try:
            self._p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self._p.kill()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
