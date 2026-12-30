"""One store per workspace, shared by all requests that this server handles."""
from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable

from .. import config
from ..gdrive_client import GoogleDriveClient
from . import InventoryStore

MAX_OPEN_STORES = 32


class TenantManager:
    def __init__(self, drive_client: GoogleDriveClient | None = None, write_through: bool | None = None) -> None:
        self._lock = threading.Lock()
        self._stores: OrderedDict[str, InventoryStore] = OrderedDict()
        self._write_through = write_through
        self.master_drive = drive_client or _master_drive()

    def get_store(self, tenant_id: str = "default", business_name: str = "") -> InventoryStore:
        """Workspace in the operator's own Drive, or on this computer when no Drive is configured."""
        def create() -> InventoryStore:
            return InventoryStore(tenant_id, self.master_drive, write_through=self._write_through, business_name=business_name)

        return self._open(tenant_id, create)

    def get_user_drive_store(self, owner_id: str, refresh_token: str, business_name: str = "") -> InventoryStore:
        """Workspace in the Google Drive of the signed-in user."""
        def create() -> InventoryStore:
            return InventoryStore(
                drive_client=GoogleDriveClient(
                    config.GOOGLE_CLIENT_ID, config.GOOGLE_CLIENT_SECRET, refresh_token, root_folder_name=config.GDRIVE_ROOT_FOLDER_NAME,
                ),
                write_through=self._write_through,
                cache_base_dir=config.APP_CACHE_DIR / "user_drives" / owner_id,
                business_name=business_name,
            )

        store = self._open(f"gdrive_{owner_id}", create)
        store.drive.use_refresh_token(refresh_token)
        return store

    def get_shared_store(self, owner_id: str, refresh_token: str, root_folder_name: str) -> InventoryStore:
        """Somebody else's workspace, opened for a viewer.

        It is separate from the owner's own store, because the access an owner once stored for viewers may
        have expired; that must not disturb the owner's own work.
        """
        def create() -> InventoryStore:
            return InventoryStore(
                drive_client=GoogleDriveClient(
                    config.GOOGLE_CLIENT_ID, config.GOOGLE_CLIENT_SECRET, refresh_token, root_folder_name=root_folder_name,
                ),
                start_worker=False, write_through=True, cache_base_dir=config.APP_CACHE_DIR / "shared" / owner_id,
            )

        store = self._open(f"shared_{owner_id}", create)
        store.drive.use_refresh_token(refresh_token)
        return store

    def _open(self, key: str, create: Callable[[], InventoryStore]) -> InventoryStore:
        with self._lock:
            if key not in self._stores:
                self._stores[key] = create()
            self._stores.move_to_end(key)
            if len(self._stores) > MAX_OPEN_STORES:
                # Everything in a write-through store is already in Drive, so it can simply be dropped.
                idle = next((name for name, store in self._stores.items() if store.write_through and name != key), None)
                if idle:
                    del self._stores[idle]
            return self._stores[key]

    def shutdown_all(self) -> None:
        with self._lock:
            stores = list(self._stores.values())
        for store in stores:
            store.shutdown()


def _master_drive() -> GoogleDriveClient | None:
    if not config.MASTER_DRIVE_ENABLED:
        return None
    return GoogleDriveClient(
        config.GOOGLE_CLIENT_ID, config.GOOGLE_CLIENT_SECRET, config.GDRIVE_REFRESH_TOKEN,
        root_folder_id=config.GDRIVE_ROOT_FOLDER_ID, root_folder_name=config.GDRIVE_ROOT_FOLDER_NAME,
    )
