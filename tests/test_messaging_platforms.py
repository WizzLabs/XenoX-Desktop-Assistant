import unittest
from unittest import mock

from actions import open_app
from actions import send_message as messaging


class MessagingPlatformTests(unittest.TestCase):
    def test_retained_platforms_have_first_class_handlers(self):
        expected = {
            "whatsapp": messaging._send_whatsapp,
            "discord": messaging._send_discord,
            "instagram": messaging._send_instagram,
            "messenger": messaging._send_messenger,
        }

        for platform, handler in expected.items():
            with self.subTest(platform=platform):
                self.assertIs(handler, messaging._resolve_platform(platform))

    def test_removed_platforms_are_rejected_before_generic_fallback(self):
        for platform in ("Telegram", "tg", "Telegram Desktop", "Signal", "Signal Desktop"):
            with self.subTest(platform=platform), mock.patch.object(
                messaging, "_desktop_send"
            ) as desktop_send:
                result = messaging.send_message({
                    "receiver": "Example",
                    "message_text": "Hello",
                    "platform": platform,
                })

                self.assertIn("not a supported messaging platform", result)
                desktop_send.assert_not_called()

    def test_tool_metadata_advertises_only_retained_platforms(self):
        metadata = str(messaging.TOOL).lower()

        for platform in ("whatsapp", "discord", "instagram", "messenger"):
            self.assertIn(platform, metadata)
        self.assertNotIn("telegram", metadata)
        self.assertNotIn("signal", metadata)

    def test_generic_messaging_fallback_remains_available(self):
        with mock.patch.object(
            messaging, "_desktop_send", return_value="custom result"
        ) as desktop_send:
            handler = messaging._resolve_platform("Custom Chat")
            self.assertEqual("custom result", handler("Example", "Hello"))
            desktop_send.assert_called_once_with("Custom Chat", "Example", "Hello")

    def test_open_app_aliases_drop_removed_platforms_but_keep_generic_names(self):
        self.assertNotIn("telegram", open_app._APP_ALIASES)
        self.assertNotIn("signal", open_app._APP_ALIASES)
        self.assertIn("whatsapp", open_app._APP_ALIASES)
        self.assertIn("discord", open_app._APP_ALIASES)
        self.assertIn("instagram", open_app._APP_ALIASES)
        self.assertEqual("Unlisted Custom App", open_app._normalize("Unlisted Custom App"))


if __name__ == "__main__":
    unittest.main()
