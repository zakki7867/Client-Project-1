import csv
import io
import re
from decimal import Decimal, InvalidOperation
from zipfile import BadZipFile
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
import openpyxl

from apps.audit.models import AuditLog
from apps.audit.services import log_audit
from apps.core.models import StoreLocation, StoreSettings
from apps.core.utils import money_round, next_sequence_number
from .models import (
    PAIRS_PER_DOZEN,
    Brand,
    Category,
    Product,
    ProductVariant,
    StockBalance,
    StockCount,
    StockCountItem,
    StockMovement,
    StockTransfer,
    StockTransferItem,
    format_pairs_as_dozens,
    format_purchase_uom,
    parse_purchase_uom_dozens,
)


class InsufficientStockError(ValidationError):
    """Raised when a stock deduction would result in negative stock while disallowed."""


@transaction.atomic
def record_stock_movement(
    *,
    variant: ProductVariant,
    movement_type: str,
    quantity: int = 0,
    user,
    pair_quantity: int | None = None,
    location: StoreLocation | None = None,
    direction: str | None = None,
    reference: str = "",
    reason: str = "",
    notes: str = "",
    request=None,
    allow_negative_override: bool = False,
) -> StockMovement:
    """
    Atomically record a StockMovement and synchronize StockBalance (Carton & Pairs)
    after locking the variant-location balance row and enforcing negative-stock policy.
    """
    carton_qty = int(quantity or 0)
    resolved_location = location or StoreLocation.get_default()
    locked_variant = ProductVariant.all_objects.select_for_update().select_related("product").get(pk=variant.pk)
    resolved_pairs = (
        int(pair_quantity)
        if pair_quantity is not None
        else carton_qty * int(locked_variant.units_per_degen)
    )

    if carton_qty < 0 or resolved_pairs < 0 or (carton_qty == 0 and resolved_pairs == 0):
        raise ValidationError("Carton or Pairs quantity must be a positive integer.")

    balance_obj, created = StockBalance.objects.get_or_create(
        variant=locked_variant,
        location=resolved_location,
        defaults={"quantity": 0, "pair_quantity": 0},
    )
    balance_obj = StockBalance.objects.select_for_update().get(pk=balance_obj.pk)
    if created:
        agg = locked_variant.stock_movements.filter(location=resolved_location).aggregate(
            total=Coalesce(Sum("signed_quantity"), Value(0)),
            total_pairs=Coalesce(Sum("signed_pair_quantity"), Value(0)),
        )
        balance_obj.quantity = int(agg["total"])
        balance_obj.pair_quantity = int(agg["total_pairs"])

    if movement_type in StockMovement.INBOUND_TYPES:
        resolved_direction = StockMovement.Direction.IN
    elif movement_type in StockMovement.OUTBOUND_TYPES:
        resolved_direction = StockMovement.Direction.OUT
    elif movement_type == StockMovement.MovementType.ADJUSTMENT:
        if direction not in (StockMovement.Direction.IN, StockMovement.Direction.OUT):
            raise ValidationError("Adjustment requires direction IN or OUT.")
        resolved_direction = direction
    else:
        raise ValidationError(f"Unsupported movement type: {movement_type}")

    delta = carton_qty if resolved_direction == StockMovement.Direction.IN else -carton_qty
    pair_delta = resolved_pairs if resolved_direction == StockMovement.Direction.IN else -resolved_pairs
    previous_stock = int(balance_obj.quantity)
    previous_pairs = int(balance_obj.pair_quantity)
    new_stock = previous_stock + delta
    new_pairs = previous_pairs + pair_delta

    if (delta < 0 or pair_delta < 0) and not allow_negative_override:
        store_settings = StoreSettings.get_settings()
        if not store_settings.allow_negative_stock:
            is_short = (new_pairs < 0) if carton_qty == 0 else (new_stock < 0 or new_pairs < 0)
            if is_short:
                raise InsufficientStockError(
                    f"Insufficient stock for {locked_variant.sku} at {resolved_location.code}: "
                    f"available {format_pairs_as_dozens(balance_obj.pair_quantity)}, "
                    f"requested {format_pairs_as_dozens(resolved_pairs)}."
                )

    movement = StockMovement.objects.create(
        variant=locked_variant,
        location=resolved_location,
        movement_type=movement_type,
        direction=resolved_direction,
        quantity=carton_qty,
        previous_stock=previous_stock,
        new_stock=new_stock,
        pair_quantity=resolved_pairs,
        previous_pairs=previous_pairs,
        new_pairs=new_pairs,
        reference=reference,
        reason=reason,
        notes=notes,
        user=user,
    )

    balance_obj.quantity = new_stock
    balance_obj.pair_quantity = new_pairs
    balance_obj.save(update_fields=["quantity", "pair_quantity", "updated_at"])

    if movement_type in (
        StockMovement.MovementType.ADJUSTMENT,
        StockMovement.MovementType.DAMAGE,
        StockMovement.MovementType.TRANSFER_IN,
        StockMovement.MovementType.TRANSFER_OUT,
    ):
        log_audit(
            user=user,
            action=AuditLog.Action.ADJUST,
            instance=movement,
            changes={
                "variant_sku": locked_variant.sku,
                "location": resolved_location.code,
                "movement_type": movement_type,
                "signed_quantity": movement.signed_quantity,
                "signed_pair_quantity": movement.signed_pair_quantity,
                "reference": reference,
                "reason": reason,
            },
            request=request,
            notes=notes or reason or f"Stock {movement_type.lower()} for {locked_variant.sku}",
        )

    return movement


