import platform as _platform
import subprocess as _subprocess

# ── Nuclear: force CREATE_NO_WINDOW on EVERY subprocess call on Windows ───────
# This patches Popen itself, so no per-file flag is needed anywhere.
if _platform.system() == "Windows":
    _OrigPopen = _subprocess.Popen

    class _Popen(_OrigPopen):
        def __init__(self, args, **kw):
            kw["creationflags"] = kw.get("creationflags", 0) | _subprocess.CREATE_NO_WINDOW
            kw.pop("startupinfo", None)   # drop any stale/shared STARTUPINFO
            super().__init__(args, **                       kw)

    _subprocess.Popen = _Popen


# ── Console must survive non-UTF-8 code pages ────────────────────────────────
# Every status line in this file carries an emoji, and on a legacy Windows
# console the active code page is the system one — cp1254 in Turkey, cp1251 in
# Russia, cp932 in Japan. Printing an emoji there raises UnicodeEncodeError, and
# because most of these prints sit inside the receive loop it takes the session
# down on startup. Reconfiguring to UTF-8 with a replacement fallback costs
# nothing and makes the app launch the same way in every locale.
import sys as _sys

for _stream in ("stdout", "stderr"):
    try:
        _s = getattr(_sys, _stream, None)
        if _s is not None and hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass          # pythonw / redirected pipes / anything exotic — never fatal

# ─────────────────────────────────────────────────────────────────────────────

import asyncio
import logging
import os
import re
import threading
import time
import json
import sys
import traceback
from datetime import datetime
from pathlib import Path

import sounddevice as sd
import numpy as np
from google import genai
from google.genai import types
from ui import XenoXUI
from memory.memory_manager import (
    load_memory, update_memory, format_memory_for_prompt,
    search_memory, set_trim_notifier,
)

# The file-backed tools (open_app, web_search, browser_control, …) are no longer
# imported or declared here — they self-describe via a TOOL dict in their own
# actions/*.py file and are auto-discovered by core.action_loader at startup.
# Only tools that are tied to live-session state stay inline in this file
# (screen_process, save_memory, manage_monitor, shutdown_xenox, system_status).
from actions.screen_processor  import _capture_screen
from actions.system_monitor    import SystemMonitor, get_system_status
from actions.proactive         import ProactiveEngine
from actions.background_monitor import (
    add_monitor, remove_monitor, list_monitors, check_all as monitor_check_all,
)
from memory.config_manager     import (
    CONFIG_FILE, load_api_keys,
    get_gemini_key,
    get_media_resolution, get_proactive_audio_enabled, get_proactive_checkins,
    get_push_to_talk_enabled, get_thinking_enabled, get_turn_tuning, get_voice,
    get_wake_word_enabled, save_wake_word_enabled,    get_input_device, get_output_device,
)
from core.plugin_loader        import discover_plugins
from core                      import undo as undo_stack
from core                      import confirm as confirm_gate, tool_policy, execution
from core                      import audio_devices
from core.action_loader        import discover_actions
from core.echo                 import EchoGuard
from core.prompt_context       import PromptContextBuilder
from core.runtime_events       import XenoXUIRuntimeEventsAdapter
from core.runtime_lifetime     import SessionTaskRegistration, register_session_tasks
from core.session_controller   import SessionController
from core.audio_playback       import AudioPlaybackService
from core.task_owner           import OwnedTasks
from core.viseme               import VisemeStream
from core.wake_word            import (
    WakeWordDetector, is_ready as wake_is_ready, install_and_download as wake_install,
)
from devices.pairing           import GatewayPairingClient
from devices.qr_pairing        import encode_qr_pairing_payload


logger = logging.getLogger(__name__)
from devices.bootstrap         import get_device_manager, register_gateway_record
from devices.models            import ConnectionState
from devices.endpoint          import EndpointPreparationError, EndpointStage, GatewayEndpointManager

# How long the assistant stays awake with no user speech before it auto-sleeps
# again (wake-word mode only).
WAKE_SLEEP_TIMEOUT = 120.0   # seconds (2 minutes)

def get_base_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent

BASE_DIR        = get_base_dir()
API_CONFIG_PATH = CONFIG_FILE
PROMPT_PATH     = Path(__file__).resolve().parent / "core" / "prompt.txt"
LIVE_MODEL          = "models/gemini-3.1-flash-live-preview"
CHANNELS            = 1
SEND_SAMPLE_RATE    = 16000 
RECEIVE_SAMPLE_RATE = 24000
CHUNK_SIZE          = 1024

# RMS below which 16-bit PCM is treated as room silence; above _LEVEL_FULL it
# reads as a full-height waveform. Tuned so ordinary speech lands mid-range and
# the bars still move for a quiet talker — language- and device-independent.
_LEVEL_FLOOR = 60.0
_LEVEL_FULL  = 2600.0


def _pcm_level(samples) -> float:
    """Map a block of int16 PCM samples to a 0.0–1.0 loudness level for the HUD
    waveform. Returns 0.0 on empty/invalid input so it can never raise."""
    try:
        x = np.asarray(samples, dtype=np.float32)
        if x.size == 0:
            return 0.0
        rms = float(np.sqrt(np.mean(x * x)))
    except Exception:
        return 0.0
    if rms <= _LEVEL_FLOOR:
        return 0.0
    return min(1.0, (rms - _LEVEL_FLOOR) / (_LEVEL_FULL - _LEVEL_FLOOR))


# ── Viseme extraction ─────────────────────────────────────────────────────────
# Fine-grained 20 ms speech frames preserve the existing audio/viseme signal
# used by the abstract orb. No transcript alignment or language assumption is
# required for its level-reactive motion.
#
# Two numbers come out. Openness tracks the first formant — F1 climbs as the jaw
# drops, so /a/ reads open and /i/ or /u/ read closed. Width tracks the second —
# F2 is high for spread vowels (/i/, /e/) and low for rounded ones (/u/, /o/).
# Extra time beyond the device's reported output latency before the microphone
# is trusted again: covers room decay and the speaker's own settling.
_TAIL_MARGIN = 0.25

_VIS_WIN = 1024        # ~43 ms analysis window at 24 kHz: enough for formants
_VIS_HOP = 480         # 20 ms between frames, i.e. 50 shapes a second

# Delay from handing the first bytes of a reply to an already-running output
# stream to hearing them: one callback period, plus whatever the DAC adds.
_FIRST_SOUND = CHUNK_SIZE / RECEIVE_SAMPLE_RATE      # ~43 ms
# How far past the device's own buffer the mouth's timeline may drift before it
# is re-anchored. The buffer is the hard limit on how much audio can be queued
# ahead, so anything beyond it plus a margin for clock error is impossible.
_CURSOR_SLACK = 0.15

# Erring early is the safe direction. A viewer tolerates a mouth that moves
# slightly before the sound far better than one that moves after it — the
# broadcast limits are about 45 ms of lag against 125 ms of lead — so where
# this is uncertain it is biased to lead.


def _pcm_visemes(samples, sr: int = 24000):
    """Slice a PCM block into (level, openness, width) frames, one per 20 ms.

    Returns [] on anything unexpected — the mouth falls back to loudness-only
    articulation rather than the caller having to handle an error.
    """
    try:
        x = np.asarray(samples, dtype=np.float32)
        if x.size < _VIS_WIN:
            return []
        win = np.hanning(_VIS_WIN).astype(np.float32)
        freqs = np.fft.rfftfreq(_VIS_WIN, 1.0 / sr)
        b_f1_lo = (freqs >= 150) & (freqs < 450)     # F1 of close vowels
        b_f1_hi = (freqs >= 450) & (freqs < 1100)    # F1 of open vowels
        b_f2_bk = (freqs >= 600) & (freqs < 1300)    # F2 of rounded vowels
        b_f2_fr = (freqs >= 1700) & (freqs < 3200)   # F2 of spread vowels
        b_hiss = (freqs >= 3800) & (freqs < 8000)    # fricatives

        # One frame per hop across the *whole* block. Stepping only while a full
        # window fits stopped 1024 - 480 samples short of the end, so a 200 ms
        # batch yielded 160 ms of schedule: the mouth ran out of frames before
        # the audio ran out of sound, and each batch no longer lined up with the
        # end of the one before it. Losing 20 % of every batch is most of why
        # the mouth did not track the words.
        out = []
        for start in range(0, x.size, _VIS_HOP):
            # The level gates closures, so it is measured over exactly this
            # 20 ms and never looks ahead. The spectrum needs a longer window
            # to resolve formants and may be short-filled at the very end.
            level = _pcm_level(x[start:start + _VIS_HOP])
            seg = x[start:start + _VIS_WIN]
            if seg.size < _VIS_WIN:
                seg = np.concatenate([seg, np.zeros(_VIS_WIN - seg.size,
                                                    dtype=np.float32)])
            if level <= 0.0:
                out.append((0.0, 0.0, 0.0))
                continue
            mag = np.abs(np.fft.rfft((seg - seg.mean()) * win))
            f1l, f1h = float(mag[b_f1_lo].sum()), float(mag[b_f1_hi].sum())
            f2b, f2f = float(mag[b_f2_bk].sum()), float(mag[b_f2_fr].sum())
            hiss = float(mag[b_hiss].sum())

            openness = f1h / (f1l + f1h + 1e-6)
            width = (f2f - f2b) / (f2f + f2b + 1e-6)
            # A wide-open jaw physically cannot purse, so openness damps width.
            # /a/ has a low enough F2 to read as "rounded" on the bands alone;
            # letting openness suppress the width term is what keeps an open
            # vowel from pursing.
            width *= (1.0 - openness) ** 0.8
            # Fricatives are formed with a nearly closed mouth.
            h = hiss / (f1l + f1h + f2b + f2f + hiss + 1e-6)
            openness *= 1.0 - 0.65 * min(1.0, h * 2.5)
            out.append((level,
                        float(min(1.0, max(0.0, openness))),
                        float(min(1.0, max(-1.0, width)))))
        return out
    except Exception:
        return []


def _get_api_key() -> str:
    return get_gemini_key() or ""


def _load_system_prompt() -> str:
    try:
        return PROMPT_PATH.read_text(encoding="utf-8")
    except Exception:
        return (
            "You are XenoX, a private personal AI assistant. "
            "Be concise, direct, and always use the provided tools to complete tasks. "
            "Never simulate or guess results — always call the appropriate tool."
        )

_CTRL_RE = re.compile(r"<ctrl\d+>", re.IGNORECASE)

# Transcript chunks shorter than this may legitimately repeat ("evet, evet"),
# so only longer ones are treated as duplicates.
_REPEAT_MIN = 12


