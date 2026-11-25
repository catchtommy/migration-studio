"""JSON over HTTPS for the platform clients (the process trusts the OS certificate store, app/main.py; HTTPS_PROXY
and NO_PROXY in the environment apply)."""

import json
import urllib.error
import urllib.request

TIMEOUT_SECONDS = 15.0


class PlatformError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def call(method: str, url: str, headers: dict, body: dict | None = None, timeout: float = TIMEOUT_SECONDS):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Accept": "application/json", **headers}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - the repository's host
            raw = response.read()
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:300]
        except OSError:
            pass
        hint = {401: ": the access token was refused", 403: ": the access token lacks the permission",
                404: ": not found (or the token can't see it)"}.get(e.code, "")
        raise PlatformError(f"HTTP {e.code}{hint}{' (' + detail + ')' if detail and not hint else ''}", e.code) from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise PlatformError(f"couldn't reach it ({getattr(e, 'reason', e)})") from e
    try:
        return json.loads(raw) if raw else {}
    except ValueError as e:
        raise PlatformError("its answer isn't JSON (a sign-in page from a proxy?)") from e
