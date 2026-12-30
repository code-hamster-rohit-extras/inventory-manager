"""View-only sharing. The operator's Drive holds the list; owners and viewers sign in with Google."""
from __future__ import annotations

import json

import pytest

from app import sharing
from app.gdrive_client import GoogleDriveClient
from app.sharing import SharingRegistry

from .helpers import bill_for, take_in


@pytest.fixture
def shop(cloud, app, google, monkeypatch):
    """Asha owns a workspace with stock and one bill. Ravi has signed in, too."""
    monkeypatch.setattr(sharing, "CACHE_SEC", 0)
    app.state.sharing = SharingRegistry(GoogleDriveClient("client", "secret", "operator-token", root_folder_name="operator"))
    asha, ravi = cloud("asha@example.com"), cloud("ravi@example.com", "ravi-token")
    asha.post("/api/sales", json=bill_for(take_in(asha)))
    return asha, ravi


def share(browser, *emails, visible=True):
    return browser.put("/api/sharing/mine", json={"visible": visible, "allowed_emails": emails, "business_name": "Asha Medical"})


def test_nobody_sees_anything_until_the_owner_allows_it(shop):
    asha, ravi = shop
    assert ravi.get("/api/sharing/available").json()["workspaces"] == []
    assert ravi.get("/api/shared/g_asha/meta").status_code == 403
    mine = asha.get("/api/sharing/mine").json()
    assert (mine["visible"], mine["can_share"], mine["registry_ok"], mine["viewer_email"]) == (False, True, True, "asha@example.com")
    saved = share(asha, " Ravi@Example.com ", "ravi@example.com", "").json()
    assert saved["visible"] and saved["allowed_emails"] == ["ravi@example.com"]
    offered = ravi.get("/api/sharing/available").json()["workspaces"]
    assert [(row["owner_id"], row["business_name"]) for row in offered] == [("g_asha", "Asha Medical")]


def test_viewer_can_look_but_not_change(shop, app):
    asha, ravi = shop
    share(asha, "ravi@example.com")
    base = "/api/shared/g_asha"
    meta = ravi.get(f"{base}/meta").json()
    assert meta["read_only"] and meta["shared_owner"]["owner_email"] == "asha@example.com"
    stock = ravi.get(f"{base}/inventory").json()
    assert stock[0]["canonical_name"] == "Paracetamol 650"
    assert ravi.get(f"{base}/lots/{stock[0]['lots'][0]['lot_id']}/trace").status_code == 200
    bill = ravi.get(f"{base}/sales").json()["bills"][0]
    assert ravi.get(f"{base}/sales/{bill['bill_id']}").json()["party_name"] == "Dr Sharma"
    assert ravi.get(f"{base}/sales/{bill['bill_id']}/pdf").content.startswith(b"%PDF-")
    assert b"Asha Medical" in ravi.get(f"{base}/snapshot").content
    assert ravi.get(f"{base}/uploads/x/y.jpg").status_code == 404
    shared = [path for path in app.openapi()["paths"].items() if path[0].startswith("/api/shared/")]
    assert len(shared) == 8 and all(set(methods) == {"get"} for _, methods in shared)


def test_access_ends_at_once(shop):
    asha, ravi = shop
    share(asha, "ravi@example.com")
    assert ravi.get("/api/shared/g_asha/meta").status_code == 200
    share(asha, "someone@example.com")
    assert ravi.get("/api/shared/g_asha/meta").status_code == 403
    share(asha, "ravi@example.com", visible=False)
    assert ravi.get("/api/shared/g_asha/meta").status_code == 403


def test_stored_access_is_encrypted_and_deleted_when_sharing_ends(shop, google):
    asha, _ravi = shop
    share(asha, "ravi@example.com")
    raw = google.named("sharing.json")[0]["content"]
    assert b"refresh-1" not in raw and json.loads(raw)["owners"]["g_asha"]["enc_refresh_token"]
    share(asha, visible=False)
    assert json.loads(google.named("sharing.json")[0]["content"])["owners"]["g_asha"]["enc_refresh_token"] == ""


