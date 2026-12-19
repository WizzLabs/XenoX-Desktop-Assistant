"""Immutable provider-neutral content and audio values."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from ._values import require_text


class ContentRole(str, Enum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class MediaSource(str, Enum):
    SCREEN = "screen"
    FILE = "file"
    OTHER = "other"


@dataclass(frozen=True)
class TextPart:
    text: str

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or not self.text:
            raise ValueError("text must be a non-empty string")


def _media_bytes(data: bytes, mime_type: str, prefix: str) -> tuple[bytes, str]:
    if not isinstance(data, (bytes, bytearray, memoryview)) or not data:
        raise ValueError("media data must be non-empty bytes")
    mime = require_text(mime_type, label="mime_type").lower()
    if not mime.startswith(prefix + "/"):
        raise ValueError(f"mime_type must be {prefix}/*")
    return bytes(data), mime


@dataclass(frozen=True)
class ImagePart:
    data: bytes
    mime_type: str
    source: MediaSource = MediaSource.OTHER
    alt_text: str | None = None

    def __post_init__(self) -> None:
        data, mime = _media_bytes(self.data, self.mime_type, "image")
        if not isinstance(self.source, MediaSource):
            raise TypeError("source must be MediaSource")
        if self.alt_text is not None and not isinstance(self.alt_text, str):
            raise TypeError("alt_text must be str or None")
        object.__setattr__(self, "data", data)
        object.__setattr__(self, "mime_type", mime)


@dataclass(frozen=True)
class VideoPart:
    data: bytes
    mime_type: str
    source: MediaSource = MediaSource.OTHER

    def __post_init__(self) -> None:
        data, mime = _media_bytes(self.data, self.mime_type, "video")
        if not isinstance(self.source, MediaSource):
            raise TypeError("source must be MediaSource")
        object.__setattr__(self, "data", data)
        object.__setattr__(self, "mime_type", mime)


ContentPart = TextPart | ImagePart | VideoPart


@dataclass(frozen=True)
class ContentTurn:
    role: ContentRole
    parts: tuple[ContentPart, ...]
    turn_complete: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.role, ContentRole):
            raise TypeError("role must be ContentRole")
        parts = tuple(self.parts)
        if not parts:
            raise ValueError("content turn must contain at least one part")
        if not all(isinstance(part, (TextPart, ImagePart, VideoPart)) for part in parts):
            raise TypeError("parts must contain neutral content parts")
        if not isinstance(self.turn_complete, bool):
            raise TypeError("turn_complete must be bool")
        object.__setattr__(self, "parts", parts)


class AudioSampleFormat(str, Enum):
    PCM_S16_LE = "pcm_s16_le"
    PCM_F32_LE = "pcm_f32_le"


class AudioEncoding(str, Enum):
    PCM = "pcm"
    WAV = "wav"
    MP3 = "mp3"
    OPUS = "opus"


class AudioDirection(str, Enum):
    INPUT = "input"
    OUTPUT = "output"


@dataclass(frozen=True)
class AudioFrame:
    data: bytes
    sample_rate_hz: int
    channels: int
    sample_format: AudioSampleFormat
    encoding: AudioEncoding
    direction: AudioDirection
    mime_type: str | None = None
    timestamp: float | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.data, (bytes, bytearray, memoryview)) or not self.data:
            raise ValueError("audio data must be non-empty bytes")
        if not isinstance(self.sample_rate_hz, int) or isinstance(self.sample_rate_hz, bool) or self.sample_rate_hz <= 0:
            raise ValueError("sample_rate_hz must be a positive integer")
        if not isinstance(self.channels, int) or isinstance(self.channels, bool) or self.channels <= 0:
            raise ValueError("channels must be a positive integer")
        if not isinstance(self.sample_format, AudioSampleFormat):
            raise TypeError("sample_format must be AudioSampleFormat")
        if not isinstance(self.encoding, AudioEncoding):
            raise TypeError("encoding must be AudioEncoding")
        if not isinstance(self.direction, AudioDirection):
            raise TypeError("direction must be AudioDirection")
        if self.mime_type is not None:
            object.__setattr__(self, "mime_type", require_text(self.mime_type, label="mime_type").lower())
        if self.timestamp is not None and (
            not isinstance(self.timestamp, (int, float)) or isinstance(self.timestamp, bool) or self.timestamp < 0
        ):
            raise ValueError("timestamp must be a non-negative number or None")
        object.__setattr__(self, "data", bytes(self.data))