@transaction.atomic
def set_variant_stock_levels(
    *,
    variant: ProductVariant,
    target_cartons: int,
    target_pairs: int,
    user,
    location: StoreLocation | None = None,
    reason: str = "Direct Stock Update (Carton / Pairs)",
    request=None,
) -> list[StockMovement]:
    """Adjust a variant's Carton and Pairs stock to exact target values via audited movements."""
    if target_cartons < 0 or target_pairs < 0:
        raise ValidationError("Carton and Pairs quantities cannot be negative.")

    resolved_loc = location or StoreLocation.get_default()
    balance_obj, created = StockBalance.objects.get_or_create(
        variant=variant,
        location=resolved_loc,
        defaults={"quantity": 0, "pair_quantity": 0},
    )
    balance_obj = StockBalance.objects.select_for_update().get(pk=balance_obj.pk)
    if created:
        agg = variant.stock_movements.filter(location=resolved_loc).aggregate(
            total=Coalesce(Sum("signed_quantity"), Value(0)),
            total_pairs=Coalesce(Sum("signed_pair_quantity"), Value(0)),
        )
        balance_obj.quantity = int(agg["total"])
        balance_obj.pair_quantity = int(agg["total_pairs"])
        balance_obj.save(update_fields=["quantity", "pair_quantity", "updated_at"])

    delta_c = int(target_cartons) - int(balance_obj.quantity)
    delta_p = int(target_pairs) - int(balance_obj.pair_quantity)
    created_movements: list[StockMovement] = []

    if delta_c == 0 and delta_p == 0:
        return created_movements

    if (delta_c >= 0 and delta_p >= 0) or (delta_c <= 0 and delta_p <= 0):
        direction = StockMovement.Direction.IN if (delta_c > 0 or delta_p > 0) else StockMovement.Direction.OUT
        created_movements.append(
            record_stock_movement(
                variant=variant,
                location=resolved_loc,
                movement_type=StockMovement.MovementType.ADJUSTMENT,
                direction=direction,
                quantity=abs(delta_c),
                pair_quantity=abs(delta_p),
                reason=reason,
                user=user,
                request=request,
            )
        )
        return created_movements

    if delta_c != 0:
        created_movements.append(
            record_stock_movement(
                variant=variant,
                location=resolved_loc,
                movement_type=StockMovement.MovementType.ADJUSTMENT,
                direction=StockMovement.Direction.IN if delta_c > 0 else StockMovement.Direction.OUT,
                quantity=abs(delta_c),
                pair_quantity=0,
                reason=reason,
                user=user,
                request=request,
            )
        )
    if delta_p != 0:
        created_movements.append(
            record_stock_movement(
                variant=variant,
                location=resolved_loc,
                movement_type=StockMovement.MovementType.ADJUSTMENT,
                direction=StockMovement.Direction.IN if delta_p > 0 else StockMovement.Direction.OUT,
                quantity=0,
                pair_quantity=abs(delta_p),
                reason=reason,
                user=user,
                request=request,
            )
        )
    return created_movements


