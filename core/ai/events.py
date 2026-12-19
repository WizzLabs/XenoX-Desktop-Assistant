"""Small provider-neutral event sets for generation and realtime sessions."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from ._values import require_text
from .content import AudioDirection, AudioFrame
from .errors import ProviderError
from .identifiers import ModelId, ProviderId
from .tools import ToolCall


class TextChannel(str, Enum):
    OUTPUT = "output"


class TranscriptSource(str, Enum):
    INPUT = "input"
    OUTPUT = "output"


class CompletionReason(str, Enum):
    STOP = "stop"
    TOOL_CALLS = "tool_calls"
    LENGTH = "length"
    OTHER = "other"


class ResumeScope(str, Enum):
    PROCESS = "process"


@dataclass(frozen=True)
class ResumeState:
    provider_id: ProviderId
    model_id: ModelId
    opaque_token: str | bytes
    resumable: bool
    scope: ResumeScope = ResumeScope.PROCESS

    def __post_init__(self) -> None:
        if not isinstance(self.provider_id, ProviderId):
            raise TypeError("provider_id must be ProviderId")
        if not isinstance(self.model_id, ModelId):
            raise TypeError("model_id must be ModelId")
        token = self.opaque_token
        if not isinstance(token, (str, bytes)) or not token:
            raise ValueError("opaque_token must be a non-empty string or bytes")
        if not isinstance(self.resumable, bool):
            raise TypeError("resumable must be bool")
        if not isinstance(self.scope, ResumeScope):
            raise TypeError("scope must be ResumeScope")
        if isinstance(token, bytes):
            object.__setattr__(self, "opaque_token", bytes(token))


@dataclass(frozen=True)
class TextDelta:
    text: str
    channel: TextChannel = TextChannel.OUTPUT

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or not self.text:
            raise ValueError("text delta must not be empty")
        if not isinstance(self.channel, TextChannel):
            raise TypeError("channel must be TextChannel")


@dataclass(frozen=True)
class ToolCallsRequested:
    calls: tuple[ToolCall, ...]

    def __post_init__(self) -> None:
        calls = tuple(self.calls)
        if not calls or not all(isinstance(call, ToolCall) for call in calls):
            raise ValueError("calls must contain at least one ToolCall")
        object.__setattr__(self, "calls", calls)


@dataclass(frozen=True)
class ResponseCompleted:
    reason: CompletionReason = CompletionReason.STOP

    def __post_init__(self) -> None:
        if not isinstance(self.reason, CompletionReason):
            raise TypeError("reason must be CompletionReason")


@dataclass(frozen=True)
class SessionClosed:
    reason: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "reason", require_text(self.reason, label="reason"))


@dataclass(frozen=True)
class ErrorOccurred:
    error: ProviderError

    def __post_init__(self) -> None:
        if not isinstance(self.error, ProviderError):
            raise TypeError("error must be ProviderError")


@dataclass(frozen=True)
class AudioReceived:
    frame: AudioFrame

    def __post_init__(self) -> None:
        if not isinstance(self.frame, AudioFrame):
            raise TypeError("frame must be AudioFrame")
        if self.frame.direction is not AudioDirection.OUTPUT:
            raise ValueError("received audio must have OUTPUT direction")


@dataclass(frozen=True)
class TranscriptReceived:
    text: str
    source: TranscriptSource
    is_final: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or not self.text:
            raise ValueError("transcript text must not be empty")
        if not isinstance(self.source, TranscriptSource):
            raise TypeError("source must be TranscriptSource")
        if not isinstance(self.is_final, bool):
            raise TypeError("is_final must be bool")


@dataclass(frozen=True)
class TurnCompleted:
    pass


@dataclass(frozen=True)
class ResumptionStateUpdated:
    state: ResumeState

    def __post_init__(self) -> None:
        if not isinstance(self.state, ResumeState):
            raise TypeError("state must be ResumeState")


GenerationEvent = TextDelta | ToolCallsRequested | ResponseCompleted | SessionClosed | ErrorOccurred
RealtimeEvent = (
    GenerationEvent
    | AudioReceived
    | TranscriptReceived
    | TurnCompleted
    | ResumptionStateUpdated
)
