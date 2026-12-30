"""Pages, scripts, styles and fonts.

Everything that a page loads is served under /assets/<version>/, where the version changes with the content.
Browsers and the CDN can therefore keep the files for good, and never combine files of two versions.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from functools import lru_cache

from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

from . import config

STATIC_DIR = config.BASE_DIR / "static"
TEMPLATE_DIR = config.BASE_DIR / "app" / "templates"
_FOREVER = "public, max-age=31536000, s-maxage=31536000, immutable"  # s-maxage is for Vercel's CDN

_PART = re.compile(r"\{\{> ([\w./-]+)\}\}")
_MAIN_SCRIPT = re.compile(r'<script type="module" src="\{\{ASSETS\}\}/js/([\w-]+\.js)">')
_IMPORT = re.compile(r'^import .*"\./([\w-]+\.js)";$', re.MULTILINE)


@lru_cache(maxsize=1)
def version() -> str:
    digest = hashlib.sha256()
    for folder in (STATIC_DIR, TEMPLATE_DIR):
        for path in sorted(file for file in folder.rglob("*") if file.is_file()):
            digest.update(path.relative_to(folder).as_posix().encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


def _read(template: str) -> str:
    return (TEMPLATE_DIR / template).read_text("utf-8")


def _imported_by(script: str) -> list[str]:
    """Everything that a script imports, directly or not."""
    found, unread = [script], [script]
    while unread:
        imports = _IMPORT.findall((STATIC_DIR / "js" / unread.pop(0)).read_text("utf-8"))
        new = [name for name in dict.fromkeys(imports) if name not in found]
        found += new
        unread += new
    return found[1:]


@lru_cache
def render(template: str) -> str:
    """A page or the service worker. Templates can contain:

    {{> file}}    another template
    {{ASSETS}}    the folder of the current scripts, styles and fonts
    {{MODULES}}   preload links for what the page's script imports; one by one, the browser would find them late
    {{VERSION}}, "{{PRECACHE}}"   for the service worker: the version, and the files to keep on the device
    """
    text = _PART.sub(lambda part: _read(part[1]).strip(), _read(template))
    if script := _MAIN_SCRIPT.search(text):
        links = [f'<link rel="modulepreload" href="{{{{ASSETS}}}}/js/{name}">' for name in _imported_by(script[1])]
        text = text.replace("{{MODULES}}", "\n  ".join(links))
    base = f"/assets/{version()}"
    precache = [
        f"{base}/{path.relative_to(STATIC_DIR).as_posix()}"
        for path in sorted(STATIC_DIR.rglob("*")) if path.suffix in (".js", ".css", ".woff2")
    ]
    return text.replace("{{ASSETS}}", base).replace("{{VERSION}}", version()).replace('"{{PRECACHE}}"', json.dumps(precache))


class VersionedFiles(StaticFiles):
    """/assets/<version>/js/main.js -> static/js/main.js"""

    def __init__(self) -> None:
        super().__init__(directory=STATIC_DIR)

    def get_path(self, scope: Scope) -> str:
        return super().get_path(scope).partition(os.sep)[2]

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        current = f"/assets/{version()}/" in scope["path"]
        response.headers["Cache-Control"] = _FOREVER if current else "no-cache"
        return response
