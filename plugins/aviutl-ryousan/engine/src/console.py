import sys


def utf8_console() -> None:
    """日本語 Windows の既定（CP932）で出力が化けないよう、標準出力を UTF-8 に固定する。"""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
