"""Reusable unittest conformance contract for provider-neutral adapters."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Callable
import unittest

from core.ai import (
    CapabilityResolution,
    CapabilitySet,
    CredentialResolver,
    ExplicitResolutionResult,
    ModelId,
    ProviderError,
    ProviderErrorCategory,
    ProviderOperation,
    ProviderSelection,
    ProviderSession,
    ProviderId,
    SessionCreateRequest,
)


@dataclass(frozen=True)
class AdapterConformanceFixture:
    """Inputs supplied by one adapter's deterministic conformance test."""

    result: ExplicitResolutionResult
    credentials: CredentialResolver
    request: SessionCreateRequest
    resolve: Callable[[ProviderSelection], ExplicitResolutionResult]
    unsupported_selection: ProviderSelection
    missing_credential_selection: ProviderSelection
    secret_sentinel: str = "SUPER_SECRET_TEST_KEY"


class ProviderAdapterConformanceTestCase(unittest.TestCase):
    """Base suite a future adapter test can subclass with one fixture builder."""

    __unittest_skip__ = True
    __unittest_skip_why__ = "base conformance contract; subclasses provide a fixture"

    def build_conformance_fixture(self) -> AdapterConformanceFixture:
        raise NotImplementedError

    @staticmethod
    def _request_with(request: SessionCreateRequest, **overrides) -> SessionCreateRequest:
        values = {
            "provider_id": request.provider_id,
            "model_id": request.model_id,
            "session_kind": request.session_kind,
            "capabilities": request.capabilities,
            "endpoint": request.endpoint,
            "credential_refs": request.credential_refs,
            "provider_options": request.provider_options,
            "system_instruction": request.system_instruction,
            "tools": request.tools,
            "input_audio": request.input_audio,
            "output_audio": request.output_audio,
            "transcription": request.transcription,
            "content_requirements": request.content_requirements,
            "resume_state": request.resume_state,
            "preferences": request.preferences,
        }
        if (
            ("provider_id" in overrides or "model_id" in overrides)
            and "resume_state" not in overrides
        ):
            # ResumeState is intentionally identity-bound; keep mismatch requests valid.
            values["resume_state"] = None
        values.update(overrides)
        return SessionCreateRequest(**values)

    def test_adapter_identity_registration_and_session_context(self):
        fixture = self.build_conformance_fixture()
        self.assertEqual(fixture.result.provider.provider_id, fixture.result.adapter.provider_id)
        session = fixture.result.create_session(fixture.request, fixture.credentials)
        self.assertIsInstance(session, ProviderSession)
        self.assertEqual(fixture.request.provider_id, session.session_info.provider_id)
        self.assertEqual(fixture.request.model_id, session.session_info.model_id)
        self.assertEqual(fixture.request.session_kind, session.session_info.session_kind)
        self.assertFalse(session.closed)

    def test_session_close_is_safe_and_deterministic(self):
        fixture = self.build_conformance_fixture()
        session = fixture.result.create_session(fixture.request, fixture.credentials)
        asyncio.run(session.close())
        self.assertTrue(session.closed)
        asyncio.run(session.close())
        self.assertTrue(session.closed)

    def test_request_mismatches_and_required_capabilities_are_rejected(self):
        fixture = self.build_conformance_fixture()
        request = fixture.request
        mismatches = (
            self._request_with(request, provider_id=ProviderId("conformance.other-provider")),
            self._request_with(request, model_id=ModelId("conformance.other-model")),
            self._request_with(request, capabilities=CapabilityResolution(CapabilitySet())),
            self._request_with(
                request,
                credential_refs={"mismatch": next(iter(request.credential_refs.values()))},
            ),
        )
        for mismatch in mismatches:
            with self.subTest(mismatch=mismatch), self.assertRaises(ProviderError) as raised:
                fixture.result.create_session(mismatch, fixture.credentials)
            self.assertEqual(ProviderErrorCategory.INVALID_REQUEST, raised.exception.category)
        with self.assertRaises(TypeError):
            fixture.result.create_session(object(), fixture.credentials)
        with self.assertRaises(ProviderError) as capability_error:
            fixture.resolve(fixture.unsupported_selection)
        self.assertEqual(ProviderErrorCategory.UNSUPPORTED_CAPABILITY, capability_error.exception.category)
        with self.assertRaises(ProviderError) as credential_error:
            fixture.resolve(fixture.missing_credential_selection)
        self.assertEqual(ProviderErrorCategory.CREDENTIAL_MISSING, credential_error.exception.category)

    def test_neutral_inputs_are_immutable_and_secret_safe(self):
        fixture = self.build_conformance_fixture()
        request = fixture.request
        session = fixture.result.create_session(request, fixture.credentials)
        with self.assertRaises(TypeError):
            request.provider_options["other"] = "value"
        with self.assertRaises(TypeError):
            request.credential_refs["other"] = next(iter(request.credential_refs.values()))
        with self.assertRaises((AttributeError, TypeError)):
            request.tools.append(None)
        with self.assertRaises((AttributeError, TypeError)):
            session.session_info.provider_id = ProviderId("conformance.changed")
        mismatch = self._request_with(request, model_id=ModelId("conformance.other-model"))
        with self.assertRaises(ProviderError) as raised:
            fixture.result.create_session(mismatch, fixture.credentials)
        for value in (request, fixture.result.adapter, session, raised.exception):
            self.assertNotIn(fixture.secret_sentinel, repr(value))

    def test_adapter_normalizes_unclassified_errors_without_leaking_secrets(self):
        fixture = self.build_conformance_fixture()
        normalized = fixture.result.adapter.normalize_error(
            RuntimeError(fixture.secret_sentinel),
            model_id=fixture.request.model_id,
            operation=ProviderOperation.CONNECT,
        )
        self.assertIsInstance(normalized, ProviderError)
        self.assertEqual(ProviderErrorCategory.UNKNOWN, normalized.category)
        self.assertEqual(fixture.request.provider_id, normalized.provider_id)
        self.assertEqual(fixture.request.model_id, normalized.model_id)
        self.assertEqual(ProviderOperation.CONNECT, normalized.operation)
        self.assertNotIn(fixture.secret_sentinel, str(normalized))
        self.assertNotIn(fixture.secret_sentinel, repr(normalized))
