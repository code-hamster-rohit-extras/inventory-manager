"""Every test runs without credentials, without network, and in its own empty folder."""
from __future__ import annotations

import os
import socket
import tempfile

_CREDENTIALS = (
    "GEMINI_API_KEY", "OPENAI_API_KEY", "GDRIVE_WEB_CLIENT_ID", "GDRIVE_CLIENT_ID", "GOOGLE_WEB_CLIENT_SECRET",
    "GDRIVE_WEB_CLIENT_SECRET", "GDRIVE_CLIENT_SECRET", "GDRIVE_REFRESH_TOKEN", "GDRIVE_ROOT_FOLDER_ID",
    "GOOGLE_REDIRECT_URI", "APP_PASSCODE", "VERCEL", "VERCEL_ENV", "SYNC_WRITE_THROUGH", "ENABLE_OPENAI_FALLBACK",
)
# Before the app is imported: an existing variable, even an empty one, wins over the .env file.
os.environ.update(dict.fromkeys(_CREDENTIALS, ""), SESSION_SECRET="test-secret-that-is-long-enough", APP_CACHE_DIR=tempfile.mkdtemp(prefix="inv-test-"))

import pytest
import requests
from fastapi.testclient import TestClient

from app import config, extraction, gdrive_client, security
from app.gdrive_client import GoogleDriveClient
from app.main import create_app
from app.routes import intake
from app.store import InventoryStore

from .fake_google import FakeGoogle
from .helpers import AI_ANSWER

assert not (config.GEMINI_API_KEY or config.GDRIVE_REFRESH_TOKEN or config.GOOGLE_CLIENT_SECRET), "credentials reached the tests"


_connect = socket.socket.connect


def _connect_locally(self: socket.socket, address):
    """Other libraries (the AI clients, for example) must not reach the internet either."""
    if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1", "localhost"):
        raise AssertionError(f"a test tried to connect to {address[0]}")
    return _connect(self, address)


@pytest.fixture(autouse=True)
def google(monkeypatch) -> FakeGoogle:
    """The only thing that answers network requests."""
    fake = FakeGoogle()
    monkeypatch.setattr(requests.Session, "get_adapter", lambda _session, url: fake)
    monkeypatch.setattr(socket.socket, "connect", _connect_locally)
    monkeypatch.setattr(gdrive_client, "_RETRY_DELAY_SEC", 0)
    monkeypatch.setattr(gdrive_client, "_CREATE_SETTLE_SEC", 0)
    monkeypatch.setattr("app.store.engine.time.sleep", lambda _seconds: None)
    return fake


@pytest.fixture
def store(tmp_path) -> InventoryStore:
    """A workspace on this computer only."""
    opened = InventoryStore(cache_base_dir=tmp_path / "local")
    opened.ensure_ready()
    return opened


@pytest.fixture
def server(tmp_path, google):
    """Opens the shared Drive workspace as another server would: ``server("A")``."""
    def open_server(name: str, *, write_through: bool = True, ready: bool = True) -> InventoryStore:
        opened = InventoryStore(
            drive_client=GoogleDriveClient("client", "secret", "refresh-1"), start_worker=False,
            write_through=write_through, cache_base_dir=tmp_path / name,
        )
        if ready:
            opened.ensure_ready()
        return opened

    return open_server


# ---------- The web application ----------

@pytest.fixture
def app(tmp_path, monkeypatch):
    """The whole application, used by one person on their own computer, without sign-in and without Drive."""
    monkeypatch.setattr(config, "APP_CACHE_DIR", tmp_path / "cache")
    security._secret.cache_clear()
    created = create_app()
    yield created
    created.state.tenants.shutdown_all()


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app, base_url="http://localhost", raise_server_exceptions=False)


@pytest.fixture
def cloud(monkeypatch, app):
    """The application as it runs on the internet: Google sign-in, everything in Drive.

    ``cloud("a@example.com")`` is the browser of somebody who has signed in, ``cloud("")`` of somebody who has not.
    """
    monkeypatch.setattr(config, "GOOGLE_SIGN_IN_ENABLED", True)
    monkeypatch.setattr(config, "GOOGLE_CLIENT_ID", "client")
    monkeypatch.setattr(config, "GOOGLE_CLIENT_SECRET", "secret")
    app.state.tenants._write_through = True

    def browser(email: str, token: str = "refresh-1") -> TestClient:
        opened = TestClient(app, base_url="https://shop.example", raise_server_exceptions=False)
        if email:
            owner = f"g_{email.partition('@')[0]}"
            user = security.User(owner, owner, email.partition("@")[0].title(), email, refresh_token=token)
            opened.cookies.set(security.SESSION_COOKIE, security.create_session(user))
        return opened

    return browser


@pytest.fixture
def ai(monkeypatch):
    """Set ``ai.answers`` to what the models say, one after the other: data or an exception."""
    class Ai:
        answers = [AI_ANSWER]
        asked = []

        def __call__(self, material, model, timeout):
            self.asked.append((model, material, timeout))
            answer = self.answers[min(len(self.asked), len(self.answers)) - 1]
            if isinstance(answer, Exception):
                raise answer
            return extraction._Answer(answer, 1000, 200)

    fake = Ai()
    fake.asked = []
    monkeypatch.setattr(config, "GEMINI_API_KEY", "AIza-secret-key")
    monkeypatch.setattr(config, "GEMINI_MODELS", ["gemini-a", "gemini-b"])
    monkeypatch.setattr(extraction, "_ask_gemini", fake)
    monkeypatch.setattr(intake, "_pace", intake._Pace())
    return fake
