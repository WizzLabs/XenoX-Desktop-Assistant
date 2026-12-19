"""Application-owned preparation of the reachable Android gateway endpoint."""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse

from websockets.sync.client import connect
import psutil

from memory.config_manager import BASE_DIR
from .pairing import GatewayPairingClient, gateway_opener, gateway_origin


logger = logging.getLogger(__name__)


def _ensure_terminal_logging() -> None:
    """Make development pairing diagnostics visible when no app logger exists."""
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )


LOCAL_GATEWAY_URL = "http://127.0.0.1:8765"
GATEWAY_PORT = 8765
_PUBLIC_URL = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)
_TUNNEL_READY = re.compile(r"registered tunnel connection", re.IGNORECASE)

# Cloudflare Quick Tunnels emit a trycloudflare.com hostname before its DNS
# record has propagated to public resolvers.  Polling for up to this long
# avoids a guaranteed race on every automated tunnel startup.
DNS_RETRY_TIMEOUT = 30.0   # seconds — bounded so the UI never hangs forever
DNS_RETRY_INTERVAL = 0.5   # seconds — short enough to feel responsive


def _project_cloudflared_path() -> Path:
    base = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
    return base / "gateway" / ("cloudflared.exe" if os.name == "nt" else "cloudflared")


class EndpointStage(str, Enum):
    GATEWAY = "Gateway unavailable"
    CLOUDFLARED = "Secure tunnel launch failed"
    TUNNEL_URL = "Secure tunnel address unavailable"
    DNS = "Public address could not be resolved"
    TLS = "Secure certificate connection failed"
    PUBLIC_HEALTH = "Public gateway verification failed"
    WEBSOCKET = "Secure WebSocket connection failed"
    PAIRING_AUTHENTICATION = "Pairing authentication failed"
    PAIRING_APPROVAL = "Device approval failed"
    CANCELLED = "Connection preparation cancelled"


class EndpointPreparationError(RuntimeError):
    """Stage-specific failure with safe diagnostics for the pairing UI."""

    def __init__(self, stage: EndpointStage, reason: str, *, detail: str = "", endpoint: str = ""):
        super().__init__(reason)
        self.stage = stage
        self.reason = reason
        self.detail = detail
        self.endpoint = endpoint


@dataclass(frozen=True)
class PreparedGatewayEndpoint:
    gateway_url: str
    admin_token: str = field(repr=False)


