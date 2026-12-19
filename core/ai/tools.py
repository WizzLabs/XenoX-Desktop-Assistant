"""Provider-neutral tool declaration, call and result values."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum

from ._values import FrozenJSON, freeze_mapping, require_text


_TOOL_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


class ToolExecutionBehavior(str, Enum):
    DEFAULT = "default"
    BLOCKING = "blocking"
    NON_BLOCKING = "non_blocking"


class ToolResultDelivery(str, Enum):
    DEFAULT = "default"
    WHEN_IDLE = "when_idle"
    SILENT = "silent"
    INTERRUPT = "interrupt"


def _name(value: str) -> str:
    name = require_text(value, label="tool name")
    if not _TOOL_NAME.fullmatch(name):
        raise ValueError(f"invalid tool name: {name!r}")
    return name


@dataclass(frozen=True)
class ToolDeclaration:
    name: str
    description: str
    input_schema: Mapping[str, FrozenJSON]
    execution_behavior: ToolExecutionBehavior = ToolExecutionBehavior.DEFAULT

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _name(self.name))
        object.__setattr__(self, "description", require_text(self.description, label="description"))
        object.__setattr__(self, "input_schema", freeze_mapping(self.input_schema, label="input_schema"))
        if not isinstance(self.execution_behavior, ToolExecutionBehavior):
            raise TypeError("execution_behavior must be ToolExecutionBehavior")


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: Mapping[str, FrozenJSON] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", require_text(self.id, label="tool call ID"))
        object.__setattr__(self, "name", _name(self.name))
        object.__setattr__(self, "arguments", freeze_mapping(self.arguments, label="arguments"))


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    name: str
    output: Mapping[str, FrozenJSON]
    delivery: ToolResultDelivery = ToolResultDelivery.DEFAULT
    is_error: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "call_id", require_text(self.call_id, label="tool call ID"))
        object.__setattr__(self, "name", _name(self.name))
        object.__setattr__(self, "output", freeze_mapping(self.output, label="output"))
        if not isinstance(self.delivery, ToolResultDelivery):
            raise TypeError("delivery must be ToolResultDelivery")
        if not isinstance(self.is_error, bool):
            raise TypeError("is_error must be bool")
