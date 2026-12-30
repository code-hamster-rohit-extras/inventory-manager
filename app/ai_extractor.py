"""Multi-modal Vision LLM extractor (images + PDFs + text) via Gemini free-tier Flash models."""
from __future__ import annotations

import base64
import io
import json
from typing import Any

from PIL import Image, ImageOps
from pydantic import BaseModel, Field

from .config import (
    ENABLE_OPENAI_FALLBACK,
    GEMINI_API_KEY,
    GEMINI_MODELS,
    OPENAI_API_KEY,
    OPENAI_LIFETIME_BUDGET_USD,
    OPENAI_MODEL,
)
from .store import InventoryStore, tenant_manager


class KeyValueField(BaseModel):
    key: str = Field(..., description="Field label exactly as shown on bill/box")
    value: str = Field(..., description="Value as shown on bill/box")


class ExtractedItem(BaseModel):
    product_name: str = Field(..., description="Medicine/product name including strength (e.g., Paracetamol 650mg)")
    manufacturer: str = Field(default="", description="Brand/pharma company if visible")
    hsn_code: str = Field(default="", description="HSN/SAC code if visible")
    pack_size: str = Field(default="", description="Pack format e.g. 1x10, 10x10, 100ml")
    batch_no: str = Field(default="", description="Batch or lot number")
    expiry_date: str = Field(default="", description="Expiry date as shown (prefer MM/YYYY or YYYY-MM)")
    qty: float = Field(default=1.0, description="Billed quantity (numeric)")
    free_qty: float = Field(default=0.0, description="Free/scheme quantity (numeric)")
    mrp: float = Field(default=0.0, description="MRP per unit/pack")
    purchase_rate: float = Field(default=0.0, description="Purchase/billing rate per unit/pack before tax")
    discount_pct: float = Field(default=0.0, description="Line discount percentage")
    gst_pct: float = Field(default=0.0, description="Total GST/tax percentage (CGST+SGST or IGST)")
    line_total: float = Field(default=0.0, description="Total line amount shown on bill")
    confidence: str = Field(default="medium", description="high, medium, or low")
    warnings: list[str] = Field(default_factory=list, description="Any uncertainty, smudge, or missing info")
    extra_fields: list[KeyValueField] = Field(default_factory=list, description="Any other columns/values printed for this row")


class ExtractedBill(BaseModel):
    company_name: str = Field(default="", description="Supplier/manufacturer/company issuing the bill")
    stockist_name: str = Field(default="", description="Buyer/stockist/distributor receiving the stock from the company")
    bill_no: str = Field(default="", description="Invoice, bill, or challan number")
    bill_date: str = Field(default="", description="Bill date in YYYY-MM-DD if readable")
    document_type: str = Field(
        default="mixed",
        description="One of: printed_bill, challan, handwritten_slip, product_photo, mixed",
    )
    subtotal: float = Field(default=0.0)
    discount_total: float = Field(default=0.0)
    tax_total: float = Field(default=0.0)
    grand_total: float = Field(default=0.0)
    notes: str = Field(default="", description="General remarks or uncertainties across all inputs")
    extra_fields: list[KeyValueField] = Field(
        default_factory=list,
        description="All extra header fields such as GSTIN, DL No, phone, address, transport, PO no, etc.",
    )
    items: list[ExtractedItem] = Field(default_factory=list)


EXTRACTION_PROMPT = """You are an expert medical/pharma inventory invoice & stock OCR extractor.
You may receive ONE or MULTIPLE inputs from the SAME stock intake — including photos (printed company bills, delivery challans, handwritten slips, product boxes/strips), PDF invoices, and/or pasted/uploaded text notes or messages.

Rules:
1. Extract ALL information visible across all photos, PDFs, and text notes. Combine complementary sources carefully (e.g., if a box photo shows batch/expiry for an item listed in text or a PDF, merge them cleanly into one item row; do NOT double-count).
2. If the same product appears with DIFFERENT prices OR DIFFERENT expiry dates/batches, keep them as SEPARATE item rows.
3. Preserve every extra field printed on the bill header or item rows inside `extra_fields` (e.g., GSTIN, DL No., Mfg Date, Rate/PTS/PTR, Scheme, CGST/SGST, Address, Phone, Transport, Barcode).
4. Never invent unreadable digits. Leave uncertain numbers as 0 or empty string, set `confidence` to "low" or "medium", and explain clearly in `warnings`.
5. For `bill_date`, convert to YYYY-MM-DD if unambiguous. For `expiry_date`, prefer MM/YYYY or YYYY-MM.
6. Return ONLY valid JSON matching the requested schema."""

