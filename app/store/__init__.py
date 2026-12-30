"""The data of one business: stock, bills and master lists, kept in the owner's Google Drive.

engine.py     loading, saving and synchronising (start here)
state.py      shape of the data; legacy.py converts data of the first version
events.py     applies a recorded change; merge.py fits it to simultaneous changes; rules.py: stock effects
catalog.py, intake.py, stock.py, sales.py, analytics.py, attachments.py, backup.py: what users can do
"""
from __future__ import annotations

from .analytics import AnalyticsOps
from .backup import BackupOps
from .catalog import CatalogOps
from .intake import IntakeOps
from .sales import SalesOps
from .stock import StockOps


class InventoryStore(CatalogOps, IntakeOps, StockOps, SalesOps, AnalyticsOps, BackupOps):
    """All operations on one workspace."""


__all__ = ["InventoryStore"]
