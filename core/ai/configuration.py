"""Typed, inactive AI profile boundary. It does not read or write settings."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from urllib.parse import urlsplit

from ._values import FrozenJSON, freeze_mapping
from .capabilities import CapabilityRequirements, ModelCapability
from .credentials import CredentialReference
from .identifiers import ModelId, ProfileId, ProviderId, SessionKind


@dataclass(frozen=True)
class AIProfile:
    profile_id: ProfileId
    provider_id: ProviderId
    model_id: ModelId
    session_kind: SessionKind
    endpoint: str | None = None
    credential_refs: Mapping[str, CredentialReference] = field(default_factory=dict)
    requirements: CapabilityRequirements = field(default_factory=CapabilityRequirements)
    configurable_capabilities: Mapping[ModelCapability, bool] = field(default_factory=dict)
    provider_options: Mapping[ProviderId, Mapping[str, FrozenJSON]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.profile_id, ProfileId):
            raise TypeError("profile_id must be ProfileId")
        if not isinstance(self.provider_id, ProviderId):
            raise TypeError("provider_id must be ProviderId")
        if not isinstance(self.model_id, ModelId):
            raise TypeError("model_id must be ModelId")
        if not isinstance(self.session_kind, SessionKind):
            raise TypeError("session_kind must be SessionKind")
        endpoint = self.endpoint
        if endpoint is not None:
            if not isinstance(endpoint, str) or not endpoint.strip():
                raise ValueError("endpoint must be a non-empty URL or None")
            endpoint = endpoint.strip().rstrip("/")
            parsed = urlsplit(endpoint)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValueError("endpoint must be an absolute HTTP(S) URL")
        references = dict(self.credential_refs)
        if not all(isinstance(name, str) and name.strip() for name in references):
            raise TypeError("credential_refs keys must be non-empty strings")
        if not all(isinstance(item, CredentialReference) for item in references.values()):
            raise TypeError("credential_refs values must be CredentialReference")
        if not isinstance(self.requirements, CapabilityRequirements):
            raise TypeError("requirements must be CapabilityRequirements")
        configurable = dict(self.configurable_capabilities)
        if not all(isinstance(key, ModelCapability) for key in configurable):
            raise TypeError("configurable_capabilities keys must be ModelCapability")
        if not all(isinstance(value, bool) for value in configurable.values()):
            raise TypeError("configurable_capabilities values must be bool")
        options: dict[ProviderId, Mapping[str, FrozenJSON]] = {}
        for provider_id, values in self.provider_options.items():
            if not isinstance(provider_id, ProviderId):
                raise TypeError("provider_options keys must be ProviderId")
            options[provider_id] = freeze_mapping(values, label="provider_options")
        object.__setattr__(self, "endpoint", endpoint)
        object.__setattr__(self, "credential_refs", MappingProxyType(references))
        object.__setattr__(self, "configurable_capabilities", MappingProxyType(configurable))
        object.__setattr__(self, "provider_options", MappingProxyType(options))


@dataclass(frozen=True)
class AIConfiguration:
    schema_version: int
    active_profile: ProfileId
    profiles: Mapping[ProfileId, AIProfile]

    def __post_init__(self) -> None:
        if not isinstance(self.schema_version, int) or isinstance(self.schema_version, bool) or self.schema_version <= 0:
            raise ValueError("schema_version must be a positive integer")
        if not isinstance(self.active_profile, ProfileId):
            raise TypeError("active_profile must be ProfileId")
        profiles = dict(self.profiles)
        if not profiles:
            raise ValueError("profiles must not be empty")
        for profile_id, profile in profiles.items():
            if not isinstance(profile_id, ProfileId) or not isinstance(profile, AIProfile):
                raise TypeError("profiles must map ProfileId to AIProfile")
            if profile.profile_id != profile_id:
                raise ValueError("profile key must match profile.profile_id")
        if self.active_profile not in profiles:
            raise ValueError("active_profile must identify a configured profile")
        object.__setattr__(self, "profiles", MappingProxyType(profiles))

    @property
    def active(self) -> AIProfile:
        return self.profiles[self.active_profile]