class GatewayEndpointManager:
    """Owns an on-demand local gateway and Cloudflare Quick Tunnel.

    Configured origins fail closed. Quick Tunnel mode starts the retained
    gateway and an installed/configured ``cloudflared`` on user request.
    Processes it did not create are never terminated.
    """

    def __init__(self, *, environ=None, urlopen=None, popen=None, which=None, ownership_path=None):
        self._environ = os.environ if environ is None else environ
        self._urlopen = urlopen or self._open_health
        self._popen = subprocess.Popen if popen is None else popen
        self._which = shutil.which if which is None else which
        self._gateway_process = None
        self._tunnel_process = None
        self._prepared: PreparedGatewayEndpoint | None = None
        self._instance_id = ""
        self._last_health_error: tuple[EndpointStage, str] | None = None
        self._lock = threading.Lock()
        self._cancelled = threading.Event()
        self._project_root = Path(__file__).resolve().parents[1]
        self._ownership_path = Path(ownership_path) if ownership_path else BASE_DIR / "config" / "gateway-owner.json"

    @staticmethod
    def _open_health(url: str, *, timeout: int):
        return gateway_opener(url).open(url, timeout=timeout)

    def pairing_client(self, gateway_url: str) -> GatewayPairingClient:
        """UI input can select a trusted gateway but cannot redirect its secret."""
        origin = gateway_origin(gateway_url)
        prepared = self._prepared
        if prepared and origin == prepared.gateway_url and not self._cancelled.is_set():
            admin_origin = origin
            if self._instance_id:
                # A generated hostname only routes phone traffic. Keep admin local.
                if (not self._gateway_process or self._gateway_process.poll() is not None
                        or not self._tunnel_process or self._tunnel_process.poll() is not None
                        or not self._healthy(LOCAL_GATEWAY_URL, expected_instance=self._instance_id)
                        or self._cancelled.is_set()):
                    raise RuntimeError("local gateway session expired")
                admin_origin = LOCAL_GATEWAY_URL
            return GatewayPairingClient(origin, prepared.admin_token, admin_origin=admin_origin)
        configured = str(self._environ.get("XENOX_GATEWAY_URL", "")).strip()
        if not configured or origin != gateway_origin(configured):
            raise ValueError("gateway is not the approved XENOX_GATEWAY_URL")
        token = str(self._environ.get("XENOX_GATEWAY_ADMIN_TOKEN", "")).strip()
        return GatewayPairingClient(origin, token)

    @property
    def admin_token(self) -> str:
        if self._prepared:
            return self._prepared.admin_token
        return str(self._environ.get("XENOX_GATEWAY_ADMIN_TOKEN", ""))

    def ensure_reachable(self, *, fresh_quick_tunnel: bool = False, progress=None) -> PreparedGatewayEndpoint:
        with self._lock:
            try:
                return self._prepare(fresh_quick_tunnel, progress)
            except Exception:
                self.close()
                raise

    def _check_cancelled(self):
        if self._cancelled.is_set():
            raise EndpointPreparationError(
                EndpointStage.CANCELLED, "Secure connection preparation was cancelled."
            )

    def _prepare(self, fresh_quick_tunnel, progress):
        _ensure_terminal_logging()
        report = progress or (lambda _stage: None)
        self._cancelled.clear()
        if (self._prepared
                and (not fresh_quick_tunnel or self._instance_id)
                and (not fresh_quick_tunnel or self._tunnel_process is not None)
                and self._healthy(self._prepared.gateway_url, expected_instance=self._instance_id)
                and (self._tunnel_process is None or self._tunnel_process.poll() is None)
                and (self._gateway_process is None or self._gateway_process.poll() is None)):
            self._check_cancelled()
            report("Public URL verified")
            return self._prepared
        self._prepared = None
        self._instance_id = ""
        self._cleanup_owned()
        self._check_cancelled()

        token = str(self._environ.get("XENOX_GATEWAY_ADMIN_TOKEN", "")).strip()
        configured = str(self._environ.get("XENOX_GATEWAY_URL", "")).strip().rstrip("/")
        if not fresh_quick_tunnel and configured:
            configured = gateway_origin(configured)
            if not token:
                raise EndpointPreparationError(
                    EndpointStage.PAIRING_AUTHENTICATION, "Configured gateway requires an administrator token."
                )
            self._require_dns(configured)
            if not self._healthy(configured):
                stage, detail = self._last_health_error or (EndpointStage.PUBLIC_HEALTH, "health_failed")
                raise EndpointPreparationError(
                    stage, "The configured gateway did not pass verification.", detail=detail
                )
            self._require_websocket_upgrade(configured)
            self._check_cancelled()
            self._prepared = PreparedGatewayEndpoint(configured, token)
            return self._prepared

        # Temporary gateways must never reuse credentials for the configured server.
        token = secrets.token_urlsafe(48)
        self._instance_id = "gateway_" + secrets.token_urlsafe(18)
        logger.info("Android pairing: local gateway startup begins")
        report("Preparing gateway")
        self._check_cancelled()
        self._ensure_local_gateway(token)
        logger.info("Android pairing: local gateway is healthy")
        report("Gateway healthy")
        logger.info("Android pairing: Cloudflare Quick Tunnel startup begins")
        report("Starting Cloudflare")
        self._check_cancelled()
        public_url = gateway_origin(self._start_quick_tunnel())
        logger.info("Android pairing: public URL obtained: %s", public_url)
        report("Public URL obtained")
        self._require_dns(public_url)
        logger.info("Android pairing: public HTTPS health verification begins: %s", public_url)
        if not self._wait_healthy(public_url, timeout=20.0, expected_instance=self._instance_id):
            self._check_cancelled()
            stage, detail = self._last_health_error or (EndpointStage.PUBLIC_HEALTH, "health_timeout")
            logger.info("Android pairing: public HTTPS health verification failed: %s (%s)", public_url, detail)
            self.close()
            raise EndpointPreparationError(
                stage, (
                    "The secure certificate connection could not be verified."
                    if stage is EndpointStage.TLS
                    else "The secure link did not reach this XenoX gateway."
                ), detail=detail, endpoint=public_url,
            )
        logger.info("Android pairing: public HTTPS health verification succeeded: %s", public_url)
        logger.info("Android pairing: WebSocket verification begins: %s", public_url)
        self._require_websocket_upgrade(public_url)
        logger.info("Android pairing: WebSocket verification succeeded: %s", public_url)
        report("Public URL verified")
        self._check_cancelled()
        self._prepared = PreparedGatewayEndpoint(public_url, token)
        return self._prepared

    def cancel(self) -> None:
        """Cancel the active attempt and stop only processes this manager owns."""
        self._cancelled.set()
        self._prepared = None
        self._cleanup_owned()

    def close(self) -> None:
        self.cancel()
        self._prepared = None

    def _cleanup_owned(self) -> None:
        tunnel, gateway = self._tunnel_process, self._gateway_process
        self._tunnel_process = None
        self._gateway_process = None
        for process in (tunnel, gateway):
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except Exception:
                    process.kill()
        self._remove_ownership_if_owned(gateway)

    def _ensure_local_gateway(self, token: str) -> None:
        if self._healthy(LOCAL_GATEWAY_URL):
            # Expose only our own gateway. A matching health document alone
            # cannot prove ownership of an external listener on this port.
            if not self._recover_stale_gateway():
                owner = self._port_owner_pid()
                raise EndpointPreparationError(
                    EndpointStage.GATEWAY,
                    "Port 8765 is in use. XenoX could not verify ownership of the listener.",
                    detail=f"port=8765; pid={owner or 'unknown'}; ownership=unverified; recovery=not_attempted",
                )
            if not self._wait_port_free(timeout=5.0):
                raise EndpointPreparationError(
                    EndpointStage.GATEWAY,
                    "Previous XenoX gateway could not release port 8765.",
                    detail="port=8765; ownership=verified; recovery=release_timeout",
                )
        environment = dict(os.environ)
        environment.update(dict(self._environ))
        environment["XENOX_GATEWAY_ADMIN_TOKEN"] = token
        environment["XENOX_GATEWAY_HOST"] = "127.0.0.1"
        environment["XENOX_GATEWAY_INSTANCE_ID"] = self._instance_id
        if getattr(sys, "frozen", False):
            db = BASE_DIR / "gateway" / "xenox-gateway.db"
            db.parent.mkdir(parents=True, exist_ok=True)
            environment.setdefault("XENOX_GATEWAY_DB", str(db))
        self._check_cancelled()
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            self._gateway_process = self._popen(
                [sys.executable, "-m", "gateway.app"],
                cwd=str(Path(__file__).resolve().parents[1]), env=environment,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
        except OSError as exc:
            logger.info("Android pairing: local gateway startup failed: %s", type(exc).__name__)
            raise EndpointPreparationError(
                EndpointStage.GATEWAY, "XenoX could not start its local gateway.",
                detail=type(exc).__name__,
            ) from None
        self._write_ownership()
        if not self._wait_healthy(LOCAL_GATEWAY_URL, timeout=10.0, expected_instance=self._instance_id):
            self._check_cancelled()
            logger.info("Android pairing: local gateway health verification failed")
            self.close()
            raise EndpointPreparationError(
                EndpointStage.GATEWAY, "XenoX could not start its local gateway."
            )

    def _start_quick_tunnel(self) -> str:
        configured_path = str(self._environ.get("XENOX_CLOUDFLARED_PATH", "")).strip()
        project_local = _project_cloudflared_path()
        executable = configured_path or (
            str(project_local) if project_local.is_file() else self._which("cloudflared")
        )
        if not executable or not Path(executable).is_file():
            logger.info("Android pairing: Cloudflare Quick Tunnel startup failed: executable unavailable")
            self.close()
            raise EndpointPreparationError(
                EndpointStage.CLOUDFLARED, "The secure tunnel component is unavailable."
            )
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            self._tunnel_process = self._popen(
                [executable, "tunnel", "--url", LOCAL_GATEWAY_URL, "--no-autoupdate"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                encoding="utf-8", errors="replace", creationflags=flags,
                env={k: v for k, v in os.environ.items() if k != "XENOX_GATEWAY_ADMIN_TOKEN"},
            )
        except OSError as exc:
            logger.info("Android pairing: Cloudflare Quick Tunnel startup failed: %s", type(exc).__name__)
            self.close()
            raise EndpointPreparationError(
                EndpointStage.CLOUDFLARED, "XenoX could not start the secure tunnel.",
                detail=type(exc).__name__,
            ) from None
        self._check_cancelled()
        process = self._tunnel_process
        self._write_ownership()
        lines: queue.Queue[str | None] = queue.Queue(maxsize=64)
        discovered = threading.Event()

        def read_output() -> None:
            try:
                for line in process.stdout:
                    # Keep draining the pipe while connected, without retaining logs.
                    if discovered.is_set() or not (_PUBLIC_URL.search(line) or _TUNNEL_READY.search(line)):
                        continue
                    try:
                        lines.put_nowait(line)
                    except queue.Full:
                        continue
            finally:
                if not discovered.is_set():
                    try:
                        lines.put_nowait(None)
                    except queue.Full:
                        pass

        threading.Thread(target=read_output, name="xenox-tunnel-output", daemon=True).start()
        deadline = time.monotonic() + 20.0
        public_url = ""
        ready = False
        process_exited = False
        while time.monotonic() < deadline:
            if self._cancelled.is_set():
                self._cleanup_owned()
                raise EndpointPreparationError(
                    EndpointStage.CANCELLED, "Secure connection preparation was cancelled."
                )
            if process.poll() is not None:
                process_exited = True
                break
            try:
                line = lines.get(timeout=0.25)
            except queue.Empty:
                continue
            if line is None:
                break
            match = _PUBLIC_URL.search(line or "")
            if match and not public_url:
                public_url = match.group(0).rstrip("/")
                logger.info("Android pairing: fresh public URL extracted from cloudflared: %s", public_url)
                logger.info("Android pairing: waiting for tunnel readiness: %s", public_url)
                if ready:
                    discovered.set()
                    return public_url
            if _TUNNEL_READY.search(line or ""):
                ready = True
                logger.info("Android pairing: tunnel ready/registered")
                if public_url:
                    discovered.set()
                    return public_url
        self.close()
        detail = (
            "tunnel_exited_before_ready" if process_exited
            else "tunnel_readiness_timeout" if public_url
            else "public_url_unavailable"
        )
        if public_url:
            logger.info("Android pairing: tunnel readiness failed: %s", public_url)
        else:
            logger.info("Android pairing: Cloudflare Quick Tunnel did not provide a public URL")
        raise EndpointPreparationError(
            EndpointStage.TUNNEL_URL,
            "The secure tunnel did not become ready." if public_url
            else "The secure tunnel did not provide a public address.",
            detail=detail, endpoint=public_url,
        )

    def _wait_healthy(self, url: str, *, timeout: float, expected_instance: str = "") -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._cancelled.is_set():
                return False
            if self._gateway_process and self._gateway_process.poll() is not None:
                self._last_health_error = (EndpointStage.GATEWAY, "gateway_exited")
                return False
            if self._healthy(url, expected_instance=expected_instance):
                return True
            self._cancelled.wait(0.2)
        return False

    def _healthy(self, url: str, *, expected_instance: str = "") -> bool:
        self._last_health_error = None
        try:
            with self._urlopen(url.rstrip("/") + "/health", timeout=3) as response:
                value = json.loads(response.read().decode("utf-8"))
            valid = (
                value.get("service") == "xenox-device-gateway"
                and value.get("status") == "ok"
                and (not expected_instance or value.get("instanceId") == expected_instance)
            )
            if not valid:
                self._last_health_error = (EndpointStage.PUBLIC_HEALTH, "gateway_identity_mismatch")
            return valid
        except HTTPError as exc:
            self._last_health_error = (EndpointStage.PUBLIC_HEALTH, f"HTTP {exc.code}")
            return False
        except URLError as exc:
            reason = exc.reason
            stage = EndpointStage.TLS if isinstance(reason, ssl.SSLError) else EndpointStage.PUBLIC_HEALTH
            self._last_health_error = (stage, type(reason).__name__)
            return False
        except ssl.SSLError as exc:
            self._last_health_error = (EndpointStage.TLS, type(exc).__name__)
            return False
        except Exception as exc:
            self._last_health_error = (EndpointStage.PUBLIC_HEALTH, type(exc).__name__)
            return False

    def _require_dns(self, url: str) -> None:
        """Wait for the same OS resolver used by HTTPS and WebSocket clients.

        An unrelated DNS server seeing a record does not unblock these clients.
        Respect host DNS policy and wait for local negative caches to expire.
        """
        parsed = urlparse(url)
        host = parsed.hostname or ""
        deadline = time.monotonic() + DNS_RETRY_TIMEOUT
        while True:
            self._check_cancelled()
            try:
                if socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM):
                    self._check_cancelled()
                    return
                detail = "empty_address_list"
            except OSError as exc:
                detail = type(exc).__name__
            self._check_cancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.close()
                raise EndpointPreparationError(
                    EndpointStage.DNS, "The secure tunnel address could not be resolved.",
                    detail=detail, endpoint=url,
                )
            self._cancelled.wait(timeout=min(DNS_RETRY_INTERVAL, remaining))

    def _require_websocket_upgrade(self, url: str) -> None:
        ws_url = "wss://" + (urlparse(url).netloc or "") + "/v1/ws/device"
        try:
            with connect(ws_url, open_timeout=8, close_timeout=2, max_size=64 * 1024):
                return
        except ssl.SSLError as exc:
            logger.info("Android pairing: WebSocket verification failed: %s", type(exc).__name__)
            self.close()
            raise EndpointPreparationError(
                EndpointStage.TLS, "The secure certificate connection could not be verified.",
                detail=type(exc).__name__, endpoint=url,
            ) from None
        except Exception as exc:
            self.close()
            cause = getattr(exc, "__cause__", None)
            if isinstance(cause, ssl.SSLError):
                logger.info("Android pairing: WebSocket verification failed: %s", type(cause).__name__)
                raise EndpointPreparationError(
                    EndpointStage.TLS, "The secure certificate connection could not be verified.",
                    detail=type(cause).__name__, endpoint=url,
                ) from None
            logger.info("Android pairing: WebSocket verification failed: %s", type(exc).__name__)
            raise EndpointPreparationError(
                EndpointStage.WEBSOCKET, "The public gateway did not accept a secure WebSocket connection.",
                detail=type(exc).__name__, endpoint=url,
            ) from None

    def _port_owner_pid(self) -> int | None:
        try:
            for connection in psutil.net_connections(kind="tcp"):
                if (
                    connection.status == psutil.CONN_LISTEN
                    and connection.laddr
                    and connection.laddr.port == GATEWAY_PORT
                ):
                    return connection.pid
        except (psutil.Error, OSError):
            pass
        return None

    def _recover_stale_gateway(self) -> bool:
        pid = self._port_owner_pid()
        if not pid:
            return False
        try:
            process = psutil.Process(pid)
            command = tuple(process.cmdline())
            parent_pid = process.ppid()
            parent_alive = bool(parent_pid and psutil.pid_exists(parent_pid))
        except (psutil.Error, OSError):
            return False
        normalized = " ".join(command).lower().replace("\\", "/")
        command_matches = " -m gateway.app" in normalized
        health = self._health_payload(LOCAL_GATEWAY_URL)
        service_matches = bool(health and health.get("service") == "xenox-device-gateway")
        record = self._read_ownership()
        recorded = bool(
            record
            and record.get("gatewayPid") == pid
            and record.get("projectRoot") == str(self._project_root)
            and record.get("instanceId") == str((health or {}).get("instanceId", ""))
        )
        recorded_stale = recorded and command_matches and service_matches and not parent_alive
        if not recorded_stale or not record.get("instanceId"):
            return False
        self._terminate_recorded_tunnel(record)
        try:
            process.terminate()
            process.wait(timeout=5)
        except psutil.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)
        except (psutil.Error, OSError):
            return False
        self._remove_ownership_file()
        return True

    def _terminate_recorded_tunnel(self, record: dict | None) -> None:
        if not record or not isinstance(record.get("tunnelPid"), int):
            return
        try:
            process = psutil.Process(record["tunnelPid"])
            normalized = " ".join(process.cmdline()).lower().replace("\\", "/")
            expected = str(record.get("tunnelExecutable", "")).lower().replace("\\", "/")
            if expected and normalized.startswith(expected) and " tunnel " in normalized and LOCAL_GATEWAY_URL in normalized:
                process.terminate()
                process.wait(timeout=5)
        except (psutil.Error, OSError):
            return

    def _wait_port_free(self, *, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._port_owner_pid() is None:
                return True
            if self._cancelled.wait(0.1):
                return False
        return False

    def _health_payload(self, url: str) -> dict | None:
        try:
            with self._urlopen(url.rstrip("/") + "/health", timeout=3) as response:
                value = json.loads(response.read().decode("utf-8"))
            return value if isinstance(value, dict) else None
        except Exception:
            return None

    def _write_ownership(self) -> None:
        gateway_pid = getattr(self._gateway_process, "pid", None)
        if not isinstance(gateway_pid, int):
            return
        tunnel_pid = getattr(self._tunnel_process, "pid", None)
        tunnel_args = getattr(self._tunnel_process, "args", ()) if self._tunnel_process else ()
        payload = {
            "version": 1,
            "projectRoot": str(self._project_root),
            "instanceId": self._instance_id,
            "ownerPid": os.getpid(),
            "gatewayPid": gateway_pid,
            "tunnelPid": tunnel_pid if isinstance(tunnel_pid, int) else None,
            "tunnelExecutable": str(tunnel_args[0]) if tunnel_args else "",
        }
        self._ownership_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._ownership_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(temporary, self._ownership_path)

    def _read_ownership(self) -> dict | None:
        try:
            value = json.loads(self._ownership_path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else None
        except (OSError, ValueError):
            return None

    def _remove_ownership_if_owned(self, gateway_process) -> None:
        record = self._read_ownership()
        pid = getattr(gateway_process, "pid", None)
        if record and pid and record.get("gatewayPid") == pid and record.get("ownerPid") == os.getpid():
            self._remove_ownership_file()

    def _remove_ownership_file(self) -> None:
        try:
            self._ownership_path.unlink(missing_ok=True)
        except OSError:
            pass
