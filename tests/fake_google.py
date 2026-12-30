"""Google sign-in and the parts of the Drive API that the app uses, kept in memory.

It replaces the network below the ``requests`` library, so the real Drive client is tested as well.
One object is one Google account; every store that is opened with it is another server or device.
"""
from __future__ import annotations

import hashlib
import json
import random
import re
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from io import BytesIO
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import requests
from requests.adapters import BaseAdapter

FOLDER = "application/vnd.google-apps.folder"
_FIELDS = ("id", "name", "mimeType", "createdTime", "modifiedTime", "size", "md5Checksum", "parents", "trashed")


class Call:
    def __init__(self, request: requests.PreparedRequest) -> None:
        url = urlsplit(request.url)
        self.method = request.method
        self.host, self.path = url.netloc, url.path
        self.params = {key: values[0] for key, values in parse_qs(url.query).items()}
        self.headers = request.headers
        self.body = request.body.encode() if isinstance(request.body, str) else request.body or b""
        self.name = ""
        if "/upload/" in self.path:
            boundary = re.search(r"boundary=(\w+)", self.headers["Content-Type"]).group(1).encode()
            _, meta, content = self.body.split(b"--" + boundary, 3)[:3]
            self.meta = json.loads(meta.split(b"\r\n\r\n", 1)[1])
            self.content = content.split(b"\r\n\r\n", 1)[1].removesuffix(b"\r\n")
            self.name = self.meta.get("name", "")

    @property
    def is_upload(self) -> bool:
        return "/upload/" in self.path

    @property
    def is_list(self) -> bool:
        return self.method == "GET" and self.path.endswith("/drive/v3/files")

    def __repr__(self) -> str:
        return f"<{self.method} {self.path} {self.name or self.params.get('q', '')}>"


