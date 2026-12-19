"""Provider and model metadata, kept separate by construction."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import re

from ._values import require_text
from .capabilities import CapabilitySet
from .identifiers import ModelId, ProviderId, SessionKind


@dataclass(frozen=True)
class CredentialRequirement:
    name: str
    description: str
    required: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", require_text(self.name, label="credential name"))
        object.__setattr__(self, "description", require_text(self.description, label="credential description"))
        if not isinstance(self.required, bool):
            raise TypeError("required must be bool")


class EndpointPolicy(str, Enum):
    MANAGED = "managed"
    CONFIGURABLE_HTTPS = "configurable_https"
    CONFIGURABLE_LOCAL = "configurable_local"


class IntegrationKind(str, Enum):
    """Classifies a registered integration without changing its runtime identity."""

    DIRECT_PROVIDER = "direct_provider"
    GATEWAY = "gateway"


class ApiFamily(str, Enum):
    """Neutral transport-family metadata; it never implies capabilities."""

    GEMINI_NATIVE = "gemini_native"
    OPENAI_RESPONSES = "openai_responses"
    OPENAI_CHAT_COMPATIBLE = "openai_chat_compatible"
    ANTHROPIC_NATIVE = "anthropic_native"
    REALTIME_NATIVE = "realtime_native"
    LOCAL_HTTP = "local_http"
    OTHER = "other"


class CatalogProvenance(str, Enum):
    BUNDLED_CURATED = "bundled_curated"
    EXPLICIT_REFRESH = "explicit_refresh"
    REMOTE_DISCOVERY = "remote_discovery"


class CatalogVersion(str):
    """Validated identifier for the static catalog that supplied a descriptor."""

    _PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")

    def __new__(cls, value: str) -> "CatalogVersion":
        if not isinstance(value, str) or not cls._PATTERN.fullmatch(value):
            raise ValueError(f"invalid catalog version: {value!r}")
        return str.__new__(cls, value)


@dataclass(frozen=True)
class ContextLimits:
    input_tokens: int | None = None
    output_tokens: int | None = None

    def __post_init__(self) -> None:
        for name, value in (("input_tokens", self.input_tokens), ("output_tokens", self.output_tokens)):
            if value is not None and (
                not isinstance(value, int) or isinstance(value, bool) or value <= 0
            ):
                raise ValueError(f"{name} must be a positive integer or None")


@dataclass(frozen=True)
class ProviderDescriptor:
    provider_id: ProviderId
    display_name: str
    adapter_version: str
    available_session_kinds: frozenset[SessionKind]
    credential_requirements: tuple[CredentialRequirement, ...]
    endpoint_policy: EndpointPolicy
    capabilities: CapabilitySet
    integration_kind: IntegrationKind = IntegrationKind.DIRECT_PROVIDER
    api_families: frozenset[ApiFamily] = field(
        default_factory=lambda: frozenset({ApiFamily.OTHER})
    )

    def __post_init__(self) -> None:
        if not isinstance(self.provider_id, ProviderId):
            raise TypeError("provider_id must be ProviderId")
        object.__setattr__(self, "display_name", require_text(self.display_name, label="display_name"))
        object.__setattr__(self, "adapter_version", require_text(self.adapter_version, label="adapter_version"))
        kinds = frozenset(self.available_session_kinds)
        if not kinds or not all(isinstance(kind, SessionKind) for kind in kinds):
            raise ValueError("available_session_kinds must contain SessionKind values")
        requirements = tuple(self.credential_requirements)
        if not all(isinstance(item, CredentialRequirement) for item in requirements):
            raise TypeError("credential_requirements must contain CredentialRequirement values")
        if len({item.name for item in requirements}) != len(requirements):
            raise ValueError("credential requirement names must be unique")
        if not isinstance(self.endpoint_policy, EndpointPolicy):
            raise TypeError("endpoint_policy must be EndpointPolicy")
        if not isinstance(self.capabilities, CapabilitySet):
            raise TypeError("capabilities must be CapabilitySet")
        if not isinstance(self.integration_kind, IntegrationKind):
            raise TypeError("integration_kind must be IntegrationKind")
        api_families = frozenset(self.api_families)
        if not api_families or not all(isinstance(item, ApiFamily) for item in api_families):
            raise ValueError("api_families must contain ApiFamily values")
        object.__setattr__(self, "available_session_kinds", kinds)
        object.__setattr__(self, "credential_requirements", requirements)
        object.__setattr__(self, "api_families", api_families)


@dataclass(frozen=True)
class ModelDescriptor:
    provider_id: ProviderId
    model_id: ModelId
    display_name: str
    session_kinds: frozenset[SessionKind]
    capabilities: CapabilitySet
    context_limits: ContextLimits | None = None
    deprecated: bool = False
    aliases: tuple[str, ...] = field(default_factory=tuple)
    api_families: frozenset[ApiFamily] = field(
        default_factory=lambda: frozenset({ApiFamily.OTHER})
    )
    catalog_provenance: CatalogProvenance | None = None
    catalog_version: CatalogVersion | None = None
    upstream_attribution: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.provider_id, ProviderId):
            raise TypeError("provider_id must be ProviderId")
        if not isinstance(self.model_id, ModelId):
            raise TypeError("model_id must be ModelId")
        object.__setattr__(self, "display_name", require_text(self.display_name, label="display_name"))
        kinds = frozenset(self.session_kinds)
        if not kinds or not all(isinstance(kind, SessionKind) for kind in kinds):
            raise ValueError("session_kinds must contain SessionKind values")
        if not isinstance(self.capabilities, CapabilitySet):
            raise TypeError("capabilities must be CapabilitySet")
        if self.context_limits is not None and not isinstance(self.context_limits, ContextLimits):
            raise TypeError("context_limits must be ContextLimits or None")
        if not isinstance(self.deprecated, bool):
            raise TypeError("deprecated must be bool")
        aliases = tuple(require_text(alias, label="model alias") for alias in self.aliases)
        if len(set(aliases)) != len(aliases):
            raise ValueError("model aliases must be unique")
        api_families = frozenset(self.api_families)
        if not api_families or not all(isinstance(item, ApiFamily) for item in api_families):
            raise ValueError("api_families must contain ApiFamily values")
        if self.catalog_provenance is not None and not isinstance(self.catalog_provenance, CatalogProvenance):
            raise TypeError("catalog_provenance must be CatalogProvenance or None")
        if self.catalog_version is not None and not isinstance(self.catalog_version, CatalogVersion):
            raise TypeError("catalog_version must be CatalogVersion or None")
        if (self.catalog_provenance is None) != (self.catalog_version is None):
            raise ValueError("catalog_provenance and catalog_version must be specified together")
        if self.upstream_attribution is not None:
            object.__setattr__(
                self,
                "upstream_attribution",
                require_text(self.upstream_attribution, label="upstream_attribution"),
            )
        object.__setattr__(self, "session_kinds", kinds)
        object.__setattr__(self, "aliases", aliases)
        object.__setattr__(self, "api_families", api_families)
