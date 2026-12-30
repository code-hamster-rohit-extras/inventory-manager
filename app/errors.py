"""Errors raised on purpose. Each one carries the HTTP status and a message that is safe to show."""
from __future__ import annotations

from typing import Any


class AppError(Exception):
    """Base class: ``str(error)`` is always wording the user may see."""

    status = 500
    code = "error"

    def __init__(self, message: str, *, code: str = "", **details: Any) -> None:
        super().__init__(message)
        if code:
            self.code = code
        self.details = details


class InvalidInput(AppError, ValueError):
    """The request cannot be carried out as sent."""

    status = 400
    code = "invalid_input"


class NotFound(InvalidInput):
    status = 404
    code = "not_found"


class Conflict(InvalidInput):
    """Valid input that clashes with the current data; the user has to decide what to do."""

    status = 409
    code = "conflict"


class SignInRequired(AppError):
    status = 401
    code = "sign_in_required"


class AccessDenied(AppError):
    status = 403
    code = "access_denied"


class TooManyRequests(AppError):
    status = 429
    code = "too_many_requests"


class StoreUnavailable(AppError):
    """The workspace cannot be read or written right now. Nothing was saved."""

    status = 503
    code = "storage_unavailable"