class FakeGoogle(BaseAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.files: dict[str, dict[str, Any]] = {}
        self.calls: list[Call] = []
        self.offset = timedelta()
        self.max_lag = 0  # new files stay out of listings for up to this many requests
        self.random = random.Random(0)
        self.tokens_valid = True
        self.scope = "openid email profile https://www.googleapis.com/auth/drive.file"
        self.profile = {"sub": "1234567890", "email": "owner@example.com", "email_verified": True, "name": "Test Owner"}
        self._rules: list[tuple[Callable[[Call], bool], Callable[[], Any], int]] = []
        self._lock = threading.RLock()
        self._next_id = 0

    # ---------- For tests ----------

    def fail(self, matches: Callable[[Call], bool], status: int | type[Exception] = 503, times: int = 10**9, reason: str = "backendError") -> None:
        """Answer matching requests with an HTTP status, or raise an exception as if the network was down."""
        def outcome() -> Any:
            if isinstance(status, int):
                return _response(status, {"error": {"code": status, "errors": [{"reason": reason}]}})
            raise status("simulated network problem")

        self._rules.append((matches, outcome, times))

    def before(self, matches: Callable[[Call], bool], action: Callable[[], None]) -> None:
        """Run ``action`` once, just before a matching request is handled: something happens elsewhere."""
        def outcome() -> None:
            action()

        self._rules.append((matches, outcome, 1))

    def recover(self) -> None:
        self._rules.clear()

    def advance(self, **delta: float) -> None:
        self.offset += timedelta(**delta)

    def named(self, name: str) -> list[dict[str, Any]]:
        return [file for file in self.files.values() if file["name"] == name and not self._in_trash(file)]

    def folder(self, path: str) -> dict[str, Any]:
        found = None
        for part in ("inventory-manager", *path.split("/")) if path else ("inventory-manager",):
            found = next(
                file for file in self.files.values()
                if file["name"] == part and file["mimeType"] == FOLDER and (found is None or file["parents"] == [found["id"]])
            )
        return found

    def in_folder(self, path: str) -> list[dict[str, Any]]:
        folder_id = self.folder(path)["id"]
        return sorted((file for file in self.files.values() if folder_id in file["parents"]), key=lambda file: file["name"])

    def state(self) -> dict[str, Any]:
        return json.loads(self.named("state.json")[0]["content"])

    # ---------- Transport ----------

    def close(self) -> None:
        pass

    def send(self, request: requests.PreparedRequest, **_options: Any) -> requests.Response:
        call = Call(request)
        action = None
        with self._lock:
            self.calls.append(call)
            for index, (matches, outcome, times) in enumerate(self._rules):
                if matches(call):
                    if times == 1:
                        del self._rules[index]
                    else:
                        self._rules[index] = (matches, outcome, times - 1)
                    action = outcome
                    break
        answer = action() if action else None  # outside the lock, because it may cause further requests
        if answer is None:
            with self._lock:
                answer = self._handle(call)
        answer.request, answer.url = request, request.url
        return answer

    def _handle(self, call: Call) -> requests.Response:
        if call.host == "oauth2.googleapis.com":
            if not self.tokens_valid:
                return _response(400, {"error": "invalid_grant"})
            return _response(200, {"access_token": f"token-{len(self.calls)}", "expires_in": 3600, "refresh_token": "refresh-1", "scope": self.scope})
        if call.host == "openidconnect.googleapis.com":
            return _response(200, self.profile)
        if call.host != "www.googleapis.com":
            raise AssertionError(f"unexpected request to {call.host}")
        if not call.headers.get("Authorization", "").startswith("Bearer token-"):
            return _response(401, {"error": {"errors": [{"reason": "authError"}]}})
        file_id = call.path.rsplit("/files", 1)[1].strip("/")
        if file_id:
            return self._handle_file(call, file_id)
        if call.is_list:
            return self._list(call)
        meta = call.meta if call.is_upload else json.loads(call.body)
        for parent in meta.get("parents", []):
            if parent not in self.files:
                return _response(404, {"error": {"errors": [{"reason": "notFound"}]}})
        return self._stored(self._create(meta, call.content if call.is_upload else b""))

    def _handle_file(self, call: Call, file_id: str) -> requests.Response:
        file = self.files.get(file_id)
        if file is None:
            return _response(404, {"error": {"errors": [{"reason": "notFound"}]}})
        if call.method == "DELETE":
            del self.files[file_id]
            return _response(204, None)
        if call.method == "PATCH":
            file.update({"name": (call.meta if call.is_upload else json.loads(call.body)).get("name", file["name"]), "modifiedTime": self._time()})
            if call.is_upload:
                file["content"] = call.content
            if parent := call.params.get("addParents"):
                file["parents"] = [parent]
            return self._stored(file)
        if call.params.get("alt") == "media":
            return _response(200, file["content"])
        return self._stored(file)

    def _create(self, meta: dict[str, Any], content: bytes) -> dict[str, Any]:
        self._next_id += 1
        file = {
            "id": f"file{self._next_id:06d}", "name": meta["name"], "mimeType": meta.get("mimeType", "application/octet-stream"),
            "parents": meta.get("parents", []), "content": content, "trashed": False,
            "createdTime": self._time(), "modifiedTime": self._time(),
            "listed_from": len(self.calls) + (self.random.randint(0, self.max_lag) if self.max_lag else 0),
        }
        self.files[file["id"]] = file
        return file

    def _time(self) -> str:
        return (datetime.now(UTC) + self.offset).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def _in_trash(self, file: dict[str, Any]) -> bool:
        return file["trashed"] or any(parent in self.files and self._in_trash(self.files[parent]) for parent in file["parents"])

    def _public(self, file: dict[str, Any]) -> dict[str, Any]:
        details = {**file, "trashed": self._in_trash(file)}
        if file["mimeType"] != FOLDER:
            details.update(size=str(len(file["content"])), md5Checksum=hashlib.md5(file["content"]).hexdigest())
        return {key: details[key] for key in _FIELDS if key in details}

    def _stored(self, file: dict[str, Any]) -> requests.Response:
        return _response(200, self._public(file))

    def _list(self, call: Call) -> requests.Response:
        matches = _parse_query(call.params["q"])
        found = [
            self._public(file) for file in self.files.values()
            if file["listed_from"] <= len(self.calls) and matches(self._public(file))
        ]
        if call.params.get("orderBy") == "createdTime":
            found.sort(key=lambda file: file["createdTime"])
        else:
            self.random.shuffle(found)  # Drive promises no order
        size, start = int(call.params.get("pageSize", 100)), int(call.params.get("pageToken", 0))
        page = {"files": found[start:start + size]}
        if len(found) > start + size:
            page["nextPageToken"] = str(start + size)
        return _response(200, page)


def _parse_query(query: str) -> Callable[[dict[str, Any]], bool]:
    """The query forms that the client sends; anything else is an error in the client."""
    def condition(text: str) -> Callable[[dict[str, Any]], bool]:
        text = text.strip()
        if text.startswith("(") and text.endswith(")"):
            parts = [condition(part) for part in text[1:-1].split(" or ")]
            return lambda file: any(part(file) for part in parts)
        if match := re.fullmatch(r"'([^']+)' in parents", text):
            return lambda file: match.group(1) in file["parents"]
        if match := re.fullmatch(r"trashed = (true|false)", text):
            return lambda file: file["trashed"] == (match.group(1) == "true")
        if match := re.fullmatch(r"(name|mimeType) (=|!=) '((?:[^'\\]|\\.)*)'", text):
            key, operator, value = match.group(1), match.group(2), re.sub(r"\\(.)", r"\1", match.group(3))
            return lambda file: (file[key] == value) == (operator == "=")
        raise AssertionError(f"query not understood: {text!r} in {query!r}")

    conditions = [condition(part) for part in query.split(" and ")]
    return lambda file: all(part(file) for part in conditions)


def _response(status: int, content: Any) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response.raw = BytesIO(content if isinstance(content, bytes) else b"" if content is None else json.dumps(content).encode())
    response.headers["Content-Type"] = "application/octet-stream" if isinstance(content, bytes) else "application/json"
    return response


def redirect_params(location: str) -> dict[str, str]:
    return {key: unquote(values[0]) for key, values in parse_qs(urlsplit(location).query).items()}
