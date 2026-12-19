"""Provider-owned model discovery and credential/model validation."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from core.ai import ModelId, ProviderError, ProviderErrorCategory, ProviderId, ProviderOperation

from .http_transport import HttpTransportError, JsonTransport, RequestsJsonTransport


@dataclass(frozen=True)
class DiscoveredModel:
    provider_id: ProviderId
    model_id: ModelId
    display_name: str
    volatile_metadata: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.provider_id, ProviderId):
            raise TypeError("provider_id must be ProviderId")
        if not isinstance(self.model_id, ModelId):
            raise TypeError("model_id must be ModelId")
        if not isinstance(self.display_name, str) or not self.display_name.strip():
            raise ValueError("display_name must not be empty")


@dataclass(frozen=True)
class DiscoveryConfiguration:
    provider_id: ProviderId
    models_endpoint: str
    parse_models: Callable[[Mapping[str, Any]], tuple[DiscoveredModel, ...]]
    build_headers: Callable[[str], Mapping[str, str]]
    credential_endpoint: str | None = None


class ProviderModelDiscovery:
    def __init__(
        self,
        configuration: DiscoveryConfiguration,
        *,
        transport: JsonTransport | None = None,
        normalize_error: Callable[..., ProviderError],
    ) -> None:
        self.provider_id = configuration.provider_id
        self._configuration = configuration
        self._transport = transport or RequestsJsonTransport()
        self._normalize_error = normalize_error

    def discover_models(self, api_key: str) -> tuple[DiscoveredModel, ...]:
        key = self._key(api_key)
        try:
            data = self._transport.get_json(
                self._configuration.models_endpoint,
                self._configuration.build_headers(key),
                30.0,
            )
            models = self._configuration.parse_models(data)
            if not models:
                raise ValueError("provider returned no usable models")
            return models
        except ProviderError:
            raise
        except BaseException as error:
            raise self._normalize_error(
                error, model_id=None, operation=ProviderOperation.RECEIVE
            ) from error

    def validate(self, api_key: str, model_id: ModelId) -> tuple[DiscoveredModel, ...]:
        key = self._key(api_key)
        if not isinstance(model_id, ModelId):
            raise TypeError("model_id must be ModelId")
        try:
            if self._configuration.credential_endpoint:
                self._transport.get_json(
                    self._configuration.credential_endpoint,
                    self._configuration.build_headers(key),
                    30.0,
                )
            models = self.discover_models(key)
            if not any(model.model_id == model_id for model in models):
                raise ProviderError(
                    ProviderErrorCategory.MODEL_UNAVAILABLE,
                    self.provider_id,
                    "Selected provider model is unavailable.",
                    model_id=model_id,
                    operation=ProviderOperation.CONNECT,
                )
            return models
        except ProviderError:
            raise
        except BaseException as error:
            raise self._normalize_error(
                error, model_id=model_id, operation=ProviderOperation.CONNECT
            ) from error

    @staticmethod
    def _key(value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("API key must not be empty")
        return value
