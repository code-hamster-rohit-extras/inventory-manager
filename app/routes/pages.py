"""The web pages. They contain no data; the scripts fetch it once the user has signed in."""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import FileResponse, HTMLResponse, Response

from .. import assets

router = APIRouter()

_ALWAYS_CHECK = {"Cache-Control": "no-cache"}


def _page(template: str) -> HTMLResponse:
    return HTMLResponse(assets.render(template), headers=_ALWAYS_CHECK)


@router.get("/")
def main_page() -> HTMLResponse:
    return _page("index.html")


@router.get("/shared")
def shared_page() -> HTMLResponse:
    return _page("shared.html")


@router.get("/privacy")
def privacy_page() -> HTMLResponse:
    return _page("privacy.html")


@router.get("/offline")
def offline_page() -> HTMLResponse:
    return _page("offline.html")


@router.get("/sw.js")
def service_worker() -> Response:
    return Response(assets.render("sw.js"), media_type="text/javascript", headers=_ALWAYS_CHECK)


@router.get("/favicon.ico")
def favicon() -> FileResponse:
    return FileResponse(assets.STATIC_DIR / "icons" / "icon-192.png", headers={"Cache-Control": "public, max-age=86400"})
