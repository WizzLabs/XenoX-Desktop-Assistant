from datetime import datetime
import unittest
from unittest.mock import patch

import main
from core.prompt_context import PromptContextBuilder


class PromptCharacterizationTests(unittest.TestCase):
    def test_render_replaces_known_tokens_and_preserves_unknown_or_stray_braces(self):
        template = "Hello {assistant_name}; {unknown}; literal { brace"

        rendered = PromptContextBuilder.render(template, {"assistant_name": "XenoX"})

        self.assertEqual("Hello XenoX; {unknown}; literal { brace", rendered)

    def test_render_stringifies_values_and_replaces_each_occurrence(self):
        rendered = PromptContextBuilder.render(
            "{count} tools, again {count}",
            {"count": 3},
        )

        self.assertEqual("3 tools, again 3", rendered)

    def test_tool_description_assembly_normalizes_whitespace_and_skips_missing_names(self):
        declarations = [
            {"name": "device.ping", "description": "  Ping\n the device  "},
            {"description": "missing name"},
            {"name": "undo", "description": ""},
        ]

        rendered = PromptContextBuilder.describe_tools(declarations)

        self.assertEqual("- device.ping: Ping the device\n- undo", rendered)

    def test_current_prompt_template_accepts_runtime_identity_capability_and_limit_values(self):
        template = main._load_system_prompt()
        values = {
            "assistant_name": "CharacterizationXenoX",
            "platform": "TestOS 1",
            "capabilities": "- test_tool: deterministic test capability",
            "limits": "- deterministic test limit",
        }

        rendered = PromptContextBuilder.render(template, values)

        for value in values.values():
            self.assertIn(value, rendered)
        for key in values:
            self.assertNotIn("{" + key + "}", rendered)

    def test_limit_description_changes_only_the_current_vision_and_microphone_lines(self):
        without_inputs = PromptContextBuilder.describe_limits(has_vision=False, has_mic=False)
        with_inputs = PromptContextBuilder.describe_limits(has_vision=True, has_mic=True)

        self.assertIn("You have no sight at all", without_inputs)
        self.assertNotIn("microphone is muted", without_inputs)
        self.assertIn("Your sight is not continuous", with_inputs)
        self.assertIn("microphone is muted", with_inputs)

    def test_builder_preserves_exact_context_order_and_optional_memory_behavior(self):
        builder = PromptContextBuilder()

        rendered = builder.build_system_instruction(
            prompt_template="NAME={assistant_name}|PLATFORM={platform}|TOOLS={capabilities}|LIMITS={limits}",
            assistant_name="AuditX",
            user_name="Tester",
            memory_text="[MEMORY]\nremember this\n",
            platform="TestOS 1",
            declarations=[{"name": "screen_process", "description": "  Capture\n screen "}],
            now=datetime(2026, 9, 25, 13, 5),
        )

        self.assertEqual(
            "[CURRENT DATE & TIME]\n"
            "Right now it is: Friday, September 25, 2026 — 01:05 PM\n"
            "Use this to calculate exact times for reminders.\n\n\n"
            "[IDENTITY]\n"
            "Your name is AuditX. Always refer to yourself as AuditX.\n"
            "ADDRESS: Always call the user 'Tester'.\n\n\n"
            "[MEMORY]\nremember this\n\n"
            "NAME=AuditX|PLATFORM=TestOS 1|TOOLS=- screen_process: Capture screen|LIMITS="
            "- Anything not listed above is outside your reach. Say so in one clause "
            "and offer the nearest thing you can actually do — never mime an action "
            "you cannot take, and never report a result you did not get.\n"
            "- You act on this machine only. You cannot reach the user's other "
            "devices, accounts or hardware except through the tools listed above.\n"
            "- You remember what is in the memory block and what has been said this "
            "session. Anything else you were told before is gone unless it was saved.\n"
            "- Your sight is not continuous. You see nothing until you call a "
            "vision tool, and then only that single frame at that moment — you "
            "cannot watch, monitor or notice something changing on screen.\n"
            "- You hear nothing while the microphone is muted, and you cannot unmute it yourself.",
            rendered,
        )

    def test_builder_omits_empty_memory_and_keeps_default_address_wording(self):
        rendered = PromptContextBuilder().build_system_instruction(
            prompt_template="{assistant_name}|{platform}|{capabilities}|{limits}",
            assistant_name="XenoX",
            user_name="",
            memory_text="",
            platform="",
            declarations=[],
            now=datetime(2026, 1, 2, 0, 3),
            has_mic=False,
        )

        self.assertNotIn("[MEMORY]", rendered)
        self.assertIn("Right now it is: Friday, January 02, 2026 — 12:03 AM", rendered)
        self.assertIn("ADDRESS: Address the user with the ordinary respectful form", rendered)
        self.assertIn("XenoX|||- Anything not listed above", rendered)

    def test_live_config_assembles_identity_memory_prompt_and_discovered_tools(self):
        class Registry:
            def __init__(self, name):
                self.name = name

            def get_tool_declarations(self):
                return [{"name": self.name, "description": f"{self.name} description"}]

        runtime = main.XenoXLive.__new__(main.XenoXLive)
        runtime._action_registry = Registry("characterized_action")
        runtime._plugin_registry = Registry("characterized_plugin")
        runtime._resume_handle = None
        runtime._enhanced_live = False
        runtime._tuned_live = False

        with patch.multiple(
            main,
            load_api_keys=lambda: {"assistant_name": "AuditX", "user_name": "Tester"},
            load_memory=lambda: {"notes": {}},
            format_memory_for_prompt=lambda _memory: "[CHARACTERIZED MEMORY]\n",
            _load_system_prompt=lambda: "{assistant_name}\n{capabilities}\n{limits}",
            get_voice=lambda: "Charon",
        ):
            config = runtime._build_config()

        instruction = config.system_instruction
        declaration_names = {
            declaration.name
            for declaration in config.tools[0].function_declarations
        }
        self.assertIn("Your name is AuditX", instruction)
        self.assertIn("Always call the user 'Tester'", instruction)
        self.assertIn("[CHARACTERIZED MEMORY]", instruction)
        self.assertIn("- characterized_action: characterized_action description", instruction)
        self.assertIn("- characterized_plugin: characterized_plugin description", instruction)
        self.assertIn("characterized_action", declaration_names)
        self.assertIn("characterized_plugin", declaration_names)


if __name__ == "__main__":
    unittest.main()