@transaction.atomic
def transfer_stock(
    *,
    from_location: StoreLocation,
    to_location: StoreLocation,
    items_data: list[dict],
    user,
    transfer_date=None,
    notes: str = "",
    request=None,
) -> StockTransfer:
    if from_location.pk == to_location.pk:
        raise ValidationError("Source and destination locations must be different.")
    if not items_data:
        raise ValidationError("Stock transfer must contain at least one item.")

    trf_num = next_sequence_number("TRF", StockTransfer)

    transfer = StockTransfer.objects.create(
        transfer_number=trf_num,
        from_location=from_location,
        to_location=to_location,
        transfer_date=transfer_date or timezone.localdate(),
        notes=notes,
        created_by=user,
    )

    for row in items_data:
        variant = row["variant"]
        qty = int(row["quantity"])
        # Lock source and destination StockBalance rows in deterministic location order to prevent deadlocks
        for loc_to_lock in sorted((from_location, to_location), key=lambda loc: loc.pk):
            bal_obj, _ = StockBalance.objects.get_or_create(
                variant=variant,
                location=loc_to_lock,
                defaults={"quantity": 0},
            )
            StockBalance.objects.select_for_update().get(pk=bal_obj.pk)
        StockTransferItem.objects.create(transfer=transfer, variant=variant, quantity=qty)
        record_stock_movement(
            variant=variant,
            location=from_location,
            movement_type=StockMovement.MovementType.TRANSFER_OUT,
            quantity=qty,
            reference=f"TRF:{transfer.transfer_number}",
            reason=f"Transfer to {to_location.code}",
            notes=notes,
            user=user,
            request=request,
        )
        record_stock_movement(
            variant=variant,
            location=to_location,
            movement_type=StockMovement.MovementType.TRANSFER_IN,
            quantity=qty,
            reference=f"TRF:{transfer.transfer_number}",
            reason=f"Transfer from {from_location.code}",
            notes=notes,
            user=user,
            request=request,
        )

    return transfer


@transaction.atomic
def record_stock_count(
    *,
    location: StoreLocation,
    items_data: list[dict],
    user,
    count_date=None,
    notes: str = "",
    request=None,
) -> StockCount:
    if not items_data:
        raise ValidationError("Stock count must contain at least one item.")

    cnt_num = next_sequence_number("CNT", StockCount)

    sc = StockCount.objects.create(
        count_number=cnt_num,
        location=location,
        count_date=count_date or timezone.localdate(),
        notes=notes,
        created_by=user,
    )

    for row in items_data:
        variant = row["variant"]
        counted = int(row["counted_quantity"])
        if counted < 0:
            raise ValidationError("Counted quantity cannot be negative.")
        bal_obj, created = StockBalance.objects.get_or_create(
            variant=variant,
            location=location,
            defaults={"quantity": 0},
        )
        bal_obj = StockBalance.objects.select_for_update().get(pk=bal_obj.pk)
        if created:
            existing_sum = variant.stock_movements.filter(location=location).aggregate(
                total=Coalesce(Sum("signed_quantity"), Value(0))
            )["total"]
            bal_obj.quantity = int(existing_sum)
            bal_obj.save(update_fields=["quantity", "updated_at"])
        sys_qty = int(bal_obj.quantity)
        variance = counted - sys_qty
        StockCountItem.objects.create(
            stock_count=sc,
            variant=variant,
            system_quantity=sys_qty,
            counted_quantity=counted,
            variance_quantity=variance,
        )
        if variance != 0:
            record_stock_movement(
                variant=variant,
                location=location,
                movement_type=StockMovement.MovementType.ADJUSTMENT,
                direction=StockMovement.Direction.IN if variance > 0 else StockMovement.Direction.OUT,
                quantity=abs(variance),
                reference=f"CNT:{sc.count_number}",
                reason="Physical Stock Count Variance",
                notes=notes,
                user=user,
                request=request,
            )

    return sc


_KNOWN_COLORS = (
    "black/gray", "white/gray", "beige/red", "white/silver", "beige/blue", "gray/white",
    "l-gray", "black", "white", "beige", "gray", "grey", "brown", "pink", "khaki",
    "camel", "coffee", "blue", "navy", "red", "silver", "green", "yellow", "tan",
    "gold", "purple", "orange", "maroon",
)


def _norm_header(raw) -> str:
    text = str(raw or "").strip().lower()
    text = re.sub(r"[\s/_-]+", " ", text)
    return text.strip()


def _clean_text(raw) -> str:
    if raw is None:
        return ""
    return re.sub(r"\s+", " ", str(raw).strip())


