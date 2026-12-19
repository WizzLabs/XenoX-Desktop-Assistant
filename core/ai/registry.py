"""Provider registration and provider/model/capability resolution."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Protocol, runtime_checkable
from urllib.parse import urlsplit

from ._values import FrozenJSON, freeze_mapping
from .capabilities import (
    CapabilityResolution,
    CapabilityResolutionError,
    CapabilityRequirements,
    ModelCapability,
    resolve_capabilities,
)
from .configuration import AIProfile
from .credentials import CredentialReference, CredentialResolver
from .errors import ProviderError, ProviderErrorCategory, ProviderErrorNormalizer, ProviderOperation
from .identifiers import ModelId, ProviderId, SessionKind
from .metadata import EndpointPolicy, ModelDescriptor, ProviderDescriptor
from .sessions import ProviderSession, SessionCreateRequest


@runtime_checkable
class ProviderAdapter(ProviderErrorNormalizer, Protocol):
    """Provider-owned construction boundary; it receives no stored secret values."""

    @property
    def provider_id(self) -> ProviderId: ...

    def create_session(
        self,
        request: SessionCreateRequest,
        credentials: CredentialResolver,
    ) -> ProviderSession: ...


@dataclass(frozen=True)
class ProviderRegistration:
    descriptor: ProviderDescriptor
    models: tuple[ModelDescriptor, ...]
    adapter: ProviderAdapter = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.descriptor, ProviderDescriptor):
            raise TypeError("descriptor must be ProviderDescriptor")
        models = tuple(self.models)
        if not models or not all(isinstance(model, ModelDescriptor) for model in models):
            raise ValueError("models must contain at least one ModelDescriptor")
        if not isinstance(self.adapter, ProviderAdapter):
            raise TypeError("adapter must implement ProviderAdapter")
        if self.adapter.provider_id != self.descriptor.provider_id:
            raise ValueError("adapter provider_id must match descriptor provider_id")
        object.__setattr__(self, "models", models)


@dataclass(frozen=True)
class ProviderSelection:
    provider_id: ProviderId
    model_id: ModelId
    session_kind: SessionKind
    requirements: CapabilityRequirements = field(default_factory=CapabilityRequirements)
    configurable_capabilities: Mapping[ModelCapability, bool] = field(default_factory=dict)
    endpoint: str | None = None
    credential_refs: Mapping[str, CredentialReference] = field(default_factory=dict)
    provider_options: Mapping[str, FrozenJSON] = field(default_factory=dict)
    require_ready_credentials: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.provider_id, ProviderId):
            raise TypeError("provider_id must be ProviderId")
        if not isinstance(self.model_id, ModelId):
            raise TypeError("model_id must be ModelId")
        if not isinstance(self.session_kind, SessionKind):
            raise TypeError("session_kind must be SessionKind")
        if not isinstance(self.requirements, CapabilityRequirements):
            raise TypeError("requirements must be CapabilityRequirements")
        configurable = dict(self.configurable_capabilities)
        if not all(isinstance(key, ModelCapability) for key in configurable):
            raise TypeError("configurable capability keys must be ModelCapability")
        if not all(isinstance(value, bool) for value in configurable.values()):
            raise TypeError("configurable capability values must be bool")
        references = dict(self.credential_refs)
        if not all(isinstance(name, str) and name.strip() for name in references):
            raise TypeError("credential reference names must be non-empty strings")
        if not all(isinstance(value, CredentialReference) for value in references.values()):
            raise TypeError("credential reference values must be CredentialReference")
        if not isinstance(self.require_ready_credentials, bool):
            raise TypeError("require_ready_credentials must be bool")
        if self.endpoint is not None:
            if not isinstance(self.endpoint, str) or not self.endpoint.strip():
                raise ValueError("endpoint must be a non-empty URL or None")
            endpoint = self.endpoint.strip().rstrip("/")
            parsed = urlsplit(endpoint)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValueError("endpoint must be an absolute HTTP(S) URL")
            object.__setattr__(self, "endpoint", endpoint)
        object.__setattr__(self, "configurable_capabilities", MappingProxyType(configurable))
        object.__setattr__(self, "credential_refs", MappingProxyType(references))
        object.__setattr__(self, "provider_options", freeze_mapping(self.provider_options, label="provider_options"))

    @classmethod
    def from_profile(cls, profile: AIProfile) -> "ProviderSelection":
        options = profile.provider_options.get(profile.provider_id, {})
        return cls(
            provider_id=profile.provider_id,
            model_id=profile.model_id,
            session_kind=profile.session_kind,
            requirements=profile.requirements,
            configurable_capabilities=profile.configurable_capabilities,
            endpoint=profile.endpoint,
            credential_refs=profile.credential_refs,
            provider_options=options,
        )


@dataclass(frozen=True)
class ResolvedProviderSelection:
    provider: ProviderDescriptor
    model: ModelDescriptor
    session_kind: SessionKind
    capabilities: CapabilityResolution
    endpoint: str | None
    credential_refs: Mapping[str, CredentialReference]
    provider_options: Mapping[str, FrozenJSON]
    adapter: ProviderAdapter = field(repr=False, compare=False)

    def create_session_request(
        self,
        *,
        system_instruction: str = "",
        tools=(),
        input_audio=None,
        output_audio=None,
        transcription=None,
        content_requirements: CapabilityRequirements | None = None,
        resume_state=None,
        preferences: Mapping[str, FrozenJSON] | None = None,
    ) -> SessionCreateRequest:
        """Build the complete, validated adapter construction request."""
        return SessionCreateRequest(
            provider_id=self.provider.provider_id,
            model_id=self.model.model_id,
            session_kind=self.session_kind,
            capabilities=self.capabilities,
            endpoint=self.endpoint,
            credential_refs=self.credential_refs,
            provider_options=self.provider_options,
            system_instruction=system_instruction,
            tools=tools,
            input_audio=input_audio,
            output_audio=output_audio,
            transcription=transcription,
            content_requirements=(
                content_requirements
                if content_requirements is not None
                else CapabilityRequirements()
            ),
            resume_state=resume_state,
            preferences=preferences or {},
        )


class ProviderRegistry:
    def __init__(self) -> None:
        self._registrations: dict[ProviderId, ProviderRegistration] = {}

    def register(self, registration: ProviderRegistration) -> None:
        if not isinstance(registration, ProviderRegistration):
            raise TypeError("registration must be ProviderRegistration")
        provider = registration.descriptor
        if provider.provider_id in self._registrations:
            raise ValueError(f"provider already registered: {provider.provider_id}")

        self.validate_descriptors(provider, registration.models)
        self._registrations[provider.provider_id] = registration

    @staticmethod
    def validate_descriptors(
        provider: ProviderDescriptor,
        models: tuple[ModelDescriptor, ...] | list[ModelDescriptor],
    ) -> tuple[ModelDescriptor, ...]:
        """Validate catalog/registration metadata without requiring a factory."""
        if not isinstance(provider, ProviderDescriptor):
            raise TypeError("provider must be ProviderDescriptor")
        models = tuple(models)
        if not models or not all(isinstance(model, ModelDescriptor) for model in models):
            raise ValueError("models must contain at least one ModelDescriptor")

        seen: set[ModelId] = set()
        aliases: set[str] = set()
        for model in models:
            if model.provider_id != provider.provider_id:
                raise ValueError(
                    f"model {model.model_id} belongs to {model.provider_id}, not {provider.provider_id}"
                )
            if model.model_id in seen:
                raise ValueError(f"duplicate model ID: {model.model_id}")
            if not model.session_kinds.issubset(provider.available_session_kinds):
                raise ValueError(f"model {model.model_id} advertises unavailable session kinds")
            if not model.api_families.issubset(provider.api_families):
                raise ValueError(f"model {model.model_id} advertises unavailable API families")
            for alias in model.aliases:
                if alias in aliases or alias == str(model.model_id):
                    raise ValueError(f"duplicate model alias: {alias}")
                aliases.add(alias)
            seen.add(model.model_id)
        return models

    def registration(self, provider_id: ProviderId) -> ProviderRegistration | None:
        return self._registrations.get(provider_id)

    def adapter(self, provider_id: ProviderId) -> ProviderAdapter | None:
        """Return the exactly registered adapter for one provider identity."""
        registration = self.registration(provider_id)
        return registration.adapter if registration is not None else None

    def providers(self) -> tuple[ProviderDescriptor, ...]:
        return tuple(item.descriptor for item in self._registrations.values())


class ProviderResolver:
    def __init__(self, registry: ProviderRegistry) -> None:
        if not isinstance(registry, ProviderRegistry):
            raise TypeError("registry must be ProviderRegistry")
        self._registry = registry

    def resolve(self, selection: ProviderSelection) -> ResolvedProviderSelection:
        if not isinstance(selection, ProviderSelection):
            raise TypeError("selection must be ProviderSelection")
        registration = self._registry.registration(selection.provider_id)
        if registration is None:
            raise ProviderError(
                ProviderErrorCategory.INVALID_CONFIGURATION,
                selection.provider_id,
                f"Unknown AI provider: {selection.provider_id}",
                model_id=selection.model_id,
                operation=ProviderOperation.RESOLVE,
            )
        provider = registration.descriptor
        model = next(
            (item for item in registration.models if item.model_id == selection.model_id),
            None,
        )
        if model is None:
            raise ProviderError(
                ProviderErrorCategory.INVALID_MODEL,
                selection.provider_id,
                f"Unknown model for {selection.provider_id}: {selection.model_id}",
                model_id=selection.model_id,
                operation=ProviderOperation.RESOLVE,
            )
        if (
            selection.session_kind not in provider.available_session_kinds
            or selection.session_kind not in model.session_kinds
        ):
            raise ProviderError(
                ProviderErrorCategory.UNSUPPORTED_CAPABILITY,
                selection.provider_id,
                f"Model {selection.model_id} does not support {selection.session_kind.value}",
                model_id=selection.model_id,
                operation=ProviderOperation.RESOLVE,
            )
        self._validate_endpoint(provider, selection)
        self._validate_credentials(provider, selection)
        try:
            capabilities = resolve_capabilities(
                provider.capabilities,
                model.capabilities,
                selection.requirements,
                selection.configurable_capabilities,
            )
        except CapabilityResolutionError as error:
            category = (
                ProviderErrorCategory.INVALID_CONFIGURATION
                if error.configurable
                else ProviderErrorCategory.UNSUPPORTED_CAPABILITY
            )
            raise ProviderError(
                category,
                selection.provider_id,
                f"Capability {error.capability.value} {error.reason}",
                model_id=selection.model_id,
                operation=ProviderOperation.RESOLVE,
            ) from error
        return ResolvedProviderSelection(
            provider=provider,
            model=model,
            session_kind=selection.session_kind,
            capabilities=capabilities,
            endpoint=selection.endpoint,
            credential_refs=selection.credential_refs,
            provider_options=selection.provider_options,
            adapter=registration.adapter,
        )

    @staticmethod
    def _validate_endpoint(provider: ProviderDescriptor, selection: ProviderSelection) -> None:
        endpoint = selection.endpoint
        if provider.endpoint_policy is EndpointPolicy.MANAGED and endpoint is not None:
            raise ProviderError(
                ProviderErrorCategory.INVALID_CONFIGURATION,
                selection.provider_id,
                f"Provider {selection.provider_id} does not accept a custom endpoint",
                model_id=selection.model_id,
                operation=ProviderOperation.RESOLVE,
            )
        if provider.endpoint_policy is EndpointPolicy.CONFIGURABLE_HTTPS and endpoint:
            if urlsplit(endpoint).scheme != "https":
                raise ProviderError(
                    ProviderErrorCategory.INVALID_CONFIGURATION,
                    selection.provider_id,
                    "Provider endpoint must use HTTPS",
                    model_id=selection.model_id,
                    operation=ProviderOperation.RESOLVE,
                )

    @staticmethod
    def _validate_credentials(provider: ProviderDescriptor, selection: ProviderSelection) -> None:
        missing = [
            requirement.name
            for requirement in provider.credential_requirements
            if requirement.required and requirement.name not in selection.credential_refs
        ]
        if missing:
            raise ProviderError(
                ProviderErrorCategory.INVALID_CONFIGURATION,
                selection.provider_id,
                "Missing credential references: " + ", ".join(sorted(missing)),
                model_id=selection.model_id,
                operation=ProviderOperation.RESOLVE,
            )
