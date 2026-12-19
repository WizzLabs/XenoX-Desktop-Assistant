"""Pure prompt/context assembly for the Gemini Live runtime.

The runtime resolves configuration, memory, time, platform, and discovered tool
declarations before calling :class:`PromptContextBuilder`.  This module neither
loads those values nor depends on UI, audio, network, or Gemini APIs.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Iterable


class PromptContextBuilder:
    """Build the existing XenoX system-instruction text from resolved values."""

    @staticmethod
    def describe_tools(declarations: Iterable[Any] | None) -> str:
        """Return the existing one-line-per-capability prompt representation."""
        lines = []
        for declaration in declarations or ():
            try:
                name = (declaration.get("name") if isinstance(declaration, dict)
                        else getattr(declaration, "name", None))
                description = ((declaration.get("description")
                                if isinstance(declaration, dict)
                                else getattr(declaration, "description", "")) or "")
            except Exception:
                continue
            if not name:
                continue
            description = " ".join(str(description).split())
            lines.append(
                f"- {name}: {description[:150]}" if description else f"- {name}"
            )
        return "\n".join(lines)

    @staticmethod
    def describe_limits(has_vision: bool, has_mic: bool) -> str:
        """Return the existing capability-limit wording without changing it."""
        out = [
            "- Anything not listed above is outside your reach. Say so in one clause "
            "and offer the nearest thing you can actually do — never mime an action "
            "you cannot take, and never report a result you did not get.",
            "- You act on this machine only. You cannot reach the user's other "
            "devices, accounts or hardware except through the tools listed above.",
            "- You remember what is in the memory block and what has been said this "
            "session. Anything else you were told before is gone unless it was saved.",
        ]
        if has_vision:
            out.append(
                "- Your sight is not continuous. You see nothing until you call a "
                "vision tool, and then only that single frame at that moment — you "
                "cannot watch, monitor or notice something changing on screen."
            )
        else:
            out.append("- You have no sight at all in this build.")
        if has_mic:
            out.append(
                "- You hear nothing while the microphone is muted, and you cannot "
                "unmute it yourself."
            )
        return "\n".join(out)

    @staticmethod
    def render(template: str, values: dict[str, Any]) -> str:
        """Fill known brace tokens while preserving unknown or stray braces."""
        out = template or ""
        for key, value in values.items():
            out = out.replace("{" + key + "}", str(value))
        return out

    def build_system_instruction(
        self,
        *,
        prompt_template: str,
        assistant_name: str,
        user_name: str,
        memory_text: str,
        platform: str,
        declarations: Iterable[Any],
        now: datetime,
        has_mic: bool = True,
    ) -> str:
        """Assemble the current time, identity, memory, and rendered template."""
        declarations = list(declarations)
        names = {
            (declaration.get("name") if isinstance(declaration, dict)
             else getattr(declaration, "name", ""))
            for declaration in declarations
        }
        time_context = (
            "[CURRENT DATE & TIME]\n"
            f"Right now it is: {now.strftime('%A, %B %d, %Y — %I:%M %p')}\n"
            "Use this to calculate exact times for reminders.\n\n"
        )
        address = (
            f"ADDRESS: Always call the user '{user_name}'."
            if user_name
            else 'ADDRESS: Address the user with the ordinary respectful form '
            'for a superior in the language you are currently speaking — '
            '"sir" in English, its everyday equivalent in any other '
            'language. Never an archaic or aristocratic form, and never '
            'the form from a different language than the one you are '
            'speaking in this sentence.'
        )
        identity_context = (
            "[IDENTITY]\n"
            f"Your name is {assistant_name}. "
            f"Always refer to yourself as {assistant_name}.\n"
            f"{address}\n\n"
        )
        rendered_prompt = self.render(prompt_template, {
            "assistant_name": assistant_name,
            "platform": platform,
            "capabilities": self.describe_tools(declarations),
            "limits": self.describe_limits(
                has_vision="screen_process" in names,
                has_mic=has_mic,
            ),
        })
        parts = [time_context, identity_context]
        if memory_text:
            parts.append(memory_text)
        parts.append(rendered_prompt)
        return "\n".join(parts)