def _detect_gender_from_desc(desc: str) -> str:
    low = f" {desc.lower()} "
    if any(tok in low for tok in ("(w-", " w-", "women", "womens", "ladies", "lady")):
        return Product.Gender.WOMEN
    if any(tok in low for tok in ("(m-", " m-", "mens", "men ", " men", "man ")):
        return Product.Gender.MEN
    if any(tok in low for tok in ("baby", "kids", "kid ", "boy", "girl")):
        return Product.Gender.KIDS
    return Product.Gender.UNISEX


def _detect_category_from_desc(desc: str) -> str:
    low = desc.lower()
    if "sketcher" in low:
        return "Sketcher"
    if "sport" in low or "spoer" in low:
        return "Sports Shoes"
    if "leather" in low:
        return "Leather Shoes"
    if "sandal" in low or "sandle" in low:
        return "Sandals"
    if "slipper" in low:
        return "Slippers"
    if "cheppal" in low or "chappal" in low:
        return "Chappal / Plastic"
    if "ballorin" in low or "ballerina" in low:
        return "Ballerina"
    if "winter" in low:
        return "Winter Items"
    if "boot" in low:
        return "Boots"
    if "p/s" in low:
        return "Women P/S"
    if "jumbo" in low:
        return "Jumbo"
    return "General"


def _extract_color_from_desc(desc: str) -> str:
    cleaned = desc.strip()
    low = cleaned.lower()
    for color in _KNOWN_COLORS:
        if low.startswith(color) and (len(low) == len(color) or low[len(color)] in ("-", " ", "(")):
            return color.title()
    return ""


def _parse_int_cell(val: str, default: int = 0) -> int:
    if val in (None, ""):
        return default
    return int(round(float(val)))


def _parse_money_cell(val: str) -> tuple[Decimal, bool]:
    if val in (None, ""):
        return Decimal("0.000"), True
    return money_round(val), False


def _parse_product_import_file(uploaded_file) -> tuple[list[tuple[int, dict]], int]:
    """Read raw normalized rows from a .csv or .xlsx product import workbook."""
    if uploaded_file.size > 5 * 1024 * 1024:
        raise ValidationError("Import file size cannot exceed 5 MB.")
    name = uploaded_file.name.lower()
    rows: list[tuple[int, dict]] = []
    skipped_blank = 0

    if name.endswith(".csv"):
        try:
            raw_bytes = uploaded_file.read()
            decoded = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValidationError("CSV file must be UTF-8 encoded.") from exc
        reader = csv.DictReader(io.StringIO(decoded))
        for idx, r in enumerate(reader, start=2):
            if any(v is not None and str(v).strip() != "" for v in r.values()):
                rows.append((idx, {_norm_header(k): _clean_text(v) for k, v in r.items()}))
            else:
                skipped_blank += 1
    elif name.endswith(".xlsx"):
        try:
            wb = openpyxl.load_workbook(uploaded_file, data_only=True)
        except (BadZipFile, OSError, ValueError) as exc:
            raise ValidationError("Invalid or corrupted .xlsx file.") from exc
        ws = wb.active
        raw_rows = list(ws.iter_rows(values_only=True))
        if not raw_rows:
            raise ValidationError("Uploaded Excel file is empty.")

        header_idx = 0
        header_markers = {
            "article no", "description", "product", "product name",
            "model number", "sku", "purchase uom", "default sale uom",
        }
        for candidate_idx, r in enumerate(raw_rows[:10]):
            normed = {_norm_header(c) for c in r if c is not None and str(c).strip() != ""}
            if normed & header_markers:
                header_idx = candidate_idx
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
                skipped_blank += 1
    else:
        raise ValidationError("Unsupported file format. Upload .csv or .xlsx.")

    if not rows:
        raise ValidationError("No product rows found in the uploaded file.")
    return rows, skipped_blank


