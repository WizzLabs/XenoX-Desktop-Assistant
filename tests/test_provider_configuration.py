"""Offline tests for staged provider/model configuration."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.ai import ModelId, ProviderError, ProviderErrorCategory, ProviderOperation
from core.ai_adapters import (
    DEFAULT_CREDENTIAL_REFERENCES,
    GEMINI,
    GROQ,
    NVIDIA,
    OPENCODE_ZEN,
    OPENROUTER,
    DiscoveredModel,
    provider_discoveries,
)
from core.provider_configuration import ProviderSetupService
from memory.secret_repository import SecretRepository
from memory.settings_repository import SettingsRepository


class FakeDiscovery:
    def __init__(self, provider_id, models):
        self.provider_id = provider_id
        self.models = tuple(DiscoveredModel(provider_id, ModelId(item), item) for item in models)
        self.calls = []

    def discover_models(self, api_key):
        self.calls.append(("discover", api_key))
        if api_key == "bad-secret":
            raise ProviderError(
                ProviderErrorCategory.AUTHENTICATION,
                self.provider_id,
                "Provider authentication failed.",
                operation=ProviderOperation.RECEIVE,
            )
        return self.models

    def validate(self, api_key, model_id):
        self.calls.append(("validate", api_key, model_id))
        if api_key == "bad-secret":
            raise ProviderError(
                ProviderErrorCategory.AUTHENTICATION,
                self.provider_id,
                "Provider authentication failed.",
                model_id=model_id,
                operation=ProviderOperation.CONNECT,
            )
        if not any(model.model_id == model_id for model in self.models):
            raise ProviderError(
                ProviderErrorCategory.MODEL_UNAVAILABLE,
                self.provider_id,
                "Selected provider model is unavailable.",
                model_id=model_id,
            )
        return self.models


class DiscoveryTransport:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def get_json(self, url, headers, timeout_seconds):
        self.calls.append((url, "Authorization" in headers or "x-goog-api-key" in headers))
        return self.response

    def post_json(self, url, headers, payload, timeout_seconds):
        raise AssertionError("discovery must not generate user content")


class ProviderConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.settings = SettingsRepository(root / "xenox.json", root / "legacy.json", reporter=lambda _: None)
        self.secrets = SecretRepository(root / "secrets.json")
        self.discoveries = {
            GEMINI: FakeDiscovery(GEMINI, ("gemini-a", "gemini-b")),
            GROQ: FakeDiscovery(GROQ, ("groq-a", "groq-b")),
            NVIDIA: FakeDiscovery(NVIDIA, ("nvidia-a",)),
            OPENROUTER: FakeDiscovery(OPENROUTER, ("router-a",)),
            OPENCODE_ZEN: FakeDiscovery(OPENCODE_ZEN, ("zen-a",)),
        }
        self.service = ProviderSetupService(
            self.settings, self.secrets, discoveries=self.discoveries
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_validation_stages_nothing_until_explicit_confirmation(self):
        pending = self.service.validate(GROQ, ModelId("groq-a"), api_key="new-secret")
        self.assertEqual({}, dict(self.service.configuration().providers))
        self.assertFalse(self.secrets.has_secret("groq_api_key"))
        self.assertNotIn("new-secret", repr(pending))

        saved = self.service.confirm_save(pending, make_active=True)
        self.assertEqual(GROQ, saved.active_provider_id)
        self.assertEqual(ModelId("groq-a"), saved.providers[GROQ].model_id)
        self.assertEqual("new-secret", self.secrets.get_secret("groq_api_key"))

    def test_multiple_provider_configurations_and_credentials_coexist(self):
        for provider, model, secret in (
            (GEMINI, "gemini-a", "gemini-secret"),
            (GROQ, "groq-a", "groq-secret"),
            (OPENROUTER, "router-a", "router-secret"),
        ):
            self.service.confirm_save(
                self.service.validate(provider, ModelId(model), api_key=secret)
            )
        self.service.set_active(OPENROUTER)
        restored = ProviderSetupService(
            self.settings, self.secrets, discoveries=self.discoveries
        ).configuration()
        self.assertEqual({GEMINI, GROQ, OPENROUTER}, set(restored.providers))
        self.assertEqual(OPENROUTER, restored.active_provider_id)
        self.assertEqual("gemini-secret", self.secrets.get_secret("gemini_api_key"))
        self.assertEqual("groq-secret", self.secrets.get_secret("groq_api_key"))

    def test_selected_model_changes_without_reentering_existing_key(self):
        self.service.confirm_save(
            self.service.validate(GROQ, ModelId("groq-a"), api_key="working-secret")
        )
        pending = self.service.validate(GROQ, ModelId("groq-b"))
        self.service.confirm_save(pending)
        self.assertEqual(ModelId("groq-b"), self.service.configuration().providers[GROQ].model_id)
        self.assertEqual("working-secret", self.secrets.get_secret("groq_api_key"))

    def test_failed_validation_does_not_overwrite_working_configuration(self):
        self.service.confirm_save(
            self.service.validate(GROQ, ModelId("groq-a"), api_key="working-secret"),
            make_active=True,
        )
        with self.assertRaises(ProviderError) as caught:
            self.service.validate(GROQ, ModelId("groq-b"), api_key="bad-secret")
        self.assertEqual(ProviderErrorCategory.AUTHENTICATION, caught.exception.category)
        self.assertNotIn("bad-secret", repr(caught.exception))
        self.assertEqual("working-secret", self.secrets.get_secret("groq_api_key"))
        self.assertEqual(ModelId("groq-a"), self.service.configuration().providers[GROQ].model_id)

    def test_curated_choices_need_no_key_and_remote_discovery_is_explicit(self):
        curated = self.service.model_choices(GEMINI)
        remote = self.service.model_choices(GEMINI, "temporary-secret")
        self.assertFalse(curated.remote)
        self.assertTrue(remote.remote)
        self.assertEqual((ModelId("gemini-a"), ModelId("gemini-b")), tuple(item.model_id for item in remote.models))
        self.assertNotIn("temporary-secret", repr(remote))

    def test_discovery_failure_returns_curated_fallback_with_safe_error(self):
        choices = self.service.model_choices(GROQ, "bad-secret")
        self.assertFalse(choices.remote)
        self.assertEqual(ModelId("openai/gpt-oss-20b"), choices.models[0].model_id)
        self.assertEqual(ProviderErrorCategory.AUTHENTICATION, choices.discovery_error.category)
        self.assertNotIn("bad-secret", repr(choices))

    def test_remove_can_preserve_or_explicitly_delete_provider_credential(self):
        self.service.confirm_save(
            self.service.validate(GEMINI, ModelId("gemini-a"), api_key="secret")
        )
        self.service.remove(GEMINI)
        self.assertTrue(self.secrets.has_secret("gemini_api_key"))
        self.service.confirm_save(
            self.service.validate(GEMINI, ModelId("gemini-a"))
        )
        self.service.remove(GEMINI, remove_credential=True)
        self.assertFalse(self.secrets.has_secret("gemini_api_key"))

    def test_persisted_settings_contain_references_but_no_plaintext_secret(self):
        secret = "must-not-enter-settings"
        self.service.confirm_save(
            self.service.validate(NVIDIA, ModelId("nvidia-a"), api_key=secret)
        )
        settings_text = self.settings.path.read_text(encoding="utf-8")
        self.assertNotIn(secret, settings_text)
        self.assertIn(str(DEFAULT_CREDENTIAL_REFERENCES[NVIDIA]), settings_text)

    def test_settings_write_failure_rolls_back_new_credential(self):
        self.secrets.set_secret("groq_api_key", "working-secret")
        pending = self.service.validate(GROQ, ModelId("groq-a"), api_key="replacement-secret")
        original_save = self.service._repository.save
        self.service._repository.save = lambda _: (_ for _ in ()).throw(OSError("disk unavailable"))
        try:
            with self.assertRaises(OSError):
                self.service.confirm_save(pending)
        finally:
            self.service._repository.save = original_save
        self.assertEqual("working-secret", self.secrets.get_secret("groq_api_key"))
        self.assertEqual({}, dict(self.service.configuration().providers))

    def test_nested_provider_options_round_trip_as_normal_settings(self):
        pending = self.service.validate(
            NVIDIA,
            ModelId("nvidia-a"),
            api_key="secret",
            provider_options={"sampling": {"temperature": 0.2}, "stops": ["done"]},
        )
        self.service.confirm_save(pending)
        restored = self.service.configuration().providers[NVIDIA].provider_options
        self.assertEqual(0.2, restored["sampling"]["temperature"])
        self.assertEqual(("done",), restored["stops"])


class ProviderDiscoveryParsingTests(unittest.TestCase):
    def test_all_provider_discovery_parsers_use_mocked_get_requests(self):
        responses = {
            GEMINI: {"models": [{"name": "models/gemini-dynamic", "displayName": "Dynamic Gemini", "supportedGenerationMethods": ["generateContent"]}]},
            GROQ: {"data": [{"id": "groq-dynamic"}]},
            NVIDIA: {"data": [{"id": "nvidia-dynamic"}]},
            OPENROUTER: {"data": [{"id": "router/dynamic"}]},
            OPENCODE_ZEN: {"data": [{"id": "zen-dynamic"}]},
        }
        transports = {provider: DiscoveryTransport(response) for provider, response in responses.items()}
        discoveries = provider_discoveries(transports=transports)
        for provider, discovery in discoveries.items():
            with self.subTest(provider=provider):
                models = discovery.discover_models("temporary-secret")
                self.assertEqual(provider, models[0].provider_id)
                self.assertTrue(transports[provider].calls[0][1])
                self.assertNotIn("temporary-secret", repr(models))

    def test_openrouter_validation_checks_key_endpoint_and_selected_model(self):
        transport = DiscoveryTransport({"data": [{"id": "router/model"}]})
        discovery = provider_discoveries(transports={OPENROUTER: transport})[OPENROUTER]
        discovery.validate("temporary-secret", ModelId("router/model"))
        self.assertEqual(2, len(transport.calls))
        self.assertIn("/auth/key", transport.calls[0][0])
        self.assertIn("/models", transport.calls[1][0])


if __name__ == "__main__":
    unittest.main()
