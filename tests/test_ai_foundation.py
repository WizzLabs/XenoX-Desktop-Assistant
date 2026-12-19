"""Deterministic offline coverage for the provider-neutral AI foundation."""

from __future__ import annotations

import asyncio
import unittest

from tests import provider_adapter_conformance

from core.ai import (
    AIConfiguration,
    AIProfile,
    AISession,
    ApiFamily,
    AudioDirection,
    AudioEncoding,
    AudioFrame,
    AudioStreamConfiguration,
    AudioReceived,
    AudioSampleFormat,
    CapabilityRequirements,
    CapabilitySet,
    CapabilitySupport,
    CapabilityValue,
    CatalogProvenance,
    CatalogProvider,
    CatalogVersion,
    CompletionReason,
    ContentRole,
    ContentTurn,
    CredentialReference,
    CredentialReadiness,
    CredentialRequirement,
    EndpointPolicy,
    ErrorOccurred,
    ExplicitSelectionResolver,
    ImagePart,
    IntegrationKind,
    MediaSource,
    ModelCapability,
    ModelDescriptor,
    ModelId,
    ProfileId,
    ProviderDescriptor,
    ProviderError,
    ProviderErrorCategory,
    ProviderOperation,
    ProviderCatalog,
    ProviderAdapter,
    ProviderId,
    ProviderRegistration,
    ProviderRegistry,
    ProviderResolver,
    ProviderSession,
    ProviderSelection,
    RealtimeSession,
    RequestResponseSession,
    ResponseCompleted,
    ResumeState,
    ResumptionStateUpdated,
    SessionClosed,
    SessionInfo,
    SessionKind,
    SessionCreateRequest,
    StreamingGenerationSession,
    TextDelta,
    TextPart,
    ToolCall,
    ToolCallsRequested,
    ToolDeclaration,
    ToolExecutionBehavior,
    ToolResult,
    ToolResultDelivery,
    TranscriptReceived,
    TranscriptionConfiguration,
    TranscriptSource,
    TurnCompleted,
    VideoPart,
    normalize_unclassified_provider_error,
    resolve_capabilities,
)


def caps(**values: CapabilitySupport) -> CapabilitySet:
    return CapabilitySet({
        ModelCapability[name]: CapabilityValue(value)
        for name, value in values.items()
    })


class FictionalProviderSession:
    """In-memory test-only session: no provider SDK, I/O, or secret retention."""

    def __init__(self, request):
        self.session_info = SessionInfo(
            request.provider_id, request.model_id, request.session_kind,
            resume_requested=request.resume_state is not None,
        )
        self.closed = False

    async def close(self):
        self.closed = True


class FictionalAuthenticationFailure(Exception):
    pass


class FictionalModelUnavailableFailure(Exception):
    pass


class FictionalRateLimitFailure(Exception):
    pass


class FictionalNetworkFailure(Exception):
    pass


class FictionalInvalidConfigurationFailure(Exception):
    pass


class FictionalProviderAdapter:
    """Test-only adapter that records safe request metadata only."""

    def __init__(self, provider_id):
        self.provider_id = provider_id
        self.requests = []
        self.credential_reference_names = []
        self.credential_available = []

    def create_session(self, request, credentials):
        self.requests.append(request)
        self.credential_reference_names.append(tuple(request.credential_refs))
        # The resolver remains injected and opaque; no secret value is requested.
        self.credential_available.append(tuple(
            credentials.has_credential(reference)
            for reference in request.credential_refs.values()
        ))
        return FictionalProviderSession(request)

    def normalize_error(self, error, *, model_id=None, operation=None):
        mappings = (
            (FictionalAuthenticationFailure, ProviderErrorCategory.AUTHENTICATION, "Authentication failed.", False),
            (FictionalModelUnavailableFailure, ProviderErrorCategory.MODEL_UNAVAILABLE, "Selected model is unavailable.", True),
            (FictionalRateLimitFailure, ProviderErrorCategory.RATE_LIMIT, "Provider rate limit reached.", True),
            (FictionalNetworkFailure, ProviderErrorCategory.NETWORK, "Provider network connection failed.", True),
            (FictionalInvalidConfigurationFailure, ProviderErrorCategory.INVALID_CONFIGURATION, "Provider configuration is invalid.", False),
        )
        for error_type, category, safe_message, retryable in mappings:
            if isinstance(error, error_type):
                return ProviderError(
                    category, self.provider_id, safe_message,
                    model_id=model_id, operation=operation, retryable=retryable, cause=error,
                )
        return normalize_unclassified_provider_error(
            error, self.provider_id, model_id=model_id, operation=operation
        )


class IdentifierTests(unittest.TestCase):
    def test_valid_identifiers_and_session_kinds(self):
        self.assertEqual("sample-provider", ProviderId("sample-provider"))
        self.assertEqual("models/sample:v1", ModelId("models/sample:v1"))
        self.assertEqual("desktop_live", ProfileId("desktop_live"))
        self.assertEqual(
            {"realtime_duplex", "streaming_generation", "request_response"},
            {kind.value for kind in SessionKind},
        )

    def test_invalid_or_empty_identifiers_are_rejected(self):
        for constructor, value in (
            (ProviderId, ""), (ProviderId, "Upper"), (ProfileId, "has space"),
            (ModelId, ""), (ModelId, "model with space"),
        ):
            with self.subTest(constructor=constructor.__name__, value=value):
                with self.assertRaises(ValueError):
                    constructor(value)


