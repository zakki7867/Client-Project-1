import csv
import io
import re
from decimal import Decimal, InvalidOperation
from zipfile import BadZipFile

from django.core.exceptions import ValidationError
from django.db import transaction
import openpyxl

from apps.audit.models import AuditLog
from apps.audit.services import log_audit
from apps.core.utils import money_round
from .models import Customer

_TOTAL_ROW_MARKERS = {
    "total",
    "grand total",
    "sub total",
    "subtotal",
    "sum",
    "الإجمالي",
    "المجموع",
    "الاجمالي",
}

_NAME_HEADERS = (
    "customer name",
    "customer",
    "name",
    "party name",
    "party",
    "client name",
    "client",
    "account name",
    "shop name",
    "buyer",
    "buyer name",
    "العميل",
    "اسم العميل",
)

_BALANCE_HEADERS = (
    "opening balance",
    "balance amount",
    "previous balance",
    "outstanding balance",
    "balance",
    "bal",
    "due amount",
    "due",
    "amount",
    "kd",
    "الرصيد",
    "الرصيد الافتتاحي",
)

_PHONE_HEADERS = (
    "phone",
    "telephone",
    "telephone number",
    "tel",
    "tel no",
    "mobile",
    "mobile no",
    "contact",
    "contact no",
    "تلفون",
    "موبايل",
    "رقم الهاتف",
)

_CODE_HEADERS = (
    "customer code",
    "customer no",
    "cust no",
    "code",
    "account no",
    "acc no",
    "ref",
    "رقم العميل",
)


def _norm_header(raw) -> str:
    text = str(raw or "").strip().lower()
    text = re.sub(r"[\s/_.,-]+", " ", text)
    return text.strip()


def _clean_text(raw) -> str:
    if raw is None:
        return ""
    return re.sub(r"\s+", " ", str(raw).strip())


def _pick(row: dict, keys: tuple[str, ...]) -> str:
    for k in keys:
        val = row.get(k, "")
        if val != "":
            return val
    return ""


def _parse_balance(raw: str) -> Decimal:
    if not raw:
        return Decimal("0.000")
    cleaned = raw.strip()
    # Handle accounting parentheses e.g. (125.500) -> -125.500
    negative = cleaned.startswith("(") and cleaned.endswith(")")
    if negative:
        cleaned = cleaned[1:-1]
    cleaned = re.sub(r"(?i)\b(kd|kwd|k\.d\.?)\b", "", cleaned)
    cleaned = cleaned.replace(",", "").replace(" ", "")
    if cleaned in ("", "-", "—", "–"):
        return Decimal("0.000")
    try:
        val = money_round(cleaned)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"invalid balance '{raw}'") from exc
    return -abs(val) if negative else val


def _parse_non_negative_decimal(raw: str) -> Decimal:
    val = _parse_balance(raw)
    if val < Decimal("0.000"):
        raise ValueError(f"cannot be negative ('{raw}')")
    return val


def _parse_int(raw: str, default: int) -> int:
    if not raw:
        return default
    cleaned = re.sub(r"[^\d.-]", "", raw)
    if not cleaned:
        return default
    return int(round(float(cleaned)))


