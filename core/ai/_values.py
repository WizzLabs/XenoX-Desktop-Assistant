"""Small immutable-value helpers shared by provider-neutral AI contracts."""

from __future__ import annotations

import math
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any


JSONScalar = str | int | float | bool | None
FrozenJSON = JSONScalar | tuple["FrozenJSON", ...] | Mapping[str, "FrozenJSON"]


def freeze_json(value: Any, *, label: str = "value") -> FrozenJSON:
    """Validate JSON-compatible data and return an immutable defensive copy."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{label} must not contain non-finite numbers")
        return value
    if isinstance(value, Mapping):
        frozen: dict[str, FrozenJSON] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"{label} mapping keys must be strings")
            frozen[key] = freeze_json(item, label=label)
        return MappingProxyType(frozen)
    if isinstance(value, (list, tuple)):
        return tuple(freeze_json(item, label=label) for item in value)
    raise TypeError(f"{label} must be JSON-compatible")


def freeze_mapping(value: Mapping[str, Any], *, label: str) -> Mapping[str, FrozenJSON]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{label} must be a mapping")
    frozen = freeze_json(value, label=label)
    assert isinstance(frozen, Mapping)
    return frozen


def require_text(value: str, *, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value.strip()
