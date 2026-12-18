"""JSON のスキーマの検査（YMM4 版の src/validate.py の check だけを写した。決定 P24）。"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from .errors import RyousanError

SCHEMA_DIR = Path(__file__).resolve().parent.parent / "schemas"
MAX_ERRORS = 8


@lru_cache(maxsize=None)
def _registry() -> Registry:
    resources = []
    for p in SCHEMA_DIR.glob("*.schema.json"):
        schema = json.loads(p.read_text(encoding="utf-8"))
        res = Resource.from_contents(schema)
        resources += [(schema["$id"], res), (p.name, res)]
    return Registry().with_resources(resources)


@lru_cache(maxsize=None)
def _validator(name: str) -> Draft202012Validator:
    reg = _registry()
    schema = reg.contents(f"{name}.schema.json")
    return Draft202012Validator(schema, registry=reg)


def check(what: str, data: dict, schema_name: str) -> None:
    errors = sorted(_validator(schema_name).iter_errors(data), key=lambda e: list(e.absolute_path))
    if errors:
        lines = [f"  - {'/'.join(map(str, e.absolute_path)) or '(先頭)'}: {e.message}" for e in errors[:MAX_ERRORS]]
        more = f"\n  ほか {len(errors) - MAX_ERRORS} 件" if len(errors) > MAX_ERRORS else ""
        raise RyousanError(f"{what} がスキーマ {schema_name}.schema.json に合いません:\n" + "\n".join(lines) + more)
