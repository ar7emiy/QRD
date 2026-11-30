"""Canonical hashing: the same JSON value always gives the same digest."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
import hashlib
import json
from typing import Any


def _default(v: Any):
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return str(v)
    if hasattr(v, "model_dump"):
        return v.model_dump(mode="json")
    raise TypeError(f"Cannot serialize {type(v).__name__}")


def canonical_json(value: Any) -> str:
    # Empty optional fields are left out, so adding an optional field to a contract does not
    # change the hash of any spec frozen before the field existed.
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json", exclude_none=True)
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=_default)


def digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()
