"""Provider/model capability declarations and deterministic resolution."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any

from ._values import FrozenJSON, freeze_mapping


class CapabilitySupport(str, Enum):
    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"
    CONFIGURABLE = "configurable"


class ModelCapability(str, Enum):
    TEXT_INPUT = "text_input"
    TEXT_OUTPUT = "text_output"
    STREAMING_TEXT_OUTPUT = "streaming_text_output"
    REALTIME_AUDIO_INPUT = "realtime_audio_input"
    REALTIME_AUDIO_OUTPUT = "realtime_audio_output"
    IMAGE_INPUT = "image_input"
    VIDEO_INPUT = "video_input"
    SCREEN_FRAME_INPUT = "screen_frame_input"
    TOOL_CALLING = "tool_calling"
    STRUCTURED_OUTPUT = "structured_output"
    THINKING_CONTROL = "thinking_control"
    NATIVE_TURN_DETECTION = "native_turn_detection"
    SESSION_RESUMPTION = "session_resumption"
    CONVERSATION_STATE = "conversation_state"
    NATIVE_SPEECH_RECOGNITION = "native_speech_recognition"
    NATIVE_SPEECH_SYNTHESIS = "native_speech_synthesis"


@dataclass(frozen=True)
class CapabilityValue:
    support: CapabilitySupport
    constraints: Mapping[str, FrozenJSON] = field(default_factory=dict)
    default_enabled: bool | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.support, CapabilitySupport):
            raise TypeError("support must be CapabilitySupport")
        if self.default_enabled is not None and not isinstance(self.default_enabled, bool):
            raise TypeError("default_enabled must be bool or None")
        if self.support is not CapabilitySupport.CONFIGURABLE and self.default_enabled is not None:
            raise ValueError("default_enabled is valid only for configurable capabilities")
        object.__setattr__(self, "constraints", freeze_mapping(self.constraints, label="constraints"))


@dataclass(frozen=True)
class CapabilitySet:
    values: Mapping[ModelCapability, CapabilityValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        copied: dict[ModelCapability, CapabilityValue] = {}
        for capability, value in self.values.items():
            if not isinstance(capability, ModelCapability):
                raise TypeError("capability keys must be ModelCapability")
            if not isinstance(value, CapabilityValue):
                raise TypeError("capability values must be CapabilityValue")
            copied[capability] = value
        object.__setattr__(self, "values", MappingProxyType(copied))

    def get(self, capability: ModelCapability) -> CapabilityValue:
        return self.values.get(
            capability, CapabilityValue(CapabilitySupport.UNSUPPORTED)
        )


@dataclass(frozen=True)
class CapabilityRequirements:
    required: frozenset[ModelCapability] = field(default_factory=frozenset)
    preferred: frozenset[ModelCapability] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        required = frozenset(self.required)
        preferred = frozenset(self.preferred)
        if not all(isinstance(item, ModelCapability) for item in required | preferred):
            raise TypeError("requirements must contain ModelCapability values")
        overlap = required & preferred
        if overlap:
            names = ", ".join(sorted(item.value for item in overlap))
            raise ValueError(f"capabilities cannot be both required and preferred: {names}")
        object.__setattr__(self, "required", required)
        object.__setattr__(self, "preferred", preferred)


@dataclass(frozen=True)
class CapabilityNote:
    capability: ModelCapability
    message: str


@dataclass(frozen=True)
class CapabilityResolution:
    effective: CapabilitySet
    notes: tuple[CapabilityNote, ...] = ()


class CapabilityResolutionError(ValueError):
    def __init__(self, capability: ModelCapability, reason: str, *, configurable: bool = False):
        self.capability = capability
        self.reason = reason
        self.configurable = configurable
        super().__init__(f"{capability.value}: {reason}")


def _combined_value(
    capability: ModelCapability,
    provider: CapabilitySet,
    model: CapabilitySet,
    configurable: Mapping[ModelCapability, bool],
) -> tuple[CapabilityValue, str | None, bool]:
    provider_value = provider.get(capability)
    model_value = model.get(capability)
    values = (provider_value, model_value)
    constraints: dict[str, Any] = {}
    constraints.update(provider_value.constraints)
    constraints.update(model_value.constraints)

    if any(value.support is CapabilitySupport.UNSUPPORTED for value in values):
        return CapabilityValue(CapabilitySupport.UNSUPPORTED, constraints), "unsupported", False

    if any(value.support is CapabilitySupport.CONFIGURABLE for value in values):
        if capability in configurable:
            enabled = configurable[capability]
        else:
            defaults = [
                value.default_enabled
                for value in values
                if value.support is CapabilitySupport.CONFIGURABLE
            ]
            enabled = all(value is True for value in defaults)
            if not defaults or any(value is None for value in defaults):
                return (
                    CapabilityValue(CapabilitySupport.UNSUPPORTED, constraints),
                    "requires explicit configuration",
                    True,
                )
        if not isinstance(enabled, bool):
            raise TypeError("configurable capability selections must be bool")
        if not enabled:
            return CapabilityValue(CapabilitySupport.UNSUPPORTED, constraints), "disabled by configuration", True

    return CapabilityValue(CapabilitySupport.SUPPORTED, constraints), None, False


def resolve_capabilities(
    provider: CapabilitySet,
    model: CapabilitySet,
    requirements: CapabilityRequirements,
    configurable: Mapping[ModelCapability, bool] | None = None,
) -> CapabilityResolution:
    """Resolve only requested capabilities; never invent a fallback."""
    selections = dict(configurable or {})
    if not all(isinstance(key, ModelCapability) for key in selections):
        raise TypeError("configurable keys must be ModelCapability")

    effective: dict[ModelCapability, CapabilityValue] = {}
    notes: list[CapabilityNote] = []
    for capability in sorted(
        requirements.required | requirements.preferred, key=lambda item: item.value
    ):
        value, reason, is_configurable = _combined_value(
            capability, provider, model, selections
        )
        effective[capability] = value
        if value.support is CapabilitySupport.SUPPORTED:
            continue
        if capability in requirements.required:
            raise CapabilityResolutionError(
                capability, reason or "unsupported", configurable=is_configurable
            )
        notes.append(CapabilityNote(capability, reason or "unsupported"))
    return CapabilityResolution(CapabilitySet(effective), tuple(notes))