@pytest.mark.parametrize("email", ["ravi", "ravi@", "@example.com", "a@b", "x" * 200, "ravi@example.com,b@example.com"])
def test_not_an_address(shop, email):
    response = share(shop[0], email)
    assert response.status_code == 400 and "not an email address" in response.json()["detail"]


def test_two_owners_at_the_same_moment(shop, app, google, cloud):
    asha, _ravi = shop
    other = SharingRegistry(GoogleDriveClient("client", "secret", "operator-token", root_folder_name="operator"))
    from app.security import User

    google.before(
        lambda call: call.is_upload and call.name == "sharing.json",
        lambda: other.update(User("g_zoe", "g_zoe", "Zoe", "zoe@example.com", refresh_token="t"), "Zoe", True, ["ravi@example.com"]),
    )
    assert share(asha, "ravi@example.com").status_code == 200
    assert "g_asha" in json.loads(google.named("sharing.json")[0]["content"])["owners"]
    assert len(google.named("sharing.json")) == 1


def test_unreadable_list_is_not_overwritten(shop, google):
    asha, ravi = shop
    share(asha, "ravi@example.com")
    before = google.named("sharing.json")[0]["content"]
    google.fail(lambda call: call.params.get("alt") == "media" and "file" in call.path and call.path.endswith(google.named("sharing.json")[0]["id"]), 503)
    assert share(asha, "x@example.com").status_code == 503
    assert asha.get("/api/sharing/mine").json()["registry_ok"] is False
    assert ravi.get("/api/sharing/available").status_code == 503
    google.recover()
    assert google.named("sharing.json")[0]["content"] == before


def test_operator_has_to_renew_the_access(shop, google):
    asha, _ravi = shop
    google.tokens_valid = False
    mine = asha.get("/api/sharing/mine")
    assert mine.status_code == 200 and "setup_gdrive_oauth" in mine.json()["registry_error"], "must not look as if Asha had to sign in"


def test_expired_access_of_the_owner_does_not_sign_the_viewer_out(shop, app, google):
    asha, ravi = shop
    share(asha, "ravi@example.com")
    app.state.sharing._drive._token()  # the operator's access is still valid
    app.state.tenants._stores.clear()
    google.tokens_valid = False
    response = ravi.get("/api/shared/g_asha/meta")
    assert response.status_code == 503 and response.json()["code"] == "owner_sign_in_required" and "Asha Medical" in response.json()["detail"]


def test_signing_in_again_renews_the_stored_access(shop, app, google):
    asha, _ravi = shop
    share(asha, "ravi@example.com")
    from app.security import User

    app.state.sharing.refresh_token_of(User("g_asha", "g_asha", "Asha", "asha@example.com", refresh_token="refresh-2"))
    assert app.state.sharing.access("g_asha", "ravi@example.com").refresh_token == "refresh-2"
    app.state.sharing.refresh_token_of(User("g_ravi", "g_ravi", "Ravi", "ravi@example.com", refresh_token="t"))
    assert "g_ravi" not in json.loads(google.named("sharing.json")[0]["content"])["owners"], "only for those who share"


def test_without_sign_in_there_is_nobody_to_share_with(client):
    assert client.get("/api/sharing/mine").json()["can_share"] is False
    assert client.put("/api/sharing/mine", json={"visible": True}).status_code == 403
    assert client.get("/api/sharing/available").json()["workspaces"] == []


def test_list_kept_on_this_computer(tmp_path, monkeypatch, app):
    from app.security import User

    registry = SharingRegistry(None)
    registry.update(User("g_1", "g_1", "A", "a@example.com", refresh_token="t"), "", True, ["b@example.com"])
    assert SharingRegistry(None).shared_with("B@example.com")[0]["business_name"] == "A"
