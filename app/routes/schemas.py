"""Request bodies. They limit sizes and types; what makes sense is checked by the store."""
from __future__ import annotations

from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints

MAX_LINES = 500

Text = Annotated[str, StringConstraints(max_length=300)]
LongText = Annotated[str, StringConstraints(max_length=4000)]
# An emptied number field arrives as "" or null and means "not given".
Number = Annotated[float | None, BeforeValidator(lambda value: None if isinstance(value, str) and not value.strip() else value)]


class Body(BaseModel):
    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)


# ---------- Intake and stock ----------

class IntakeItem(Body):
    product_name: Text
    matched_product_id: int | None = None
    manufacturer: Text = ""
    hsn_code: Text = ""
    pack_size: Text = ""
    batch_no: Text = ""
    expiry_date: Text = ""
    qty: Number = None
    free_qty: Number = None
    mrp: Number = None
    purchase_rate: Number = None
    sale_rate: Number = None
    discount_pct: Number = None
    gst_pct: Number = None
    line_total: Number = None
    extra_fields: dict[str, Any] = Field(default_factory=dict, max_length=60)


class Intake(Body):
    company_name: Text = ""
    stockist_name: Text
    bill_no: Text = ""
    bill_date: Text = ""
    document_type: Text = "mixed"
    entry_mode: Text = "MANUAL"
    ai_provider: Text = ""
    ai_model: Text = ""
    subtotal: Number = None
    discount_total: Number = None
    tax_total: Number = None
    grand_total: Number = None
    notes: LongText = ""
    extra_fields: dict[str, Any] = Field(default_factory=dict, max_length=60)
    staging_tokens: list[Text] = Field(default_factory=list, max_length=40)
    items: list[IntakeItem] = Field(max_length=MAX_LINES)
    allow_duplicate: bool = False


class LotEdit(Body):
    """Only fields that are present are changed."""

    product_name: Text | None = None
    stockist_name: Text | None = None
    company_name: Text | None = None
    batch_no: Text | None = None
    expiry_date: Text | None = None
    available_qty: Number = None
    expected_available_qty: Number = None
    purchase_rate: Number = None
    mrp: Number = None
    sale_rate: Number = None
    discount_pct: Number = None
    gst_pct: Number = None
    hsn_code: Text | None = None
    pack_size: Text | None = None
    rack_location: Text | None = None
    mfg_date: Text | None = None
    reason: Text = ""


class StockAdjustment(Body):
    qty_delta: Number
    reason: Text = ""


class WriteOff(Body):
    qty: Number = None
    reason_code: Text
    reason: Text = ""


# ---------- Estimated bills ----------

class BillItem(Body):
    lot_id: int
    qty: Number
    bonus_pct: Number = None
    mrp: Number = None
    ptr: Number = None
    discount_pct: Number = None
    gst_pct: Number = None


class NewBill(Body):
    stockist_id: int | None = None
    stockist_name: Text = ""
    party_id: int | None = None
    party_name: Text = ""
    party_clinic: Text = ""
    party_phone: Text = ""
    bill_date: Text = ""
    tax_mode: Text = "INTRA"
    amount_paid: Number = None
    payment_method: Text = "Cash"
    payment_reference: Text = ""
    notes: LongText = ""
    items: list[BillItem] = Field(max_length=MAX_LINES)
    allow_excess: bool = False


class BillEdit(Body):
    party_name: Text | None = None
    party_clinic: Text | None = None
    party_phone: Text | None = None
    bill_date: Text | None = None
    tax_mode: Text | None = None
    notes: LongText | None = None
    reason: Text = ""
    items: list[BillItem] = Field(max_length=MAX_LINES)
    expected_revision_no: int | None = None


class Payment(Body):
    amount: Number
    date: Text = ""
    method: Text = "Cash"
    reference: Text = ""
    note: Text = ""
    allow_excess: bool = False


class Reason(Body):
    reason: Text = ""


class ReturnedItem(Body):
    sale_item_id: int
    qty: Number
    condition: Text = "SALEABLE"


class SaleReturn(Body):
    items: list[ReturnedItem] = Field(max_length=MAX_LINES)
    reason: Text = ""


# ---------- Settings and master lists ----------

class Settings(Body):
    business_name: Text | None = None
    business_address: LongText | None = None
    business_phone: Text | None = None
    business_gstin: Text | None = None
    business_dl_no: Text | None = None
    payment_footer: LongText | None = None


class ContactDetails(Body):
    name: Text
    clinic_name: Text | None = None
    phone: Text | None = None
    address: LongText | None = None
    gstin: Text | None = None
    dl_no: Text | None = None


class ProductDetails(Body):
    name: Text
    company_id: int | None = None
    hsn_code: Text | None = None
    pack_size: Text | None = None


class SharingChoice(Body):
    visible: bool
    allowed_emails: list[Text] = Field(default_factory=list, max_length=100)
    business_name: Text = ""


class BackupName(Body):
    name: Text
