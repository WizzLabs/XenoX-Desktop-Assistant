"""Application service for staged AI-provider setup and persistence.

This module is deliberately outside ``core.ai``: it composes provider adapters
with XenoX's settings and secret repositories without adding application or
provider knowledge to the neutral contracts.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from core.ai import CredentialReference, ModelId, ProviderError, ProviderId
from core.ai._values import freeze_mapping
from core.ai_adapters import (
    DEFAULT_CREDENTIAL_REFERENCES,
    DiscoveredModel,
    ProviderModelDiscovery,
    SECRET_NAMES,
    provider_catalog,
    provider_discoveries,
)
from memory.secret_repository import SecretRepository
from memory.settings_repository import SettingsRepository


AI_CONFIGURATION_KEY = "ai_provider_configuration"
AI_CONFIGURATION_SCHEMA_VERSION = 1


def _json_value(value):
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_json_value(item) for item in value]
    return value


@dataclass(frozen=True)
class ConfiguredProvider:
    provider_id: ProviderId
    model_id: ModelId
    credential_ref: CredentialReference
    enabled: bool = True
    provider_options: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.provider_id, ProviderId):
            raise TypeError("provider_id must be ProviderId")
        if not isinstance(self.model_id, ModelId):
            raise TypeError("model_id must be ModelId")
        if not isinstance(self.credential_ref, CredentialReference):
            raise TypeError("credential_ref must be CredentialReference")
        if not isinstance(self.enabled, bool):
            raise TypeError("enabled must be bool")
        object.__setattr__(
            self, "provider_options",
            freeze_mapping(self.provider_options, label="provider_options"),
        )


@dataclass(frozen=True)
class StoredProviderConfiguration:
    providers: Mapping[ProviderId, ConfiguredProvider] = field(default_factory=dict)
    active_provider_id: ProviderId | None = None
    schema_version: int = AI_CONFIGURATION_SCHEMA_VERSION

    def __post_init__(self) -> None:
        providers = dict(self.providers)
        if not all(isinstance(key, ProviderId) for key in providers):
            raise TypeError("provider configuration keys must be ProviderId")
        if not all(
            isinstance(value, ConfiguredProvider) and value.provider_id == key
            for key, value in providers.items()
        ):
            raise ValueError("provider configuration keys must match their records")
        if self.active_provider_id is not None:
            if not isinstance(self.active_provider_id, ProviderId):
                raise TypeError("active_provider_id must be ProviderId or None")
            if self.active_provider_id not in providers:
                raise ValueError("active provider must identify a stored configuration")
        object.__setattr__(self, "providers", MappingProxyType(providers))


@dataclass(frozen=True)
class ModelChoices:
    models: tuple[DiscoveredModel, ...]
    remote: bool
    discovery_error: ProviderError | None = None


@dataclass(frozen=True)
class ValidatedProviderSetup:
    configuration: ConfiguredProvider
    discovered_models: tuple[DiscoveredModel, ...]
    _api_key: str | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._api_key is not None and (
            not isinstance(self._api_key, str) or not self._api_key.strip()
        ):
            raise ValueError("api_key must be non-empty or None")


class ProviderConfigurationRepository:
    def __init__(self, settings: SettingsRepository) -> None:
        self._settings = settings

    def load(self) -> StoredProviderConfiguration:
        raw = self._settings.load().source.get(AI_CONFIGURATION_KEY)
        if not isinstance(raw, dict):
            return StoredProviderConfiguration()
        providers: dict[ProviderId, ConfiguredProvider] = {}
        for raw_id, record in (raw.get("providers") or {}).items():
            try:
                provider_id = ProviderId(raw_id)
                if not isinstance(record, dict):
                    continue
                providers[provider_id] = ConfiguredProvider(
                    provider_id=provider_id,
                    model_id=ModelId(record["model_id"]),
                    credential_ref=CredentialReference(record["credential_ref"]),
                    enabled=record.get("enabled", True),
                    provider_options=record.get("provider_options") or {},
                )
            except (KeyError, TypeError, ValueError):
                continue
        try:
            active = ProviderId(raw["active_provider_id"]) if raw.get("active_provider_id") else None
        except (TypeError, ValueError):
            active = None
        if active not in providers:
            active = None
        return StoredProviderConfiguration(providers, active)

    def save(self, configuration: StoredProviderConfiguration) -> None:
        if not isinstance(configuration, StoredProviderConfiguration):
            raise TypeError("configuration must be StoredProviderConfiguration")
        payload = {
            "schema_version": configuration.schema_version,
            "active_provider_id": (
                str(configuration.active_provider_id)
                if configuration.active_provider_id else None
            ),
            "providers": {
                str(provider_id): {
                    "model_id": str(record.model_id),
                    "credential_ref": str(record.credential_ref),
                    "enabled": record.enabled,
                    "provider_options": _json_value(record.provider_options),
                }
                for provider_id, record in configuration.providers.items()
            },
        }
        self._settings.update({AI_CONFIGURATION_KEY: payload})


class ProviderSetupService:
    def __init__(
        self,
        settings: SettingsRepository,
        secrets: SecretRepository,
        *,
        discoveries: Mapping[ProviderId, ProviderModelDiscovery] | None = None,
    ) -> None:
        self._repository = ProviderConfigurationRepository(settings)
        self._secrets = secrets
        self._catalog = provider_catalog()
        self._discoveries = dict(discoveries or provider_discoveries())

    def available_providers(self):
        return self._catalog.providers()

    def configuration(self) -> StoredProviderConfiguration:
        return self._repository.load()

    def model_choices(self, provider_id: ProviderId, api_key: str | None = None) -> ModelChoices:
        self._require_provider(provider_id)
        if api_key:
            try:
                return ModelChoices(self._discoveries[provider_id].discover_models(api_key), True)
            except ProviderError as error:
                fallback = self._curated_choices(provider_id)
                return ModelChoices(fallback, False, error)
        return ModelChoices(self._curated_choices(provider_id), False)

    def _curated_choices(self, provider_id: ProviderId) -> tuple[DiscoveredModel, ...]:
        curated = tuple(
            DiscoveredModel(model.provider_id, model.model_id, model.display_name)
            for model in self._catalog.list_models(provider_id)
        )
        return curated

    def validate(
        self,
        provider_id: ProviderId,
        model_id: ModelId,
        *,
        api_key: str | None = None,
        enabled: bool = True,
        provider_options: Mapping[str, Any] | None = None,
    ) -> ValidatedProviderSetup:
        self._require_provider(provider_id)
        reference = DEFAULT_CREDENTIAL_REFERENCES[provider_id]
        discovery = self._discoveries[provider_id]
        if api_key is not None:
            models = discovery.validate(api_key, model_id)
        else:
            secret_name = SECRET_NAMES[str(reference)]
            existing = self._secrets.get_secret(secret_name)
            if not existing:
                raise ValueError("Provider credential is not configured")
            models = discovery.validate(existing, model_id)
        configuration = ConfiguredProvider(
            provider_id, model_id, reference, enabled, provider_options or {}
        )
        return ValidatedProviderSetup(configuration, models, api_key)

    def confirm_save(
        self, validated: ValidatedProviderSetup, *, make_active: bool = False
    ) -> StoredProviderConfiguration:
        if not isinstance(validated, ValidatedProviderSetup):
            raise TypeError("validated must be ValidatedProviderSetup")
        provider_id = validated.configuration.provider_id
        secret_name = SECRET_NAMES[str(validated.configuration.credential_ref)]
        previous_secret = self._secrets.get_secret(secret_name)
        saved_new_secret = validated._api_key is not None
        if saved_new_secret:
            self._secrets.set_secret(secret_name, validated._api_key)
        current = self._repository.load()
        providers = dict(current.providers)
        providers[provider_id] = validated.configuration
        active = provider_id if make_active else current.active_provider_id
        updated = StoredProviderConfiguration(providers, active)
        try:
            self._repository.save(updated)
        except BaseException:
            if saved_new_secret:
                if previous_secret is None:
                    self._secrets.delete_secret(secret_name)
                else:
                    self._secrets.set_secret(secret_name, previous_secret)
            raise
        return updated

    def set_active(self, provider_id: ProviderId) -> StoredProviderConfiguration:
        current = self._repository.load()
        if provider_id not in current.providers or not current.providers[provider_id].enabled:
            raise ValueError("active provider must be configured and enabled")
        updated = StoredProviderConfiguration(current.providers, provider_id)
        self._repository.save(updated)
        return updated

    def remove(self, provider_id: ProviderId, *, remove_credential: bool = False):
        current = self._repository.load()
        providers = dict(current.providers)
        removed = providers.pop(provider_id, None)
        active = None if current.active_provider_id == provider_id else current.active_provider_id
        updated = StoredProviderConfiguration(providers, active)
        self._repository.save(updated)
        if removed and remove_credential:
            self._secrets.delete_secret(SECRET_NAMES[str(removed.credential_ref)])
        return updated

    def _require_provider(self, provider_id: ProviderId) -> None:
        if not isinstance(provider_id, ProviderId):
            raise TypeError("provider_id must be ProviderId")
        if self._catalog.get_provider(provider_id) is None:
            raise ValueError("Unknown provider")
