import unittest

from core.runtime_lifetime import (
    RUNTIME_COMPONENTS,
    RuntimeLifetime,
    SessionTaskRegistration,
    components_for,
    register_session_tasks,
)


class RuntimeLifetimeTests(unittest.TestCase):
    def test_component_classification_covers_current_explicit_lifetimes(self):
        components = {component.name: component.lifetime for component in RUNTIME_COMPONENTS}

        self.assertEqual(RuntimeLifetime.APPLICATION_RUNTIME, components["device_gateway_transports"])
        self.assertEqual(RuntimeLifetime.SESSION_RUNTIME, components["gemini_live_connection"])
        self.assertEqual(RuntimeLifetime.SESSION_RUNTIME, components["microphone_listener"])
        self.assertEqual(RuntimeLifetime.SESSION_RUNTIME, components["speaker_player"])
        self.assertNotIn("startup_briefing", components)
        self.assertNotIn("session_summary_save", components)
        self.assertNotIn("delayed_camera_close", components)
        self.assertNotIn("briefing_news_followup", components)
        self.assertNotIn("dashboard_server", components)
        self.assertNotIn("phone_audio_relay", components)

    def test_session_registration_preserves_the_caller_supplied_order(self):
        created = []

        class TaskGroup:
            def create_task(self, coroutine):
                created.append(coroutine)

        register_session_tasks(TaskGroup(), [
            SessionTaskRegistration("first", lambda: "first-task"),
            SessionTaskRegistration("second", lambda: "second-task"),
        ])

        self.assertEqual(["first-task", "second-task"], created)

    def test_components_for_returns_only_the_requested_lifetime(self):
        session_components = components_for(RuntimeLifetime.SESSION_RUNTIME)

        self.assertTrue(session_components)
        self.assertTrue(all(
            component.lifetime is RuntimeLifetime.SESSION_RUNTIME
            for component in session_components
        ))


if __name__ == "__main__":
    unittest.main()