def _extract_import_row_fields(idx: int, norm: dict, default_ppc: int) -> dict | None:
    """Normalize a single spreadsheet row into validated product/carton/dozen fields (returns None for stray blanks)."""
    prod_desc = (
        norm.get("description")
        or norm.get("product")
        or norm.get("product name")
        or norm.get("details")
        or ""
    )
    model_no = (
        norm.get("article no")
        or norm.get("article")
        or norm.get("art no")
        or norm.get("model number")
        or norm.get("model no")
        or norm.get("model")
        or norm.get("style code")
        or norm.get("item ref")
        or ""
    )
    product_code = norm.get("product code") or ""
    sku = norm.get("sku") or ""
    if not prod_desc and model_no:
        prod_desc = model_no
    if not prod_desc:
        if not any(
            norm.get(k)
            for k in (
                "carton qty", "carton", "cartons", "opening stock", "quantity", "qty",
                "cost", "cost price", "selling price", "wholesale",
            )
        ):
            return None
        raise ValidationError(f"Row {idx}: missing product description.")

    cat_name = norm.get("category") or norm.get("product category") or _detect_category_from_desc(prod_desc)
    brand_name = norm.get("brand") or ""
    size = norm.get("size") or ""
    color = norm.get("color") or _extract_color_from_desc(prod_desc)

    try:
        raw_cost = norm.get("cost") or norm.get("cost price") or norm.get("purchase price") or ""
        raw_wholesale = (
            norm.get("wholesale")
            or norm.get("wholesale price")
            or norm.get("selling price")
            or norm.get("price")
            or ""
        )
        cost, cost_blank = _parse_money_cell(raw_cost)
        wholesale, sell_blank = _parse_money_cell(raw_wholesale)

        raw_puom = norm.get("purchase uom") or norm.get("purchase unit") or norm.get("uom") or ""
        raw_sale_uom = (norm.get("default sale uom") or norm.get("sale uom") or norm.get("sales unit") or "DOZEN").upper()
        raw_ppc = norm.get("units per degen") or norm.get("units degen") or norm.get("pairs per carton") or ""
        raw_dozen = (
            norm.get("carton per dozen")
            or norm.get("dozens per carton")
            or norm.get("dozen per carton")
            or norm.get("dozen")
            or norm.get("dozens")
            or ""
        )
        parsed_from_puom = parse_purchase_uom_dozens(raw_puom) if raw_puom else None

        if raw_ppc:
            units_per_degen = _parse_int_cell(raw_ppc, default_ppc)
            purchase_uom = raw_puom or (format_purchase_uom(units_per_degen // PAIRS_PER_DOZEN) if units_per_degen % PAIRS_PER_DOZEN == 0 else "")
        elif parsed_from_puom:
            units_per_degen = parsed_from_puom * PAIRS_PER_DOZEN
            purchase_uom = raw_puom
        elif raw_dozen:
            doz = max(_parse_int_cell(raw_dozen, 1), 1)
            units_per_degen = doz * PAIRS_PER_DOZEN
            purchase_uom = raw_puom or format_purchase_uom(doz)
        else:
            units_per_degen = default_ppc
            purchase_uom = raw_puom or (format_purchase_uom(default_ppc // PAIRS_PER_DOZEN) if default_ppc % PAIRS_PER_DOZEN == 0 else "")

        reorder = _parse_int_cell(norm.get("reorder level") or norm.get("reorder") or "", 10)
        opening = _parse_int_cell(
            norm.get("carton qty")
            or norm.get("carton")
            or norm.get("cartons")
            or norm.get("number of cartons")
            or norm.get("opening stock")
            or norm.get("quantity")
            or norm.get("qty")
            or "",
            0,
        )
        raw_pairs = norm.get("pairs") or norm.get("opening pairs") or ""
        opening_pairs = _parse_int_cell(raw_pairs, 0) if raw_pairs != "" else None
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError(f"Row {idx}: invalid numeric value ({exc}).") from exc

    if (
        any(p < Decimal("0.000") for p in (cost, wholesale))
        or units_per_degen < 1
        or reorder < 0
        or opening < 0
        or (opening_pairs is not None and opening_pairs < 0)
    ):
        raise ValidationError(f"Row {idx}: prices, pairs per carton, reorder level, and quantity cannot be negative.")

    raw_gender = (norm.get("gender") or "").upper()
    gender_val = raw_gender if raw_gender in Product.Gender.values else _detect_gender_from_desc(prod_desc)
    total_pairs = opening_pairs if opening_pairs is not None else opening * units_per_degen
    dozens_per_carton = (
        units_per_degen // PAIRS_PER_DOZEN
        if units_per_degen % PAIRS_PER_DOZEN == 0
        else round(units_per_degen / PAIRS_PER_DOZEN, 2)
    )
    return {
        "row_num": idx,
        "prod_desc": prod_desc[:255],
        "product_code": product_code[:64],
        "model_no": model_no[:64],
        "sku": sku,
        "barcode": norm.get("barcode") or None,
        "cat_name": cat_name,
        "brand_name": brand_name,
        "size": size,
        "color": color,
        "gender": gender_val,
        "purchase_uom": purchase_uom[:32],
        "sale_uom": raw_sale_uom[:20] or "DOZEN",
        "units_per_degen": units_per_degen,
        "dozens_per_carton": dozens_per_carton,
        "cost": cost,
        "cost_blank": cost_blank,
        "wholesale": wholesale,
        "sell_blank": sell_blank,
        "reorder": reorder,
        "opening_cartons": opening,
        "opening_pairs": opening_pairs,
        "total_dozens": total_pairs // PAIRS_PER_DOZEN,
        "total_pairs": total_pairs,
    }


def _find_existing_variant(parsed: dict) -> tuple[Product | None, ProductVariant | None]:
    """Match an imported row against existing records without creating duplicates."""
    if parsed["sku"]:
        v = ProductVariant.all_objects.select_related("product").filter(sku=parsed["sku"]).first()
        if v:
            return v.product, v
    if parsed["product_code"]:
        p = Product.all_objects.filter(product_code=parsed["product_code"]).first()
        if p:
            v = ProductVariant.all_objects.filter(product=p, color=parsed["color"], size=parsed["size"]).first()
            return p, v
    prod = Product.all_objects.filter(description=parsed["prod_desc"], style_code=parsed["model_no"]).first()
    if prod:
        if parsed["model_no"]:
            v = ProductVariant.all_objects.filter(product=prod, color=parsed["color"], size=parsed["size"]).first()
            return prod, v
        return prod, ProductVariant.all_objects.filter(product=prod, color=parsed["color"], size=parsed["size"]).first()
    return None, None


def preview_products_from_file(uploaded_file) -> dict:
    """Parse and validate an import workbook and classify each row WITHOUT writing to the database."""
    rows, skipped_blank = _parse_product_import_file(uploaded_file)
    default_ppc = StoreSettings.get_settings().default_pairs_per_carton
    preview_rows: list[dict] = []
    seen_keys: set[tuple] = set()
    counts = {"new": 0, "match_existing": 0, "duplicate_in_file": 0, "error": 0, "missing_price": 0}
    total_cartons = 0
    total_dozens = 0
    total_pairs = 0

    for idx, norm in rows:
        try:
            parsed = _extract_import_row_fields(idx, norm, default_ppc)
        except ValidationError as exc:
            counts["error"] += 1
            preview_rows.append({"row_num": idx, "status": "ERROR", "error": str(exc.message if hasattr(exc, "message") else exc)})
            continue
        if parsed is None:
            skipped_blank += 1
            continue

        dedup_key = (
            parsed["sku"].lower(),
            parsed["product_code"].lower(),
            parsed["model_no"].lower(),
            parsed["prod_desc"].lower(),
            parsed["color"].lower(),
            parsed["size"].lower(),
        )
        _, existing_var = _find_existing_variant(parsed)
        if dedup_key in seen_keys:
            status = "DUPLICATE"
            counts["duplicate_in_file"] += 1
        elif existing_var is not None:
            status = "MATCH EXISTING"
            counts["match_existing"] += 1
        else:
            status = "NEW"
            counts["new"] += 1
        seen_keys.add(dedup_key)

        if parsed["cost_blank"] and parsed["sell_blank"]:
            counts["missing_price"] += 1
        total_cartons += parsed["opening_cartons"]
        total_dozens += parsed["total_dozens"]
        total_pairs += parsed["total_pairs"]
        preview_rows.append({**parsed, "status": status, "existing_sku": existing_var.sku if existing_var else ""})

    return {
        "rows": preview_rows,
        "skipped_blank": skipped_blank,
        "total_rows": len(preview_rows),
        "new_count": counts["new"],
        "match_existing_count": counts["match_existing"],
        "duplicate_count": counts["duplicate_in_file"],
        "error_count": counts["error"],
        "missing_price_count": counts["missing_price"],
        "total_cartons": total_cartons,
        "total_dozens": total_dozens,
        "total_pairs": total_pairs,
    }


@transaction.atomic
def import_products_from_file(
    uploaded_file,
    user,
    location: StoreLocation | None = None,
    request=None,
    stock_mode: str = "add",
    skip_duplicates: bool = True,
) -> dict:
    """
    Import products & variants from CSV or Excel (.xlsx).

    Supports:
      1) Standard ERP template
      2) Marina Shoes Store Stock Sheet (Article no, Carton / qty, Carton Per Dozen, Description, Cost price, selling price)
      3) Inventy-New-3.xlsx format (Product Name, Purchase UOM, Default Sale UOM, Model Number, Quantity, Cost Price, Selling Price)
    Never invents missing product codes or prices. Reconciles existing records without duplication.
    """
    rows, skipped_blank = _parse_product_import_file(uploaded_file)

    created_products = 0
    created_variants = 0
    updated_variants = 0
    skipped_duplicates = 0
    total_cartons_added = 0
    total_pairs_added = 0
    missing_price_count = 0
    seen_keys: set[tuple] = set()
    loc = location or StoreLocation.get_default()
    default_ppc = StoreSettings.get_settings().default_pairs_per_carton

    for idx, norm in rows:
        parsed = _extract_import_row_fields(idx, norm, default_ppc)
        if parsed is None:
            skipped_blank += 1
            continue

        dedup_key = (
            parsed["sku"].lower(),
            parsed["product_code"].lower(),
            parsed["model_no"].lower(),
            parsed["prod_desc"].lower(),
            parsed["color"].lower(),
            parsed["size"].lower(),
        )
        if skip_duplicates and dedup_key in seen_keys:
            skipped_duplicates += 1
            continue
        seen_keys.add(dedup_key)

        if parsed["cost_blank"] and parsed["sell_blank"]:
            missing_price_count += 1

        cat, _ = Category.objects.get_or_create(name=parsed["cat_name"])
        brand = Brand.objects.get_or_create(name=parsed["brand_name"])[0] if parsed["brand_name"] else None
        product, prod_created = Product.objects.get_or_create(
            description=parsed["prod_desc"],
            style_code=parsed["model_no"],
            defaults={
                "product_code": parsed["product_code"],
                "category": cat,
                "brand": brand,
                "purchase_uom": parsed["purchase_uom"],
                "sale_uom": parsed["sale_uom"],
                "units_per_degen": parsed["units_per_degen"],
                "gender": parsed["gender"],
            },
        )
        if prod_created:
            created_products += 1
        else:
            changed_fields = []
            if product.is_deleted:
                product.is_deleted = False
                product.deleted_at = None
                changed_fields.extend(["is_deleted", "deleted_at"])
            if parsed["product_code"] and not product.product_code:
                product.product_code = parsed["product_code"]
                changed_fields.append("product_code")
            if parsed["purchase_uom"] and product.purchase_uom != parsed["purchase_uom"]:
                product.purchase_uom = parsed["purchase_uom"]
                changed_fields.append("purchase_uom")
            if parsed["units_per_degen"] and product.units_per_degen != parsed["units_per_degen"]:
                product.units_per_degen = parsed["units_per_degen"]
                changed_fields.append("units_per_degen")
            if changed_fields:
                changed_fields.append("updated_at")
                product.save(update_fields=changed_fields)

        existing = None
        if parsed["sku"]:
            existing = ProductVariant.all_objects.filter(sku=parsed["sku"]).first()
        elif parsed["model_no"]:
            existing = ProductVariant.all_objects.filter(
                product=product,
                color=parsed["color"],
                size=parsed["size"],
            ).first()

        is_new_variant = False
        if existing:
            if existing.product.is_deleted:
                existing.product.is_deleted = False
                existing.product.deleted_at = None
                existing.product.save(update_fields=["is_deleted", "deleted_at", "updated_at"])
            if not parsed["cost_blank"]:
                existing.cost_price = parsed["cost"]
            if not parsed["sell_blank"]:
                existing.wholesale_price = parsed["wholesale"]
            existing.reorder_level = parsed["reorder"]
            if parsed["barcode"]:
                existing.barcode = parsed["barcode"]
            existing.is_deleted = False
            existing.deleted_at = None
            existing.save()
            variant = existing
            updated_variants += 1
        else:
            variant = ProductVariant.objects.create(
                product=product,
                size=parsed["size"],
                color=parsed["color"],
                sku=parsed["sku"],
                barcode=parsed["barcode"],
                cost_price=parsed["cost"],
                wholesale_price=parsed["wholesale"],
                reorder_level=parsed["reorder"],
            )
            created_variants += 1
            is_new_variant = True

        opening = parsed["opening_cartons"]
        opening_pairs = parsed["opening_pairs"]
        should_apply_stock = opening > 0 or (opening_pairs or 0) > 0
        if should_apply_stock:
            if stock_mode == "skip_existing_stock" and not is_new_variant:
                continue
            if stock_mode == "set" and not is_new_variant:
                current_qty = variant.current_stock_at(loc)
                delta = opening - current_qty
                if delta != 0:
                    record_stock_movement(
                        variant=variant,
                        location=loc,
                        movement_type=StockMovement.MovementType.ADJUSTMENT,
                        direction=StockMovement.Direction.IN if delta > 0 else StockMovement.Direction.OUT,
                        quantity=abs(delta),
                        pair_quantity=abs(delta) * variant.units_per_degen,
                        reference="IMPORT-SYNC",
                        reason="Excel stock sheet reconciliation",
                        user=user,
                        request=request,
                    )
                    if delta > 0:
                        total_cartons_added += delta
                        total_pairs_added += delta * variant.units_per_degen
            else:
                resolved_p = opening_pairs if opening_pairs is not None else opening * variant.units_per_degen
                record_stock_movement(
                    variant=variant,
                    location=loc,
                    movement_type=StockMovement.MovementType.OPENING_STOCK,
                    quantity=opening,
                    pair_quantity=resolved_p,
                    reference="IMPORT",
                    reason=f"Catalog Excel import ({opening} Ctn / {resolved_p // PAIRS_PER_DOZEN} Doz / {resolved_p} Pairs)",
                    user=user,
                    request=request,
                )
                total_cartons_added += opening
                total_pairs_added += resolved_p

    return {
        "created": created_variants,
        "updated": updated_variants,
        "products_created": created_products,
        "skipped_blank": skipped_blank,
        "skipped_duplicates": skipped_duplicates,
        "stock_cartons_added": total_cartons_added,
        "stock_dozens_added": total_pairs_added // PAIRS_PER_DOZEN,
        "stock_pairs_added": total_pairs_added,
        "missing_price_count": missing_price_count,
    }


def get_low_stock_variants():
    return ProductVariant.objects.select_related("product", "product__category").low_stock()


def get_out_of_stock_variants():
    return ProductVariant.objects.select_related("product", "product__category").out_of_stock()


def get_out_of_stock_count() -> int:
    return ProductVariant.objects.with_stock().filter(is_active=True, calculated_pairs__lte=0).count()


def get_total_stock_value() -> Decimal:
    """Compute total inventory valuation from exact remaining pairs (cost_price is per carton)."""
    total = Decimal("0.000")
    for v in ProductVariant.objects.select_related("product").with_stock().only("cost_price", "product__units_per_degen"):
        pairs = max(int(v.calculated_pairs or 0), 0)
        ppc = Decimal(max(int(v.units_per_degen or PAIRS_PER_DOZEN), 1))
        total += Decimal(pairs) * v.cost_price / ppc
    return money_round(total)


def get_stock_value_by_category() -> list[dict]:
    """Compute stock pairs, dozens, and cost valuation grouped by product category."""
    buckets: dict[str, dict] = {}
    grand_total = Decimal("0.000")
    qs = ProductVariant.objects.select_related("product__category").with_stock().only(
        "cost_price", "product__units_per_degen", "product__category__name"
    )
    for v in qs:
        pairs = max(int(v.calculated_pairs or 0), 0)
        ppc = Decimal(max(int(v.units_per_degen or PAIRS_PER_DOZEN), 1))
        val = Decimal(pairs) * v.cost_price / ppc
        cat_name = v.product.category.name if v.product and v.product.category else "Uncategorized"
        if cat_name not in buckets:
            buckets[cat_name] = {"category": cat_name, "units": 0, "dozens": 0, "value": Decimal("0.000")}
        buckets[cat_name]["units"] += pairs
        buckets[cat_name]["dozens"] += pairs // PAIRS_PER_DOZEN
        buckets[cat_name]["value"] += val
        grand_total += val

    rows = []
    for row in buckets.values():
        row["value"] = money_round(row["value"])
        row["pct"] = round(float((row["value"] / grand_total) * Decimal("100")), 1) if grand_total > Decimal("0.000") else 0.0
        rows.append(row)
    rows.sort(key=lambda r: r["value"], reverse=True)
    return rows
