"""Static, deterministic provider/model catalog metadata.

The catalog deliberately has no network, provider SDK, credential, routing, or
availability behavior. Descriptor validation is delegated to ProviderRegistry.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from .capabilities import (
    CapabilityRequirements,
    CapabilityResolutionError,
    ModelCapability,
    resolve_capabilities,
)
from .identifiers import ModelId, ProviderId, SessionKind
from .metadata import (
    CatalogProvenance,
    CatalogVersion,
    ModelDescriptor,
    ProviderDescriptor,
)
from .registry import ProviderRegistry


@dataclass(frozen=True)
class CatalogProvider:
    """One provider descriptor and its ordered curated model descriptors."""

    descriptor: ProviderDescriptor
    models: tuple[ModelDescriptor, ...]

    def __post_init__(self) -> None:
        models = ProviderRegistry.validate_descriptors(self.descriptor, self.models)
        object.__setattr__(self, "models", models)


class ProviderCatalog:
    """Read-only catalog with deterministic supplied ordering and no factories."""

    def __init__(
        self,
        version: CatalogVersion,
        provenance: CatalogProvenance,
        providers: Iterable[CatalogProvider],
    ) -> None:
        if not isinstance(version, CatalogVersion):
            raise TypeError("version must be CatalogVersion")
        if not isinstance(provenance, CatalogProvenance):
            raise TypeError("provenance must be CatalogProvenance")
        entries = tuple(providers)
        if not entries or not all(isinstance(entry, CatalogProvider) for entry in entries):
            raise ValueError("providers must contain at least one CatalogProvider")

        provider_ids: set[ProviderId] = set()
        for entry in entries:
            provider_id = entry.descriptor.provider_id
            if provider_id in provider_ids:
                raise ValueError(f"duplicate catalog provider ID: {provider_id}")
            provider_ids.add(provider_id)
            for model in entry.models:
                if model.catalog_version != version or model.catalog_provenance != provenance:
                    raise ValueError(
                        f"model {model.model_id} must declare catalog version and provenance"
                    )

        self._version = version
        self._provenance = provenance
        self._providers = entries
        self._by_provider = {entry.descriptor.provider_id: entry for entry in entries}

    @property
    def version(self) -> CatalogVersion:
        return self._version

    @property
    def provenance(self) -> CatalogProvenance:
        return self._provenance

    def providers(self) -> tuple[ProviderDescriptor, ...]:
        return tuple(entry.descriptor for entry in self._providers)

    def get_provider(self, provider_id: ProviderId) -> ProviderDescriptor | None:
        if not isinstance(provider_id, ProviderId):
            raise TypeError("provider_id must be ProviderId")
        entry = self._by_provider.get(provider_id)
        return entry.descriptor if entry else None

    def list_models(
        self, provider_id: ProviderId, *, include_deprecated: bool = False
    ) -> tuple[ModelDescriptor, ...]:
        if not isinstance(provider_id, ProviderId):
            raise TypeError("provider_id must be ProviderId")
        if not isinstance(include_deprecated, bool):
            raise TypeError("include_deprecated must be bool")
        entry = self._by_provider.get(provider_id)
        if entry is None:
            return ()
        if include_deprecated:
            return entry.models
        return tuple(model for model in entry.models if not model.deprecated)

    def get_model(
        self, provider_id: ProviderId, model_id: ModelId
    ) -> ModelDescriptor | None:
        if not isinstance(provider_id, ProviderId):
            raise TypeError("provider_id must be ProviderId")
        if not isinstance(model_id, ModelId):
            raise TypeError("model_id must be ModelId")
        entry = self._by_provider.get(provider_id)
        if entry is None:
            return None
        return next((model for model in entry.models if model.model_id == model_id), None)

    def find_by_alias(
        self,
        provider_id: ProviderId,
        alias: str,
        *,
        include_deprecated: bool = False,
    ) -> ModelDescriptor | None:
        if not isinstance(alias, str) or not alias.strip():
            raise ValueError("alias must be a non-empty string")
        normalized = alias.strip()
        return next(
            (model for model in self.list_models(provider_id, include_deprecated=include_deprecated)
             if normalized in model.aliases),
            None,
        )

    def query_models(
        self,
        *,
        provider_id: ProviderId | None = None,
        session_kind: SessionKind | None = None,
        required_capabilities: Iterable[ModelCapability] = (),
        include_deprecated: bool = False,
    ) -> tuple[ModelDescriptor, ...]:
        """Filter declared support in catalog order; never rank or route models."""
        if provider_id is not None and not isinstance(provider_id, ProviderId):
            raise TypeError("provider_id must be ProviderId or None")
        if session_kind is not None and not isinstance(session_kind, SessionKind):
            raise TypeError("session_kind must be SessionKind or None")
        requirements = CapabilityRequirements(required=frozenset(required_capabilities))
        entries = (
            (self._by_provider[provider_id],)
            if provider_id is not None and provider_id in self._by_provider
            else (() if provider_id is not None else self._providers)
        )
        results: list[ModelDescriptor] = []
        for entry in entries:
            for model in self.list_models(entry.descriptor.provider_id, include_deprecated=include_deprecated):
                if session_kind is not None and session_kind not in model.session_kinds:
                    continue
                try:
                    resolve_capabilities(
                        entry.descriptor.capabilities, model.capabilities, requirements
                    )
                except CapabilityResolutionError:
                    continue
                results.append(model)
        return tuple(results)
