import os
import sys
import threading
from pathlib import Path

from memory.secret_repository import SecretRepository
from memory.settings_repository import SettingsRepository, _canonical_assistant_name

def get_base_dir() -> Path:
    """Keep packaged state separate from read-only program resources."""
    if not getattr(sys, "frozen", False):
        return Path(__file__).resolve().parent.parent
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "XenoX"
    if sys.platform == "win32":
        env_key, fallback = "LOCALAPPDATA", Path.home() / "AppData" / "Local"
    else:
        env_key, fallback = "XDG_DATA_HOME", Path.home() / ".local" / "share"
    candidate = Path(os.environ.get(env_key, ""))
    return (candidate if candidate.is_absolute() else fallback) / "XenoX"


BASE_DIR    = get_base_dir()
CONFIG_DIR  = BASE_DIR / "config"
CONFIG_FILE = CONFIG_DIR / "xenox.json"
LEGACY_CONFIG_FILE = CONFIG_DIR / "api_keys.json"
SECRET_FILE = CONFIG_DIR / "secrets.json"
_migration_lock = threading.Lock()
_settings_lock = threading.RLock()
_secret_lock = threading.RLock()
_migration_attempted = False


def _repository() -> SettingsRepository:
    # Resolve the paths at call time so frozen builds and isolated tests can
    # substitute them without maintaining a second writer implementation.
    return SettingsRepository(CONFIG_FILE, LEGACY_CONFIG_FILE, lock=_settings_lock)


def _secrets() -> SecretRepository:
    return SecretRepository(SECRET_FILE, lock=_secret_lock)


def _migrate_embedded_secrets() -> None:
    """Copy provider keys first, verify them, then remove settings duplicates.

    Existing secret-store values always win.  A failure before verification
    leaves the old settings value untouched, making the migration recoverable
    and idempotent without ever logging credential material.
    """
    embedded = _repository().embedded_secrets()
    migrated: set[str] = set()
    for name, old_value in embedded.items():
        if not _secrets().has_secret(name):
            _secrets().set_secret(name, old_value)
        if _secrets().get_secret(name) is not None:
            migrated.add(name)
    _repository().remove_embedded_secrets(migrated)


def _ensure_secret_migration() -> bool:
    try:
        _migrate_embedded_secrets()
        return True
    except Exception as e:
        # Exception classes are useful diagnostics and cannot contain a key.
        print(f"[Config] Credential migration failed: {type(e).__name__}")
        return False

def ensure_config_dir() -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)

def migrate_legacy_config() -> bool:
    """Copy a valid legacy config into XenoX's canonical store exactly once.

    The legacy file is deliberately retained for rollback. Existing XenoX data
    is never overwritten, and values (including secrets) are never logged.
    """
    global _migration_attempted
    with _migration_lock:
        if _migration_attempted:
            return CONFIG_FILE.exists()
        _migration_attempted = True

        try:
            existed = CONFIG_FILE.exists()
            migrated = _repository().migrate_legacy()
            if migrated:
                _ensure_secret_migration()
            if migrated and not existed:
                print("[Config] Migrated legacy configuration to config/xenox.json; legacy retained.")
            return migrated
        except Exception as e:
            label = "XenoX configuration is invalid" if CONFIG_FILE.exists() else "Legacy configuration migration failed"
            print(f"[Config] {label}: {e}")
            return False

def config_exists() -> bool:
    migrate_legacy_config()
    return CONFIG_FILE.exists()

def save_api_keys(gemini_api_key: str) -> None:
    migrate_legacy_config()
    set_secret("gemini_api_key", gemini_api_key.strip())

def load_api_keys() -> dict:
    migrate_legacy_config()
    _ensure_secret_migration()
    if not CONFIG_FILE.exists():
        return {}
    try:
        return _repository().load_compatible_dict()
    except Exception as e:
        print(f"❌ Failed to load xenox.json: {e}")
        return {}

def get_gemini_key() -> str | None:
    try:
        return get_secret("gemini_api_key")
    except Exception as e:
        print(f"[Config] Credential load failed: {type(e).__name__}")
        return None


def get_secret(name: str) -> str | None:
    migrate_legacy_config()
    _ensure_secret_migration()
    return _secrets().get_secret(name)


def set_secret(name: str, value: str) -> None:
    _secrets().set_secret(name, value)


def delete_secret(name: str) -> bool:
    return _secrets().delete_secret(name)


def has_secret(name: str) -> bool:
    return _secrets().has_secret(name)

def is_configured() -> bool:
    key = get_gemini_key()
    return bool(key and len(key) > 15)


def get_assistant_name() -> str:
    """Return the configured assistant name, or 'XenoX' if not set."""
    return _canonical_assistant_name(load_api_keys().get("assistant_name"))


