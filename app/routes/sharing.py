"""View-only sharing: what the owner allows, and what the people they invited can see."""
from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated, Any, NamedTuple

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import FileResponse

from .. import config
from ..errors import AccessDenied, SignInRequired, StoreUnavailable
from ..security import USER_DRIVE, User
from ..sharing import Access, SharingRegistry
from ..store import InventoryStore
from .deps import CurrentUser, tenants
from .intake import photo_response
from .sales import pdf_response
from .schemas import SharingChoice
from .stock import ReportFormat, SearchText, stock_snapshot

router = APIRouter(prefix="/api")


def _registry(request: Request) -> SharingRegistry:
    return request.app.state.sharing


Registry = Annotated[SharingRegistry, Depends(_registry)]


# ---------- For the owner ----------

def _can_share(user: User) -> bool:
    return user.role == "OWNER" and bool(user.email) and config.GOOGLE_SIGN_IN_ENABLED


@router.get("/sharing/mine")
def my_sharing(registry: Registry, user: CurrentUser) -> dict[str, Any]:
    return {**registry.settings_of(user), "viewer_email": user.email, "drive_mode": user.drive_mode, "can_share": _can_share(user)}


@router.put("/sharing/mine")
def change_sharing(registry: Registry, user: CurrentUser, body: SharingChoice) -> dict[str, Any]:
    if not _can_share(user):
        raise AccessDenied("Only owners who sign in with Google can share their workspace.")
    return registry.update(user, body.business_name, body.visible, body.allowed_emails)


# ---------- For viewers ----------

@router.get("/sharing/available")
def shared_with_me(registry: Registry, user: CurrentUser) -> dict[str, Any]:
    return {"viewer_email": user.email, "workspaces": registry.shared_with(user.email)}


class SharedWorkspace(NamedTuple):
    store: InventoryStore
    access: Access


def _shared_workspace(request: Request, registry: Registry, user: CurrentUser, owner_id: str) -> Iterator[SharedWorkspace]:
    """The owner's workspace, checked again for every request, so that access ends as soon as it is withdrawn."""
    access = registry.access(owner_id, user.email)
    manager = tenants(request)
    try:
        if access.drive_mode != USER_DRIVE:
            store = manager.get_store(owner_id)
        elif access.refresh_token:
            store = manager.get_shared_store(owner_id, access.refresh_token, access.root_folder_name)
        else:
            raise SignInRequired("The stored access is missing or cannot be read any more.")
        store.ensure_ready(check_remote=True)
        yield SharedWorkspace(store, access)
    except SignInRequired as exc:  # concerns the owner; the viewer cannot do anything about it
        name = access.business_name or access.display_name or "the owner"
        raise StoreUnavailable(
            f"This workspace cannot be opened at the moment. Please ask {name} to sign in to the app once.", code="owner_sign_in_required",
        ) from exc


Shared = Annotated[SharedWorkspace, Depends(_shared_workspace)]


@router.get("/shared/{owner_id}/meta")
def shared_meta(shared: Shared) -> dict[str, Any]:
    access = shared.access
    owner = {"business_name": access.business_name, "display_name": access.display_name, "owner_email": access.owner_email}
    return {**shared.store.get_meta(), "shared_owner": owner, "read_only": True}


@router.get("/shared/{owner_id}/inventory")
def shared_inventory(
    shared: Shared, stockist_id: int | None = None, search: SearchText = "", include_zero: bool = False,
) -> list[dict[str, Any]]:
    return shared.store.list_grouped_inventory(stockist_id, search, include_zero)


@router.get("/shared/{owner_id}/lots/{lot_id}/trace")
def shared_lot_trace(shared: Shared, lot_id: int) -> dict[str, Any]:
    return shared.store.get_lot_trace(lot_id)


@router.get("/shared/{owner_id}/sales")
def shared_sales(
    shared: Shared, stockist_id: int | None = None, party_id: int | None = None, status: SearchText = "", search: SearchText = "",
    limit: Annotated[int | None, Query(ge=0, le=5000)] = None, offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    return shared.store.list_sale_bills(stockist_id, party_id, status, search=search, limit=limit, offset=offset)


@router.get("/shared/{owner_id}/sales/{bill_id}")
def shared_bill(shared: Shared, bill_id: int) -> dict[str, Any]:
    return shared.store.get_sale_bill(bill_id)


@router.get("/shared/{owner_id}/sales/{bill_id}/pdf")
def shared_bill_pdf(shared: Shared, bill_id: int) -> Response:
    return pdf_response(shared.store, bill_id)


@router.get("/shared/{owner_id}/uploads/{path:path}")
def shared_photo(shared: Shared, path: str) -> FileResponse:
    return photo_response(shared.store, path)


@router.get("/shared/{owner_id}/snapshot")
def shared_snapshot(shared: Shared, fmt: ReportFormat = "html") -> Response:
    return stock_snapshot(shared.store, fmt, owner=shared.access.business_name)
