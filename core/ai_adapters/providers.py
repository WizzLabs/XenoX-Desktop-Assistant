"""Curated concrete provider registrations for XenoX Phase 5C."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from core.ai import (
    ApiFamily,
    CapabilitySet,
    CapabilitySupport,
    CapabilityValue,
    CatalogProvenance,
    CatalogProvider,
    CatalogVersion,
    CredentialReference,
    CredentialRequirement,
    EndpointPolicy,
    IntegrationKind,
    ModelCapability,
    ModelDescriptor,
    ModelId,
    ProviderCatalog,
    ProviderDescriptor,
    ProviderId,
    ProviderRegistration,
    ProviderRegistry,
    SessionKind,
    TextPart,
    ToolCall,
    GenerationResult,
    CompletionReason,
)

from .http_transport import JsonTransport
from .discovery import DiscoveredModel, DiscoveryConfiguration, ProviderModelDiscovery
from .shared import (
    HttpAdapterConfiguration,
    HttpRequestResponseAdapter,
    _plain,
    openai_messages,
    openai_tools,
    parse_chat_completion,
    parse_responses_api,
)


CATALOG_VERSION = CatalogVersion("2026-09-26")
CATALOG_PROVENANCE = CatalogProvenance.BUNDLED_CURATED

GEMINI = ProviderId("gemini")
GROQ = ProviderId("groq")
NVIDIA = ProviderId("nvidia")
OPENROUTER = ProviderId("openrouter")
OPENCODE_ZEN = ProviderId("opencode-zen")

DEFAULT_CREDENTIAL_REFERENCES = {
    GEMINI: CredentialReference("provider.gemini.default"),
    GROQ: CredentialReference("provider.groq.default"),
    NVIDIA: CredentialReference("provider.nvidia.default"),
    OPENROUTER: CredentialReference("provider.openrouter.default"),
    OPENCODE_ZEN: CredentialReference("provider.opencode-zen.default"),
}


def _caps(*values: ModelCapability) -> CapabilitySet:
    return CapabilitySet({
        capability: CapabilityValue(CapabilitySupport.SUPPORTED)
        for capability in values
    })


TEXT = (ModelCapability.TEXT_INPUT, ModelCapability.TEXT_OUTPUT)
TEXT_TOOLS = (*TEXT, ModelCapability.TOOL_CALLING, ModelCapability.STRUCTURED_OUTPUT)
GEMINI_CAPS = (*TEXT_TOOLS, ModelCapability.IMAGE_INPUT, ModelCapability.SCREEN_FRAME_INPUT)


def _descriptor(provider_id, name, kind, family, capabilities):
    return ProviderDescriptor(
        provider_id,
        name,
        "1.0",
        frozenset({SessionKind.REQUEST_RESPONSE}),
        (CredentialRequirement("api_key", f"{name} API key"),),
        EndpointPolicy.MANAGED,
        _caps(*capabilities),
        kind,
        frozenset({family}),
    )


def _model(provider_id, model_id, display_name, family, capabilities, *, upstream=None):
    return ModelDescriptor(
        provider_id,
        ModelId(model_id),
        display_name,
        frozenset({SessionKind.REQUEST_RESPONSE}),
        _caps(*capabilities),
        api_families=frozenset({family}),
        catalog_provenance=CATALOG_PROVENANCE,
        catalog_version=CATALOG_VERSION,
        upstream_attribution=upstream,
    )


PROVIDERS = (
    CatalogProvider(
        _descriptor(GEMINI, "Google Gemini", IntegrationKind.DIRECT_PROVIDER, ApiFamily.GEMINI_NATIVE, GEMINI_CAPS),
        (_model(GEMINI, "gemini-3.8-flash", "Gemini 3.8 Flash", ApiFamily.GEMINI_NATIVE, GEMINI_CAPS),),
    ),
    CatalogProvider(
        _descriptor(GROQ, "Groq", IntegrationKind.DIRECT_PROVIDER, ApiFamily.OPENAI_CHAT_COMPATIBLE, TEXT_TOOLS),
        (
            _model(GROQ, "openai/gpt-oss-20b", "GPT-OSS 20B on Groq", ApiFamily.OPENAI_CHAT_COMPATIBLE, TEXT_TOOLS, upstream="OpenAI"),
            _model(GROQ, "openai/gpt-oss-120b", "GPT-OSS 120B on Groq", ApiFamily.OPENAI_CHAT_COMPATIBLE, TEXT_TOOLS, upstream="OpenAI"),
        ),
    ),
    CatalogProvider(
        _descriptor(NVIDIA, "NVIDIA API Catalog", IntegrationKind.DIRECT_PROVIDER, ApiFamily.OPENAI_CHAT_COMPATIBLE, TEXT),
        (_model(NVIDIA, "openai/gpt-oss-20b", "GPT-OSS 20B on NVIDIA", ApiFamily.OPENAI_CHAT_COMPATIBLE, TEXT, upstream="OpenAI"),),
    ),
    CatalogProvider(
        _descriptor(OPENROUTER, "OpenRouter", IntegrationKind.GATEWAY, ApiFamily.OPENAI_CHAT_COMPATIBLE, TEXT_TOOLS),
        (_model(OPENROUTER, "openai/gpt-oss-20b", "OpenAI GPT-OSS 20B via OpenRouter", ApiFamily.OPENAI_CHAT_COMPATIBLE, TEXT_TOOLS, upstream="OpenAI"),),
    ),
    CatalogProvider(
        _descriptor(OPENCODE_ZEN, "OpenCode Zen", IntegrationKind.GATEWAY, ApiFamily.OPENAI_RESPONSES, TEXT),
        (_model(OPENCODE_ZEN, "gpt-6-luna", "GPT 6 Luna via OpenCode Zen", ApiFamily.OPENAI_RESPONSES, TEXT, upstream="OpenAI"),),
    ),
)


def provider_catalog() -> ProviderCatalog:
    return ProviderCatalog(CATALOG_VERSION, CATALOG_PROVENANCE, PROVIDERS)


def _chat_payload(session_request, request):
    payload: dict[str, Any] = {
        "model": str(session_request.model_id),
        "messages": openai_messages(request, session_request.system_instruction),
    }
    tools = request.tools or session_request.tools
    if tools:
        payload["tools"] = openai_tools(tools)
    payload.update(_plain(session_request.provider_options))
    return payload


def _responses_payload(session_request, request):
    input_turns = []
    for turn in request.turns:
        content = []
        for part in turn.parts:
            if not isinstance(part, TextPart):
                raise ValueError("OpenCode Zen response sessions currently accept text content only")
            content.append({"type": "input_text", "text": part.text})
        input_turns.append({"role": turn.role.value, "content": content})
    payload: dict[str, Any] = {
        "model": str(session_request.model_id),
        "input": input_turns,
    }
    if session_request.system_instruction:
        payload["instructions"] = session_request.system_instruction
    tools = request.tools or session_request.tools
    if tools:
        payload["tools"] = [
            {
                "type": "function",
                "name": tool.name,
                "description": tool.description,
                "parameters": _plain(tool.input_schema),
            }
            for tool in tools
        ]
    payload.update(_plain(session_request.provider_options))
    return payload


def _gemini_payload(session_request, request):
    contents = []
    for turn in request.turns:
        parts = []
        for part in turn.parts:
            if isinstance(part, TextPart):
                parts.append({"text": part.text})
            else:
                import base64
                parts.append({"inlineData": {"mimeType": part.mime_type, "data": base64.b64encode(part.data).decode("ascii")}})
        role = "model" if turn.role.value == "assistant" else "user"
        contents.append({"role": role, "parts": parts})
    payload: dict[str, Any] = {"contents": contents}
    if session_request.system_instruction:
        payload["systemInstruction"] = {"parts": [{"text": session_request.system_instruction}]}
    tools = request.tools or session_request.tools
    if tools:
        payload["tools"] = [{"functionDeclarations": [
            {"name": tool.name, "description": tool.description, "parameters": _plain(tool.input_schema)}
            for tool in tools
        ]}]
    return payload


def _parse_gemini(data: Mapping[str, Any]) -> GenerationResult:
    candidates = data.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise ValueError("Gemini response has no candidate")
    content = candidates[0].get("content", {})
    text: list[TextPart] = []
    calls: list[ToolCall] = []
    for index, part in enumerate(content.get("parts") or ()):
        if isinstance(part, Mapping) and isinstance(part.get("text"), str) and part["text"]:
            text.append(TextPart(part["text"]))
        function = part.get("functionCall") if isinstance(part, Mapping) else None
        if isinstance(function, Mapping):
            name = str(function["name"])
            calls.append(ToolCall(str(function.get("id") or f"{name}-{index}"), name, function.get("args") or {}))
    return GenerationResult(tuple(text), tuple(calls), CompletionReason.TOOL_CALLS if calls else CompletionReason.STOP)


def _adapter(provider_id: ProviderId, transport: JsonTransport | None = None):
    definitions = {
        GEMINI: (
            "https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent",
            _gemini_payload,
            _parse_gemini,
            lambda secret: {"x-goog-api-key": secret, "Content-Type": "application/json"},
        ),
        GROQ: ("https://api.groq.com/openai/v1/chat/completions", _chat_payload, parse_chat_completion, None),
        NVIDIA: ("https://integrate.api.nvidia.com/v1/chat/completions", _chat_payload, parse_chat_completion, None),
        OPENROUTER: ("https://openrouter.ai/api/v1/chat/completions", _chat_payload, parse_chat_completion, None),
        OPENCODE_ZEN: ("https://opencode.ai/zen/v1/responses", _responses_payload, parse_responses_api, None),
    }
    endpoint, build_payload, parse_response, headers = definitions[provider_id]
    return HttpRequestResponseAdapter(
        HttpAdapterConfiguration(provider_id, endpoint),
        build_payload,
        parse_response,
        transport=transport,
        build_headers=headers,
    )


def provider_registry(*, transports: Mapping[ProviderId, JsonTransport] | None = None) -> ProviderRegistry:
    catalog = provider_catalog()
    registry = ProviderRegistry()
    transports = transports or {}
    for provider in catalog.providers():
        registry.register(ProviderRegistration(
            provider,
            catalog.list_models(provider.provider_id, include_deprecated=True),
            _adapter(provider.provider_id, transports.get(provider.provider_id)),
        ))
    return registry


def _openai_model_list(provider_id: ProviderId, data: Mapping[str, Any]):
    models = []
    for item in data.get("data") or ():
        if not isinstance(item, Mapping) or not isinstance(item.get("id"), str):
            continue
        model_id = item["id"].strip()
        if model_id:
            models.append(DiscoveredModel(provider_id, ModelId(model_id), model_id))
    return tuple(models)


def _gemini_model_list(data: Mapping[str, Any]):
    models = []
    for item in data.get("models") or ():
        if not isinstance(item, Mapping) or not isinstance(item.get("name"), str):
            continue
        methods = item.get("supportedGenerationMethods") or ()
        if "generateContent" not in methods:
            continue
        model_id = item["name"].removeprefix("models/").strip()
        if model_id:
            display = item.get("displayName")
            models.append(DiscoveredModel(
                GEMINI, ModelId(model_id),
                display.strip() if isinstance(display, str) and display.strip() else model_id,
            ))
    return tuple(models)


def provider_discoveries(
    *, transports: Mapping[ProviderId, JsonTransport] | None = None
) -> Mapping[ProviderId, ProviderModelDiscovery]:
    """Build provider-owned discovery clients; construction performs no I/O."""
    transports = transports or {}
    bearer = lambda secret: {"Authorization": f"Bearer {secret}", "Accept": "application/json"}
    definitions = {
        GEMINI: DiscoveryConfiguration(
            GEMINI,
            "https://generativelanguage.googleapis.com/v1beta/models",
            _gemini_model_list,
            lambda secret: {"x-goog-api-key": secret, "Accept": "application/json"},
        ),
        GROQ: DiscoveryConfiguration(
            GROQ, "https://api.groq.com/openai/v1/models",
            lambda data: _openai_model_list(GROQ, data), bearer,
        ),
        NVIDIA: DiscoveryConfiguration(
            NVIDIA, "https://integrate.api.nvidia.com/v1/models",
            lambda data: _openai_model_list(NVIDIA, data), bearer,
        ),
        OPENROUTER: DiscoveryConfiguration(
            OPENROUTER, "https://openrouter.ai/api/v1/models",
            lambda data: _openai_model_list(OPENROUTER, data), bearer,
            credential_endpoint="https://openrouter.ai/api/v1/auth/key",
        ),
        OPENCODE_ZEN: DiscoveryConfiguration(
            OPENCODE_ZEN, "https://opencode.ai/zen/v1/models",
            lambda data: _openai_model_list(OPENCODE_ZEN, data), bearer,
        ),
    }
    return {
        provider_id: ProviderModelDiscovery(
            definition,
            transport=transports.get(provider_id),
            normalize_error=_adapter(provider_id, transports.get(provider_id)).normalize_error,
        )
        for provider_id, definition in definitions.items()
    }
