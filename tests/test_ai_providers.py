"""Offline integration and conformance tests for the five Phase 5C providers."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from core.ai import (
    CapabilityRequirements,
    ContentRole,
    ContentTurn,
    CredentialReference,
    ExplicitSelectionResolver,
    GenerationRequest,
    IntegrationKind,
    ModelCapability,
    ModelId,
    ProviderErrorCategory,
    ProviderId,
    ProviderOperation,
    ProviderSelection,
    RequestResponseSession,
    SessionKind,
    TextPart,
)
from core.ai_adapters import (
    DEFAULT_CREDENTIAL_REFERENCES,
    GEMINI,
    GROQ,
    NVIDIA,
    OPENCODE_ZEN,
    OPENROUTER,
    HttpTransportError,
    SecretRepositoryCredentialResolver,
    provider_catalog,
    provider_registry,
)
from memory.secret_repository import SecretRepository
from tests import provider_adapter_conformance


MODEL_IDS = {
    GEMINI: ModelId("gemini-3.8-flash"),
    GROQ: ModelId("openai/gpt-oss-20b"),
    NVIDIA: ModelId("openai/gpt-oss-20b"),
    OPENROUTER: ModelId("openai/gpt-oss-20b"),
    OPENCODE_ZEN: ModelId("gpt-6-luna"),
}


RESPONSES = {
    GEMINI: {"candidates": [{"content": {"parts": [{"text": "gemini response"}]}}]},
    GROQ: {"choices": [{"message": {"content": "groq response"}}]},
    NVIDIA: {"choices": [{"message": {"content": "nvidia response"}}]},
    OPENROUTER: {"choices": [{"message": {"content": "openrouter response"}}]},
    OPENCODE_ZEN: {"output_text": "opencode response"},
}


class RecordingTransport:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def post_json(self, url, headers, payload, timeout_seconds):
        self.calls.append({
            "url": url,
            "authenticated": "Authorization" in headers or "x-goog-api-key" in headers,
            "payload": payload,
            "timeout_seconds": timeout_seconds,
        })
        return self.response


class MemoryCredentials:
    secret = "SUPER_SECRET_TEST_KEY"

    def __init__(self, available=()):
        self.available = frozenset(available)

    def has_credential(self, reference):
        return reference in self.available

    def credential_readiness(self, reference):
        from core.ai import CredentialReadiness
        return CredentialReadiness.READY if self.has_credential(reference) else CredentialReadiness.MISSING

    def with_credential(self, reference, consumer):
        if reference not in self.available:
            raise LookupError("credential unavailable")
        return consumer(self.secret)


def resolved_fixture(provider_id):
    transport = RecordingTransport(RESPONSES[provider_id])
    catalog = provider_catalog()
    registry = provider_registry(transports={provider_id: transport})
    reference = DEFAULT_CREDENTIAL_REFERENCES[provider_id]
    credentials = MemoryCredentials({reference})
    selection = ProviderSelection(
        provider_id,
        MODEL_IDS[provider_id],
        SessionKind.REQUEST_RESPONSE,
        requirements=CapabilityRequirements(required={
            ModelCapability.TEXT_INPUT, ModelCapability.TEXT_OUTPUT,
        }),
        credential_refs={"api_key": reference},
    )
    resolver = ExplicitSelectionResolver(catalog, registry, credentials)
    result = resolver.resolve(selection)
    request = result.resolved.create_session_request(
        system_instruction="Provider conformance",
        preferences={"response_mode": "concise"},
    )
    return catalog, registry, resolver, result, request, credentials, transport


class ConcreteProviderConformanceBase(provider_adapter_conformance.ProviderAdapterConformanceTestCase):
    __unittest_skip__ = True
    provider_id: ProviderId

    def build_conformance_fixture(self):
        _, _, resolver, result, request, credentials, _ = resolved_fixture(self.provider_id)
        return provider_adapter_conformance.AdapterConformanceFixture(
            result=result,
            credentials=credentials,
            request=request,
            resolve=resolver.resolve,
            unsupported_selection=ProviderSelection(
                self.provider_id,
                MODEL_IDS[self.provider_id],
                SessionKind.REQUEST_RESPONSE,
                requirements=CapabilityRequirements(required={ModelCapability.REALTIME_AUDIO_INPUT}),
                credential_refs={"api_key": DEFAULT_CREDENTIAL_REFERENCES[self.provider_id]},
            ),
            missing_credential_selection=ProviderSelection(
                self.provider_id,
                MODEL_IDS[self.provider_id],
                SessionKind.REQUEST_RESPONSE,
                requirements=CapabilityRequirements(required={ModelCapability.TEXT_INPUT}),
                credential_refs={"api_key": CredentialReference("provider.missing.default")},
            ),
        )


class GeminiProviderConformanceTests(ConcreteProviderConformanceBase):
    __unittest_skip__ = False
    provider_id = GEMINI


class GroqProviderConformanceTests(ConcreteProviderConformanceBase):
    __unittest_skip__ = False
    provider_id = GROQ


class NvidiaProviderConformanceTests(ConcreteProviderConformanceBase):
    __unittest_skip__ = False
    provider_id = NVIDIA


class OpenRouterProviderConformanceTests(ConcreteProviderConformanceBase):
    __unittest_skip__ = False
    provider_id = OPENROUTER


class OpenCodeZenProviderConformanceTests(ConcreteProviderConformanceBase):
    __unittest_skip__ = False
    provider_id = OPENCODE_ZEN


# Keep the abstract reusable fixture out of unittest's module-level discovery.
del ConcreteProviderConformanceBase


class ProviderIntegrationTests(unittest.TestCase):
    def test_all_provider_and_model_metadata_registers(self):
        catalog = provider_catalog()
        registry = provider_registry()
        self.assertEqual(
            (GEMINI, GROQ, NVIDIA, OPENROUTER, OPENCODE_ZEN),
            tuple(item.provider_id for item in catalog.providers()),
        )
        for provider_id, model_id in MODEL_IDS.items():
            self.assertIsNotNone(registry.adapter(provider_id))
            self.assertIsNotNone(catalog.get_model(provider_id, model_id))
            self.assertEqual(provider_id, catalog.get_model(provider_id, model_id).provider_id)
        self.assertEqual(IntegrationKind.GATEWAY, catalog.get_provider(OPENROUTER).integration_kind)
        self.assertEqual(IntegrationKind.GATEWAY, catalog.get_provider(OPENCODE_ZEN).integration_kind)
        self.assertEqual(IntegrationKind.DIRECT_PROVIDER, catalog.get_provider(GROQ).integration_kind)

    def test_every_provider_resolves_and_generates_through_mocked_transport(self):
        for provider_id in MODEL_IDS:
            with self.subTest(provider_id=provider_id):
                _, _, _, result, request, credentials, transport = resolved_fixture(provider_id)
                session = result.create_session(request, credentials)
                self.assertIsInstance(session, RequestResponseSession)
                generated = asyncio.run(session.generate(GenerationRequest((
                    ContentTurn(ContentRole.USER, (TextPart("hello"),)),
                ))))
                self.assertTrue(generated.parts[0].text.endswith("response"))
                self.assertTrue(transport.calls[0]["authenticated"])
                self.assertNotIn(credentials.secret, repr(request))
                self.assertNotIn(credentials.secret, repr(session))
                self.assertNotIn(credentials.secret, repr(result))

    def test_capabilities_and_gateway_model_identity_are_explicit(self):
        catalog = provider_catalog()
        gemini = catalog.get_model(GEMINI, MODEL_IDS[GEMINI])
        nvidia = catalog.get_model(NVIDIA, MODEL_IDS[NVIDIA])
        self.assertEqual("supported", gemini.capabilities.get(ModelCapability.IMAGE_INPUT).support.value)
        self.assertEqual("unsupported", nvidia.capabilities.get(ModelCapability.IMAGE_INPUT).support.value)
        self.assertEqual(OPENROUTER, catalog.get_model(OPENROUTER, MODEL_IDS[OPENROUTER]).provider_id)
        self.assertEqual(OPENCODE_ZEN, catalog.get_model(OPENCODE_ZEN, MODEL_IDS[OPENCODE_ZEN]).provider_id)

    def test_http_failures_are_normalized_without_secret_leakage(self):
        for provider_id in MODEL_IDS:
            _, registry, _, _, _, _, _ = resolved_fixture(provider_id)
            adapter = registry.adapter(provider_id)
            cases = (
                (401, ProviderErrorCategory.AUTHENTICATION),
                (404, ProviderErrorCategory.MODEL_UNAVAILABLE),
                (429, ProviderErrorCategory.RATE_LIMIT),
                (503, ProviderErrorCategory.PROVIDER_FAILURE),
            )
            for status, category in cases:
                normalized = adapter.normalize_error(
                    HttpTransportError(status, f"http_{status}", cause=RuntimeError(MemoryCredentials.secret)),
                    model_id=MODEL_IDS[provider_id],
                    operation=ProviderOperation.SEND,
                )
                self.assertEqual(category, normalized.category)
                self.assertNotIn(MemoryCredentials.secret, str(normalized))
                self.assertNotIn(MemoryCredentials.secret, repr(normalized))

    def test_secret_repository_resolver_keeps_provider_credentials_separate(self):
        with tempfile.TemporaryDirectory() as root:
            repository = SecretRepository(Path(root) / "secrets.json")
            repository.set_secret("gemini_api_key", "gemini-secret")
            repository.set_secret("groq_api_key", "groq-secret")
            resolver = SecretRepositoryCredentialResolver(repository)
            self.assertTrue(resolver.has_credential(DEFAULT_CREDENTIAL_REFERENCES[GEMINI]))
            self.assertTrue(resolver.has_credential(DEFAULT_CREDENTIAL_REFERENCES[GROQ]))
            self.assertFalse(resolver.has_credential(DEFAULT_CREDENTIAL_REFERENCES[NVIDIA]))
            self.assertEqual(
                "groq-secret",
                resolver.with_credential(DEFAULT_CREDENTIAL_REFERENCES[GROQ], lambda value: value),
            )

    def test_registry_construction_needs_no_credentials_or_network(self):
        registry = provider_registry()
        self.assertEqual(5, len(registry.providers()))
