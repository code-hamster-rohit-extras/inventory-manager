"""What happens around every request: ids, security headers, logging and last-resort error handling."""
from __future__ import annotations

import logging
import time
import uuid
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import config

log = logging.getLogger("app.access")

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_FORM_OVERHEAD = 200_000  # part headers and text fields around the uploaded files

SECURITY_HEADERS = {
    "Content-Security-Policy": "; ".join((
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self' blob:",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    )),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(self), microphone=(), geolocation=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin-allow-popups",
}


def error_response(status: int, message: str, code: str, request_id: str, **details: Any) -> JSONResponse:
    """The one shape of every error: ``detail`` is a sentence for the user."""
    return JSONResponse({**details, "detail": message, "code": code, "request_id": request_id}, status_code=status)


class VercelPathRestoreMiddleware:
    """vercel.json sends every request to one function and passes the original path as ``__path``."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and b"__path=" in scope.get("query_string", b""):
            pairs = parse_qsl(scope["query_string"].decode("latin-1"), keep_blank_values=True)
            position = next((index for index, (key, _) in enumerate(pairs) if key == "__path"), None)
            if position is not None:
                path = "/" + unquote(pairs.pop(position)[1]).lstrip("/")
                scope = {**scope, "path": path, "raw_path": path.encode(), "query_string": urlencode(pairs).encode("latin-1")}
        await self.app(scope, receive, send)


class RequestMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started, request_id, path = time.perf_counter(), uuid.uuid4().hex[:10], scope["path"]
        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        status = 0

        async def send_with_headers(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
                if path == "/docs" or headers.get("content-type", "").startswith("application/pdf"):
                    # It would block the browser's own PDF viewer, and the API explorer (which only exists locally).
                    del headers["Content-Security-Policy"]
                if config.IS_VERCEL:
                    headers.setdefault("Strict-Transport-Security", "max-age=31536000")
                if path.startswith("/api/"):
                    headers.setdefault("Cache-Control", "no-store")
                if store := state.get("store"):
                    headers["X-Store-Event"] = store.last_event_id
            await send(message)

        refused = _refusal(scope, request_id)
        try:
            await (refused or self.app)(scope, receive, send_with_headers)
        except Exception:
            log.exception("%s %s failed (%s)", scope["method"], path, request_id)
            if status:  # the answer had already started
                raise
            message = f"Something went wrong on our side. Check whether your change was saved before you repeat it. (Reference {request_id})"
            await error_response(500, message, "internal_error", request_id)(scope, receive, send_with_headers)
        # The query string may contain names of people, so it is not logged.
        log.info("%s %s %s %.0f ms %s", scope["method"], path, status, (time.perf_counter() - started) * 1000, request_id)


def _refusal(scope: Scope, request_id: str) -> JSONResponse | None:
    """Requests that are answered without looking at them any further."""
    if scope["method"] in _SAFE_METHODS:
        return None
    headers = Headers(scope=scope)
    if _is_cross_site(headers):
        return error_response(403, "This request came from another website and was blocked.", "cross_site", request_id)
    length = headers.get("content-length", "")
    if length.isdigit() and int(length) > config.MAX_UPLOAD_BYTES + _FORM_OVERHEAD:
        limit = config.MAX_UPLOAD_BYTES / 1024 / 1024
        return error_response(413, f"These files are too large. Up to {limit:.0f} MB can be sent at once.", "too_large", request_id)
    return None


def _is_cross_site(headers: Headers) -> bool:
    """Other websites must not be able to change data with the user's cookie, or on a computer without sign-in."""
    if (site := headers.get("sec-fetch-site")) is not None:
        return site not in ("same-origin", "none")
    origin = headers.get("origin")
    return bool(origin) and urlsplit(origin).netloc not in (headers.get("host"), headers.get("x-forwarded-host"))


def request_id_of(request: Request) -> str:
    return getattr(request.state, "request_id", "")
