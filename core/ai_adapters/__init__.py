"""Concrete provider integrations; neutral contracts remain in core.ai."""

from .credentials import SECRET_NAMES, SecretRepositoryCredentialResolver
from .http_transport import HttpTransportError, JsonTransport, RequestsJsonTransport
from .discovery import DiscoveredModel, ProviderModelDiscovery
from .providers import (
    DEFAULT_CREDENTIAL_REFERENCES,
    GEMINI,
    GROQ,
    NVIDIA,
    OPENCODE_ZEN,
    OPENROUTER,
    provider_catalog,
    provider_discoveries,
    provider_registry,
)

__all__ = [name for name in globals() if not name.startswith("_")]
