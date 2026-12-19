"""Provider-neutral errors; SDK exception types never cross this boundary."""

from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from typing import Any, Protocol, runtime_checkable

from ._values import FrozenJSON, freeze_mapping, require_text
from .identifiers import ModelId, ProviderId


class ProviderErrorCategory(str, Enum):
    AUTHENTICATION = "authentication"
    INVALID_CONFIGURATION = "invalid_configuration"
    CREDENTIAL_MISSING = "credential_missing"
    UNSUPPORTED_CAPABILITY = "unsupported_capability"
    INVALID_MODEL = "invalid_model"
    MODEL_UNAVAILABLE = "model_unavailable"
    INVALID_REQUEST = "invalid_request"
    RATE_LIMIT = "rate_limit"
    NETWORK = "network"
    TIMEOUT = "timeout"
    PROVIDER_FAILURE = "provider_failure"
    SESSION_CLOSED = "session_closed"
    RESUMPTION_FAILURE = "resumption_failure"
    UNKNOWN = "unknown"


class ProviderOperation(str, Enum):
    RESOLVE = "resolve"
    CONNECT = "connect"
    SEND = "send"
    RECEIVE = "receive"
    CLOSE = "close"


@runtime_checkable
class ProviderErrorNormalizer(Protocol):
    """Adapter boundary that converts provider-private failures to ProviderError."""

    def normalize_error(
        self,
        error: BaseException,
        *,
        model_id: ModelId | None = None,
        operation: ProviderOperation | None = None,
    ) -> "ProviderError": ...


class ProviderError(Exception):
    """Safe public metadata plus an optional private diagnostic cause."""

    __slots__ = (
        "category", "provider_id", "model_id", "safe_message", "retryable",
        "provider_code", "retry_after_seconds", "operation", "cause", "details",
    )

    def __init__(
        self,
        category: ProviderErrorCategory,
        provider_id: ProviderId,
        safe_message: str,
        *,
        model_id: ModelId | None = None,
        retryable: bool = False,
        provider_code: str | None = None,
        retry_after_seconds: float | None = None,
        operation: ProviderOperation | None = None,
        cause: BaseException | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        if not isinstance(category, ProviderErrorCategory):
            raise TypeError("category must be ProviderErrorCategory")
        if not isinstance(provider_id, ProviderId):
            raise TypeError("provider_id must be ProviderId")
        if model_id is not None and not isinstance(model_id, ModelId):
            raise TypeError("model_id must be ModelId or None")
        if not isinstance(retryable, bool):
            raise TypeError("retryable must be bool")
        if provider_code is not None and not isinstance(provider_code, str):
            raise TypeError("provider_code must be str or None")
        if retry_after_seconds is not None and (
            not isinstance(retry_after_seconds, (int, float))
            or isinstance(retry_after_seconds, bool)
            or retry_after_seconds < 0
        ):
            raise ValueError("retry_after_seconds must be non-negative or None")
        if operation is not None and not isinstance(operation, ProviderOperation):
            raise TypeError("operation must be ProviderOperation or None")
        if cause is not None and not isinstance(cause, BaseException):
            raise TypeError("cause must be an exception or None")

        message = require_text(safe_message, label="safe_message")
        super().__init__(message)
        self.category = category
        self.provider_id = provider_id
        self.model_id = model_id
        self.safe_message = message
        self.retryable = retryable
        self.provider_code = provider_code
        self.retry_after_seconds = retry_after_seconds
        self.operation = operation
        self.cause = cause
        self.details: Mapping[str, FrozenJSON] = freeze_mapping(details or {}, label="details")

    def __str__(self) -> str:
        return self.safe_message

    def __repr__(self) -> str:
        return (
            "ProviderError("
            f"category={self.category.value!r}, provider_id={str(self.provider_id)!r}, "
            f"model_id={str(self.model_id) if self.model_id else None!r}, "
            f"safe_message={self.safe_message!r}, retryable={self.retryable!r}, "
            f"provider_code={self.provider_code!r}, operation="
            f"{self.operation.value if self.operation else None!r})"
        )


def normalize_unclassified_provider_error(
    error: BaseException,
    provider_id: ProviderId,
    *,
    model_id: ModelId | None = None,
    operation: ProviderOperation | None = None,
) -> ProviderError:
    """Create the safe, generic result for a provider error an adapter cannot classify."""
    if isinstance(error, ProviderError):
        return error
    if not isinstance(error, BaseException):
        raise TypeError("error must be an exception")
    return ProviderError(
        ProviderErrorCategory.UNKNOWN,
        provider_id,
        "Provider operation failed.",
        model_id=model_id,
        operation=operation,
        cause=error,
    )