class CapabilityTests(unittest.TestCase):
    def test_required_supported_capability_resolves(self):
        result = resolve_capabilities(
            caps(TEXT_INPUT=CapabilitySupport.SUPPORTED),
            caps(TEXT_INPUT=CapabilitySupport.SUPPORTED),
            CapabilityRequirements(required={ModelCapability.TEXT_INPUT}),
        )
        self.assertEqual(
            CapabilitySupport.SUPPORTED,
            result.effective.get(ModelCapability.TEXT_INPUT).support,
        )

    def test_required_unsupported_capability_fails(self):
        with self.assertRaisesRegex(ValueError, "image_input: unsupported"):
            resolve_capabilities(
                caps(IMAGE_INPUT=CapabilitySupport.SUPPORTED),
                caps(IMAGE_INPUT=CapabilitySupport.UNSUPPORTED),
                CapabilityRequirements(required={ModelCapability.IMAGE_INPUT}),
            )

    def test_preferred_unsupported_capability_is_reported(self):
        result = resolve_capabilities(
            caps(VIDEO_INPUT=CapabilitySupport.SUPPORTED),
            caps(VIDEO_INPUT=CapabilitySupport.UNSUPPORTED),
            CapabilityRequirements(preferred={ModelCapability.VIDEO_INPUT}),
        )
        self.assertEqual(ModelCapability.VIDEO_INPUT, result.notes[0].capability)
        self.assertEqual("unsupported", result.notes[0].message)

    def test_configurable_capability_requires_resolution(self):
        provider = CapabilitySet({
            ModelCapability.THINKING_CONTROL: CapabilityValue(
                CapabilitySupport.CONFIGURABLE
            )
        })
        model = caps(THINKING_CONTROL=CapabilitySupport.SUPPORTED)
        requirements = CapabilityRequirements(required={ModelCapability.THINKING_CONTROL})
        with self.assertRaisesRegex(ValueError, "requires explicit configuration"):
            resolve_capabilities(provider, model, requirements)
        resolved = resolve_capabilities(
            provider, model, requirements,
            {ModelCapability.THINKING_CONTROL: True},
        )
        self.assertEqual(
            CapabilitySupport.SUPPORTED,
            resolved.effective.get(ModelCapability.THINKING_CONTROL).support,
        )

    def test_provider_support_does_not_override_model_support(self):
        with self.assertRaises(ValueError):
            resolve_capabilities(
                caps(TOOL_CALLING=CapabilitySupport.SUPPORTED),
                CapabilitySet(),
                CapabilityRequirements(required={ModelCapability.TOOL_CALLING}),
            )


