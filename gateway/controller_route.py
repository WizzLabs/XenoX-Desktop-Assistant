"""Temporary mobile tunnel owned solely by one desktop access session."""
import hashlib
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import threading
import time
from pathlib import Path
from urllib.error import HTTPError, URLError

from devices.pairing import gateway_opener

QUICK = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com(?=/?(?:[\s|'\x22]|$))")
# Authenticode-verified Cloudflare, Inc. binary in the recovered Windows workspace.
WINDOWS_PIN = "f096265ec2fcbe9bb6e2d64268db167ced3fcbb83d894bdb9e2fcdb26f2ea7e2"


def executable():
    local = Path(__file__).with_name("cloudflared.exe")
    if os.name == "nt" and local.is_file():
        with local.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != WINDOWS_PIN:
                raise RuntimeError("Local cloudflared failed its integrity check.")
        return str(local)
    path = shutil.which("cloudflared")
    if not path or not os.path.isabs(path):
        raise RuntimeError("Install cloudflared on PATH for a temporary tunnel.")
    return path


def _http_issue(status):
    if 300 <= status <= 399:
        return "HTTPS redirected. Use the final dedicated hostname and check Cloudflare Access rules."
    if status in (401, 403):
        return "Route denied. Check Cloudflare Access and that the original Host header reaches XenoX."
    if status == 404:
        return "Controller health path missing. Route /control/ and /pwa/ to HTTP 127.0.0.1:8766."
    if status == 429:
        return "Rate limited. Wait before testing another invitation."
    if status == 502:
        return "Bad gateway. Check the connector can reach http://127.0.0.1:8766 on this desktop."
    if status in (503, 504, 530):
        return "Check the tunnel connector status and DNS route for this hostname."
    return "Check the tunnel target."


def _connector_issue(line):
    """Extract a fixed diagnostic only. Connector logs may contain private data."""
    lower = line.lower()
    if "no such host" in lower or "failed to resolve" in lower:
        return "Cloudflare DNS lookup failed on this desktop."
    if "x509:" in lower or "certificate verify failed" in lower:
        return "Cloudflare TLS validation failed. Check the desktop clock and certificate trust."
    if "429" in lower and "request" in lower:
        return "Cloudflare rate limited this request. Wait before starting another temporary tunnel."
    if "failed to dial" in lower or "failed to connect to edge" in lower:
        return "Cloudflare edge connection failed. Check outbound tunnel connectivity."
    if "config.yml" in lower or "config.yaml" in lower:
        return "Check cloudflared configuration. Use a dedicated hostname for an existing named tunnel."
    return ""


def check_route(origin, instance):
    try:
        with gateway_opener(origin).open(origin + "/control/health", timeout=3) as response:
            if response.status == 200 and json.loads(response.read(512)).get("instance") == instance:
                return ""
            return "The hostname points to another service."
    except HTTPError as error:
        error.close()
        return f"HTTP {error.code}. {_http_issue(error.code)}"
    except (URLError, OSError) as error:
        reason = getattr(error, "reason", error)
        if isinstance(reason, socket.gaierror):
            return "Hostname has not resolved yet."
        if isinstance(reason, ssl.SSLError):
            return "HTTPS certificate verification failed."
        return "HTTPS route is unreachable."
    except (ValueError, AttributeError):
        return "Unexpected response. Check the tunnel target and access rules."


class ControllerRoute:
    def __init__(self, origin):
        self.origin = origin
        self.ready = False
        self.error = ""
        self.note = "Starting private controller…"
        self.stop = threading.Event()
        self.process = None
        self._lock = threading.Lock()
        self._app = None
        self._terminating = False
        self._connector_issue = ""

    @staticmethod
    def _reap(process):
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
                process.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass
        except OSError:
            pass

    def close(self):
        with self._lock:
            self.stop.set()
            self.ready = False
            if self._app is not None:
                self._app.state.origin = None
            process = self.process
            if self._terminating or process is None or process.poll() is not None:
                return
            self._terminating = True
        try:
            process.terminate()
        except OSError:
            pass
        # An owned connector must not outlive the local server or forward a
        # newly reused port. Bound the wait without blocking the Qt thread.
        threading.Thread(target=self._reap, args=(process,),
                         name="mobile-tunnel-shutdown", daemon=False).start()

    def _temporary(self):
        if self.stop.is_set():
            return
        self.note = "Waiting for a temporary Cloudflare hostname…"
        env = {k: v for k, v in os.environ.items()
               if k.upper() in {"PATH", "SYSTEMROOT", "USERPROFILE", "HOME", "TEMP", "TMP", "WINDIR"}}
        program = executable()
        if self.stop.is_set():
            return
        process = subprocess.Popen(
            [program, "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:8766"],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        with self._lock:
            self.process = process
        if self.stop.is_set():
            self.close()
            return

        drained = threading.Event()

        def drain():
            try:
                with process.stdout:
                    for line in process.stdout:
                        if self.stop.is_set() or self.ready:
                            continue
                        issue = _connector_issue(line)
                        if issue:
                            self._connector_issue = issue
                        match = QUICK.search(line)
                        if match and not self.origin:
                            self.origin = match.group()
            finally:
                drained.set()

        threading.Thread(target=drain, daemon=True, name="mobile-tunnel-output").start()
        deadline = time.monotonic() + 30
        while not self.origin and not self.stop.wait(0.1):
            if process.poll() is not None or time.monotonic() >= deadline:
                drained.wait(0.2)
                raise RuntimeError(self._connector_issue or
                                   "No temporary URL received. Check cloudflared and network connectivity.")

    def prepare(self, app):
        try:
            if self.stop.is_set():
                return
            if not self.origin:
                self._temporary()
            with self._lock:
                if self.stop.is_set():
                    return
                self._app = app
                app.state.origin = self.origin
            self.note = "Verifying the public HTTPS route…"
            deadline = time.monotonic() + 40
            while not self.stop.is_set():
                if self.process is not None and self.process.poll() is not None:
                    raise RuntimeError(self._connector_issue or "Temporary tunnel exited before verification.")
                reason = check_route(self.origin, app.state.instance)
                if not reason:
                    with self._lock:
                        if not self.stop.is_set():
                            self.ready = True
                    return
                if reason.startswith(("HTTP 3", "HTTP 401.", "HTTP 403.", "HTTP 429.",
                                      "HTTPS certificate verification failed")):
                    raise RuntimeError(reason)
                self.note = reason + " Retrying…"
                if time.monotonic() >= deadline:
                    raise RuntimeError(self._connector_issue or reason)
                self.stop.wait(1)
        except RuntimeError as error:
            self.error = str(error)
        except OSError:
            self.error = "Cannot launch cloudflared. Check installation, permissions and supported architecture."
        except Exception:
            self.error = "Controller could not start. Check cloudflared and the HTTPS route."
        finally:
            if not self.ready:
                self.close()

