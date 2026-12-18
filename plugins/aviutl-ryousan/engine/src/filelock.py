"""短いファイルのロック（YMM4 版の ymm4_lock.guard と同じ作り）。"""
from __future__ import annotations

import contextlib
import os
import time
from pathlib import Path

from .errors import RyousanError


@contextlib.contextmanager
def guard(path: Path, name: str):
    """読んでから書くまでを 1 つずつにする短いロック（同じフォルダの name のファイルで取る）。"""
    g = path.with_name(name)
    g.parent.mkdir(parents=True, exist_ok=True)
    f = open(g, "a+b")
    try:
        deadline = time.monotonic() + 10
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise RyousanError(f"ロックの確かめが 10 秒たっても終わりません: {g}")
                time.sleep(0.05)
        yield
    finally:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        f.close()