def _is_repeat_chunk(txt: str, buf: list) -> bool:
    """True if this transcript chunk has already been seen this turn.

    Guards against the API re-sending the tail of a response across the several
    turn_completes a tool-using turn produces.
    """
    if len(txt) < _REPEAT_MIN:
        return bool(buf) and txt == buf[-1]
    joined = " ".join(buf)
    return txt in joined

def _clean_transcript(text: str) -> str:    
    text = _CTRL_RE.sub("", text)
    text = re.sub(r"[\x00-\x08\x0b-\x1f]", "", text)
    return text.strip()

TOOL_DECLARATIONS = [
    # ── Inline tools ─────────────────────────────────────────────────────────
    # These stay here (rather than in an actions/*.py TOOL dict) because their
    # handling is woven into live-session state — screen capture/injection,
    # memory writes, the monitor engine, and shutdown. All other
    # tools live in their own action file and are auto-discovered by
    # core.action_loader (see the legacy runtime coordinator constructor).
    {
        "name": "system_status",
        "description": (
            "Returns real-time system metrics: CPU usage, RAM, GPU load, CPU temperature, "
            "uptime, and process count. Use when the user asks about computer performance, "
            "temperature, memory, or resource usage."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {},
        }
    },
    {
        "name": "screen_process",
        "description": (
            "Captures a screen image and lets you analyze it. "
            "MUST be called when user asks what is on screen, what you see, "
            "or analyze my screen. "
            "You have NO visual ability without this tool. "
            "After the image is captured it is sent directly to you — describe what you see and answer the user's question."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "text":  {"type": "STRING", "description": "The question or instruction about the captured image"}
            },
            "required": ["text"]
        }
    },
    {
        "name": "manage_monitor",
        "description": (
            "Add, remove, or list background monitoring topics. "
            "XenoX checks these topics once a day and alerts the user when there is a new development. "
            "Use 'add' when the user says 'monitor X', 'track X', 'follow X'. "
            "Use 'remove' when the user says 'stop monitoring X'. "
            "Use 'list' when the user asks what is being monitored. "
            "Do NOT add crypto, financial, or trading topics."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type":        "STRING",
                    "description": "add | remove | list",
                },
                "topic": {
                    "type":        "STRING",
                    "description": "Topic to monitor or stop monitoring (e.g. 'space exploration', 'AI news')",
                },
            },
            "required": ["action"],
        },
    },
    {
        "name": "shutdown_xenox",
        "description": (
            "Shuts down the assistant completely. "
            "Call this when the user expresses intent to end the conversation, "
            "close the assistant, say goodbye, or stop XenoX. "
            "The user can say this in ANY language."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {},
        }
    },
    {
        "name": "save_memory",
        "description": (
            "Save an important personal fact about the user to long-term memory. "
            "Call this silently whenever the user reveals something worth remembering: "
            "name, age, city, job, preferences, hobbies, relationships, projects, or future plans. "
            "Do NOT call for: weather, reminders, searches, or one-time commands. "
            "Do NOT announce that you are saving — just call it silently. "
            "Values must be in English regardless of the conversation language."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "category": {
                    "type": "STRING",
                    "description": (
                        "identity — name, age, birthday, city, job, language, nationality | "
                        "preferences — favorite food/color/music/film/game/sport, hobbies | "
                        "projects — active projects, goals, things being built | "
                        "relationships — friends, family, partner, colleagues | "
                        "wishes — future plans, things to buy, travel dreams | "
                        "notes — habits, schedule, anything else worth remembering"
                    )
                },
                "key":   {"type": "STRING", "description": "Short snake_case key (e.g. name, favorite_food, sister_name)"},
                "value": {"type": "STRING", "description": "Concise value in English (e.g. Alex, pizza, older sister)"},
            },
            "required": ["category", "key", "value"]
        }
    },
    {
        "name": "recall_memory",
        "description": (
            "Look up a fact you have stored about the user but which is NOT in "
            "the memory block of your system prompt. "
            "The prompt lists the keys it did not have room for under "
            "'[ALSO REMEMBERED]' — if the user asks about anything named there, "
            "call this FIRST. "
            "Also call it before saying you do not know something personal, and "
            "when the user asks what you remember about them (leave query empty "
            "for everything). "
            "This is a local file search: it is instant and costs nothing."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {
                    "type": "STRING",
                    "description": (
                        "Keyword to search for — a name, a topic, a category "
                        "(e.g. 'ayse', 'coffee', 'projects'). "
                        "Leave empty to list everything stored."
                    ),
                },
            },
            "required": [],
        },
    },
    {
        "name": "undo",
        "description": (
            "Reverse the last change YOU made to this computer — a file you "
            "moved, renamed, created or wrote, or a setting you changed such as "
            "volume, brightness, dark mode or WiFi. "
            "Call this whenever the user says undo, revert, take it back, put it "
            "back, cancel that, or tells you that you did the wrong thing, in ANY "
            "language. "
            "Use action='list' when they ask what can be undone. "
            "This only covers your own actions — it is not the Ctrl+Z of whatever "
            "application is on screen (that is computer_settings with action 'undo')."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "undo (default) — reverse the last change | list — show what can be undone",
                },
            },
            "required": [],
        },
    },
]

class _ReconnectSignal(Exception):
    """Raised inside the session TaskGroup to force a clean, voluntary reconnect
    (e.g. the user picked a new voice — the voice is fixed at connect time, so
    the session must be rebuilt).

    Carries `keep_context`: True for an ordinary rebuild, where the stored
    resumption handle is replayed and the conversation continues; False when the
    new session must genuinely start clean (see the voice-change note in
    _on_voice_change)."""

    def __init__(self, keep_context: bool = True):
        super().__init__()
        self.keep_context = keep_context


class _ShutdownSignal(Exception):
    """Raised by the session shutdown watcher to unwind the active TaskGroup."""


def _is_reconnect_signal(exc: BaseException) -> bool:
    """True if `exc` is a _ReconnectSignal, or a(n) (Base)ExceptionGroup that
    wraps one — TaskGroup bundles child exceptions into a group."""
    if isinstance(exc, _ReconnectSignal):
        return True
    if isinstance(exc, BaseExceptionGroup):
        return any(_is_reconnect_signal(sub) for sub in exc.exceptions)
    return False


def _is_shutdown_signal(exc: BaseException) -> bool:
    if isinstance(exc, _ShutdownSignal):
        return True
    if isinstance(exc, BaseExceptionGroup):
        return any(_is_shutdown_signal(sub) for sub in exc.exceptions)
    return False


def _keep_context_of(exc: BaseException) -> bool:
    """Read `keep_context` off a reconnect signal, unwrapping the group the
    TaskGroup put it in. Defaults to True: an unexpected shape must not silently
    wipe the conversation."""
    if isinstance(exc, _ReconnectSignal):
        return getattr(exc, "keep_context", True)
    if isinstance(exc, BaseExceptionGroup):
        for sub in exc.exceptions:
            if _is_reconnect_signal(sub):
                return _keep_context_of(sub)
    return True


