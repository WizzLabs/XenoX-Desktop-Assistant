"""Provider-neutral session protocols; no concrete provider implementation."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Protocol, runtime_checkable

from ._values import FrozenJSON, freeze_mapping
from .capabilities import CapabilityResolution, CapabilityRequirements
from .content import (
    AudioDirection,
    AudioEncoding,
    AudioFrame,
    AudioSampleFormat,
    ContentPart,
    ContentTurn,
    ImagePart,
    TextPart,
    VideoPart,
)
from .credentials import CredentialReference
from .events import CompletionReason, GenerationEvent, RealtimeEvent, ResumeState
from .identifiers import ModelId, ProviderId, SessionKind
from .tools import ToolCall, ToolDeclaration, ToolResult


@dataclass(frozen=True)
class SessionInfo:
    provider_id: ProviderId
    model_id: ModelId
    session_kind: SessionKind
    resume_requested: bool = False
    resumed: bool | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.provider_id, ProviderId):
            raise TypeError("provider_id must be ProviderId")
        if not isinstance(self.model_id, ModelId):
            raise TypeError("model_id must be ModelId")
        if not isinstance(self.session_kind, SessionKind):
            raise TypeError("session_kind must be SessionKind")
        if not isinstance(self.resume_requested, bool):
            raise TypeError("resume_requested must be bool")
        if self.resumed is not None and not isinstance(self.resumed, bool):
            raise TypeError("resumed must be bool or None")


@dataclass(frozen=True)
class AudioStreamConfiguration:
    """Requested stream format only; this contract does not own audio devices."""

    sample_rate_hz: int
    channels: int
    sample_format: AudioSampleFormat
    encoding: AudioEncoding
    mime_type: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.sample_rate_hz, int) or isinstance(self.sample_rate_hz, bool) or self.sample_rate_hz <= 0:
            raise ValueError("sample_rate_hz must be a positive integer")
        if not isinstance(self.channels, int) or isinstance(self.channels, bool) or self.channels <= 0:
            raise ValueError("channels must be a positive integer")
        if not isinstance(self.sample_format, AudioSampleFormat):
            raise TypeError("sample_format must be AudioSampleFormat")
        if not isinstance(self.encoding, AudioEncoding):
            raise TypeError("encoding must be AudioEncoding")
        if self.mime_type is not None:
            if not isinstance(self.mime_type, str) or not self.mime_type.strip() or "/" not in self.mime_type:
                raise ValueError("mime_type must be a MIME type or None")
            object.__setattr__(self, "mime_type", self.mime_type.strip().lower())


@dataclass(frozen=True)
class TranscriptionConfiguration:
    input_enabled: bool = False
    output_enabled: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.input_enabled, bool) or not isinstance(self.output_enabled, bool):
            raise TypeError("transcription settings must be bool")


@dataclass(frozen=True)
class SessionCreateRequest:
    """Complete neutral adapter construction input after provider resolution."""

    provider_id: ProviderId
    model_id: ModelId
    session_kind: SessionKind
    capabilities: CapabilityResolution
    endpoint: str | None = None
    credential_refs: Mapping[str, CredentialReference] = field(default_factory=dict)
    provider_options: Mapping[str, FrozenJSON] = field(default_factory=dict)
    system_instruction: str = ""
    tools: tuple[ToolDeclaration, ...] = ()
    input_audio: AudioStreamConfiguration | None = None
    output_audio: AudioStreamConfiguration | None = None
    transcription: TranscriptionConfiguration | None = None
    content_requirements: CapabilityRequirements = field(default_factory=CapabilityRequirements)
    resume_state: ResumeState | None = None
    preferences: Mapping[str, FrozenJSON] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.provider_id, ProviderId):
            raise TypeError("provider_id must be ProviderId")
        if not isinstance(self.model_id, ModelId):
            raise TypeError("model_id must be ModelId")
        if not isinstance(self.session_kind, SessionKind):
            raise TypeError("session_kind must be SessionKind")
        if not isinstance(self.capabilities, CapabilityResolution):
            raise TypeError("capabilities must be CapabilityResolution")
        if self.endpoint is not None:
            if not isinstance(self.endpoint, str) or not self.endpoint.strip():
                raise ValueError("endpoint must be a non-empty URL or None")
            object.__setattr__(self, "endpoint", self.endpoint.strip().rstrip("/"))
        references = dict(self.credential_refs)
        if not all(isinstance(name, str) and name.strip() for name in references):
            raise TypeError("credential_refs keys must be non-empty strings")
        if not all(isinstance(reference, CredentialReference) for reference in references.values()):
            raise TypeError("credential_refs values must be CredentialReference")
        if not all(isinstance(value, (str, int, float, bool, type(None), tuple, Mapping)) for value in self.provider_options.values()):
            raise TypeError("provider_options must be JSON-compatible mappings")
        if not isinstance(self.system_instruction, str):
            raise TypeError("system_instruction must be str")
        tools = tuple(self.tools)
        if not all(isinstance(tool, ToolDeclaration) for tool in tools):
            raise TypeError("tools must contain ToolDeclaration values")
        if self.input_audio is not None and not isinstance(self.input_audio, AudioStreamConfiguration):
            raise TypeError("input_audio must be AudioStreamConfiguration or None")
        if self.output_audio is not None and not isinstance(self.output_audio, AudioStreamConfiguration):
            raise TypeError("output_audio must be AudioStreamConfiguration or None")
        if self.transcription is not None and not isinstance(self.transcription, TranscriptionConfiguration):
            raise TypeError("transcription must be TranscriptionConfiguration or None")
        if not isinstance(self.content_requirements, CapabilityRequirements):
            raise TypeError("content_requirements must be CapabilityRequirements")
        if self.resume_state is not None:
            if not isinstance(self.resume_state, ResumeState):
                raise TypeError("resume_state must be ResumeState or None")
            if (
                self.resume_state.provider_id != self.provider_id
                or self.resume_state.model_id != self.model_id
            ):
                raise ValueError("resume state is bound to another provider/model")
        object.__setattr__(self, "tools", tools)
        object.__setattr__(self, "credential_refs", MappingProxyType(references))
        object.__setattr__(self, "provider_options", freeze_mapping(self.provider_options, label="provider_options"))
        object.__setattr__(self, "preferences", freeze_mapping(self.preferences, label="preferences"))


@dataclass(frozen=True)
class GenerationRequest:
    turns: tuple[ContentTurn, ...]
    tools: tuple[ToolDeclaration, ...] = ()

    def __post_init__(self) -> None:
        turns = tuple(self.turns)
        tools = tuple(self.tools)
        if not turns or not all(isinstance(turn, ContentTurn) for turn in turns):
            raise ValueError("turns must contain at least one ContentTurn")
        if not all(isinstance(tool, ToolDeclaration) for tool in tools):
            raise TypeError("tools must contain ToolDeclaration values")
        object.__setattr__(self, "turns", turns)
        object.__setattr__(self, "tools", tools)


@dataclass(frozen=True)
class GenerationResult:
    parts: tuple[ContentPart, ...] = ()
    tool_calls: tuple[ToolCall, ...] = ()
    completion_reason: CompletionReason = CompletionReason.STOP

    def __post_init__(self) -> None:
        parts = tuple(self.parts)
        calls = tuple(self.tool_calls)
        if not all(isinstance(part, (TextPart, ImagePart, VideoPart)) for part in parts):
            raise TypeError("parts must contain neutral content parts")
        if not all(isinstance(call, ToolCall) for call in calls):
            raise TypeError("tool_calls must contain ToolCall values")
        if not isinstance(self.completion_reason, CompletionReason):
            raise TypeError("completion_reason must be CompletionReason")
        object.__setattr__(self, "parts", parts)
        object.__setattr__(self, "tool_calls", calls)


@runtime_checkable
class ProviderSession(Protocol):
    """An already-created provider session with provider-neutral lifecycle."""

    @property
    def session_info(self) -> SessionInfo: ...

    @property
    def closed(self) -> bool: ...

    async def close(self) -> None: ...


@runtime_checkable
class AISession(ProviderSession, Protocol):
    """Compatibility name for the provider-neutral session lifecycle."""


@runtime_checkable
class RealtimeSession(AISession, Protocol):
    async def send_audio(self, frame: AudioFrame) -> None: ...

    async def send_content(self, turn: ContentTurn) -> None: ...

    async def send_tool_results(self, results: Sequence[ToolResult]) -> None: ...

    def events(self) -> AsyncIterator[RealtimeEvent]: ...


@runtime_checkable
class StreamingGenerationSession(AISession, Protocol):
    def stream(self, request: GenerationRequest) -> AsyncIterator[GenerationEvent]: ...


@runtime_checkable
class RequestResponseSession(AISession, Protocol):
    async def generate(self, request: GenerationRequest) -> GenerationResult: ...