OPENAI_INPUT_USD_PER_M = 0.15
OPENAI_OUTPUT_USD_PER_M = 0.60
OPENAI_PRECALL_BUFFER_USD = 0.05


def _redact(text: str) -> str:
    msg = str(text)
    for secret in (GEMINI_API_KEY, OPENAI_API_KEY):
        if secret and len(secret) > 8:
            msg = msg.replace(secret, "[REDACTED]")
    return msg


def _preprocess_image(raw_bytes: bytes, max_dim: int = 1600) -> bytes:
    with Image.open(io.BytesIO(raw_bytes)) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode != "RGB":
            img = img.convert("RGB")
        w, h = img.size
        if max(w, h) > max_dim:
            scale = max_dim / float(max(w, h))
            img = img.resize((int(w * scale), int(h * scale)), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=86, optimize=True)
        return buf.getvalue()


def _kv_list_to_dict(kv_list: list[dict[str, Any]] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for entry in kv_list or []:
        k = str(entry.get("key") or "").strip()
        v = str(entry.get("value") or "").strip()
        if k:
            out[k] = v
    return out


def _apply_math_checks(data: dict[str, Any]) -> dict[str, Any]:
    items = data.get("items") or []
    line_sum = 0.0
    review_flags: list[str] = []

    for item in items:
        warnings = list(item.get("warnings") or [])
        for num_field in ("qty", "free_qty", "mrp", "purchase_rate", "discount_pct", "gst_pct", "line_total"):
            if item.get(num_field) is None or item.get(num_field) == "":
                item[num_field] = 0.0
        qty = float(item.get("qty") or 0)
        rate = float(item.get("purchase_rate") or 0)
        disc = float(item.get("discount_pct") or 0)
        gst = float(item.get("gst_pct") or 0)
        total = float(item.get("line_total") or 0)

        if not str(item.get("product_name") or "").strip():
            warnings.append("Missing product name.")
        if qty <= 0 and float(item.get("free_qty") or 0) <= 0:
            warnings.append("Quantity is 0 — please verify.")
        if not str(item.get("expiry_date") or "").strip():
            warnings.append("Expiry not detected — verify if visible.")

        if qty > 0 and rate > 0:
            expected_pre_tax = qty * rate * (1 - disc / 100.0)
            expected_post_tax = expected_pre_tax * (1 + gst / 100.0)
            if total > 0:
                diff_pre = abs(total - expected_pre_tax)
                diff_post = abs(total - expected_post_tax)
                if min(diff_pre, diff_post) > max(1.5, total * 0.03):
                    warnings.append(
                        f"Math mismatch: qty×rate gives ~{expected_post_tax:.2f} (or {expected_pre_tax:.2f} pre-tax) vs bill total {total:.2f}."
                    )
                    if item.get("confidence") == "high":
                        item["confidence"] = "medium"
            else:
                item["line_total"] = round(expected_post_tax, 2)

        line_sum += float(item.get("line_total") or 0)
        item["warnings"] = warnings
        item["extra_fields"] = (
            _kv_list_to_dict(item["extra_fields"])
            if isinstance(item.get("extra_fields"), list)
            else (item.get("extra_fields") or {})
        )

    for num_field in ("subtotal", "discount_total", "tax_total", "grand_total"):
        if data.get(num_field) is None or data.get(num_field) == "":
            data[num_field] = 0.0
    grand = float(data.get("grand_total") or 0)
    if grand > 0 and line_sum > 0 and abs(grand - line_sum) > max(2.0, grand * 0.03):
        review_flags.append(
            f"Sum of extracted line totals ({line_sum:.2f}) differs from bill grand total ({grand:.2f})."
        )

    data["extra_fields"] = (
        _kv_list_to_dict(data["extra_fields"])
        if isinstance(data.get("extra_fields"), list)
        else (data.get("extra_fields") or {})
    )
    data["review_flags"] = review_flags
    return data


def _extract_with_gemini(
    jpeg_images: list[bytes],
    pdf_docs: list[bytes],
    text_notes: list[str],
    model_name: str,
) -> tuple[dict[str, Any], int, int]:
    from google import genai
    from google.genai import types

    if model_name.lower().startswith("gemini-4"):
        raise RuntimeError(f"Blocked Gemini 4 model '{model_name}' to stay strictly on free-tier Flash models.")

    client = genai.Client(api_key=GEMINI_API_KEY)
    prompt = EXTRACTION_PROMPT
    if text_notes:
        joined = "\n\n---\n\n".join(t.strip() for t in text_notes if t.strip())
        if joined:
            prompt += f"\n\nAdditional text / notes supplied by the user:\n\"\"\"\n{joined[:25000]}\n\"\"\""
    contents: list[Any] = [prompt]
    for img_bytes in jpeg_images:
        contents.append(types.Part.from_bytes(data=img_bytes, mime_type="image/jpeg"))
    for pdf_bytes in pdf_docs:
        contents.append(types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"))

    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=ExtractedBill,
        temperature=0.1,
    )
    response = client.models.generate_content(
        model=model_name,
        contents=contents,
        config=config,
    )
    data = json.loads(response.text or "")
    usage = getattr(response, "usage_metadata", None)
    in_tok = int(getattr(usage, "prompt_token_count", 0) or 0)
    out_tok = int(getattr(usage, "candidates_token_count", 0) or 0)
    return data, in_tok, out_tok


def _extract_with_openai_guarded(
    jpeg_images: list[bytes],
    pdf_docs: list[bytes],
    text_notes: list[str],
    active_store: InventoryStore,
) -> tuple[dict[str, Any], int, int, float]:
    if not ENABLE_OPENAI_FALLBACK:
        raise RuntimeError("OpenAI fallback is disabled (ENABLE_OPENAI_FALLBACK=false).")
    if not OPENAI_API_KEY:
        raise RuntimeError("OPENAI_API_KEY is not configured.")
    if pdf_docs:
        raise RuntimeError("OpenAI fallback does not support raw PDF extraction; use Gemini.")

    spent = active_store.get_ai_spend_summary()["openai_spent_usd"]
    if spent + OPENAI_PRECALL_BUFFER_USD >= OPENAI_LIFETIME_BUDGET_USD:
        active_store.log_ai_usage(
            provider="openai",
            model=OPENAI_MODEL,
            status="BLOCKED_BUDGET",
            error_message=f"Blocked: spent ${spent:.4f} + buffer >= cap ${OPENAI_LIFETIME_BUDGET_USD:.2f}",
        )
        raise RuntimeError(
            f"OpenAI lifetime safety cap reached (${spent:.4f} used of ${OPENAI_LIFETIME_BUDGET_USD:.2f} max)."
        )

    from openai import OpenAI

    client = OpenAI(api_key=OPENAI_API_KEY)
    prompt = EXTRACTION_PROMPT + "\nJSON keys: company_name, stockist_name, bill_no, bill_date, document_type, subtotal, discount_total, tax_total, grand_total, notes, extra_fields:[{key,value}], items:[{product_name,manufacturer,hsn_code,pack_size,batch_no,expiry_date,qty,free_qty,mrp,purchase_rate,discount_pct,gst_pct,line_total,confidence,warnings,extra_fields:[{key,value}]}]"
    if text_notes:
        prompt += "\n\nAdditional text:\n" + "\n\n".join(t.strip() for t in text_notes if t.strip())[:20000]
    user_content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    for img_bytes in jpeg_images:
        b64 = base64.b64encode(img_bytes).decode("ascii")
        user_content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}", "detail": "high"}})

    resp = client.chat.completions.create(
        model=OPENAI_MODEL,
        messages=[{"role": "user", "content": user_content}],
        response_format={"type": "json_object"},
        temperature=0.1,
    )
    data = json.loads(resp.choices[0].message.content or "{}")
    usage = getattr(resp, "usage", None)
    in_tok = int(getattr(usage, "prompt_tokens", 0) or 0)
    out_tok = int(getattr(usage, "completion_tokens", 0) or 0)
    est_cost = (in_tok / 1_000_000.0) * OPENAI_INPUT_USD_PER_M + (out_tok / 1_000_000.0) * OPENAI_OUTPUT_USD_PER_M
    return data, in_tok, out_tok, est_cost


