"""Every error leaves the API in the same shape, with a sentence that the user can act on."""
from __future__ import annotations

import logging
import re
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, Response
from starlette.exceptions import HTTPException

from ..errors import AppError
from ..middleware import error_response, request_id_of

log = logging.getLogger(__name__)

_LABELS = {
    "qty": "Quantity", "free_qty": "Free quantity", "mrp": "MRP", "ptr": "PTR", "sale_rate": "PTR", "purchase_rate": "Buy rate",
    "gst_pct": "GST %", "discount_pct": "Discount %", "bonus_pct": "Bonus %", "qty_delta": "Quantity", "amount": "Amount",
    "amount_paid": "Amount paid", "available_qty": "Quantity", "name": "Name",
}
_NOT_FOUND = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Page not found</title><body style="font-family:system-ui,sans-serif;max-width:32rem;margin:15vh auto;padding:0 1rem;color:#0f172a">
<h1>Page not found</h1><p>There is nothing at this address.</p><p><a href="/" style="color:#0f766e">Open the app</a></p></body></html>"""


def _describe(error: dict[str, Any]) -> str:
    path = [part for part in error["loc"] if part not in ("body", "query", "path", "header")]
    name = next((part for part in reversed(path) if isinstance(part, str)), "")
    label = _LABELS.get(name) or name.replace("_", " ").capitalize() or "The request"
    line = next((part for part in path if isinstance(part, int)), None)
    where = f"{label} in line {line + 1}" if line is not None and path[0] == "items" else label
    kind, limits = error["type"], error.get("ctx") or {}
    if kind == "missing":
        return f"{where} is missing."
    if kind == "string_too_long":
        return f"{where} is too long (at most {limits.get('max_length')} characters)."
    if kind == "too_long":
        return f"{where}: at most {limits.get('max_length')} entries are possible."
    if kind in ("float_parsing", "float_type", "finite_number", "int_parsing", "int_type", "int_from_float", "int_parsing_size"):
        return f"{where} must be a number."
    if kind == "json_invalid":
        return "The request could not be read."
    return f"{where}: {re.sub(r'^Value error, ', '', error['msg'])}."


def install(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    def app_error(request: Request, exc: AppError) -> Response:
        if exc.status >= 500:
            log.warning("%s: %s (%s)", exc.code, exc, request_id_of(request))
        return error_response(exc.status, str(exc), exc.code, request_id_of(request), **exc.details)

    @app.exception_handler(RequestValidationError)
    def invalid_request(request: Request, exc: RequestValidationError) -> Response:
        messages = list(dict.fromkeys(_describe(error) for error in exc.errors()))
        text = " ".join(messages[:3]) + (f" (and {len(messages) - 3} more)" if len(messages) > 3 else "")
        fields = [".".join(str(part) for part in error["loc"][1:]) for error in exc.errors()]
        return error_response(422, text, "invalid_request", request_id_of(request), fields=fields)

    @app.exception_handler(HTTPException)
    def http_error(request: Request, exc: HTTPException) -> Response:
        if request.url.path.startswith("/api/"):
            message = "This address does not exist." if exc.status_code == 404 else str(exc.detail)
            return error_response(exc.status_code, message, f"http_{exc.status_code}", request_id_of(request))
        return HTMLResponse(_NOT_FOUND, exc.status_code, headers=exc.headers)