def get_user_name() -> str:
    """Return the configured user name for addressing."""
    return load_api_keys().get("user_name", "")


def save_assistant_config(assistant_name: str, user_name: str) -> None:
    """Persist assistant name and user name to config."""
    _patch_config(
        assistant_name=_canonical_assistant_name(assistant_name),
        user_name=user_name.strip(),
    )


# ── Assistant voice ──────────────────────────────────────────────────────────
# Gemini Live prebuilt voices. Names are proper nouns — identical in every
# language, so this list is safe to show verbatim in any locale.
AVAILABLE_VOICES = ["Charon", "Puck", "Kore", "Fenrir", "Aoede"]
DEFAULT_VOICE    = "Charon"


def get_voice() -> str:
    """Return the configured Live voice, falling back to the default if unset
    or if the stored value is not a voice we recognise."""
    v = load_api_keys().get("voice_name", DEFAULT_VOICE) or DEFAULT_VOICE
    return v if v in AVAILABLE_VOICES else DEFAULT_VOICE


def save_voice(voice_name: str) -> None:
    """Persist the chosen Live voice. Unknown names collapse to the default so a
    bad value can never reach the API and break the session."""
    v = (voice_name or "").strip()
    _patch_config(voice_name=v if v in AVAILABLE_VOICES else DEFAULT_VOICE)


def get_wake_word_enabled() -> bool:
    """Whether local wake-word gating is enabled."""
    return load_api_keys().get("wake_word_enabled", False)


def save_wake_word_enabled(enabled: bool) -> None:
    _patch_config(wake_word_enabled=bool(enabled))


def get_push_to_talk_enabled() -> bool:
    """Hold-a-key-to-speak. When on, the mic is closed unless the chord is held."""
    return load_api_keys().get("push_to_talk_enabled", False)


def save_push_to_talk_enabled(enabled: bool) -> None:
    _save_flag("push_to_talk_enabled", enabled)


# ── Live-session tuning ──────────────────────────────────────────────────────
# Everything here is optional and has a working default, so an untouched
# config behaves exactly like a configured one. Each value is also a way out:
# if a future model dislikes one of these, set it back and nothing else changes.

def get_thinking_enabled() -> bool:
    """Whether the Live model may spend tokens thinking before it answers.

    Off by default. A voice assistant is judged on how fast it starts talking,
    and the reasoning that actually needs deliberation in this app is delegated
    to the planning tools, which run on a separate non-Live model.
    """
    return bool(load_api_keys().get("thinking_enabled", False))


def save_thinking_enabled(enabled: bool) -> None:
    _save_flag("thinking_enabled", enabled)


def get_turn_tuning() -> dict:
    """How eagerly the server decides you have stopped speaking.

    OFF by default, and that default was earned. Cutting turns shorter looks
    like a free speed win and is not: proactive audio has to judge whether an
    utterance was even addressed to the assistant, and a turn clipped early
    gives it less to judge, so it stays quiet — and the reply to your first
    sentence only arrives once your second one has given it enough context.
    That reads as the assistant being a turn behind, which is far worse than
    the fraction of a second the tuning saves.

    Turn it on with "turn_tuning": {"enabled": true} if your own microphone and
    speaking pace suit it. `silence_ms` is the one that is felt: the pause the
    server sits through before accepting your turn is over.
    """
    cfg = load_api_keys().get("turn_tuning")
    cfg = cfg if isinstance(cfg, dict) else {}

    def _int(key, default, lo, hi):
        try:
            return max(lo, min(hi, int(cfg.get(key, default))))
        except (TypeError, ValueError):
            return default

    return {
        "enabled":    bool(cfg.get("enabled", False)),
        "silence_ms": _int("silence_ms", 550, 200, 3000),
        "prefix_ms":  _int("prefix_ms", 150, 0, 1000),
        # "high" = quicker to decide speech has ended.
        "end_sensitivity":   str(cfg.get("end_sensitivity", "high")).lower(),
        "start_sensitivity": str(cfg.get("start_sensitivity", "default")).lower(),
    }


def save_turn_tuning(values: dict) -> None:
    def merge(data: dict) -> None:
        cur = data.get("turn_tuning")
        cur = dict(cur) if isinstance(cur, dict) else {}
        cur.update(values or {})
        data["turn_tuning"] = cur

    _mutate_config(merge)


def get_proactive_checkins() -> bool:
    """Unsolicited check-ins require an explicit local setting."""
    return _repository().load().proactive_checkins


