"""Small injectable JSON HTTP boundary shared by concrete AI adapters."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class HttpTransportError(Exception):
    status_code: int | None
    safe_code: str
    retry_after_seconds: float | None = None
    cause: BaseException | None = None


class JsonTransport(Protocol):
    def post_json(
        self,
        url: str,
        headers: Mapping[str, str],
        payload: Mapping[str, Any],
        timeout_seconds: float,
    ) -> Mapping[str, Any]: ...

    def get_json(
        self,
        url: str,
        headers: Mapping[str, str],
        timeout_seconds: float,
    ) -> Mapping[str, Any]: ...


class RequestsJsonTransport:
    """Production transport; imported lazily so registration stays offline."""

    def post_json(self, url, headers, payload, timeout_seconds):
        import requests

        try:
            response = requests.post(
                url, headers=dict(headers), json=dict(payload), timeout=timeout_seconds
            )
            if response.status_code >= 400:
                retry_after = response.headers.get("Retry-After")
                try:
                    retry_after_seconds = float(retry_after) if retry_after else None
                except ValueError:
                    retry_after_seconds = None
                raise HttpTransportError(
                    response.status_code,
                    f"http_{response.status_code}",
                    retry_after_seconds,
                )
            data = response.json()
            if not isinstance(data, Mapping):
                raise HttpTransportError(None, "invalid_json_response")
            return data
        except HttpTransportError:
            raise
        except requests.Timeout as error:
            raise HttpTransportError(None, "timeout", cause=error) from error
        except requests.RequestException as error:
            raise HttpTransportError(None, "network", cause=error) from error
        except ValueError as error:
            raise HttpTransportError(None, "invalid_json_response", cause=error) from error

    def get_json(self, url, headers, timeout_seconds):
        import requests

        try:
            response = requests.get(url, headers=dict(headers), timeout=timeout_seconds)
            if response.status_code >= 400:
                retry_after = response.headers.get("Retry-After")
                try:
                    retry_after_seconds = float(retry_after) if retry_after else None
                except ValueError:
                    retry_after_seconds = None
                raise HttpTransportError(
                    response.status_code,
                    f"http_{response.status_code}",
                    retry_after_seconds,
                )
            data = response.json()
            if not isinstance(data, Mapping):
                raise HttpTransportError(None, "invalid_json_response")
            return data
        except HttpTransportError:
            raise
        except requests.Timeout as error:
            raise HttpTransportError(None, "timeout", cause=error) from error
        except requests.RequestException as error:
            raise HttpTransportError(None, "network", cause=error) from error
        except ValueError as error:
            raise HttpTransportError(None, "invalid_json_response", cause=error) from error
