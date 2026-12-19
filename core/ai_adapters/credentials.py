"""Application-level SecretRepository adapter for provider credential references."""

from __future__ import annotations

from core.ai import CredentialReadiness, CredentialReference
from memory.secret_repository import SecretRepository


SECRET_NAMES = {
    "provider.gemini.default": "gemini_api_key",
    "provider.groq.default": "groq_api_key",
    "provider.nvidia.default": "nvidia_api_key",
    "provider.openrouter.default": "openrouter_api_key",
    "provider.opencode-zen.default": "opencode_zen_api_key",
}


class SecretRepositoryCredentialResolver:
    def __init__(self, repository: SecretRepository) -> None:
        if not isinstance(repository, SecretRepository):
            raise TypeError("repository must be SecretRepository")
        self._repository = repository

    @staticmethod
    def _secret_name(reference: CredentialReference) -> str | None:
        return SECRET_NAMES.get(str(reference))

    def has_credential(self, reference: CredentialReference) -> bool:
        name = self._secret_name(reference)
        return bool(name and self._repository.has_secret(name))

    def credential_readiness(self, reference: CredentialReference) -> CredentialReadiness:
        return CredentialReadiness.READY if self.has_credential(reference) else CredentialReadiness.MISSING

    def with_credential(self, reference: CredentialReference, consumer):
        name = self._secret_name(reference)
        value = self._repository.get_secret(name) if name else None
        if not value:
            raise LookupError("provider credential is unavailable")
        return consumer(value)
