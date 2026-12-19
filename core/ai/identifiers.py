"""Strongly typed identifiers and interaction styles for AI providers."""

from __future__ import annotations

import re
from enum import Enum


_SIMPLE_ID = re.compile(r"^[a-z][a-z0-9._-]{0,127}$")
_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}$")


class _ValidatedId(str):
    pattern = _SIMPLE_ID
    label = "identifier"

    def __new__(cls, value: str):
        if not isinstance(value, str):
            raise TypeError(f"{cls.label} must be a string")
        if not cls.pattern.fullmatch(value):
            raise ValueError(f"invalid {cls.label}: {value!r}")
        return str.__new__(cls, value)


class ProviderId(_ValidatedId):
    label = "provider ID"


class ModelId(_ValidatedId):
    pattern = _MODEL_ID
    label = "model ID"


class ProfileId(_ValidatedId):
    label = "profile ID"


class SessionKind(str, Enum):
    REALTIME_DUPLEX = "realtime_duplex"
    STREAMING_GENERATION = "streaming_generation"
    REQUEST_RESPONSE = "request_response"
