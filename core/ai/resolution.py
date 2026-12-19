"""Catalog-aware explicit provider/model selection with secret-free readiness."""

from __future__ import annotations

from dataclasses import dataclass, field

from .catalog import ProviderCatalog
from .capabilities import CapabilityResolution
from .credentials import (
    CredentialReadiness,
    CredentialReadinessReport,
    CredentialReadinessResult,
    CredentialResolver,
    check_credential_readiness,
)
from .errors import ProviderError, ProviderErrorCategory, ProviderOperation
from .metadata import ModelDescriptor, ProviderDescriptor
from .registry import ProviderAdapter, ProviderRegistry, ProviderResolver, ProviderSelection, ResolvedProviderSelection
from .sessions import ProviderSession, SessionCreateRequest


@dataclass(frozen=True)
class ExplicitResolutionResult:
    """Validated selection facts; it intentionally contains no credential values."""

    selection: ProviderSelection
    provider: ProviderDescriptor
    model: ModelDescriptor
    capabilities: CapabilityResolution
    credential_readiness: CredentialReadinessReport
    resolved: ResolvedProviderSelection = field(repr=False, compare=False)

    @property
    def endpoint(self) -> str | None:
        return self.resolved.endpoint

    @property
    def credential_refs(self):
        return self.resolved.credential_refs

    @property
    def provider_options(self):
        return self.resolved.provider_options

    @property
    def adapter(self) -> ProviderAdapter:
        """The deterministic provider adapter selected during resolution."""
        return self.resolved.adapter

    def create_session(
        self,
        request: SessionCreateRequest,
        credentials: CredentialResolver,
    ) -> ProviderSession:
        """Create the selected session without retaining credential values here."""
        if not isinstance(request, SessionCreateRequest):
            raise TypeError("request must be SessionCreateRequest")
        if not isinstance(credentials, CredentialResolver):
            raise TypeError("credentials must implement CredentialResolver")
        if (
            request.provider_id != self.provider.provider_id
            or request.model_id != self.model.model_id
            or request.session_kind is not self.resolved.session_kind
            or request.capabilities != self.capabilities
            or request.endpoint != self.endpoint
            or request.credential_refs != self.credential_refs
            or request.provider_options != self.provider_options
        ):
            raise ProviderError(
                ProviderErrorCategory.INVALID_REQUEST,
                self.provider.provider_id,
                "Session request does not match the resolved provider selection",
                model_id=self.model.model_id,
                operation=ProviderOperation.CONNECT,
            )
        session = self.adapter.create_session(request, credentials)
        if not isinstance(session, ProviderSession):
            raise ProviderError(
                ProviderErrorCategory.PROVIDER_FAILURE,
                self.provider.provider_id,
                "Provider adapter returned an invalid session",
                model_id=self.model.model_id,
                operation=ProviderOperation.CONNECT,
            )
        return session


class ExplicitSelectionResolver:
    """Resolve one selected catalog model; never discover candidates or route."""

    def __init__(
        self,
        catalog: ProviderCatalog,
        registry: ProviderRegistry,
        credential_resolver: CredentialResolver | None,
    ) -> None:
        if not isinstance(catalog, ProviderCatalog):
            raise TypeError("catalog must be ProviderCatalog")
        if not isinstance(registry, ProviderRegistry):
            raise TypeError("registry must be ProviderRegistry")
        self._catalog = catalog
        self._registry = registry
        self._credentials = credential_resolver
        self._resolver = ProviderResolver(registry)

    def resolve(self, selection: ProviderSelection) -> ExplicitResolutionResult:
        if not isinstance(selection, ProviderSelection):
            raise TypeError("selection must be ProviderSelection")

        resolved = self._resolver.resolve(selection)
        catalog_model = self._catalog.get_model(selection.provider_id, selection.model_id)
        if catalog_model is None or catalog_model != resolved.model:
            raise ProviderError(
                ProviderErrorCategory.MODEL_UNAVAILABLE,
                selection.provider_id,
                f"Model is not available in the configured catalog: {selection.model_id}",
                model_id=selection.model_id,
                operation=ProviderOperation.RESOLVE,
            )

        report = self._readiness_report(resolved)
        if selection.require_ready_credentials:
            self._require_ready_credentials(resolved, report)
        return ExplicitResolutionResult(
            selection=selection,
            provider=resolved.provider,
            model=resolved.model,
            capabilities=resolved.capabilities,
            credential_readiness=report,
            resolved=resolved,
        )

    def _readiness_report(self, resolved: ResolvedProviderSelection) -> CredentialReadinessReport:
        values: dict[str, CredentialReadinessResult] = {}
        for requirement in resolved.provider.credential_requirements:
            values[requirement.name] = check_credential_readiness(
                self._credentials, resolved.credential_refs.get(requirement.name)
            )
        return CredentialReadinessReport(values)

    @staticmethod
    def _require_ready_credentials(
        resolved: ResolvedProviderSelection, report: CredentialReadinessReport
    ) -> None:
        for requirement in resolved.provider.credential_requirements:
            status = report.for_requirement(requirement.name)
            if not requirement.required or status is None or status.readiness is CredentialReadiness.READY:
                continue
            if status.readiness is CredentialReadiness.MISSING:
                category = ProviderErrorCategory.CREDENTIAL_MISSING
                message = f"Required credential is missing: {requirement.name}"
            else:
                category = ProviderErrorCategory.INVALID_CONFIGURATION
                message = f"Required credential is not ready: {requirement.name}"
            raise ProviderError(
                category,
                resolved.provider.provider_id,
                message,
                model_id=resolved.model.model_id,
                operation=ProviderOperation.RESOLVE,
            )