class XenoXLive:
    def __init__(self, ui: XenoXUI):
        self.ui             = ui
        self.events         = XenoXUIRuntimeEventsAdapter(ui)
        self._session_controller = SessionController()
        self._application_tasks = OwnedTasks("application", print)
        self._session_tasks: OwnedTasks | None = None
        self._shutdown_event: asyncio.Event | None = None
        self._shutdown_requested = False
        self._cancel_epoch = 0
        self._seen_tool_ids = {}
        self._active_stop = threading.Event()
        try:
            self._journal = execution.Journal(CONFIG_FILE.parent / "operations.sqlite")
            outstanding = self._journal.outstanding()
            if outstanding:
                self.events.write_log("RECOVERY: Review unfinished steps in Activity before retrying. Nothing replayed.")
                for batch, step, name, state in reversed(outstanding):
                    self.events.write_log(f"RECOVERY: {batch[:8]} step {step + 1} {name} · {state}")
        except Exception:
            self._journal = None
            self.events.write_log("ERR: Operation history unavailable. Tool execution disabled.")
        self._gateway_endpoint = GatewayEndpointManager()
        self._playback_service = AudioPlaybackService(
            self._open_output_stream, audio_devices.resolve, get_output_device,
            self.events.write_log, print,
        )
        self._asst_name     = "XenoX"   # updated each session from config
        self.session              = None
        self.audio_in_queue       = None
        self.out_queue            = None
        self._loop                     = None
        self._is_speaking         = False
        self._speaking_lock       = threading.Lock()
        self._pending_vision       = None    # (img_bytes, mime_type, question) to inject after tool response
        self._vision_last_time     = 0.0     # monotonic time of last screen_process call (cooldown guard)
        self._vision_busy          = False   # True while a vision capture/inject cycle is in flight
        self._interrupted          = False   # True while draining audio after user interrupt
        # Existing transcript/audio viseme stream. The UI consumes its energy
        # as abstract orb motion; it is not tied to a character or face.
        self._visemes              = VisemeStream()
        self._last_out_logged      = ""      # de-dupes a re-sent transcript tail
        # Push-to-talk
        self._ptt_enabled          = False
        self._ptt_held             = False
        self._ptt                  = None    # core.hotkey.PushToTalk
        self._out_level            = 0.0     # level of the audio being played right now
        self._echo                 = EchoGuard()
        # `stream.write()` returns when the buffer accepts the audio, not when the
        # speaker has finished with it, so sound is still in the room after the
        # speaking flag drops. Streaming the microphone during that gap is how an
        # assistant ends up answering itself. Measured from the device rather than
        # guessed; see _play_audio.
        self._out_latency          = 0.20    # seconds, replaced with the real value
        self._tail_until           = 0.0     # monotonic time the echo tail expires
        # Wall-clock time at which the audio written next will begin to sound.
        # The mouth is scheduled against this, never against "now": batches are
        # handed to the device far faster than they play, so "now" ran the lips
        # ahead of the words and cut every schedule short. 0 = nothing playing.
        self._play_cursor          = 0.0
        self.ui.on_push_to_talk   = self.set_push_to_talk
        self.ui.ptt_hold          = self._on_ptt
        self.ui.on_text_command   = self._on_text_command
        self.ui.on_android_pairing_clicked = self._start_android_pairing
        self.ui.on_android_pairing_cancel = self._gateway_endpoint.cancel
        self.ui.on_android_pairing_status = self._android_pairing_status
        self.ui.on_android_pairing_approve = self._approve_android_pairing
        self.ui.on_interrupt      = self.interrupt
        self.ui.on_voice_change   = self._on_voice_change     # voice picker → rebuild session
        self.ui.on_audio_device_change = self._on_audio_device_change
        self._reconnect_event: asyncio.Event | None = None
        self._reconnect_keep = True   # False → next rebuild drops the resumption handle

        # ── Session resumption ─────────────────────────────────────────
        # The server issues a resumption handle every few seconds and reissues
        # it as the conversation moves on. Before this, session_resumption was
        # switched ON in the config and the update was never read, so the handle
        # was thrown away and EVERY reconnect — a dropped packet, a voice change,
        # switching microphone — started an empty session. "Unlimited sessions"
        # leaked through exactly this hole.
        #
        # Deliberately in RAM only, never written to disk. A fresh launch starts
        # a new conversation; reconnects within this runtime retain continuity.
        self._resume_handle: str | None = None
        self._turn_done_event: asyncio.Event | None = None
        self._sys_monitor      = SystemMonitor()  # persistent cooldown state
        self._proactive        = ProactiveEngine()
        self._last_user_speech = time.monotonic()  # updated on every user utterance
        self._session_log: list[str] = []          # recent turns for proactive context

        self._enhanced_live = True  # proactive audio; auto-disabled if the server rejects it
        self._tuned_live    = True  # turn-taking / media / thinking knobs; same fallback

        _base_dir = Path(__file__).resolve().parent
        _inline_names = {t["name"] for t in TOOL_DECLARATIONS}

        # File-backed tools: every actions/*.py with a TOOL dict, discovered the
        # same way plugins are. Reserved names = the inline tools above, so an
        # action can never shadow one.
        self._action_registry = discover_actions(
            actions_dir=_base_dir / "actions",
            reserved_names=_inline_names,
            logger=lambda msg: print(f"[Actions] {msg}"),
        )

        # Plugins must not collide with either an inline tool or a discovered action.
        _core_names = _inline_names | self._action_registry.names()
        self._plugin_registry = discover_plugins(
            plugins_dir=_base_dir / "plugins",
            core_tool_names=_core_names,
            # Console gets the full boot transcript; the activity log gets only
            # what the user has to know about. Every plugin loading correctly is
            # the expected case and does not belong in their conversation.
            logger=lambda msg: print(f"[Plugins] {msg}"),
            notify=lambda msg: self.events.write_log(f"SYS: {msg}"),
        )
        self.ui.get_plugins = self._plugin_registry.list_for_ui
        self.ui.get_plugin_settings = self._plugin_registry.settings_schemas  # ⚙ settings tab
        _available_plugins = sum(
            1 for plugin in self._plugin_registry.list_for_ui()
            if plugin.get("valid") and plugin.get("enabled")
        )
        _set_tool_count = getattr(self.ui, "set_tool_count", None)
        if callable(_set_tool_count):
            _set_tool_count(len(set(_core_names) - tool_policy.DISABLED) + _available_plugins)
        self.ui.request_say = self.plugin_say   # plugins: mid-task speech channel

        # ── Wake word ────────────────────────────────────────────────────────
        # _awake gates the mic (see _listen_audio) and the background speakers.
        # It is True whenever wake word is OFF, so default behaviour is unchanged.
        self._wake_enabled     = get_wake_word_enabled()
        self._awake            = not self._wake_enabled
        self._wake_detector: WakeWordDetector | None = None
        self._wake_sleep_timeout = WAKE_SLEEP_TIMEOUT

        # Restore the saved push-to-talk preference. Doing it here rather than
        # in __init__ means the hotkey thread only exists once there is a
        # session to talk to.
        if get_push_to_talk_enabled():
            try:
                self.set_push_to_talk(True)
            except Exception as e:
                print(f"[XenoX] ⚠ Push-to-talk unavailable: {e}")
        # UI control surface for the Wake Word settings section.
        self.ui.wake_is_ready    = wake_is_ready          # () -> bool
        self.ui.wake_get_state   = self._wake_state       # () -> dict
        self.ui.on_wake_toggle   = self._ui_wake_toggle   # (enable: bool) -> str
        self.ui.on_wake_manual   = self._ui_wake_manual   # () -> toggle awake/asleep
        self.ui.on_wake_install  = self._ui_wake_install  # () -> (ok, msg)

    # ── Wake word: state machine ─────────────────────────────────────────────

    def _wake_state(self) -> dict:
        # A loaded, running detector is definitively ready; otherwise fall back
        # to the cheap on-disk model-file check (no Model construction).
        ready = bool(self._wake_detector and self._wake_detector.ready) or wake_is_ready()
        return {"enabled": self._wake_enabled, "awake": self._awake, "ready": ready}

    def _ensure_wake_detector(self) -> bool:
        """Load the detector once (model loads on first start). Idempotent."""
        if self._wake_detector is None:
            self._wake_detector = WakeWordDetector(
                on_detect=self._on_wake_detected,
                logger=lambda m: print(f"[Wake] {m}"),
                notify=lambda m: self.events.write_log(f"SYS: {m}"),
            )
        if not self._wake_detector.ready:
            return self._wake_detector.start()
        return True

    def _on_wake_detected(self) -> None:
        """Called from the detector thread when the configured wake phrase is heard."""
        self.wake(reason="wake word")

    def wake(self, reason: str = "wake word") -> None:
        if self._awake:
            return
        self._awake = True
        self._last_user_speech = time.monotonic()   # start the auto-sleep clock now
        if not self.ui.muted:
            self.events.set_state("LISTENING")
        self.events.write_log(f"SYS: Awake — {reason}.")

    def sleep(self, reason: str = "timeout") -> None:
        if not self._awake:
            return
        self._awake = False
        self.set_speaking(False)
        self.events.set_state("SLEEPING")
        self.events.write_log(f"SYS: Sleeping — {reason}. Use the configured wake phrase to wake me.")

    async def _run_sleep_watch(self) -> None:
        """Auto-sleep after the configured silence window (wake-word mode only)."""
        while True:
            await asyncio.sleep(5)
            if not self._wake_enabled or not self._awake:
                continue
            with self._speaking_lock:
                speaking = self._is_speaking
            if speaking:
                continue
            if (time.monotonic() - self._last_user_speech) > self._wake_sleep_timeout:
                self.sleep(reason="no speech for 2 minutes")

    # ── Wake word: UI callbacks (called from the Qt thread) ──────────────────

    def _ui_wake_toggle(self, enable: bool) -> str:
        """Enable/disable wake word from the settings UI. Returns a status token:
        'enabled' | 'disabled' | 'need_download'."""
        if enable:
            if not wake_is_ready():
                return "need_download"
            self._wake_enabled = True
            save_wake_word_enabled(True)
            self._ensure_wake_detector()
            self.sleep(reason="wake word enabled")
            return "enabled"
        else:
            self._wake_enabled = False
            save_wake_word_enabled(False)
            self.wake(reason="wake word disabled")
            return "disabled"

    def _ui_wake_manual(self) -> None:
        """Manual sleep/wake button in the UI."""
        if not self._wake_enabled:
            return
        if self._awake:
            self.sleep(reason="you tapped sleep")
        else:
            self.wake(reason="you tapped wake")

    def _ui_wake_install(self) -> tuple[bool, str]:
        """Download openwakeword + the model (runs in a UI worker thread)."""
        # Triggered by the user pressing the button, so its progress is exactly
        # what they are waiting to see.
        return wake_install(logger=lambda m: print(f"[Wake] {m}"),
                            notify=lambda m: self.events.write_log(f"SYS: {m}"))

    def plugin_say(self, instruction: str) -> None:
        """
        Thread-safe speech channel for plugins: lets a plugin ask XenoX to
        say something short WHILE its run() is still executing (plugins block
        their executor thread, so they can't speak through the tool response
        until they finish). The instruction is injected into the Live session
        exactly like a proactive check-in; Gemini phrases it naturally in the
        user's language. Silently a no-op when no session is connected.
        """
        loop = getattr(self, "_loop", None)
        if not loop or not self.session:
            return

        async def _say():
            try:
                await self.session.send_client_content(
                    turns={"role": "user", "parts": [{"text": instruction}]},
                    turn_complete=True,
                )
            except Exception as e:
                print(f"[PluginSay] {e}")

        try:
            asyncio.run_coroutine_threadsafe(_say(), loop)
        except Exception as e:
            print(f"[PluginSay] {e}")

    def request_reconnect(self, keep_context: bool = True, reason: str = ""):
        """Thread-safe: ask the run loop to tear down and rebuild the Live
        session. Called from the Qt thread. No-op until the async loop and
        reconnect event exist.

        `keep_context=False` drops the resumption handle so the new session
        starts empty — only for changes the server cannot apply to a resumed
        session."""
        loop = getattr(self, "_loop", None)
        ev   = self._reconnect_event
        self._reconnect_keep   = keep_context
        self._reconnect_reason = reason
        if loop and ev is not None:
            loop.call_soon_threadsafe(ev.set)

    def request_shutdown(self) -> None:
        """Thread-safe application stop request, normally called by Qt shutdown."""
        self._shutdown_requested = True
        self._active_stop.set()
        confirm_gate.cancel_pending()
        loop = self._loop
        event = self._shutdown_event
        if loop and event is not None:
            loop.call_soon_threadsafe(event.set)

    def _spawn_application_task(self, awaitable, *, name: str):
        return self._application_tasks.create(awaitable, name=name)

    def _spawn_session_task(self, awaitable, *, name: str):
        owner = self._session_tasks
        if owner is None:
            if asyncio.iscoroutine(awaitable):
                awaitable.close()
            raise RuntimeError("no active session task owner")
        return owner.create(awaitable, name=name)

    async def _watch_shutdown(self) -> None:
        assert self._shutdown_event is not None
        await self._shutdown_event.wait()
        raise _ShutdownSignal()

    def _on_voice_change(self):
        """Voice picker applied.

        The voice is baked into the session at connect time, so a rebuild is
        required. It is rebuilt WITHOUT the resumption handle on purpose:
        resuming restores the server's own session state, and the safe reading
        is that it restores the voice with it — which would make the picker
        appear to do nothing. Losing context here is acceptable because changing
        voice is a deliberate, rare act; losing it on a dropped packet was not."""
        self.request_reconnect(keep_context=False, reason="new voice")

    def _on_audio_device_change(self):
        """Microphone or speaker changed. Both streams are opened inside the
        session TaskGroup, so they can only be re-opened by rebuilding it —
        but the conversation is kept, which is the whole reason resumption
        landed before this feature did."""
        self.request_reconnect(keep_context=True, reason="audio device")

    async def _watch_reconnect(self):
        """Session-scoped task: when a voluntary reconnect is requested, raise a
        signal that unwinds the TaskGroup so the run loop rebuilds the session."""
        assert self._reconnect_event is not None
        await self._reconnect_event.wait()
        self._reconnect_event.clear()
        keep   = self._reconnect_keep
        reason = getattr(self, "_reconnect_reason", "") or "settings"
        self.events.write_log(
            f"SYS: Applying {reason} — reconnecting"
            + ("..." if keep else " (starting a fresh conversation)...")
        )
        raise _ReconnectSignal(keep_context=keep)

    def _gateway_pairing_client(self, gateway_url: str) -> GatewayPairingClient:
        """Construct the existing administrator-authenticated gateway client.

        The desktop administrator token stays in the process environment.  It
        is used only for start/status/approval and is never included in the QR
        bootstrap payload or presented to Android.
        """
        return self._gateway_endpoint.pairing_client(gateway_url)

    def _start_android_pairing(self, gateway_url: str = "", progress=None) -> dict:
        """Start existing gateway pairing and encode its ephemeral claim data."""
        # A URL supplied by the Manual Android Connection dialog is already the
        # public gateway endpoint.  It must go straight to the existing pairing
        # API; endpoint preparation owns automatic/local tunnel creation only.
        gateway_url = gateway_url.strip().rstrip("/")
        manual_gateway_url = bool(gateway_url)
        if not manual_gateway_url:
            gateway_url = self._gateway_endpoint.ensure_reachable(
                fresh_quick_tunnel=not bool(os.getenv("XENOX_GATEWAY_URL", "").strip()), progress=progress
            ).gateway_url
        if progress:
            progress("Creating pairing session")
        logger.info("Android pairing: pairing session creation begins")
        try:
            client = self._gateway_pairing_client(gateway_url)
            pairing = client.start()
        except Exception as exc:
            reason = (
                "The direct pairing request to this gateway failed."
                if manual_gateway_url
                else "XenoX could not authenticate the pairing request."
            )
            raise EndpointPreparationError(
                EndpointStage.PAIRING_AUTHENTICATION,
                reason,
                detail=type(exc).__name__, endpoint=gateway_url,
            ) from None
        if progress:
            progress("Pairing session created")
        logger.info("Android pairing: pairing session created: %s", pairing["pairingId"])
        logger.info("Android pairing: QR generation begins")
        payload = encode_qr_pairing_payload(client.gateway_url, pairing)
        logger.info("Android pairing: QR generation succeeded")
        return {
            "gatewayUrl": client.gateway_url,
            "pairingId": pairing["pairingId"],
            "code": pairing["code"],
            "payload": payload,
        }

    def _android_pairing_status(self, gateway_url: str, pairing_id: str) -> dict:
        status = self._gateway_pairing_client(gateway_url).status(pairing_id)
        device_id = status.get("deviceId")
        if device_id:
            device = get_device_manager().get_device(str(device_id))
            status["deviceConnected"] = bool(
                device and device.connection_state is ConnectionState.CONNECTED
            )
        return status

    def _approve_android_pairing(self, gateway_url: str, pairing_id: str) -> dict:
        try:
            record = self._gateway_pairing_client(gateway_url).approve(pairing_id)
        except Exception as exc:
            raise EndpointPreparationError(
                EndpointStage.PAIRING_APPROVAL,
                "XenoX could not approve this device.",
                detail=type(exc).__name__, endpoint=gateway_url,
            ) from None
        register_gateway_record(record)
        return {"deviceId": record.device_id, "deviceName": record.name}

    def _on_text_command(self, text: str):
        if not self._loop or not self.session:
            return
        # Respect wake-word sleep: a typed command must not be answered while
        # asleep either (the sleep gate is not just for the mic). Wake first with
        # the configured wake phrase or the WAKE NOW button.
        if self._wake_enabled and not self._awake:
            self.events.write_log("SYS: I'm asleep — use the wake phrase or tap WAKE NOW first.")
            return
        asyncio.run_coroutine_threadsafe(
            self.session.send_client_content(
                turns={"role": "user", "parts": [{"text": text}]},
                turn_complete=True
            ),
            self._loop
        )
        return True  # queued only, not a verified action

    def _tail_active(self) -> bool:
        """True while the speakers may still be finishing our last sentence."""
        return time.monotonic() < self._tail_until

    def set_speaking(self, value: bool):
        with self._speaking_lock:
            self._is_speaking = value
        if value:
            self._tail_until = 0.0
        else:
            # Hold the guard open across the device's own output latency plus a
            # margin for the room. The microphone is NOT muted during it — the
            # guard still lets a genuine reply through, so answering instantly
            # still works. Only our own echo is dropped.
            self._tail_until = time.monotonic() + self._out_latency + _TAIL_MARGIN
        if not value:
            # The echo history is deliberately NOT cleared here: the tail above
            # still needs it to recognise our own voice. It is dropped when the
            # tail expires. What the guard learned about the room always stays.
            self._out_level = 0.0
        if value:
            self.events.set_state("SPEAKING")
        elif not self.ui.muted:
            self.events.set_state("LISTENING")

    def set_push_to_talk(self, enabled: bool) -> str:
        """Turn hold-to-talk on or off. Returns the scope actually achieved."""
        from core.hotkey import PushToTalk

        self._ptt_enabled = bool(enabled)
        self._ptt_held = False
        if not enabled:
            if self._ptt is not None:
                self._ptt.stop()
                self._ptt = None
            return "off"

        if self._ptt is None:
            self._ptt = PushToTalk(self._on_ptt)
        scope = self._ptt.start()
        # A window-scoped chord is a real limitation, not a detail — say it once
        # in the log so nobody wonders why it does nothing while another app is
        # focused. Reporting it must never be able to undo the thing it reports.
        try:
            self.events.write_log(
                f"SYS: Push-to-talk on — hold {self._ptt.label}"
                + ("." if scope == "global"
                   else " (works while this window is focused)."))
        except Exception:
            pass
        return scope

    def _on_ptt(self, held: bool) -> None:
        """Chord pressed or released — may arrive on the hotkey thread."""
        self._ptt_held = held
        if held:
            # Holding the key is also a way to wake it, so push-to-talk works
            # without having to say the wake word first.
            if self._wake_enabled and not self._awake:
                self._awake = True
                self._last_user_speech = time.monotonic()
        try:
            self.events.set_state("LISTENING" if held else "SLEEPING")
        except Exception:
            pass

    def interrupt(self) -> None:
        """Stop XenoX mid-speech: drain queued audio and open mic immediately."""
        confirm_gate.cancel_pending()
        self._cancel_epoch = getattr(self, "_cancel_epoch", 0) + 1
        if hasattr(self, "_active_stop"):
            self._active_stop.set()
        self._interrupted = True
        q = self.audio_in_queue
        if q:
            drained = 0
            while True:
                try:
                    q.get_nowait()
                    drained += 1
                except Exception:
                    break
            if drained:
                print(f"[XenoX] ✋ Interrupted — {drained} audio chunks discarded")
        self.set_speaking(False)
        # The words we were about to mouth are never going to be spoken now.
        self._visemes.reset()
        self._play_cursor = 0.0     # next batch starts a fresh timeline
        if self._turn_done_event:
            self._turn_done_event.clear()
        self.events.write_log("SYS: Interrupted — listening...")

    def speak(self, text: str):
        if not self._loop or not self.session:
            return
        asyncio.run_coroutine_threadsafe(
            self.session.send_client_content(
                turns={"role": "user", "parts": [{"text": text}]},
                turn_complete=True
            ),
            self._loop
        )

    def speak_error(self, tool_name: str, error: str):
        short = str(error)[:120]
        self.events.write_log(f"ERR: {tool_name} — {short}")
        self.speak(f"Sir, {tool_name} encountered an error. {short}")

    def _build_config(self) -> types.LiveConnectConfig:
        from datetime import datetime

        # Load customization from config
        try:
            _cfg = load_api_keys()
            self._asst_name = (_cfg.get("assistant_name") or "XenoX").strip()
            _user_name = (_cfg.get("user_name") or "").strip()
        except Exception:
            self._asst_name = "XenoX"
            _user_name = ""

        memory     = load_memory()
        mem_str    = format_memory_for_prompt(memory)
        sys_prompt = _load_system_prompt()

        # Everything the model is told about *itself* is derived here, not
        # written into prompt.txt: the name comes from config, the platform from
        # the host, the capability list from the registries that were just
        # discovered. Rename the assistant, add a plugin or move to another OS
        # and this follows without anyone editing a prompt.
        _all_decls = (TOOL_DECLARATIONS
                      + self._action_registry.get_tool_declarations()
                      + self._plugin_registry.get_tool_declarations())
        _all_decls = [d for d in _all_decls if d["name"] not in tool_policy.DISABLED]
        system_instruction = PromptContextBuilder().build_system_instruction(
            prompt_template=sys_prompt,
            assistant_name=self._asst_name,
            user_name=_user_name,
            memory_text=mem_str,
            platform=f"{_platform.system()} {_platform.release()}".strip(),
            declarations=_all_decls,
            now=datetime.now(),
            has_mic=True,
        )

        cfg = dict(
            response_modalities=["AUDIO"],
            output_audio_transcription={},
            input_audio_transcription={},
            system_instruction=system_instruction,
            tools=[{"function_declarations": _all_decls}],
            # Hand back the handle captured from the last session_resumption
            # update. `handle=None` is exactly the old behaviour (ask for
            # handles, start fresh), so the first connect of a run is unchanged.
            session_resumption=types.SessionResumptionConfig(
                handle=self._resume_handle
            ),
            # Sliding-window compression: session never dies from a full context
            # window — XenoX can stay in one conversation for hours
            context_window_compression=types.ContextWindowCompressionConfig(
                sliding_window=types.SlidingWindow(),
            ),
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name=get_voice()
                    )
                )
            ),
        )
        if self._enhanced_live:
            # Proactive audio: XenoX stays silent when speech isn't addressed
            # to it (background chatter, talking to someone else in the room).
            # (Affective dialog was dropped: gemini-3.1-flash-live does not
            #  support it, and it never reliably detected tone in practice.
            #  To restore it on a 2.5 native-audio model, add back:
            #  cfg["enable_affective_dialog"] = True )
            if get_proactive_audio_enabled():
                cfg["proactivity"] = types.ProactivityConfig(proactive_audio=True)

        if self._tuned_live:
            cfg.update(self._tuning_config())

        return types.LiveConnectConfig(**cfg)

    def _tuning_config(self) -> dict:
        """The optional knobs, kept apart so one bad field can be dropped wholesale.

        Every one of these is a preview-API field. If a future model release
        stops accepting any of them the connection fails at setup, so the run
        loop turns `_tuned_live` off and reconnects on the plain config rather
        than leaving the user with an assistant that will not start.
        """
        out: dict = {}

        # How long the server waits through a pause before deciding your turn is
        # over. This — not the size of the prompt — is what most of the delay
        # before a reply actually is, and the default has to suit everybody, so
        # it is necessarily cautious.
        turn = get_turn_tuning()
        if turn.get("enabled", True):
            detect = types.AutomaticActivityDetection(
                silence_duration_ms=turn["silence_ms"],
                prefix_padding_ms=turn["prefix_ms"],
            )
            if turn["end_sensitivity"] == "high":
                detect.end_of_speech_sensitivity = types.EndSensitivity.END_SENSITIVITY_HIGH
            elif turn["end_sensitivity"] == "low":
                detect.end_of_speech_sensitivity = types.EndSensitivity.END_SENSITIVITY_LOW
            if turn["start_sensitivity"] == "high":
                detect.start_of_speech_sensitivity = types.StartSensitivity.START_SENSITIVITY_HIGH
            elif turn["start_sensitivity"] == "low":
                detect.start_of_speech_sensitivity = types.StartSensitivity.START_SENSITIVITY_LOW
            out["realtime_input_config"] = types.RealtimeInputConfig(
                automatic_activity_detection=detect)

        # Screenshots are tokenised at this resolution and then
        # stay in the session's context. 'medium' keeps on-screen text legible
        # for a fraction of a full-resolution frame.
        res = get_media_resolution()
        if res != "default":
            out["media_resolution"] = {
                "low":    types.MediaResolution.MEDIA_RESOLUTION_LOW,
                "medium": types.MediaResolution.MEDIA_RESOLUTION_MEDIUM,
                "high":   types.MediaResolution.MEDIA_RESOLUTION_HIGH,
            }[res]

        # Thinking is left at the server default deliberately. Forcing the budget
        # to zero was measured on gemini-3.1-flash-live over interleaved trials
        # and did not make the first word arrive sooner — this model does not
        # appear to deliberate on the Live path, so pinning the field only adds a
        # way for a future release to behave differently. Set "thinking_enabled"
        # in config/xenox.json to true to let it reason instead.
        if get_thinking_enabled():
            out["thinking_config"] = types.ThinkingConfig(thinking_budget=-1)

        return out

    async def _execute_tool(self, fc) -> types.FunctionResponse:
        name = fc.name
        args = dict(fc.args or {})

        epoch = self._cancel_epoch
        if name == "file_processor" and not args.get("file_path") and self.ui.current_file:
            args["file_path"] = str(self.ui.current_file)
        preview = args
        expected_undo = None
        targets = ()
        if name == "file_controller":
            from actions.file_controller import approval_targets
            targets = approval_targets(args)
            if targets:
                preview = {**args, "resolved targets": [path for path, _ in targets]}
        if name == "undo" and str(args.get("action", "")).strip().lower() != "list":
            expected_undo = undo_stack.current_entry()
            if not expected_undo:
                return types.FunctionResponse(id=fc.id, name=name, response={
                    "status": "failed", "result": "There is nothing to undo."})
            preview = {"action": "undo", "target": expected_undo.label}
        decision = await tool_policy.authorize(name, preview)
        if (self._shutdown_requested or epoch != self._cancel_epoch
                or fc.id in getattr(self, "_cancelled_tools", ())):
            decision = "cancelled"
        if decision != "approved":
            self.events.write_log(f"TOOL: {name} — {decision}")
            return types.FunctionResponse(id=fc.id, name=name, response={
                "status": decision, "result": "Not executed. Do not retry without a new user request."
            })
        print(f"[XenoX] Calling {name}")
        self.events.set_state("EXECUTING")


        if name == "save_memory":
            category = args.get("category", "notes")
            key      = args.get("key", "")
            value    = args.get("value", "")
            verified = False
            if key and value:
                try:
                    await execution.run(update_memory, {category: {key: {"value": value}}})
                    saved = await execution.run(load_memory)
                    verified = saved.get(category, {}).get(key, {}).get("value") == value
                except (ValueError, TypeError, OSError, AttributeError):
                    verified = False
            self.events.set_state("IDLE" if self.ui.muted else "LISTENING")
            return types.FunctionResponse(
                id=fc.id, name=name,
                response={"result": "ok" if verified else "Memory save not verified",
                          "status": "verified" if verified else "failed", "silent": True}
            )

        result = "No outcome reported. Do not claim success."

        try:
            if name == "recall_memory":
                # Local file search: no network, no second model. Kept out of
                # the executor deliberately — it is a dictionary scan over a few
                # hundred short strings, and a thread hop would cost more than
                # the work itself.
                result = search_memory(args.get("query", ""), limit=8)

            elif name == "undo":
                if str(args.get("action", "")).lower().strip() == "list":
                    items = undo_stack.history()
                    result = ("Things I can undo, most recent first:\n"
                              + "\n".join(f"{i+1}. {t}" for i, t in enumerate(items))
                              ) if items else "I have not changed anything I can undo yet."
                else:
                    result = await execution.run(undo_stack.undo_last, expected_undo)

            elif name == "screen_process":
                import time as _t_mod
                _now = _t_mod.monotonic()
                _cooldown = 4.0  # seconds — covers echo window after speaking ends
                if self._vision_busy or (_now - self._vision_last_time) < _cooldown:
                    _wait = max(0, _cooldown - (_now - self._vision_last_time))
                    print(f"[Vision] ⏳ Cooldown active ({_wait:.1f}s remaining) — ignoring duplicate call")
                    result = "Vision is still processing the previous request. I will not call this again."
                else:
                    self._vision_busy      = True
                    self._vision_last_time = _now
                    user_text = args.get("text", "What do you see?")
                    img_b, mime_t = await execution.run(_capture_screen)
                    print(f"[Vision] 🖥️  Screen: {len(img_b):,} bytes")
                    self._pending_vision = (img_b, mime_t, user_text)
                    # The image is attached to this same exchange, so there is
                    # nothing to stall for and nothing to announce. Asking for an
                    # acknowledgement here is what produced two spoken answers —
                    # the model filled that turn by answering the question from
                    # imagination, then answered it again once it could see.
                    result = (
                        "[VISION_ACTIVE] Screen captured and attached to this "
                        f"same exchange. Do not acknowledge and do not answer yet — the image "
                        f"is arriving with this result. Reply once, from what you actually see "
                        f"in it."
                    )

            elif name == "system_status":
                r = await execution.run(get_system_status)
                result = tool_policy.VerifiedResult(str(r)) if r else tool_policy.FailedResult("No system status available.")

            elif name == "manage_monitor":
                action = args.get("action", "").lower().strip()
                topic  = args.get("topic", "").strip()
                if action == "add" and topic:
                    result = await execution.run(add_monitor, topic)
                elif action == "remove" and topic:
                    result = await execution.run(remove_monitor, topic)
                elif action == "list":
                    topics = await execution.run(list_monitors)
                    result = tool_policy.VerifiedResult(("Monitoring: " + ", ".join(topics)) if topics else "No topics are being monitored.")
                else:
                    result = "Specify action (add/remove/list) and a topic."

            elif name == "shutdown_xenox":
                self.events.write_log("SYS: Shutdown requested.")
                self._spawn_session_task(
                    self._finish_tool_shutdown(self.session, fc.id, epoch), name="tool-shutdown"
                )
                result = "Shutdown requested."

            elif self._action_registry.has(name):
                _ctx = {"player": self.ui, "speak": self.speak,
                        "response": None, "session_memory": None}
                def invoke_action():
                    if targets and approval_targets(args) != targets:
                        return tool_policy.FailedResult("Approved file changed. Review the target again.")
                    execution.checkpoint()
                    return self._action_registry.run(name, args, _ctx)
                r = await execution.run(invoke_action)
                result = r or "No outcome reported. Do not claim success."
                # web_search: mirror results to the on-screen content panel
                if (name == "web_search" and r
                        and not r.startswith("No results")
                        and not r.startswith("Search failed")):
                    _mode  = args.get("mode", "search")
                    _query = args.get("query") or ", ".join(args.get("items", []))
                    _label = f"{_mode.upper()} — {_query[:38]}" if _query else _mode.upper()
                    self.events.show_content(_label, r)

            else:
                if self._plugin_registry.has(name):
                    r = await execution.run(
                        lambda: self._plugin_registry.run(name, args, player=self.ui, session_memory=None)
                    )
                    result = r or "No outcome reported. Do not claim success."
                else:
                    result = f"Unknown tool: {name}"

        except Exception as e:
            result = f"Tool '{name}' failed: {e}"
            traceback.print_exc()
            self.speak_error(name, e)

        self.events.set_state("IDLE" if self.ui.muted else "LISTENING")

        status = tool_policy.outcome(result)
        if epoch != self._cancel_epoch:
            status = "interrupted"
            self._pending_vision = None
            self._vision_busy = False
            result = "Interrupted after dispatch. Changes may already have occurred. Do not retry."
        self.events.write_log(f"TOOL: {name} — {status}")

        # A tool that declared itself NON_BLOCKING also says when its answer may
        # re-enter the conversation. Without this the model finishes whatever it
        # was saying and then reads the result out on top of it — which, for
        # something like a phone call already ringing, is exactly the noise the
        # non-blocking call was meant to avoid. Tools that declared nothing get
        # the API default and behave as they always have.
        _sched = (self._action_registry.scheduling(name)
                  or self._plugin_registry.scheduling(name))
        _extra = {"scheduling": _sched} if _sched else {}
        return types.FunctionResponse(
            id=fc.id, name=name,
            response={"result": result, "status": status},
            **_extra
        )

    async def _finish_tool_shutdown(self, session, call_id, epoch):
        # Do not let a slow network or a stale session trigger a later shutdown.
        def invalidated():
            return (session is not self.session or self._shutdown_requested
                    or self._cancel_epoch != epoch or call_id in self._cancelled_tools)

        if invalidated():
            return
        try:
            await asyncio.wait_for(session.send_client_content(
                turns={"role": "user", "parts": [{"text": "Say a brief goodbye."}]},
                turn_complete=True,
            ), timeout=2)
        except Exception:
            pass
        await asyncio.sleep(1.5)
        if invalidated():
            self.events.write_log("SYS: Pending shutdown cancelled.")
            return
        self.request_shutdown()
        self.ui._app.quit()

    async def _send_realtime(self):
        while True:
            msg = await self.out_queue.get()
            if self.ui.muted:
                continue
            # Gemini 3.x Live rejects the old realtime_input.media_chunks field
            # (what `media=...` maps to) and closes the socket with a 1007. Send
            # mic / phone PCM through the new `audio` field instead. Queue items
            # are {"data": <bytes>, "mime_type": <str>} from _listen_audio and
            # the phone relay.
            await self.session.send_realtime_input(
                audio=types.Blob(
                    data=msg["data"],
                    mime_type=msg.get("mime_type", "audio/pcm"),
                )
            )

    async def _listen_audio(self):
        print("[XenoX] 🎤 Mic started")
        loop = asyncio.get_event_loop()

        def callback(indata, frames, time_info, status):
            if self.ui.muted:
                return
            # ── Wake-word gate ───────────────────────────────────────────────
            # While asleep, the mic audio NEVER goes to Gemini (nothing is
            # streamed, so XenoX can't respond to speech not addressed to it and
            # nothing leaves the machine). Frames are instead handed to the local
            # detector, which runs its model in ITS OWN thread — the cost here is
            # only a queue push, so the audio path is never slowed. When wake word
            # is off (default) or we're awake, this is a single boolean check.
            if self._wake_enabled and not self._awake:
                det = self._wake_detector
                if det is not None:
                    det.feed(indata)
                return
            with self._speaking_lock:
                xenox_speaking = self._is_speaking

            # ── Barge-in ─────────────────────────────────────────────────────
            # While XenoX talks the mic is not streamed, but it is still worth
            # listening to locally: if the user starts speaking, cut the answer
            # short the way a person would stop when interrupted.
            #
            # The whole difficulty is echo — on speakers the mic hears XenoX.
            # So the test is not "is the mic loud" but "is the mic louder than
            # the echo of what we are playing right now", sustained long enough
            # that a cough or a keystroke cannot trigger it.
            if xenox_speaking:
                # Nothing is streamed while XenoX talks.
                #
                # Interrupting by voice used to live here: `EchoGuard` can pick a
                # user out from under our own echo, and `core/echo.py` still does
                # that for the tail below. Re-enabling is small — classify each
                # block here and call interrupt() after `required_blocks` of
                # agreement — but it depends on the listener's room, so it stays
                # out until it can be tried on real hardware.
                return

            # ── Echo tail ────────────────────────────────────────────────────
            # The speaking flag has dropped but the speakers have not finished.
            # Sending this to the model is how an assistant hears itself, decides
            # it was addressed, and answers its own last sentence. The microphone
            # stays OPEN — the guard only drops blocks that are our own voice, so
            # replying the instant it stops still works.
            if self._tail_active():
                try:
                    if not self._echo.is_user_speech(
                            indata, SEND_SAMPLE_RATE, _pcm_level(indata)):
                        return
                    self._tail_until = 0.0      # a real voice ends the tail early
                except Exception:
                    return
            elif self._echo._hist:
                self._echo.reset()

            # ── Push-to-talk ─────────────────────────────────────────────────
            # When it is on the microphone is closed by default and the chord
            # opens it, which is the whole point: nothing leaves the machine
            # unless you are holding the key.
            if self._ptt_enabled and not self._ptt_held:
                return

            if not self.ui.muted:
                data = indata.tobytes()
                loop.call_soon_threadsafe(
                    self.out_queue.put_nowait,
                    {"data": data, "mime_type": "audio/pcm"}
                )
                # Feed the live mic level to the HUD so the waveform reacts to
                # the user's actual voice while listening. Purely cosmetic — any
                # failure here must never disturb the mic.
                try:
                    self.events.set_audio_level(_pcm_level(indata))
                except Exception:
                    pass

        try:
            def _open_mic(dev):
                return sd.InputStream(
                    samplerate=SEND_SAMPLE_RATE,
                    channels=CHANNELS,
                    dtype="int16",
                    blocksize=CHUNK_SIZE,
                    device=dev,
                    callback=callback,
                )

            # Which microphone. resolve() returns None for "system default" and
            # for a saved device that is no longer present — so a headset
            # unplugged since the last run falls back to the built-in mic
            # instead of raising on startup and taking the session with it.
            _mic_name = get_input_device()
            _mic_dev  = audio_devices.resolve(_mic_name, "input")
            if _mic_dev is not None:
                print(f"[XenoX] 🎤 Input device: {_mic_name}")
            try:
                _mic_stream = _open_mic(_mic_dev)
            except Exception as _e:
                # A device the picker listed but the driver will not open right
                # now — exclusive mode, an input device already in use, a virtual mic
                # whose source went away. Chosen hardware failing must never
                # mean the assistant cannot hear at all.
                if _mic_dev is None:
                    raise
                print(f"[XenoX] ⚠️  Mic '{_mic_name}' failed: {_e} — using default")
                self.events.write_log(
                    f"SYS: Microphone '{_mic_name}' unavailable — using system default."
                )
                _mic_stream = _open_mic(None)

            with _mic_stream:
                print("[XenoX] 🎤 Mic stream open")
                while True:
                    await asyncio.sleep(0.1)
        except Exception as e:
            print(f"[XenoX] ❌ Mic: {e}")
            raise

    async def _flush_pending_vision(self) -> bool:
        """Send a captured frame immediately after its tool response.

        The frame is already in hand by the time `screen_process` returns — the
        capture happened inside the tool call. The old flow still made the model
        speak a turn first and only injected the image on that turn's
        turn_complete, which cost a whole extra round trip AND produced two
        spoken answers: one improvised without the picture, then the real one.
        Sending it here means the model has the tool result and the image before
        it generates anything, so the user gets one answer, sooner.
        """
        if not (self._pending_vision and self.session):
            return False

        import base64 as _b64
        img_b, mime_t, question = self._pending_vision
        self._pending_vision = None
        b64 = _b64.b64encode(img_b).decode("ascii")
        print(f"[Vision] 📤 {len(img_b):,} bytes (screen) → main session")

        # Label the source. Without it the image arrives carrying nothing but
        # the user's own sentence, and a screenshot of this app can otherwise
        # be mistaken for a user-supplied photo. What the
        # label *means* is explained once, in the generated [SELF] block.
        src = "[IMAGE SOURCE: SCREEN CAPTURE]"
        await self.session.send_client_content(
            turns={"role": "user", "parts": [
                {"inline_data": {"mime_type": mime_t, "data": b64}},
                {"text": f"{src}\n\n{question}"},
            ]},
            turn_complete=True,
        )

        self._vision_busy = False
        return True

    def _cancel_tool_calls(self, ids):
        self._cancelled_tools.update(ids)
        if self._active_tool_id and self._active_tool_id in self._cancelled_tools:
            self._active_stop.set()
            confirm_gate.cancel_pending()
            self.events.write_log("TOOL: Cancellation requested. Started operations may still finish.")

    async def _dispatch_tools(self):
        """Keep receiving cancellation and disconnect events while waiting on Qt."""
        while True:
            epoch, calls = await self._tool_queue.get()
            journal = getattr(self, "_journal", None)
            responses = []
            batch = None
            stop = False
            completed = 0
            try:
                if journal is not None:
                    batch = await asyncio.to_thread(journal.plan, calls)
                elif hasattr(self, "_journal"):
                    raise RuntimeError("Journal unavailable")
                for index, fc in enumerate(calls):
                    if fc.id and fc.id in self._cancelled_tools:
                        stop = True
                        continue
                    if stop or epoch != self._cancel_epoch or (fc.id and fc.id in self._seen_tool_ids):
                        stop = True
                        responses.append(types.FunctionResponse(id=fc.id, name=fc.name,
                            response={"status": "cancelled", "result": "Skipped duplicate or interrupted batch."}))
                        continue
                    if fc.id:
                        self._seen_tool_ids[fc.id] = None
                        if len(self._seen_tool_ids) > 1024:
                            del self._seen_tool_ids[next(iter(self._seen_tool_ids))]
                    self._active_tool_id = fc.id
                    token = self._active_stop = threading.Event()
                    try:
                        if batch:
                            await asyncio.to_thread(journal.record, batch, index, "running")
                        with execution.operation(token):
                            if epoch != self._cancel_epoch or self._shutdown_requested:
                                token.set()
                            execution.checkpoint()
                            result = await self._execute_tool(fc)
                            execution.checkpoint()
                    except execution.Stopped:
                        self._pending_vision = None
                        self._vision_busy = False
                        result = types.FunctionResponse(id=fc.id, name=fc.name, response={
                            "status": "interrupted", "result": "Stopped. Inspect any partial changes before retrying."})
                    except asyncio.CancelledError:
                        token.set()
                        raise
                    except Exception:
                        result = types.FunctionResponse(id=fc.id, name=fc.name, response={
                            "status": "unknown", "result": "Operation failed unexpectedly. Check for partial changes."})
                    finally:
                        self._active_tool_id = None
                    state = result.response["status"]
                    if batch:
                        await asyncio.to_thread(journal.record, batch, index, state)
                    if fc.id in self._cancelled_tools:
                        stop = True
                        self._pending_vision = None
                        self._vision_busy = False
                        continue
                    responses.append(result)
                    if state == "verified":
                        completed += 1
                    else:
                        # The provider supplies an ordered list, not a dependency graph.
                        # Never run a later step on an unproven assumption.
                        stop = True
                if stop and len(calls) > 1:
                    self.events.write_log(f"RECOVERY: {completed}/{len(calls)} verified. "
                                          "Plan stopped. Review Activity before undoing or retrying.")
            except Exception:
                self.events.write_log("TOOL: Duplicate plan or operation history unavailable. No automatic retry.")
                responses = [types.FunctionResponse(id=fc.id, name=fc.name, response={
                    "status": "unknown", "result": "Plan blocked. Inspect history before any retry."})
                    for fc in calls if fc.id not in self._cancelled_tools]
            finally:
                if batch:
                    await asyncio.to_thread(journal.close_batch, batch)
            if responses:
                await self.session.send_tool_response(function_responses=responses)
                await self._flush_pending_vision()

    async def _receive_audio(self):
        print("[XenoX] 👂 Recv started")
        out_buf, in_buf = [], []

        try:
            while True:
                async for response in self.session.receive():

                    # ── Session resumption ───────────────────────────────────
                    # The server sends this periodically. `resumable` goes false
                    # while a turn is mid-flight — replaying a handle from that
                    # moment is what the flag exists to prevent — so only
                    # resumable handles are kept. This is three lines and it is
                    # the entire fix for "every reconnect forgets everything".
                    _sru = getattr(response, "session_resumption_update", None)
                    if _sru is not None:
                        if getattr(_sru, "resumable", False) and getattr(_sru, "new_handle", None):
                            if self._resume_handle is None:
                                print("[XenoX] 🔗 Session resumption armed")
                            self._resume_handle = _sru.new_handle

                    if response.data:
                        if self._interrupted:
                            pass  # discard: interrupted
                        else:
                            if self._turn_done_event and self._turn_done_event.is_set():
                                self._turn_done_event.clear()
                            # Split into ~50 ms chunks so interrupt() stops audio within 50 ms
                            # (24000 Hz × 2 bytes/sample × 0.05 s = 2400 bytes per slice)
                            _audio_data = response.data
                            _SLICE = 2400
                            for _i in range(0, len(_audio_data), _SLICE):
                                self.audio_in_queue.put_nowait(_audio_data[_i : _i + _SLICE])

                    if response.server_content:
                        sc = response.server_content

                        if sc.output_transcription and sc.output_transcription.text:
                            txt = _clean_transcript(sc.output_transcription.text)
                            # A turn that involves a tool call passes through
                            # several turn_completes, and the API re-sends the
                            # tail of the transcript across them. Comparing only
                            # against the previous chunk missed that — once
                            # out_buf had been flushed and emptied, the repeat
                            # sailed straight back in, which logged the answer
                            # twice and scheduled its visual speech twice.
                            if txt and not _is_repeat_chunk(txt, out_buf):
                                out_buf.append(txt)
                                # Preserve transcript timing alongside the audio
                                # signal used by the abstract visualization.
                                self._visemes.feed_text(txt)

                        if sc.input_transcription and sc.input_transcription.text:
                            txt = _clean_transcript(sc.input_transcription.text)
                            if txt:
                                in_buf.append(txt)
                                self._last_user_speech = time.monotonic()

                        if sc.turn_complete:
                            if self._turn_done_event:
                                self._turn_done_event.set()

                            # If this turn_complete ends an interrupted response, clear the
                            # flag and skip all further processing for that turn.
                            if self._interrupted:
                                self._interrupted = False
                                in_buf  = []
                                out_buf = []
                                self._visemes.reset()
                                continue

                            full_in = " ".join(in_buf).strip()
                            if full_in:
                                self._last_out_logged = ""   # new exchange
                                self.events.write_log(f"You: {full_in}")
                                self._session_log.append(f"User: {full_in}")
                            in_buf = []

                            full_out = " ".join(out_buf).strip()
                            # Second line of defence: even if a repeat slips
                            # into a *fresh* buffer after a flush, never log the
                            # same answer (or a tail of it) twice in a row.
                            if full_out and len(full_out) >= _REPEAT_MIN and self._last_out_logged:
                                if full_out in self._last_out_logged:
                                    full_out = ""
                            if full_out:
                                self._last_out_logged = full_out
                                self.events.write_log(f"{self._asst_name}: {full_out}")
                                self._session_log.append(f"{self._asst_name}: {full_out}")
                            out_buf = []

                    cancellation = getattr(response, "tool_call_cancellation", None)
                    if cancellation:
                        self._cancel_tool_calls(cancellation.ids or ())
                    if response.tool_call:
                        calls = response.tool_call.function_calls or []
                        if not 1 <= len(calls) <= execution.MAX_STEPS or self._tool_queue.full():
                            self.events.write_log("TOOL: Rejected oversized or backlogged plan.")
                            if calls:
                                await self.session.send_tool_response(function_responses=[
                                    types.FunctionResponse(id=fc.id, name=fc.name, response={
                                        "status": "rejected", "result": "Plan exceeds available capacity."})
                                    for fc in calls])
                        else:
                            self._tool_queue.put_nowait((self._cancel_epoch, calls))
        except Exception as e:
            print(f"[XenoX] ❌ Recv: {e}")
            traceback.print_exc()
            raise

    def _open_output_stream(self, device):
        stream = sd.RawOutputStream(
            samplerate=RECEIVE_SAMPLE_RATE,
            channels=CHANNELS,
            dtype="int16",
            blocksize=CHUNK_SIZE,
            device=device,
        )
        stream.start()
        return stream

    def _prepare_output_batch(self, data: bytes) -> None:
        """Update XenoX output-analysis state before opaque PCM is played."""
        # Ask the device how far behind the speakers actually are, rather than
        # assuming. This is what the echo tail is sized from, so a machine with a
        # large audio buffer gets a correspondingly longer guard — and one with a
        # tiny buffer is not penalised with a delay it does not need.
        try:
            pcm = np.frombuffer(data, dtype=np.int16)
            hop = _VIS_HOP / RECEIVE_SAMPLE_RATE
            frames = _pcm_visemes(pcm, sr=RECEIVE_SAMPLE_RATE)
            # When does this batch become audible? The stream was started at
            # launch and its callback has been pulling silence ever since, so
            # the first bytes of a reply reach the speaker about one callback
            # period later — NOT one buffer later. `stream.latency` reports the
            # buffer's capacity, which is how much can be queued ahead, and on
            # Windows that is commonly 300-500 ms. Anchoring on it put the
            # entire schedule a buffer late; that is the half second of lag,
            # and it grew with whatever the device reported.
            #
            # After the anchor nothing needs measuring: the device consumes at
            # exactly realtime, so each batch sounds one batch-duration after
            # the one before it. The cursor is re-anchored only when it leaves
            # the range physically possible — behind `now` means the device
            # drained and this batch starts a fresh stretch of speech, while
            # further ahead than the buffer can hold means it has drifted.
            now = time.time()
            horizon = self._out_latency + _CURSOR_SLACK
            if not (now <= self._play_cursor <= now + horizon):
                self._play_cursor = now + _FIRST_SOUND
            at = self._play_cursor
            # Advance by the batch's own duration whether or not it yielded
            # frames, so a block too short to analyse cannot shift everything
            # after it out of step with the audio.
            self._play_cursor += pcm.size / RECEIVE_SAMPLE_RATE
            if frames:
                frames = self._visemes.frames(frames, hop)
                self.events.push_visemes(frames, hop, at)
                # Barge-in needs to know what we are playing, not just how
                # loud: the guard subtracts this from the microphone.
                self._out_level = max(f[0] for f in frames)
                self._echo.note_output(pcm, RECEIVE_SAMPLE_RATE, self._out_level)
            else:
                level = _pcm_level(pcm)
                self.events.set_audio_level(level)
                self._out_level = level
                self._echo.note_output(pcm, RECEIVE_SAMPLE_RATE, level)
        except Exception:
            pass

    def _record_output_latency(self, stream) -> None:
        # Ask the device how far behind the speakers actually are, rather than
        # assuming. This is what the echo tail is sized from, so a machine with a
        # large audio buffer gets a correspondingly longer guard — and one with a
        # tiny buffer is not penalised with a delay it does not need.
        try:
            latency = float(getattr(stream, "latency", 0.0) or 0.0)
            if 0.0 < latency < 1.0:
                self._out_latency = latency
            print(f"[XenoX] 🔊 Output latency {self._out_latency*1000:.0f} ms "
                  f"→ echo tail {(self._out_latency + _TAIL_MARGIN)*1000:.0f} ms")
        except Exception:
            pass

    async def _play_audio(self):
        print("[XenoX] 🔊 Play started")
        await self._playback_service.play(
            self.audio_in_queue,
            self._turn_done_event,
            self.set_speaking,
            self._prepare_output_batch,
            self._record_output_latency,
        )

    # ── System monitor ──────────────────────────────────────────────────────────

    async def _run_system_monitor(self) -> None:
        """Background task: voice alerts when metrics exceed thresholds."""
        while True:
            await asyncio.sleep(10)
            alert = await asyncio.to_thread(self._sys_monitor.check)
            if not alert or not self.session or not self._awake:
                continue
            # Don't interrupt an active conversation
            with self._speaking_lock:
                speaking = self._is_speaking
            if speaking or (time.monotonic() - self._last_user_speech) < 10:
                continue
            try:
                await self.session.send_client_content(
                    turns={"role": "user", "parts": [{"text": alert}]},
                    turn_complete=True,
                )
            except Exception as e:
                print(f"[Monitor] ⚠️ Could not send alert: {e}")

    # ── Background monitor ──────────────────────────────────────────────────────

    async def _run_background_monitor(self) -> None:
        """Check user-configured topics once per day; speak alerts when new headlines appear."""
        await asyncio.sleep(300)          # wait 5 min after startup before first check
        while True:
            if self.session and self._awake:
                # Don't interrupt if user spoke recently or XenoX is mid-sentence
                with self._speaking_lock:
                    speaking = self._is_speaking
                recent_speech = (time.monotonic() - self._last_user_speech) < 30
                if not speaking and not recent_speech:
                    try:
                        alerts = await asyncio.to_thread(monitor_check_all)
                        memory = load_memory()
                        lang_e = memory.get("identity", {}).get("language", {})
                        lang   = (lang_e.get("value", "") if isinstance(lang_e, dict) else str(lang_e)).strip() or "English"
                        for alert in alerts:
                            msg = (
                                f"{alert}\n\n"
                                f"Inform the user about this development naturally in {lang}. "
                                "One brief sentence only."
                            )
                            await self.session.send_client_content(
                                turns={"role": "user", "parts": [{"text": msg}]},
                                turn_complete=True,
                            )
                            print("[XenoX] Monitor alert sent.")
                            await asyncio.sleep(6)   # gap between consecutive alerts
                    except Exception as e:
                        print(f"[Monitor] ⚠️ Background check error: {e}")
            await asyncio.sleep(1800)     # check every 30 minutes

    # ── Proactive mode ──────────────────────────────────────────────────────────

    async def _run_proactive_mode(self) -> None:
        """
        Background task: periodically checks if the user has been silent long enough,
        then hands time + memory context to Gemini so it can decide what (if anything)
        to say proactively. No hardcoded rules — Gemini makes the call.
        """
        while True:
            await asyncio.sleep(60)   # evaluate once per minute

            if not self.session or not self._awake:
                continue

            with self._speaking_lock:
                speaking = self._is_speaking
            if speaking:
                continue

            if not self._proactive.should_trigger(self._last_user_speech):
                continue

            self._proactive.mark_triggered()

            try:
                memory       = await asyncio.to_thread(load_memory)
                monitors     = await asyncio.to_thread(list_monitors)
                recent_turns = self._session_log[-8:] if self._session_log else []
                prompt = self._proactive.build_prompt(
                    memory       = memory,
                    monitors     = monitors or None,
                    recent_turns = recent_turns or None,
                )
                await self.session.send_client_content(
                    turns={"role": "user", "parts": [{"text": prompt}]},
                    turn_complete=True,
                )
                print("[XenoX] Proactive check-in.")
            except Exception as e:
                print(f"[Proactive] ⚠️ {e}")

    async def _shutdown_application_runtime(self) -> None:
        """Stop resources owned by the application runtime, in dependency order."""
        if self._wake_detector is not None:
            self._wake_detector.stop()
        if self._ptt is not None:
            self._ptt.stop()
            self._ptt = None
        try:
            from devices.bootstrap import shutdown_device_manager
            shutdown_device_manager()
        except Exception as error:
            print(f"[Devices] Shutdown warning: {error}")
        self._gateway_endpoint.close()
        await self._application_tasks.cancel_and_wait()
        self._loop = None

    # ── main loop ───────────────────────────────────────────────────────────

    async def run(self):
        self._loop = asyncio.get_event_loop()
        self._reconnect_event = asyncio.Event()
        self._shutdown_event = asyncio.Event()
        if self._shutdown_requested:
            self._shutdown_event.set()

        # ── Wire the shared core services to the interface ───────────────────
        # The confirmation gate is useless without a way to ask, and a memory
        # trim is invisible without a way to say so. Both are bound once here
        # rather than passed down through every action signature.
        confirm_gate.bind(
            show = self.events.show_confirm,
            hide = self.events.hide_confirm,
            log  = self.events.write_log,
        )
        set_trim_notifier(self.events.write_log)

        # Tell the device picker the exact rates the streams open at, from the
        # constants that actually open them — so it can never list a device that
        # cannot be opened at them.
        audio_devices.configure(SEND_SAMPLE_RATE, RECEIVE_SAMPLE_RATE)

        # Enumerate audio devices off-thread. The settings drawer must never pay
        # for host-API enumeration on the Qt thread.
        audio_devices.prefetch()

        while True:
            if self._shutdown_event.is_set():
                break
            self._session_tasks = OwnedTasks("session", print)
            try:
                print("[XenoX] Connecting...")
                self.events.set_state("THINKING")
                _resumed_with = self._resume_handle is not None
                config = self._build_config()

                # Fresh client on every reconnect — avoids stale HTTP session state
                # v1alpha carries proactive audio; if it gets rejected we fall
                # back to v1beta.
                client = genai.Client(
                    api_key=_get_api_key(),
                    http_options={"api_version": "v1alpha" if self._enhanced_live else "v1beta"}
                )

                async with self._session_controller.session_scope(
                    client.aio.live.connect(model=LIVE_MODEL, config=config), self._watch_shutdown
                ) as (session, tg):
                    self.session          = session
                    self._tool_queue = asyncio.Queue(maxsize=16)
                    self._active_tool_id = None
                    self._cancelled_tools = set()
                    self.audio_in_queue   = asyncio.Queue()
                    self.out_queue        = asyncio.Queue(maxsize=200)
                    self._turn_done_event = asyncio.Event()

                    # Reset transient state that must not carry over from a previous session
                    self._pending_vision       = None
                    self._vision_busy          = False
                    self._vision_last_time     = 0.0
                    self._interrupted          = False

                    print("[XenoX] Connected.")
                    if _resumed_with:
                        # Say it plainly: the difference between "it reconnected"
                        # and "it reconnected and still knows what we were doing"
                        # is the whole point, and it is invisible otherwise.
                        self.events.write_log("SYS: Reconnected — conversation restored.")

                    # Wake word: if enabled, come up ASLEEP (mic gated, silent)
                    # until the user uses the configured wake phrase or taps wake.
                    if self._wake_enabled:
                        self._ensure_wake_detector()
                        self._awake = False
                        self.events.set_state("SLEEPING")
                        self.events.write_log("SYS: XenoX online — sleeping. Use the wake phrase to wake me.")
                    else:
                        self._awake = True
                        self.events.set_state("LISTENING")
                        self.events.write_log("SYS: XenoX online.")

                    self._reconnect_event.clear()  # ignore requests from before this session
                    session_tasks = [
                        SessionTaskRegistration("reconnect_watcher", self._watch_reconnect),
                        SessionTaskRegistration("realtime_sender", self._send_realtime),
                        SessionTaskRegistration("microphone_listener", self._listen_audio),
                        SessionTaskRegistration("gemini_receiver", self._receive_audio),
                        SessionTaskRegistration("tool_dispatcher", self._dispatch_tools),
                        SessionTaskRegistration("speaker_player", self._play_audio),
                        SessionTaskRegistration("system_monitor_task", self._run_system_monitor),
                        SessionTaskRegistration("background_monitor_task", self._run_background_monitor),
                        SessionTaskRegistration("sleep_watcher", self._run_sleep_watch),
                    ]
                    if get_proactive_checkins():
                        session_tasks.append(SessionTaskRegistration("proactive_task", self._run_proactive_mode))
                    register_session_tasks(tg, session_tasks)

            except (KeyboardInterrupt, SystemExit):
                break
            except BaseException as e:
                # Catches both Exception and BaseExceptionGroup (Python 3.11+
                # TaskGroup raises BaseExceptionGroup when tasks are cancelled
                # externally, which `except Exception` would miss, letting the
                # exception escape the while-loop and causing asyncio.run() to
                # start shutdown — resulting in "executor after shutdown" errors).
                if _is_shutdown_signal(e):
                    print("[XenoX] Application shutdown requested.")
                    break

                # Voluntary reconnect (voice change) — not an error. Rebuild the
                # session immediately with no backoff and no scary logs.
                if _is_reconnect_signal(e):
                    print("[XenoX] Voluntary reconnect requested.")
                    if not _keep_context_of(e):
                        # A deliberate clean slate (voice change) — drop the
                        # handle so the next connect really does start empty.
                        self._resume_handle = None
                    self._conn_backoff = 0
                    continue

                # A resumption handle the server will not accept — expired, or
                # belonging to a session it has since dropped. Without this, the
                # same dead handle would be replayed on every retry and the
                # assistant would never come back at all: the feature meant to
                # survive a reconnect would be the thing preventing one. Drop it
                # once and let the next attempt start clean.
                if _resumed_with and (
                    "resum" in str(e).lower()
                    or "handle" in str(e).lower()
                    or "INVALID_ARGUMENT" in str(e)
                    or "NOT_FOUND" in str(e)
                ):
                    print("[XenoX] 🔗 Resumption handle rejected — starting a fresh session")
                    self.events.write_log("SYS: Could not restore the conversation — starting fresh.")
                    self._resume_handle = None
                    self._conn_backoff = 0
                    continue

                err_str = str(e)
                print(f"[XenoX] Error ({type(e).__name__}): {e}")
                traceback.print_exc()

                # Turn-taking / media / thinking knobs rejected by the server
                # (preview API drift) — drop them first, because they are the
                # newest fields and the cheapest to lose. Proactive audio is
                # tried again on the next pass if the error persists.
                if self._tuned_live and (
                    "INVALID_ARGUMENT" in err_str
                    or "Unknown name" in err_str
                    or "unexpected keyword" in err_str
                    or "realtime_input" in err_str.lower()
                    or "media_resolution" in err_str.lower()
                    or "thinking" in err_str.lower()
                ):
                    self._tuned_live = False
                    print("[XenoX] Live tuning rejected — reconnecting without it.")
                    continue

                # Proactive audio rejected by the server (preview API drift) —
                # drop it and reconnect with the plain config.
                if self._enhanced_live and (
                    "INVALID_ARGUMENT" in err_str
                    or "proactiv" in err_str.lower()
                    or "Unknown name" in err_str
                    or "unexpected keyword" in err_str
                ):
                    self._enhanced_live = False
                    self.events.write_log(
                        "SYS: Proactive audio unavailable — reconnecting without it."
                    )
                    continue

                # Invalid API key — stop hammering the API, prompt re-configuration
                if "API key not valid" in err_str or "1007" in err_str:
                    self.events.write_log("ERR: API key invalid — please re-enter your key.")
                    self.events.set_state("SLEEPING")
                    self.events.prompt_reconfig()
                    while not self.ui._win._ready:
                        if self._shutdown_event.is_set():
                            break
                        await asyncio.sleep(1)
                    if self._shutdown_event.is_set():
                        break
                    print("[XenoX] New API key saved — reconnecting...")
                    _conn_backoff = 3
                    continue

                # Network / timeout errors — log clearly and back off
                is_net_err = any(k in err_str for k in (
                    "TimeoutError", "timed out", "getaddrinfo", "CancelledError",
                    "ConnectionRefusedError", "OSError", "Cannot connect",
                ))
                if is_net_err:
                    _conn_backoff = min(getattr(self, "_conn_backoff", 3) * 2, 60)
                    self._conn_backoff = _conn_backoff
                    self.events.write_log(
                        f"NET: Connection failed — retrying in {_conn_backoff}s. "
                        "(a VPN may be required)"
                    )
                else:
                    self._conn_backoff = 3
            finally:
                confirm_gate.cancel_pending()
                if self._session_tasks is not None:
                    await self._session_tasks.cancel_and_wait()
                    self._session_tasks = None
                self.session = None
            self.set_speaking(False)
            self.events.set_state("DISCONNECTED")


            delay = getattr(self, "_conn_backoff", 3)
            print(f"[XenoX] Reconnecting in {delay}s...")
            try:
                await asyncio.wait_for(self._shutdown_event.wait(), timeout=delay)
                break
            except asyncio.TimeoutError:
                pass

        await self._shutdown_application_runtime()

def main():
    ui = XenoXUI()
    stop_requested = threading.Event()
    runtime_holder: dict[str, XenoXLive] = {}

    def stop_runtime():
        stop_requested.set()
        runtime = runtime_holder.get("runtime")
        if runtime is not None:
            runtime.request_shutdown()

    def runner():
        while not ui._win._ready:
            if stop_requested.wait(0.1):
                return
        xenox = XenoXLive(ui)
        runtime_holder["runtime"] = xenox
        if stop_requested.is_set():
            xenox.request_shutdown()
        try:
            asyncio.run(xenox.run())
        except KeyboardInterrupt:
            print("\n🔴 Shutting down...")
        finally:
            runtime_holder.pop("runtime", None)

    ui._app.aboutToQuit.connect(stop_runtime)
    runtime_thread = threading.Thread(
        target=runner, daemon=True, name="xenox-asyncio-runtime"
    )
    runtime_thread.start()
    ui.root.mainloop()
    stop_runtime()
    runtime_thread.join(timeout=5.0)
    if runtime_thread.is_alive():
        print("[XenoX] Runtime shutdown did not finish within 5 seconds; daemon exit remains enabled.")

if __name__ == "__main__":
    main()