def extract_bill_from_inputs(
    raw_images: list[bytes] | None = None,
    raw_pdfs: list[bytes] | None = None,
    text_notes: list[str] | None = None,
    active_store: InventoryStore | None = None,
) -> dict[str, Any]:
    """Extract bill items from any mix of images, PDFs, and text notes."""
    imgs = list(raw_images or [])
    pdfs = list(raw_pdfs or [])
    texts = [t.strip() for t in (text_notes or []) if t and t.strip()]
    if not imgs and not pdfs and not texts:
        raise ValueError("Please attach at least one photo, PDF, or text note.")
    if active_store is None:
        active_store = tenant_manager.get_store("default")

    jpeg_images = [_preprocess_image(b) for b in imgs]
    errors: list[str] = []

    if GEMINI_API_KEY:
        for model_name in GEMINI_MODELS:
            try:
                data, in_tok, out_tok = _extract_with_gemini(jpeg_images, pdfs, texts, model_name)
                active_store.log_ai_usage(
                    provider="gemini",
                    model=model_name,
                    status="OK",
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    estimated_cost_usd=0.0,
                )
                normalized = _apply_math_checks(data)
                normalized["ai_provider"] = "gemini"
                normalized["ai_model"] = model_name
                normalized["raw_ai_json"] = json.dumps(data, ensure_ascii=False)
                return normalized
            except Exception as exc:
                safe_err = _redact(str(exc))
                errors.append(f"gemini/{model_name}: {safe_err}")
                active_store.log_ai_usage(
                    provider="gemini",
                    model=model_name,
                    status="ERROR",
                    error_message=safe_err,
                )
    else:
        errors.append("GEMINI_API_KEY is missing in .env")

    if ENABLE_OPENAI_FALLBACK:
        try:
            data, in_tok, out_tok, est_cost = _extract_with_openai_guarded(jpeg_images, pdfs, texts, active_store)
            active_store.log_ai_usage(
                provider="openai",
                model=OPENAI_MODEL,
                status="OK",
                input_tokens=in_tok,
                output_tokens=out_tok,
                estimated_cost_usd=est_cost,
            )
            normalized = _apply_math_checks(data)
            normalized["ai_provider"] = "openai"
            normalized["ai_model"] = OPENAI_MODEL
            normalized["raw_ai_json"] = json.dumps(data, ensure_ascii=False)
            return normalized
        except Exception as exc:
            safe_err = _redact(str(exc))
            errors.append(f"openai/{OPENAI_MODEL}: {safe_err}")
            active_store.log_ai_usage(
                provider="openai",
                model=OPENAI_MODEL,
                status="ERROR",
                error_message=safe_err,
            )

    raise RuntimeError(
        "AI extraction could not complete. Try again or use Add Manually. Details: "
        + " | ".join(errors)
    )


def extract_bill_from_images(raw_images: list[bytes], active_store: InventoryStore | None = None) -> dict[str, Any]:
    return extract_bill_from_inputs(raw_images=raw_images, active_store=active_store)
