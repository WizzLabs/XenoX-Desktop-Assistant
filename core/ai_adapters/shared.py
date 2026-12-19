"""Provider-private request/response adapter building blocks."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Callable

from core.ai import (
    CompletionReason,
    ContentRole,
    CredentialResolver,
    GenerationRequest,
    GenerationResult,
    ImagePart,
    ModelId,
    ProviderError,
    ProviderErrorCategory,
    ProviderId,
    ProviderOperation,
    SessionCreateRequest,
    SessionInfo,
    SessionKind,
    TextPart,
    ToolCall,
    VideoPart,
    normalize_unclassified_provider_error,
)

from .http_transport import HttpTransportError, JsonTransport, RequestsJsonTransport


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_plain(item) for item in value]
    return value


def _data_url(part: ImagePart | VideoPart) -> str:
    encoded = base64.b64encode(part.data).decode("ascii")
    return f"data:{part.mime_type};base64,{encoded}"


def openai_messages(request: GenerationRequest, system_instruction: str) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    if system_instruction:
        messages.append({"role": "system", "content": system_instruction})
    for turn in request.turns:
        content: list[dict[str, Any]] = []
        for part in turn.parts:
            if isinstance(part, TextPart):
                content.append({"type": "text", "text": part.text})
            elif isinstance(part, ImagePart):
                content.append({"type": "image_url", "image_url": {"url": _data_url(part)}})
            elif isinstance(part, VideoPart):
                raise ValueError("video content is not supported by this adapter")
        messages.append({"role": turn.role.value, "content": content})
    return messages


def openai_tools(tools) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": _plain(tool.input_schema),
            },
        }
        for tool in tools
    ]


def parse_chat_completion(data: Mapping[str, Any]) -> GenerationResult:
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], Mapping):
        raise ValueError("provider response has no completion choice")
    choice = choices[0]
    message = choice.get("message")
    if not isinstance(message, Mapping):
        raise ValueError("provider response has no message")
    parts = ()
    content = message.get("content")
    if isinstance(content, str) and content:
        parts = (TextPart(content),)
    calls: list[ToolCall] = []
    for raw in message.get("tool_calls") or ():
        if not isinstance(raw, Mapping) or not isinstance(raw.get("function"), Mapping):
            continue
        function = raw["function"]
        arguments = function.get("arguments", {})
        if isinstance(arguments, str):
            arguments = json.loads(arguments or "{}")
        calls.append(ToolCall(str(raw.get("id") or function.get("name")), str(function["name"]), arguments))
    reason = CompletionReason.TOOL_CALLS if calls else CompletionReason.STOP
    return GenerationResult(parts, tuple(calls), reason)


def parse_responses_api(data: Mapping[str, Any]) -> GenerationResult:
    text = data.get("output_text")
    calls: list[ToolCall] = []
    if not isinstance(text, str):
        fragments: list[str] = []
        for item in data.get("output") or ():
            if not isinstance(item, Mapping):
                continue
            if item.get("type") == "function_call":
                arguments = item.get("arguments", {})
                if isinstance(arguments, str):
                    arguments = json.loads(arguments or "{}")
                calls.append(ToolCall(str(item.get("call_id") or item.get("id")), str(item["name"]), arguments))
            for content in item.get("content") or ():
                if isinstance(content, Mapping) and isinstance(content.get("text"), str):
                    fragments.append(content["text"])
        text = "".join(fragments)
    parts = (TextPart(text),) if text else ()
    return GenerationResult(
        parts, tuple(calls), CompletionReason.TOOL_CALLS if calls else CompletionReason.STOP
    )


class HttpRequestResponseSession:
    def __init__(
        self,
        request: SessionCreateRequest,
        credentials: CredentialResolver,
        transport: JsonTransport,
        endpoint: str,
        credential_role: str,
        build_payload: Callable[[SessionCreateRequest, GenerationRequest], Mapping[str, Any]],
        parse_response: Callable[[Mapping[str, Any]], GenerationResult],
        normalize_error: Callable[..., ProviderError],
        build_headers: Callable[[str], Mapping[str, str]],
    ) -> None:
        self.session_info = SessionInfo(request.provider_id, request.model_id, request.session_kind)
        self.closed = False
        self._request = request
        self._credentials = credentials
        self._transport = transport
        self._endpoint = endpoint
        self._credential_role = credential_role
        self._build_payload = build_payload
        self._parse_response = parse_response
        self._normalize_error = normalize_error
        self._build_headers = build_headers

    async def generate(self, request: GenerationRequest) -> GenerationResult:
        if self.closed:
            raise ProviderError(
                ProviderErrorCategory.SESSION_CLOSED,
                self.session_info.provider_id,
                "Provider session is closed.",
                model_id=self.session_info.model_id,
                operation=ProviderOperation.SEND,
            )
        if not isinstance(request, GenerationRequest):
            raise TypeError("request must be GenerationRequest")
        reference = self._request.credential_refs[self._credential_role]
        payload = self._build_payload(self._request, request)

        def send():
            return self._credentials.with_credential(
                reference,
                lambda secret: self._transport.post_json(
                    self._endpoint, self._build_headers(secret), payload, 60.0
                ),
            )

        try:
            data = await asyncio.to_thread(send)
            return self._parse_response(data)
        except ProviderError:
            raise
        except BaseException as error:
            raise self._normalize_error(
                error, model_id=self.session_info.model_id, operation=ProviderOperation.SEND
            ) from error

    async def close(self) -> None:
        self.closed = True


@dataclass(frozen=True)
class HttpAdapterConfiguration:
    provider_id: ProviderId
    endpoint: str
    credential_role: str = "api_key"


class HttpRequestResponseAdapter:
    def __init__(
        self,
        configuration: HttpAdapterConfiguration,
        build_payload,
        parse_response,
        *,
        transport: JsonTransport | None = None,
        build_headers: Callable[[str], Mapping[str, str]] | None = None,
    ) -> None:
        self.provider_id = configuration.provider_id
        self._endpoint = configuration.endpoint
        self._credential_role = configuration.credential_role
        self._transport = transport or RequestsJsonTransport()
        self._build_payload = build_payload
        self._parse_response = parse_response
        self._build_headers = build_headers or (
            lambda secret: {"Authorization": f"Bearer {secret}", "Content-Type": "application/json"}
        )

    def create_session(self, request, credentials):
        if request.provider_id != self.provider_id or request.session_kind is not SessionKind.REQUEST_RESPONSE:
            raise ProviderError(
                ProviderErrorCategory.INVALID_REQUEST,
                self.provider_id,
                "Session request does not match this provider adapter.",
                model_id=request.model_id,
                operation=ProviderOperation.CONNECT,
            )
        if self._credential_role not in request.credential_refs:
            raise ProviderError(
                ProviderErrorCategory.CREDENTIAL_MISSING,
                self.provider_id,
                "Required provider credential reference is missing.",
                model_id=request.model_id,
                operation=ProviderOperation.CONNECT,
            )
        return HttpRequestResponseSession(
            request, credentials, self._transport,
            self._endpoint.replace("{model_id}", str(request.model_id)),
            self._credential_role,
            self._build_payload, self._parse_response, self.normalize_error, self._build_headers,
        )

    def normalize_error(self, error, *, model_id=None, operation=None):
        if isinstance(error, ProviderError):
            return error
        if isinstance(error, HttpTransportError):
            status = error.status_code
            if status in {401, 403}:
                category, message, retryable = ProviderErrorCategory.AUTHENTICATION, "Provider authentication failed.", False
            elif status == 404:
                category, message, retryable = ProviderErrorCategory.MODEL_UNAVAILABLE, "Selected provider model is unavailable.", False
            elif status == 429:
                category, message, retryable = ProviderErrorCategory.RATE_LIMIT, "Provider rate limit reached.", True
            elif status is not None and status >= 500:
                category, message, retryable = ProviderErrorCategory.PROVIDER_FAILURE, "Provider service failed.", True
            elif status is not None:
                category, message, retryable = ProviderErrorCategory.INVALID_REQUEST, "Provider rejected the request.", False
            elif error.safe_code == "timeout":
                category, message, retryable = ProviderErrorCategory.TIMEOUT, "Provider request timed out.", True
            elif error.safe_code == "network":
                category, message, retryable = ProviderErrorCategory.NETWORK, "Provider network request failed.", True
            else:
                category, message, retryable = ProviderErrorCategory.PROVIDER_FAILURE, "Provider returned an invalid response.", False
            return ProviderError(
                category, self.provider_id, message, model_id=model_id, retryable=retryable,
                provider_code=error.safe_code, retry_after_seconds=error.retry_after_seconds,
                operation=operation, cause=error,
            )
        if isinstance(error, (ValueError, TypeError, KeyError, json.JSONDecodeError)):
            return ProviderError(
                ProviderErrorCategory.PROVIDER_FAILURE, self.provider_id,
                "Provider returned an invalid response.", model_id=model_id,
                operation=operation, cause=error,
            )
        return normalize_unclassified_provider_error(
            error, self.provider_id, model_id=model_id, operation=operation
        )
