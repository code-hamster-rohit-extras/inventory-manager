"""One workspace per user, shared by all requests on a server."""
from __future__ import annotations

import pytest

from app import config
from app.store import tenants
from app.store.tenants import TenantManager

from .helpers import add_stock


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "APP_CACHE_DIR", tmp_path)
    opened = TenantManager()
    yield opened
    opened.shutdown_all()


def test_workspace_on_this_computer(manager):
    store = manager.get_store(business_name="My Shop")
    store.ensure_ready()
    assert store is manager.get_store()
    assert store.get_settings()["business_name"] == "My Shop" and store.get_sync_status()["status"] == "local_only"


def test_users_do_not_see_each_other(manager, google):
    manager._write_through = True
    one, two = manager.get_user_drive_store("1", "token-a"), manager.get_user_drive_store("2", "token-b")
    assert one is manager.get_user_drive_store("1", "token-c") and one is not two
    assert one.disk.root != two.disk.root and one.drive is not two.drive


def test_newer_sign_in_replaces_the_token(manager):
    store = manager.get_user_drive_store("1", "old")
    manager.get_user_drive_store("1", "new")
    assert store.drive._refresh_token == "new"


def test_idle_workspaces_are_closed_only_if_everything_is_stored(manager, monkeypatch):
    monkeypatch.setattr(tenants, "MAX_OPEN_STORES", 2)
    manager._write_through = True
    first = manager.get_user_drive_store("1", "t")
    for owner in ("2", "3"):
        manager.get_user_drive_store(owner, "t")
    assert len(manager._stores) == 2 and manager.get_user_drive_store("1", "t") is not first
    local = manager.get_store()
    for owner in ("4", "5", "6"):
        manager.get_user_drive_store(owner, "t")
    assert manager.get_store() is local, "a workspace that lives on this computer must stay open"


def test_background_copy_to_drive(manager, google, monkeypatch):
    monkeypatch.setattr("app.store.engine.SYNC_INTERVAL_SEC", 0.01)
    manager._write_through = False
    store = manager.get_user_drive_store("1", "t")
    add_stock(store)
    manager.shutdown_all()  # waits for the last copy
    assert google.named("state.json") or google.in_folder("_system/events")
    assert store.get_sync_status()["pending_events"] == 0