class ContentAndAudioTests(unittest.TestCase):
    def test_content_order_source_and_defensive_immutability(self):
        image_bytes = bytearray(b"png")
        parts = [
            TextPart("look"),
            ImagePart(image_bytes, "image/png", MediaSource.SCREEN),
            VideoPart(b"video", "video/mp4", MediaSource.FILE),
        ]
        turn = ContentTurn(ContentRole.USER, parts)
        image_bytes[0] = 0
        parts.reverse()
        self.assertIsInstance(turn.parts[0], TextPart)
        self.assertEqual(MediaSource.SCREEN, turn.parts[1].source)
        self.assertEqual(b"png", turn.parts[1].data)
        with self.assertRaises(AttributeError):
            turn.parts += (TextPart("later"),)

    def test_invalid_media_mime_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "image/\\*"):
            ImagePart(b"x", "text/plain")
        with self.assertRaisesRegex(ValueError, "video/\\*"):
            VideoPart(b"x", "image/png")

    def test_valid_audio_frame_has_explicit_format(self):
        source = bytearray(b"\x00\x01")
        frame = AudioFrame(
            source, 16000, 1, AudioSampleFormat.PCM_S16_LE,
            AudioEncoding.PCM, AudioDirection.INPUT, "audio/pcm", 0.0,
        )
        source[0] = 9
        self.assertEqual(b"\x00\x01", frame.data)
        self.assertEqual(16000, frame.sample_rate_hz)
        self.assertEqual(AudioDirection.INPUT, frame.direction)

    def test_invalid_audio_invariants_are_rejected(self):
        valid = dict(
            data=b"pcm", sample_rate_hz=16000, channels=1,
            sample_format=AudioSampleFormat.PCM_S16_LE,
            encoding=AudioEncoding.PCM, direction=AudioDirection.INPUT,
        )
        for field, value in (("sample_rate_hz", 0), ("channels", -1)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                AudioFrame(**{**valid, field: value})
        with self.assertRaises(TypeError):
            AudioFrame(**{**valid, "direction": "input"})


class ToolAndEventTests(unittest.TestCase):
    def test_tools_preserve_identity_json_and_semantics(self):
        schema = {"type": "OBJECT", "properties": {"text": {"type": "STRING"}}}
        declaration = ToolDeclaration(
            "lookup", "Look something up", schema,
            ToolExecutionBehavior.NON_BLOCKING,
        )
        call = ToolCall("call-1", "lookup", {"text": "value"})
        result = ToolResult(
            "call-1", "lookup", {"result": [1, 2]},
            ToolResultDelivery.WHEN_IDLE,
        )
        schema["type"] = "changed"
        self.assertEqual("OBJECT", declaration.input_schema["type"])
        self.assertEqual("call-1", call.id)
        self.assertEqual((1, 2), result.output["result"])
        self.assertEqual(ToolResultDelivery.WHEN_IDLE, result.delivery)

    def test_invalid_tool_declaration_and_non_json_payload_fail(self):
        with self.assertRaises(ValueError):
            ToolDeclaration("bad name", "description", {})
        with self.assertRaises(TypeError):
            ToolCall("call", "valid", {"bad": object()})

    def test_common_and_realtime_events_validate_payloads(self):
        call = ToolCall("c1", "lookup", {})
        error = ProviderError(
            ProviderErrorCategory.NETWORK, ProviderId("sample"),
            "Connection unavailable", retryable=True,
        )
        events = (
            TextDelta("hello"), ToolCallsRequested((call,)),
            ResponseCompleted(CompletionReason.TOOL_CALLS),
            SessionClosed("done"), ErrorOccurred(error), TurnCompleted(),
            TranscriptReceived("heard", TranscriptSource.INPUT),
        )
        self.assertEqual(7, len(events))
        with self.assertRaises(ValueError):
            ToolCallsRequested(())
        with self.assertRaises(ValueError):
            TranscriptReceived("", TranscriptSource.OUTPUT)

    def test_audio_received_requires_output_direction(self):
        with self.assertRaisesRegex(ValueError, "OUTPUT"):
            AudioReceived(AudioFrame(
                b"pcm", 16000, 1, AudioSampleFormat.PCM_S16_LE,
                AudioEncoding.PCM, AudioDirection.INPUT,
            ))

    def test_resumption_state_is_opaque_bound_and_process_scoped(self):
        token = bytearray(b"opaque")
        state = ResumeState(
            ProviderId("sample"), ModelId("model-v1"), bytes(token), True
        )
        token[0] = 0
        event = ResumptionStateUpdated(state)
        self.assertEqual(b"opaque", event.state.opaque_token)
        self.assertEqual("process", event.state.scope.value)


class ErrorTests(unittest.TestCase):
    def test_all_required_error_categories_exist(self):
        self.assertEqual(
            {
                "authentication", "invalid_configuration", "unsupported_capability",
                "credential_missing", "invalid_model", "model_unavailable", "invalid_request", "rate_limit", "network",
                "timeout", "provider_failure", "session_closed",
                "resumption_failure", "unknown",
            },
            {category.value for category in ProviderErrorCategory},
        )

    def test_error_exposes_safe_metadata_and_hides_diagnostics_from_repr(self):
        secret = "never-show-this-secret"
        error = ProviderError(
            ProviderErrorCategory.RATE_LIMIT,
            ProviderId("sample"),
            "Please retry later",
            model_id=ModelId("model-v1"),
            retryable=True,
            provider_code="429",
            retry_after_seconds=2.5,
            operation=ProviderOperation.RECEIVE,
            cause=RuntimeError(secret),
            details={"diagnostic": secret},
        )
        self.assertTrue(error.retryable)
        self.assertEqual("Please retry later", str(error))
        self.assertNotIn(secret, repr(error))
        self.assertNotIn(secret, str(error))

    def test_model_unavailable_is_distinct_and_safe(self):
        error = ProviderError(
            ProviderErrorCategory.MODEL_UNAVAILABLE,
            ProviderId("sample"),
            "Selected model is temporarily unavailable",
            model_id=ModelId("model-v1"),
            retryable=True,
            details={"provider_detail": "temporary"},
        )
        self.assertEqual(ProviderErrorCategory.MODEL_UNAVAILABLE, error.category)
        self.assertNotEqual(ProviderErrorCategory.INVALID_MODEL, error.category)
        self.assertTrue(error.retryable)
        self.assertNotIn("provider_detail", repr(error))

    def test_fictional_adapter_normalizes_provider_failures_without_secret_leakage(self):
        adapter = FictionalProviderAdapter(ProviderId("test.direct"))
        secret = "SUPER_SECRET_TEST_KEY"
        cases = (
            (FictionalAuthenticationFailure(secret), ProviderErrorCategory.AUTHENTICATION),
            (FictionalModelUnavailableFailure(secret), ProviderErrorCategory.MODEL_UNAVAILABLE),
            (FictionalRateLimitFailure(secret), ProviderErrorCategory.RATE_LIMIT),
            (FictionalNetworkFailure(secret), ProviderErrorCategory.NETWORK),
            (FictionalInvalidConfigurationFailure(secret), ProviderErrorCategory.INVALID_CONFIGURATION),
            (RuntimeError(secret), ProviderErrorCategory.UNKNOWN),
        )
        for provider_error, category in cases:
            with self.subTest(category=category):
                normalized = adapter.normalize_error(
                    provider_error,
                    model_id=ModelId("test.model.text"),
                    operation=ProviderOperation.CONNECT,
                )
                self.assertIsInstance(normalized, ProviderError)
                self.assertEqual(category, normalized.category)
                self.assertIs(provider_error, normalized.cause)
                self.assertNotIn(secret, normalized.safe_message)
                self.assertNotIn(secret, repr(normalized))

    def test_unclassified_error_helper_is_safe_and_preserves_existing_provider_error(self):
        secret = "SUPER_SECRET_TEST_KEY"
        normalized = normalize_unclassified_provider_error(
            RuntimeError(secret), ProviderId("test.direct"), operation=ProviderOperation.SEND
        )
        self.assertEqual(ProviderErrorCategory.UNKNOWN, normalized.category)
        self.assertEqual(ProviderOperation.SEND, normalized.operation)
        self.assertNotIn(secret, str(normalized))
        existing = ProviderError(
            ProviderErrorCategory.NETWORK, ProviderId("test.direct"), "Network failed."
        )
        self.assertIs(existing, normalize_unclassified_provider_error(existing, ProviderId("test.direct")))


class SessionProtocolTests(unittest.TestCase):
    class RequestSession:
        session_info = SessionInfo(
            ProviderId("sample"), ModelId("model-v1"), SessionKind.REQUEST_RESPONSE
        )
        closed = False

        async def close(self):
            self.closed = True

        async def generate(self, request):
            return None

    def test_structural_protocols_and_specialization(self):
        session = self.RequestSession()
        self.assertIsInstance(session, AISession)
        self.assertIsInstance(session, RequestResponseSession)
        self.assertNotIsInstance(session, RealtimeSession)
        self.assertNotIsInstance(session, StreamingGenerationSession)
        self.assertFalse(hasattr(session, "send_audio"))
        asyncio.run(session.close())
        self.assertTrue(session.closed)

    def test_session_create_request_preserves_neutral_runtime_inputs(self):
        capabilities = resolve_capabilities(
            caps(TEXT_INPUT=CapabilitySupport.SUPPORTED),
            caps(TEXT_INPUT=CapabilitySupport.SUPPORTED),
            CapabilityRequirements(required={ModelCapability.TEXT_INPUT}),
        )
        tools = (
            ToolDeclaration("first", "First", {}),
            ToolDeclaration("second", "Second", {}),
        )
        resume = ResumeState(ProviderId("sample"), ModelId("model-v1"), b"opaque", True)
        request = SessionCreateRequest(
            ProviderId("sample"), ModelId("model-v1"), SessionKind.REQUEST_RESPONSE,
            capabilities,
            credential_refs={"api_key": CredentialReference("provider.sample.default")},
            system_instruction="System instruction",
            tools=tools,
            input_audio=AudioStreamConfiguration(
                16000, 1, AudioSampleFormat.PCM_S16_LE, AudioEncoding.PCM, "audio/pcm"
            ),
            output_audio=AudioStreamConfiguration(
                24000, 1, AudioSampleFormat.PCM_S16_LE, AudioEncoding.PCM, "audio/pcm"
            ),
            transcription=TranscriptionConfiguration(True, True),
            content_requirements=CapabilityRequirements(required={ModelCapability.IMAGE_INPUT}),
            resume_state=resume,
            preferences={"turn_mode": "manual"},
        )
        self.assertEqual(("first", "second"), tuple(tool.name for tool in request.tools))
        self.assertEqual("System instruction", request.system_instruction)
        self.assertEqual({ModelCapability.IMAGE_INPUT}, request.content_requirements.required)
        self.assertEqual(b"opaque", request.resume_state.opaque_token)
        self.assertTrue(request.transcription.input_enabled)
        self.assertEqual("manual", request.preferences["turn_mode"])


class RegistryTests(unittest.TestCase):
    provider_id = ProviderId("sample")
    model_id = ModelId("model-v1")

    def registration(self, *, model_provider=None, model_kinds=None, adapter=None):
        provider_caps = caps(
            TEXT_INPUT=CapabilitySupport.SUPPORTED,
            TOOL_CALLING=CapabilitySupport.SUPPORTED,
            THINKING_CONTROL=CapabilitySupport.CONFIGURABLE,
        )
        descriptor = ProviderDescriptor(
            self.provider_id, "Sample", "1.0",
            frozenset({SessionKind.REQUEST_RESPONSE, SessionKind.STREAMING_GENERATION}),
            (CredentialRequirement("api_key", "API key"),),
            EndpointPolicy.MANAGED,
            provider_caps,
        )
        model = ModelDescriptor(
            model_provider or self.provider_id,
            self.model_id,
            "Model V1",
            frozenset(model_kinds or {SessionKind.REQUEST_RESPONSE}),
            caps(
                TEXT_INPUT=CapabilitySupport.SUPPORTED,
                TOOL_CALLING=CapabilitySupport.UNSUPPORTED,
                THINKING_CONTROL=CapabilitySupport.SUPPORTED,
            ),
        )
        return ProviderRegistration(descriptor, (model,), adapter or FictionalProviderAdapter(self.provider_id))

    def test_provider_classification_and_api_family_are_explicit_metadata(self):
        direct = ProviderDescriptor(
            self.provider_id, "Sample", "1.0", frozenset({SessionKind.REQUEST_RESPONSE}),
            (), EndpointPolicy.MANAGED, caps(),
            IntegrationKind.DIRECT_PROVIDER, frozenset({ApiFamily.OPENAI_CHAT_COMPATIBLE}),
        )
        gateway = ProviderDescriptor(
            ProviderId("gateway"), "Gateway", "1.0", frozenset({SessionKind.REQUEST_RESPONSE}),
            (), EndpointPolicy.CONFIGURABLE_HTTPS, caps(),
            IntegrationKind.GATEWAY, frozenset({ApiFamily.OPENAI_CHAT_COMPATIBLE}),
        )
        model = ModelDescriptor(
            self.provider_id, self.model_id, "Model", frozenset({SessionKind.REQUEST_RESPONSE}),
            caps(), api_families=frozenset({ApiFamily.OPENAI_CHAT_COMPATIBLE}),
        )
        self.assertEqual(IntegrationKind.DIRECT_PROVIDER, direct.integration_kind)
        self.assertEqual(IntegrationKind.GATEWAY, gateway.integration_kind)
        self.assertFalse(model.capabilities.values)
        self.assertIn(ApiFamily.OPENAI_CHAT_COMPATIBLE, model.api_families)
        with self.assertRaises(ValueError):
            ProviderDescriptor(
                self.provider_id, "Bad", "1.0", frozenset({SessionKind.REQUEST_RESPONSE}),
                (), EndpointPolicy.MANAGED, caps(), api_families=frozenset(),
            )
        with self.assertRaises(TypeError):
            ProviderDescriptor(
                self.provider_id, "Bad", "1.0", frozenset({SessionKind.REQUEST_RESPONSE}),
                (), EndpointPolicy.MANAGED, caps(), integration_kind="gateway",
            )

    def selection(self, **overrides):
        values = dict(
            provider_id=self.provider_id,
            model_id=self.model_id,
            session_kind=SessionKind.REQUEST_RESPONSE,
            requirements=CapabilityRequirements(required={ModelCapability.TEXT_INPUT}),
            credential_refs={"api_key": CredentialReference("provider.sample.default")},
        )
        values.update(overrides)
        return ProviderSelection(**values)

    def test_registration_and_resolution_return_adapter_boundary(self):
        adapter = FictionalProviderAdapter(self.provider_id)
        registry = ProviderRegistry()
        registry.register(self.registration(adapter=adapter))
        resolved = ProviderResolver(registry).resolve(self.selection())
        self.assertIs(adapter, resolved.adapter)
        self.assertIs(adapter, registry.adapter(self.provider_id))
        self.assertIsNone(registry.adapter(ProviderId("missing")))
        self.assertEqual(self.model_id, resolved.model.model_id)
        self.assertIsInstance(adapter, ProviderAdapter)

    def test_duplicate_provider_and_duplicate_model_are_rejected(self):
        registry = ProviderRegistry()
        registration = self.registration()
        registry.register(registration)
        with self.assertRaisesRegex(ValueError, "already registered"):
            registry.register(registration)
        with self.assertRaisesRegex(ValueError, "duplicate model ID"):
            ProviderRegistry().register(ProviderRegistration(
                registration.descriptor,
                (registration.models[0], registration.models[0]),
                registration.adapter,
            ))

    def test_model_ownership_and_session_kind_are_validated(self):
        with self.assertRaisesRegex(ValueError, "belongs to"):
            ProviderRegistry().register(
                self.registration(model_provider=ProviderId("another"))
            )
        registry = ProviderRegistry()
        registry.register(self.registration())
        with self.assertRaises(ProviderError) as raised:
            ProviderResolver(registry).resolve(self.selection(
                session_kind=SessionKind.STREAMING_GENERATION
            ))
        self.assertEqual(ProviderErrorCategory.UNSUPPORTED_CAPABILITY, raised.exception.category)

    def test_unknown_provider_and_model_are_typed_errors(self):
        resolver = ProviderResolver(ProviderRegistry())
        with self.assertRaises(ProviderError) as provider_error:
            resolver.resolve(self.selection())
        self.assertEqual(ProviderErrorCategory.INVALID_CONFIGURATION, provider_error.exception.category)

        registry = ProviderRegistry()
        registry.register(self.registration())
        with self.assertRaises(ProviderError) as model_error:
            ProviderResolver(registry).resolve(self.selection(model_id=ModelId("missing")))
        self.assertEqual(ProviderErrorCategory.INVALID_MODEL, model_error.exception.category)

    def test_required_and_preferred_capabilities_are_resolved(self):
        registry = ProviderRegistry()
        registry.register(self.registration())
        resolver = ProviderResolver(registry)
        with self.assertRaises(ProviderError) as required_error:
            resolver.resolve(self.selection(requirements=CapabilityRequirements(
                required={ModelCapability.TOOL_CALLING}
            )))
        self.assertEqual(ProviderErrorCategory.UNSUPPORTED_CAPABILITY, required_error.exception.category)

        resolved = resolver.resolve(self.selection(requirements=CapabilityRequirements(
            required={ModelCapability.TEXT_INPUT},
            preferred={ModelCapability.TOOL_CALLING},
        )))
        self.assertEqual(ModelCapability.TOOL_CALLING, resolved.capabilities.notes[0].capability)

    def test_configurable_capability_requires_explicit_resolution(self):
        registry = ProviderRegistry()
        registry.register(self.registration())
        resolver = ProviderResolver(registry)
        requirements = CapabilityRequirements(required={ModelCapability.THINKING_CONTROL})
        with self.assertRaises(ProviderError) as error:
            resolver.resolve(self.selection(requirements=requirements))
        self.assertEqual(ProviderErrorCategory.INVALID_CONFIGURATION, error.exception.category)
        resolved = resolver.resolve(self.selection(
            requirements=requirements,
            configurable_capabilities={ModelCapability.THINKING_CONTROL: True},
        ))
        self.assertEqual(
            CapabilitySupport.SUPPORTED,
            resolved.capabilities.effective.get(ModelCapability.THINKING_CONTROL).support,
        )


class CatalogTests(unittest.TestCase):
    version = CatalogVersion("test-1")
    provenance = CatalogProvenance.BUNDLED_CURATED
    direct_id = ProviderId("test.direct")
    gateway_id = ProviderId("test.gateway")

    def model(self, provider_id, model_id, *, aliases=(), deprecated=False, capabilities=None, upstream=None):
        return ModelDescriptor(
            provider_id, ModelId(model_id), model_id,
            frozenset({SessionKind.REQUEST_RESPONSE}),
            capabilities or caps(TEXT_INPUT=CapabilitySupport.SUPPORTED),
            aliases=aliases,
            deprecated=deprecated,
            catalog_provenance=self.provenance,
            catalog_version=self.version,
            upstream_attribution=upstream,
        )

    def catalog(self):
        direct = ProviderDescriptor(
            self.direct_id, "Test Direct", "1.0",
            frozenset({SessionKind.REQUEST_RESPONSE}),
            (CredentialRequirement("provider_api_key", "Fictional test key"),), EndpointPolicy.MANAGED,
            caps(
                TEXT_INPUT=CapabilitySupport.SUPPORTED,
                TEXT_OUTPUT=CapabilitySupport.SUPPORTED,
                TOOL_CALLING=CapabilitySupport.SUPPORTED,
                IMAGE_INPUT=CapabilitySupport.SUPPORTED,
            ),
        )
        gateway = ProviderDescriptor(
            self.gateway_id, "Test Gateway", "1.0",
            frozenset({SessionKind.REQUEST_RESPONSE}), (), EndpointPolicy.CONFIGURABLE_HTTPS,
            caps(TEXT_INPUT=CapabilitySupport.SUPPORTED, TEXT_OUTPUT=CapabilitySupport.SUPPORTED),
            IntegrationKind.GATEWAY,
        )
        return ProviderCatalog(
            self.version, self.provenance,
            (
                CatalogProvider(direct, (
                    self.model(self.direct_id, "test.model.text", aliases=("text",), capabilities=caps(
                        TEXT_INPUT=CapabilitySupport.SUPPORTED,
                        TEXT_OUTPUT=CapabilitySupport.SUPPORTED,
                        TOOL_CALLING=CapabilitySupport.SUPPORTED,
                    )),
                    self.model(self.direct_id, "test.model.vision", aliases=("vision",), capabilities=caps(
                        TEXT_INPUT=CapabilitySupport.SUPPORTED,
                        TEXT_OUTPUT=CapabilitySupport.SUPPORTED,
                        TOOL_CALLING=CapabilitySupport.SUPPORTED,
                        IMAGE_INPUT=CapabilitySupport.SUPPORTED,
                    )),
                    self.model(self.direct_id, "test.model.old", aliases=("old",), deprecated=True, capabilities=caps(
                        TEXT_INPUT=CapabilitySupport.SUPPORTED,
                        TEXT_OUTPUT=CapabilitySupport.SUPPORTED,
                        TOOL_CALLING=CapabilitySupport.SUPPORTED,
                    )),
                )),
                CatalogProvider(gateway, (
                    self.model(self.gateway_id, "test.model.gateway", aliases=("gateway",), capabilities=caps(
                        TEXT_INPUT=CapabilitySupport.SUPPORTED,
                        TEXT_OUTPUT=CapabilitySupport.SUPPORTED,
                    ), upstream="Fictional Upstream"),
                )),
            ),
        )

    def test_catalog_version_provenance_and_gateway_identity(self):
        catalog = self.catalog()
        self.assertEqual(self.version, catalog.version)
        self.assertEqual(self.provenance, catalog.provenance)
        self.assertEqual((self.direct_id, self.gateway_id), tuple(item.provider_id for item in catalog.providers()))
        gateway_model = catalog.get_model(self.gateway_id, ModelId("test.model.gateway"))
        self.assertEqual(self.gateway_id, gateway_model.provider_id)
        self.assertEqual("Fictional Upstream", gateway_model.upstream_attribution)
        self.assertIsNone(catalog.get_model(self.direct_id, ModelId("test.model.gateway")))

    def test_catalog_aliases_deprecation_and_immutability(self):
        catalog = self.catalog()
        self.assertEqual("test.model.vision", catalog.find_by_alias(self.direct_id, "vision").model_id)
        self.assertIsNone(catalog.find_by_alias(self.direct_id, "old"))
        self.assertEqual(
            "test.model.old",
            catalog.find_by_alias(self.direct_id, "old", include_deprecated=True).model_id,
        )
        self.assertEqual(
            ("test.model.text", "test.model.vision"),
            tuple(item.model_id for item in catalog.list_models(self.direct_id)),
        )
        with self.assertRaises(AttributeError):
            catalog.providers().append(None)

    def test_catalog_filters_in_supplied_order_without_ranking(self):
        catalog = self.catalog()
        tools = catalog.query_models(required_capabilities={
            ModelCapability.TEXT_INPUT, ModelCapability.TEXT_OUTPUT, ModelCapability.TOOL_CALLING,
        })
        self.assertEqual(
            ("test.model.text", "test.model.vision"),
            tuple(item.model_id for item in tools),
        )
        vision = catalog.query_models(required_capabilities={ModelCapability.IMAGE_INPUT})
        self.assertEqual(("test.model.vision",), tuple(item.model_id for item in vision))
        request_response = catalog.query_models(session_kind=SessionKind.REQUEST_RESPONSE)
        self.assertEqual(
            ("test.model.text", "test.model.vision", "test.model.gateway"),
            tuple(item.model_id for item in request_response),
        )

    def test_catalog_reuses_registry_validation_and_rejects_bad_provenance(self):
        catalog = self.catalog()
        direct = catalog.get_provider(self.direct_id)
        with self.assertRaisesRegex(ValueError, "belongs to"):
            CatalogProvider(direct, (self.model(self.gateway_id, "test.model.wrong"),))
        mismatched = self.model(self.direct_id, "test.model.mismatch")
        with self.assertRaisesRegex(ValueError, "catalog version and provenance"):
            ProviderCatalog(
                CatalogVersion("test-2"), self.provenance,
                (CatalogProvider(direct, (mismatched,)),),
            )
        with self.assertRaisesRegex(ValueError, "duplicate catalog provider ID"):
            ProviderCatalog(
                self.version, self.provenance,
                (CatalogProvider(direct, (self.model(self.direct_id, "test.model.other"),)),
                 CatalogProvider(direct, (self.model(self.direct_id, "test.model.third"),))),
            )


class ExplicitResolutionTests(unittest.TestCase):
    class FakeCredentials:
        def __init__(self, references=(), *, failure=False, invalid=False):
            self._references = set(references)
            self._failure = failure
            self._invalid = invalid
            self.secret = "SUPER_SECRET_TEST_KEY"

        def has_credential(self, reference):
            if self._failure:
                raise RuntimeError(self.secret)
            return reference in self._references

        def credential_readiness(self, reference):
            if self._invalid:
                return CredentialReadiness.INVALID
            return CredentialReadiness.READY if self.has_credential(reference) else CredentialReadiness.MISSING

        def with_credential(self, reference, consumer):
            return consumer(self.secret)

    def catalog_and_registry(self):
        catalog = CatalogTests().catalog()
        registry = ProviderRegistry()
        for provider in catalog.providers():
            registry.register(ProviderRegistration(
                provider,
                catalog.list_models(provider.provider_id, include_deprecated=True),
                FictionalProviderAdapter(provider.provider_id),
            ))
        return catalog, registry

    def selection(self, **overrides):
        values = dict(
            provider_id=ProviderId("test.direct"),
            model_id=ModelId("test.model.text"),
            session_kind=SessionKind.REQUEST_RESPONSE,
            requirements=CapabilityRequirements(required={ModelCapability.TEXT_INPUT}),
            credential_refs={"provider_api_key": CredentialReference("provider.test.default")},
        )
        values.update(overrides)
        return ProviderSelection(**values)

    def test_successful_explicit_resolution_is_secret_free_and_immutable(self):
        catalog, registry = self.catalog_and_registry()
        reference = CredentialReference("provider.test.default")
        result = ExplicitSelectionResolver(
            catalog, registry, self.FakeCredentials({reference})
        ).resolve(self.selection())
        self.assertEqual(ProviderId("test.direct"), result.selection.provider_id)
        self.assertEqual(ModelId("test.model.text"), result.model.model_id)
        self.assertEqual(CredentialReadiness.READY, result.credential_readiness.values["provider_api_key"].readiness)
        self.assertNotIn("SUPER_SECRET_TEST_KEY", repr(result))
        self.assertNotIn("SUPER_SECRET_TEST_KEY", repr(result.provider))
        self.assertNotIn("SUPER_SECRET_TEST_KEY", repr(result.model))
        self.assertNotIn("SUPER_SECRET_TEST_KEY", repr(result.selection))
        with self.assertRaises(TypeError):
            result.credential_readiness.values["other"] = None

    def test_unknown_provider_model_and_wrong_ownership_are_typed_failures(self):
        catalog, registry = self.catalog_and_registry()
        resolver = ExplicitSelectionResolver(catalog, registry, self.FakeCredentials())
        cases = (
            (self.selection(provider_id=ProviderId("missing")), ProviderErrorCategory.INVALID_CONFIGURATION),
            (self.selection(model_id=ModelId("missing")), ProviderErrorCategory.INVALID_MODEL),
            (self.selection(provider_id=ProviderId("test.gateway")), ProviderErrorCategory.INVALID_MODEL),
        )
        for selection, category in cases:
            with self.subTest(selection=selection), self.assertRaises(ProviderError) as raised:
                resolver.resolve(selection)
            self.assertEqual(category, raised.exception.category)

    def test_catalog_absence_and_required_capability_are_distinct_failures(self):
        catalog, registry = self.catalog_and_registry()
        direct = catalog.get_provider(ProviderId("test.direct"))
        catalog_without_selected_model = ProviderCatalog(
            catalog.version, catalog.provenance,
            (CatalogProvider(direct, (catalog.get_model(ProviderId("test.direct"), ModelId("test.model.vision")),)),
             CatalogProvider(
                 catalog.get_provider(ProviderId("test.gateway")),
                 catalog.list_models(ProviderId("test.gateway"), include_deprecated=True),
             )),
        )
        reference = CredentialReference("provider.test.default")
        unavailable = ExplicitSelectionResolver(
            catalog_without_selected_model, registry, self.FakeCredentials({reference})
        )
        with self.assertRaises(ProviderError) as model_error:
            unavailable.resolve(self.selection())
        self.assertEqual(ProviderErrorCategory.MODEL_UNAVAILABLE, model_error.exception.category)

        resolver = ExplicitSelectionResolver(catalog, registry, self.FakeCredentials({reference}))
        with self.assertRaises(ProviderError) as capability_error:
            resolver.resolve(self.selection(requirements=CapabilityRequirements(
                required={ModelCapability.IMAGE_INPUT}
            )))
        self.assertEqual(ProviderErrorCategory.UNSUPPORTED_CAPABILITY, capability_error.exception.category)

    def test_preferred_capability_and_credential_readiness_failures(self):
        catalog, registry = self.catalog_and_registry()
        reference = CredentialReference("provider.test.default")
        ready = ExplicitSelectionResolver(catalog, registry, self.FakeCredentials({reference}))
        result = ready.resolve(self.selection(requirements=CapabilityRequirements(
            required={ModelCapability.TEXT_INPUT}, preferred={ModelCapability.IMAGE_INPUT}
        )))
        self.assertEqual(ModelCapability.IMAGE_INPUT, result.capabilities.notes[0].capability)

        missing = ExplicitSelectionResolver(catalog, registry, self.FakeCredentials())
        with self.assertRaises(ProviderError) as missing_error:
            missing.resolve(self.selection())
        self.assertEqual(ProviderErrorCategory.CREDENTIAL_MISSING, missing_error.exception.category)

        unavailable = ExplicitSelectionResolver(catalog, registry, self.FakeCredentials(failure=True))
        with self.assertRaises(ProviderError) as unavailable_error:
            unavailable.resolve(self.selection())
        self.assertEqual(ProviderErrorCategory.INVALID_CONFIGURATION, unavailable_error.exception.category)

        invalid = ExplicitSelectionResolver(catalog, registry, self.FakeCredentials(invalid=True))
        with self.assertRaises(ProviderError) as invalid_error:
            invalid.resolve(self.selection())
        self.assertEqual(ProviderErrorCategory.INVALID_CONFIGURATION, invalid_error.exception.category)

    def test_gateway_endpoint_and_options_are_preserved_without_trust_inference(self):
        catalog, registry = self.catalog_and_registry()
        selection = ProviderSelection(
            ProviderId("test.gateway"), ModelId("test.model.gateway"),
            SessionKind.REQUEST_RESPONSE,
            endpoint="https://gateway.example.test/api/",
            provider_options={"compatibility": {"mode": "strict"}},
        )
        result = ExplicitSelectionResolver(catalog, registry, self.FakeCredentials()).resolve(selection)
        self.assertEqual("https://gateway.example.test/api", result.endpoint)
        self.assertEqual("strict", result.provider_options["compatibility"]["mode"])
        with self.assertRaises(TypeError):
            result.provider_options["other"] = "value"
        self.assertEqual(ProviderId("test.gateway"), result.model.provider_id)


class ProviderAdapterCreationTests(unittest.TestCase):
    def _resolved(self):
        fixture = ExplicitResolutionTests()
        catalog, registry = fixture.catalog_and_registry()
        credentials = fixture.FakeCredentials({CredentialReference("provider.test.default")})
        result = ExplicitSelectionResolver(catalog, registry, credentials).resolve(fixture.selection())
        return result, credentials

    def test_fake_adapter_creates_and_closes_a_provider_session(self):
        result, credentials = self._resolved()
        request = result.resolved.create_session_request(
            system_instruction="Test system instruction",
            tools=(ToolDeclaration("lookup", "Lookup", {}),),
            input_audio=AudioStreamConfiguration(
                16000, 1, AudioSampleFormat.PCM_S16_LE, AudioEncoding.PCM, "audio/pcm"
            ),
            output_audio=AudioStreamConfiguration(
                24000, 1, AudioSampleFormat.PCM_S16_LE, AudioEncoding.PCM, "audio/pcm"
            ),
            transcription=TranscriptionConfiguration(True, True),
            content_requirements=CapabilityRequirements(required={ModelCapability.TEXT_INPUT}),
            preferences={"turn_mode": "manual"},
        )
        session = result.create_session(request, credentials)
        self.assertIsInstance(session, ProviderSession)
        self.assertEqual(request.provider_id, session.session_info.provider_id)
        self.assertEqual(request.model_id, session.session_info.model_id)
        self.assertFalse(session.closed)
        asyncio.run(session.close())
        self.assertTrue(session.closed)

    def test_adapter_selection_and_complete_request_propagation_are_deterministic(self):
        result, credentials = self._resolved()
        request = result.resolved.create_session_request(
            system_instruction="System",
            tools=(ToolDeclaration("lookup", "Lookup", {}),),
            transcription=TranscriptionConfiguration(True, False),
            preferences={"mode": "manual"},
        )
        result.create_session(request, credentials)
        adapter = result.adapter
        self.assertEqual(ProviderId("test.direct"), adapter.provider_id)
        self.assertIs(request, adapter.requests[0])
        self.assertEqual("System", adapter.requests[0].system_instruction)
        self.assertEqual(("lookup",), tuple(tool.name for tool in adapter.requests[0].tools))
        self.assertTrue(adapter.requests[0].transcription.input_enabled)
        self.assertEqual("manual", adapter.requests[0].preferences["mode"])
        self.assertEqual(("provider_api_key",), adapter.credential_reference_names[0])
        self.assertEqual((True,), adapter.credential_available[0])

    def test_mismatched_session_request_is_a_typed_invalid_request(self):
        result, credentials = self._resolved()
        request = result.resolved.create_session_request()
        mismatch = SessionCreateRequest(
            ProviderId("test.gateway"), request.model_id, request.session_kind,
            request.capabilities,
        )
        with self.assertRaises(ProviderError) as raised:
            result.create_session(mismatch, credentials)
        self.assertEqual(ProviderErrorCategory.INVALID_REQUEST, raised.exception.category)

    def test_credential_values_are_not_retained_by_request_adapter_or_session(self):
        result, credentials = self._resolved()
        request = result.resolved.create_session_request()
        session = result.create_session(request, credentials)
        secret = "SUPER_SECRET_TEST_KEY"
        for value in (request, result.adapter, session, repr(request), repr(result.adapter), repr(session)):
            self.assertNotIn(secret, repr(value))
        self.assertNotIn("secret", vars(result.adapter))
        with self.assertRaises(TypeError):
            request.credential_refs["other"] = CredentialReference("provider.other.default")


class FictionalProviderAdapterConformanceTests(
    provider_adapter_conformance.ProviderAdapterConformanceTestCase
):
    __unittest_skip__ = False

    def build_conformance_fixture(self):
        fixture = ExplicitResolutionTests()
        catalog, registry = fixture.catalog_and_registry()
        credentials = fixture.FakeCredentials({CredentialReference("provider.test.default")})
        resolver = ExplicitSelectionResolver(catalog, registry, credentials)
        selection = fixture.selection()
        result = resolver.resolve(selection)
        request = result.resolved.create_session_request(
            system_instruction="Conformance system instruction",
            tools=(ToolDeclaration("lookup", "Lookup", {}),),
            input_audio=AudioStreamConfiguration(
                16000, 1, AudioSampleFormat.PCM_S16_LE, AudioEncoding.PCM, "audio/pcm"
            ),
            output_audio=AudioStreamConfiguration(
                24000, 1, AudioSampleFormat.PCM_S16_LE, AudioEncoding.PCM, "audio/pcm"
            ),
            transcription=TranscriptionConfiguration(True, True),
            content_requirements=CapabilityRequirements(required={ModelCapability.IMAGE_INPUT}),
            resume_state=ResumeState(
                ProviderId("test.direct"), ModelId("test.model.text"), b"conformance", True
            ),
            preferences={"turn_mode": "manual"},
        )
        return provider_adapter_conformance.AdapterConformanceFixture(
            result=result,
            credentials=credentials,
            request=request,
            resolve=resolver.resolve,
            unsupported_selection=fixture.selection(
                requirements=CapabilityRequirements(required={ModelCapability.IMAGE_INPUT})
            ),
            missing_credential_selection=fixture.selection(
                credential_refs={"provider_api_key": CredentialReference("provider.test.missing")}
            ),
        )


class ConfigurationTests(unittest.TestCase):
    def profile(self):
        return AIProfile(
            ProfileId("desktop_live"), ProviderId("sample"), ModelId("model-v1"),
            SessionKind.REQUEST_RESPONSE,
            credential_refs={"api_key": CredentialReference("provider.sample.default")},
            requirements=CapabilityRequirements(required={ModelCapability.TEXT_INPUT}),
            provider_options={ProviderId("sample"): {"mode": "safe"}},
        )

    def test_profile_and_configuration_keep_provider_model_session_separate(self):
        profile = self.profile()
        config = AIConfiguration(1, profile.profile_id, {profile.profile_id: profile})
        self.assertEqual(ProviderId("sample"), config.active.provider_id)
        self.assertEqual(ModelId("model-v1"), config.active.model_id)
        self.assertEqual(SessionKind.REQUEST_RESPONSE, config.active.session_kind)

    def test_provider_options_are_opaque_immutable_and_secret_free(self):
        options = {ProviderId("sample"): {"mode": ["safe"]}}
        profile = AIProfile(
            ProfileId("profile"), ProviderId("sample"), ModelId("model"),
            SessionKind.REQUEST_RESPONSE, provider_options=options,
        )
        options[ProviderId("sample")]["mode"].append("changed")
        self.assertEqual(("safe",), profile.provider_options[ProviderId("sample")]["mode"])
        self.assertNotIn("secret", repr(profile).lower())
        with self.assertRaises(TypeError):
            profile.provider_options[ProviderId("sample")]["mode"] = "other"

    def test_invalid_active_profile_is_rejected(self):
        profile = self.profile()
        with self.assertRaisesRegex(ValueError, "active_profile"):
            AIConfiguration(1, ProfileId("missing"), {profile.profile_id: profile})


if __name__ == "__main__":
    unittest.main()