@transaction.atomic
def import_customers_from_file(
    uploaded_file,
    user=None,
    duplicate_mode: str = "update",
    request=None,
) -> dict:
    """
    Import previous wholesale customers and opening balances from Excel (.xlsx) or CSV.

    Supports flexible columns — as minimal as (Customer Name, Balance) or full details
    (Customer No., Customer Name, Phone, WhatsApp, Email, Address, Area/City, Credit Limit,
    Payment Terms Days, Opening Balance, Notes).
    """
    if uploaded_file.size > 5 * 1024 * 1024:
        raise ValidationError("Import file size cannot exceed 5 MB.")

    fname = (uploaded_file.name or "").lower()
    rows: list[tuple[int, dict]] = []
    skipped_rows = 0

    if fname.endswith(".csv"):
        try:
            decoded = uploaded_file.read().decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValidationError("CSV file must be UTF-8 encoded.") from exc
        reader = csv.DictReader(io.StringIO(decoded))
        for idx, r in enumerate(reader, start=2):
            if any(v is not None and str(v).strip() != "" for v in r.values()):
                rows.append((idx, {_norm_header(k): _clean_text(v) for k, v in r.items() if k}))
            else:
                skipped_rows += 1
    elif fname.endswith(".xlsx"):
        try:
            wb = openpyxl.load_workbook(uploaded_file, data_only=True)
        except (BadZipFile, OSError, ValueError) as exc:
            raise ValidationError("Invalid or corrupted .xlsx file.") from exc
        ws = wb.active
        raw_rows = list(ws.iter_rows(values_only=True))
        if not raw_rows:
            raise ValidationError("Uploaded Excel file is empty.")

        # Auto-detect the header row within the first 10 rows
        header_idx = 0
        marker_set = set(_NAME_HEADERS) | set(_BALANCE_HEADERS)
        for cand_idx, r in enumerate(raw_rows[:10]):
            normed = {_norm_header(c) for c in r if c is not None and str(c).strip() != ""}
            if normed & marker_set:
                header_idx = cand_idx
                break

        headers = [_norm_header(h) for h in raw_rows[header_idx]]
        for excel_row_num, r in enumerate(raw_rows[header_idx + 1 :], start=header_idx + 2):
            if any(cell is not None and str(cell).strip() != "" for cell in r):
                row_dict = {
                    headers[i]: _clean_text(r[i])
                    for i in range(len(headers))
                    if headers[i] and i < len(r)
                }
                rows.append((excel_row_num, row_dict))
            else:
                skipped_rows += 1
    else:
        raise ValidationError("Unsupported file format. Please upload an .xlsx or .csv file.")

    if not rows:
        raise ValidationError("No customer rows found in the uploaded file.")

    created = 0
    updated = 0
    skipped_existing = 0
    total_balance = Decimal("0.000")

    for row_num, norm in rows:
        cust_name = _pick(norm, _NAME_HEADERS)
        if not cust_name:
            skipped_rows += 1
            continue
        if cust_name.strip().lower() in _TOTAL_ROW_MARKERS:
            skipped_rows += 1
            continue

        cust_code = _pick(norm, _CODE_HEADERS)[:40]
        phone = _pick(norm, _PHONE_HEADERS)[:40]
        whatsapp = _pick(norm, ("whatsapp", "whatsapp number", "wa"))[:40]
        email = _pick(norm, ("email", "e mail"))
        address = _pick(norm, ("address", "shop address", "location"))
        city = _pick(norm, ("city", "area", "area city", "region", "governorate"))[:80]
        notes = _pick(norm, ("notes", "note", "remarks", "remark"))

        try:
            opening_balance = _parse_balance(_pick(norm, _BALANCE_HEADERS))
            credit_limit = _parse_non_negative_decimal(_pick(norm, ("credit limit", "limit")))
            raw_terms = _pick(norm, ("payment terms days", "credit days", "payment terms", "terms"))
            terms_days = max(_parse_int(raw_terms, 30), 0) if raw_terms else 30
        except ValueError as exc:
            raise ValidationError(f"Row {row_num} ({cust_name}): {exc}.") from exc

        existing = None
        if cust_code:
            existing = Customer.all_objects.filter(customer_code__iexact=cust_code).first()
        if existing is None:
            existing = Customer.all_objects.filter(name__iexact=cust_name).first()

        if existing:
            if duplicate_mode == "skip_existing":
                skipped_existing += 1
                continue
            existing.name = cust_name[:160]
            if cust_code:
                existing.customer_code = cust_code
            if phone:
                existing.phone = phone
            if whatsapp:
                existing.whatsapp_number = whatsapp
            if email:
                existing.email = email
            if address:
                existing.address = address
            if city:
                existing.city = city
            if _pick(norm, ("credit limit", "limit")):
                existing.credit_limit = credit_limit
            if raw_terms:
                existing.payment_terms_days = terms_days
            existing.opening_balance = opening_balance
            if notes:
                existing.notes = notes
            existing.is_active = True
            existing.is_deleted = False
            existing.deleted_at = None
            existing.save()
            updated += 1
            total_balance = money_round(total_balance + opening_balance)
        else:
            Customer.objects.create(
                customer_code=cust_code,
                name=cust_name[:160],
                phone=phone,
                whatsapp_number=whatsapp,
                email=email,
                address=address,
                city=city,
                credit_limit=credit_limit,
                payment_terms_days=terms_days,
                opening_balance=opening_balance,
                notes=notes,
                is_active=True,
            )
            created += 1
            total_balance = money_round(total_balance + opening_balance)

    if user is not None:
        log_audit(
            user=user,
            action=AuditLog.Action.CREATE,
            instance=user,
            changes={
                "source": uploaded_file.name,
                "created": created,
                "updated": updated,
                "skipped_existing": skipped_existing,
                "skipped_rows": skipped_rows,
                "total_opening_balance": str(total_balance),
            },
            request=request,
            notes="Imported customers and opening balances from Excel/CSV",
        )

    return {
        "created": created,
        "updated": updated,
        "skipped_existing": skipped_existing,
        "skipped_rows": skipped_rows,
        "total_balance": total_balance,
    }
