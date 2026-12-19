"""Secret-free credential references and resolution boundary."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Callable, Protocol, TypeVar, runtime_checkable


_REFERENCE = re.compile(r"^[a-z][a-z0-9._-]{0,191}$")
T = TypeVar("T")


@dataclass(frozen=True)
class CredentialReference:
    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or not _REFERENCE.fullmatch(self.value):
            raise ValueError(f"invalid credential reference: {self.value!r}")

    def __str__(self) -> str:
        return self.value


class CredentialReadiness(str, Enum):
    READY = "ready"
    MISSING = "missing"
    INVALID = "invalid"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class CredentialReadinessResult:
    reference: CredentialReference | None
    readiness: CredentialReadiness
    safe_message: str = ""

    def __post_init__(self) -> None:
        if self.reference is not None and not isinstance(self.reference, CredentialReference):
            raise TypeError("reference must be CredentialReference or None")
        if not isinstance(self.readiness, CredentialReadiness):
            raise TypeError("readiness must be CredentialReadiness")
        if not isinstance(self.safe_message, str):
            raise TypeError("safe_message must be str")


@dataclass(frozen=True)
class CredentialReadinessReport:
    values: Mapping[str, CredentialReadinessResult] = field(default_factory=dict)

    def __post_init__(self) -> None:
        values = dict(self.values)
        if not all(isinstance(name, str) and name.strip() for name in values):
            raise TypeError("credential readiness names must be non-empty strings")
        if not all(isinstance(value, CredentialReadinessResult) for value in values.values()):
            raise TypeError("credential readiness values must be CredentialReadinessResult")
        object.__setattr__(self, "values", MappingProxyType(values))

    def for_requirement(self, name: str) -> CredentialReadinessResult | None:
        return self.values.get(name)


@runtime_checkable
class CredentialResolver(Protocol):
    """Deliver a secret transiently to a consumer without returning/storing it here."""

    def has_credential(self, reference: CredentialReference) -> bool: ...

    def with_credential(
        self, reference: CredentialReference, consumer: Callable[[str], T]
    ) -> T: ...


def check_credential_readiness(
    resolver: CredentialResolver | None, reference: CredentialReference | None
) -> CredentialReadinessResult:
    """Check local credential reference availability without exposing its value."""
    if reference is None:
        return CredentialReadinessResult(None, CredentialReadiness.MISSING, "Credential reference is missing")
    if resolver is None:
        return CredentialReadinessResult(reference, CredentialReadiness.UNAVAILABLE, "Credential resolver is unavailable")
    try:
        readiness_method = getattr(resolver, "credential_readiness", None)
        if callable(readiness_method):
            readiness = readiness_method(reference)
            if not isinstance(readiness, CredentialReadiness):
                return CredentialReadinessResult(
                    reference, CredentialReadiness.UNAVAILABLE,
                    "Credential resolver returned an invalid readiness value",
                )
            return CredentialReadinessResult(reference, readiness)
        present = resolver.has_credential(reference)
        if not isinstance(present, bool):
            return CredentialReadinessResult(
                reference, CredentialReadiness.UNAVAILABLE,
                "Credential resolver returned an invalid availability value",
            )
        return CredentialReadinessResult(
            reference,
            CredentialReadiness.READY if present else CredentialReadiness.MISSING,
        )
    except Exception:
        return CredentialReadinessResult(
            reference, CredentialReadiness.UNAVAILABLE, "Credential resolver is unavailable"
        )
