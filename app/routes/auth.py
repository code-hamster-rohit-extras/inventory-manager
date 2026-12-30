"""Sign-in with Google. The same consent gives access to the app's own folder in the user's Drive."""
from __future__ import annotations

import hashlib
import logging
import re
import secrets
from typing import Any
from urllib.parse import urlencode

import requests
from fastapi import APIRouter, Request, Response
from fastapi.responses import RedirectResponse

from .. import config, security
from ..errors import AppError, InvalidInput
from ..security import LOCAL_OWNER, USER_DRIVE, User
from . import deps

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/auth")

STATE_COOKIE = "inv_oauth_state"
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN_URL = "https://oauth2.googleapis.com/token"
_PROFILE_URL = "https://openidconnect.googleapis.com/v1/userinfo"
_PAGE = re.compile(r"/[\w/-]*", re.ASCII)


class _SignInFailed(Exception):
    """``reason`` is a code that the sign-in page turns into a sentence."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _own_page(path: str) -> str:
    """The page to return to; never an address on another website."""
    return path if _PAGE.fullmatch(path) and not path.startswith("//") else "/"


def _redirect_uri(request: Request) -> str:
    if config.GOOGLE_REDIRECT_URI:
        return config.GOOGLE_REDIRECT_URI
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{'https' if deps.is_https(request) else 'http'}://{host}/api/auth/google/callback"


@router.get("/status")
def status(request: Request, response: Response) -> dict[str, Any]:
    needed = deps.sign_in_needed()
    if problem := security.setup_problem():
        return {"auth_required": True, "google_oauth_enabled": False, "authenticated": False, "user": None, "setup_problem": problem}
    cookie = request.cookies.get(security.SESSION_COOKIE, "")
    user = security.read_session(cookie) or (None if needed else LOCAL_OWNER)
    if security.should_renew(cookie):
        deps.set_session_cookie(request, response, user)
    return {
        "auth_required": needed,
        "google_oauth_enabled": config.GOOGLE_SIGN_IN_ENABLED,
        "authenticated": user is not None,
        "user": None if user is None else {
            "username": user.email or user.name, "email": user.email, "display_name": user.name, "role": user.role, "drive_mode": user.drive_mode,
        },
        "setup_problem": "",
    }


@router.get("/google/start")
def google_start(request: Request, next: str = "/") -> RedirectResponse:
    if not config.GOOGLE_SIGN_IN_ENABLED:
        raise InvalidInput(security.setup_problem() or "Google sign-in is not set up on this installation.")
    state = f"{secrets.token_urlsafe(24)}|{_own_page(next)}"
    query = urlencode({
        "client_id": config.GOOGLE_CLIENT_ID,
        "redirect_uri": _redirect_uri(request),
        "response_type": "code",
        "scope": f"openid email profile {DRIVE_SCOPE}",
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    })
    response = RedirectResponse(f"{_AUTHORIZE_URL}?{query}", status_code=302)
    response.set_cookie(STATE_COOKIE, state, max_age=600, httponly=True, samesite="lax", secure=deps.is_https(request), path="/api/auth")
    return response


@router.get("/google/callback")
def google_callback(request: Request, code: str = "", state: str = "", error: str = "") -> RedirectResponse:
    expected = request.cookies.get(STATE_COOKIE, "")
    page = _own_page(state.partition("|")[2])
    try:
        if error:
            raise _SignInFailed("cancelled" if error == "access_denied" else "google_error")
        if not code or not expected or not secrets.compare_digest(state.encode(), expected.encode()):
            raise _SignInFailed("expired")
        user = _finish_sign_in(request, code)
        deps.open_workspace(request, user)
        _refresh_shared_access(request, user)
        response = RedirectResponse(page, status_code=302)
        deps.set_session_cookie(request, response, user)
    except _SignInFailed as exc:
        log.warning("Google sign-in failed: %s", exc.reason)
        response = RedirectResponse(f"{page}?auth_error={exc.reason}", status_code=302)
    response.delete_cookie(STATE_COOKIE, path="/api/auth")
    return response


def _finish_sign_in(request: Request, code: str) -> User:
    try:
        answer = requests.post(_TOKEN_URL, timeout=20, data={
            "code": code, "client_id": config.GOOGLE_CLIENT_ID, "client_secret": config.GOOGLE_CLIENT_SECRET,
            "redirect_uri": _redirect_uri(request), "grant_type": "authorization_code",
        })
        if answer.status_code != 200:
            raise _SignInFailed("expired" if answer.status_code == 400 else "google_error")
        tokens = answer.json()
        if DRIVE_SCOPE not in (tokens.get("scope") or DRIVE_SCOPE).split():
            raise _SignInFailed("drive_not_allowed")  # the box for Drive was left unticked
        if not tokens.get("access_token") or not tokens.get("refresh_token"):
            raise _SignInFailed("google_error")
        answer = requests.get(_PROFILE_URL, timeout=15, headers={"Authorization": f"Bearer {tokens['access_token']}"})
        if answer.status_code != 200:
            raise _SignInFailed("google_error")
        profile = answer.json()
    except (requests.RequestException, ValueError) as exc:
        raise _SignInFailed("google_unreachable") from exc
    email = (profile.get("email") or "").strip().lower()
    if not email or profile.get("email_verified") is False:
        raise _SignInFailed("no_email")
    owner_id = f"g_{hashlib.sha256(email.encode()).hexdigest()[:12]}"
    return User(
        id=owner_id, workspace=owner_id, name=(profile.get("name") or email.split("@")[0]).strip()[:100], email=email,
        drive_mode=USER_DRIVE, refresh_token=tokens["refresh_token"],
    )


def _refresh_shared_access(request: Request, user: User) -> None:
    """People who may view this workspace use the owner's stored access, so it follows each sign-in."""
    try:
        request.app.state.sharing.refresh_token_of(user)
    except AppError as exc:
        log.warning("Could not renew the access of viewers: %s", exc)


@router.post("/logout")
def logout(response: Response) -> dict[str, bool]:
    response.delete_cookie(security.SESSION_COOKIE)
    return {"ok": True}
