"""Vercel Python serverless entrypoint wrapping our FastAPI app.

Vercel rewrites `/(.*)` to `/api/index?__path=/$1`, which otherwise overwrites
`scope['path']` with `/api/index`. This tiny ASGI wrapper restores the real
original path and strips the internal `__path` query parameter before FastAPI runs.
"""
import sys
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlencode

ROOT = str(Path(__file__).resolve().parent.parent)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app.main import app as fastapi_app  # noqa: E402


class _VercelPathRestoreASGI:
    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            raw_qs = scope.get("query_string", b"").decode("latin-1")
            pairs = parse_qsl(raw_qs, keep_blank_values=True)
            real_path = None
            kept = []
            for k, v in pairs:
                if k == "__path" and real_path is None:
                    real_path = unquote(v)
                else:
                    kept.append((k, v))
            if real_path is not None:
                if not real_path.startswith("/"):
                    real_path = "/" + real_path
                scope = dict(scope)
                scope["path"] = real_path
                scope["raw_path"] = real_path.encode("utf-8")
                scope["query_string"] = urlencode(kept).encode("latin-1")
        await self.inner(scope, receive, send)


app = _VercelPathRestoreASGI(fastapi_app)