def get_proactive_audio_enabled() -> bool:
    """Whether the model gets to decide an utterance was not aimed at it and
    stay quiet.

    On by default — it is what stops the assistant answering the room. But it
    is also the first thing to switch off if replies ever seem to arrive a turn
    late: what looks like lag is usually the model having judged your previous
    sentence as not addressed to it, and only changing its mind once the next
    one arrives.
    """
    return bool(load_api_keys().get("proactive_audio", True))


def save_proactive_audio_enabled(enabled: bool) -> None:
    _save_flag("proactive_audio", enabled)


MEDIA_RESOLUTIONS = ("default", "low", "medium", "high")


def get_media_resolution() -> str:
    """How finely the model tokenises the screenshots it is
    sent. 'medium' keeps on-screen text readable at a fraction of the tokens a
    full-resolution frame costs; 'low' is cheaper still but starts losing small
    text, which is most of what screen captures are for."""
    v = str(load_api_keys().get("media_resolution", "medium")).strip().lower()
    return v if v in MEDIA_RESOLUTIONS else "medium"


def save_media_resolution(value: str) -> None:
    v = str(value or "").strip().lower()
    _save_flag("media_resolution", v if v in MEDIA_RESOLUTIONS else "medium")


def _save_flag(key: str, value) -> None:
    """Read-modify-write one key without disturbing the rest of the config."""
    _patch_config(**{key: bool(value) if isinstance(value, bool) else value})


# ── Audio devices ────────────────────────────────────────────────────────────
# Stored as device NAMES, not sounddevice indices. Indices shift every time a
# USB device is plugged in or removed, so a saved index silently starts pointing
# at a different microphone. The empty string means "system default", which is
# both the factory setting and what an unresolvable saved device falls back to —
# so unplugging a headset degrades to the built-in speakers instead of crashing.

def _patch_config(**fields) -> None:
    """Read-modify-write one or more keys in xenox.json.

    Every setter in this file open-coded this. Collapsing it here means a new
    setting is one line, and there is one place where a corrupt config file is
    handled instead of nine."""
    migrate_legacy_config()
    _repository().update(fields)


def _mutate_config(operation) -> None:
    """Run a compound settings update under the repository's shared lock."""
    migrate_legacy_config()
    _repository().mutate(operation)


def get_input_device() -> str:
    """Microphone device name, or '' for the system default."""
    return (load_api_keys().get("input_device", "") or "").strip()


def save_input_device(name: str) -> None:
    _patch_config(input_device=(name or "").strip())


def get_output_device() -> str:
    """Speaker device name, or '' for the system default."""
    return (load_api_keys().get("output_device", "") or "").strip()


def save_output_device(name: str) -> None:
    _patch_config(output_device=(name or "").strip())


def get_plugin_enabled(plugin_name: str) -> bool:
    """Plugins are enabled by default the moment they're discovered (opt-out model)."""
    return load_api_keys().get("plugins_enabled", {}).get(plugin_name, True)


# ── Per-plugin settings ("tokens" / connection details) ───────────────────────
# Generic store so a plugin can declare its own config fields (PLUGIN_SETTINGS)
# and the settings UI renders + persists them WITHOUT any core edit — keeping the
# drop-in model intact. Values live under plugin_config[<namespace>][<key>].
# A namespace defaults to the plugin name, but a suite of plugins (e.g. the
# several printer plugins) can share ONE namespace.
def get_plugin_config(namespace: str) -> dict:
    """All stored values for a namespace (empty dict if none set yet)."""
    cfg = load_api_keys().get("plugin_config")
    val = cfg.get(namespace) if isinstance(cfg, dict) else None
    return dict(val) if isinstance(val, dict) else {}


def get_plugin_setting(namespace: str, key: str, default=None):
    """A single value from a namespace, or `default` if unset."""
    return get_plugin_config(namespace).get(key, default)


def save_plugin_config(namespace: str, values: dict) -> None:
    """Merge `values` into a namespace's stored config (read-modify-write, like
    every other helper here). Only the provided keys are touched."""
    def merge(data: dict) -> None:
        pc = data.get("plugin_config")
        if not isinstance(pc, dict):
            pc = {}
        cur = pc.get(namespace)
        if not isinstance(cur, dict):
            cur = {}
        cur.update(values)
        pc[namespace] = cur
        data["plugin_config"] = pc

    _mutate_config(merge)


def save_plugin_enabled(plugin_name: str, enabled: bool) -> None:
    def merge(data: dict) -> None:
        plugins_cfg = data.get("plugins_enabled")
        if not isinstance(plugins_cfg, dict):
            plugins_cfg = {}
        plugins_cfg[plugin_name] = enabled
        data["plugins_enabled"] = plugins_cfg

    _mutate_config(merge)


# Migrate before modules with historical direct-path readers are imported.
migrate_legacy_config()
