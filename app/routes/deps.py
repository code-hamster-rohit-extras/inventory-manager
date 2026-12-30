"""Who is asking, and which workspace the request is about."""
from __future__ import annotations

import ipaddress
import re
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, Header, Request, Response

from .. import config, security
from ..errors import AccessDenied, InvalidInput, SignInRequired
from ..security import LOCAL_OWNER, USER_DRIVE, User
from ..store import InventoryStore
from ..store.tenants import TenantManager

_REQUEST_KEY = re.compile(r"[\w-]{8,80}", re.ASCII)


def tenants(request: Request) -> TenantManager:
    return request.app.state.tenants


def sign_in_needed() -> bool:
    """Without Google sign-in the app is for one owner on their own computer; on the internet never."""
    return config.GOOGLE_SIGN_IN_ENABLED or config.IS_VERCEL


def current_user(request: Request) -> User:
    if user := security.read_session(request.cookies.get(security.SESSION_COOKIE, "")):
        return user
    if sign_in_needed():
        raise SignInRequired("Please sign in first.")
    _check_local_host(request)
    return LOCAL_OWNER


def _check_local_host(request: Request) -> None:
    """Without sign-in, answer only on this computer's own addresses.

    Otherwise a website could point its own domain at this computer and read everything ("DNS rebinding").
    """
    host = (urlsplit(f"//{request.headers.get('host', '')}").hostname or "").lower()
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if "." in host and not host.endswith((".local", ".lan", ".home", ".localhost")) and host not in config.ALLOWED_HOSTS:
            raise AccessDenied(
                "Sign-in is not set up, so the app can only be opened through this computer's name or IP address.", code="unknown_host",
            ) from None


def open_workspace(request: Request, user: User) -> InventoryStore:
    """The user's store. It still has to be loaded with ``ensure_ready``."""
    manager = tenants(request)
    if user.drive_mode != USER_DRIVE:
        return manager.get_store(user.workspace)
    if not user.refresh_token or not config.GOOGLE_SIGN_IN_ENABLED:
        raise SignInRequired("Your Google sign-in has expired. Please sign in again.")
    return manager.get_user_drive_store(user.id, user.refresh_token, user.name)


def workspace(
    request: Request, user: Annotated[User, Depends(current_user)], x_min_event: Annotated[str, Header(max_length=64)] = "",
) -> InventoryStore:
    store = open_workspace(request, user)
    store.ensure_ready(check_remote=request.method == "GET", min_event=x_min_event)
    request.state.store = store  # its version is sent back in a response header
    return store


def request_key(idempotency_key: Annotated[str, Header()] = "") -> str:
    """Sent with every save. The same key again means the same save again, not another one."""
    if idempotency_key and not _REQUEST_KEY.fullmatch(idempotency_key):
        raise InvalidInput("The Idempotency-Key header is not valid.")
    return idempotency_key


def is_https(request: Request) -> bool:
    return (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip() == "https"


def set_session_cookie(request: Request, response: Response, user: User) -> None:
    response.set_cookie(
        security.SESSION_COOKIE, security.create_session(user), max_age=security.SESSION_MAX_AGE,
        httponly=True, samesite="lax", secure=is_https(request),
    )


CurrentUser = Annotated[User, Depends(current_user)]
Workspace = Annotated[InventoryStore, Depends(workspace)]
RequestKey = Annotated[str, Depends(request_key)]
