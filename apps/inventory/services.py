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
        if not store_settings.allow_negative_stock and (new_stock < 0 or new_pairs < 0):
            raise InsufficientStockError(
                f"Insufficient stock for {locked_variant.sku} at {resolved_location.code}: "
                f"available {balance_obj.quantity} Carton ({balance_obj.pair_quantity} Pairs), "
                f"requested {carton_qty} Carton ({resolved_pairs} Pairs)."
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


@transaction.atomic
def import_products_from_file(
    uploaded_file,
    user,
    location: StoreLocation | None = None,
    request=None,
    stock_mode: str = "add",
) -> dict:
    """
    Import products & variants from CSV or Excel (.xlsx).

    Supports BOTH:
      1) Standard ERP template: Description, Model Number, Category, Pairs Per Carton, Gender, SKU, Barcode, Cost, Wholesale, Reorder Level, Carton, Pairs
      2) Marina Shoes Store Stock Sheet: Article no, Carton / qty, Carton Per Dozen, Description, Cost price, selling price
         (handles blank separator rows, trailing spaces, duplicate Article no with different colors/descriptions, and blank prices!)
    """
    if uploaded_file.size > 5 * 1024 * 1024:
        raise ValidationError("Import file size cannot exceed 5 MB.")
    name = uploaded_file.name.lower()
    rows: list[tuple[int, dict]] = []
    skipped_blank = 0

    if name.endswith(".csv"):
        try:
            decoded = uploaded_file.read().decode("utf-8-sig")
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

        # Auto-detect the header row within the first 10 rows
        header_idx = 0
        header_markers = {"article no", "description", "product", "product name", "model number", "sku"}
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

    created_products = 0
    created_variants = 0
    updated_variants = 0
    total_cartons_added = 0
    total_pairs_added = 0
    missing_price_count = 0
    loc = location or StoreLocation.get_default()
    default_ppc = StoreSettings.get_settings().default_pairs_per_carton

    for idx, norm in rows:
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
        sku = norm.get("sku") or ""
        if not prod_desc and model_no:
            prod_desc = model_no
        if not prod_desc:
            # Skip stray note/empty rows that have neither Article no nor Description
            if not any(norm.get(k) for k in ("carton qty", "carton", "cartons", "opening stock", "cost", "cost price", "selling price", "wholesale")):
                skipped_blank += 1
                continue
            raise ValidationError(f"Row {idx}: missing product description.")

        cat_name = norm.get("category") or _detect_category_from_desc(prod_desc)
        brand_name = norm.get("brand") or ""
        size = norm.get("size") or ""
        color = norm.get("color") or _extract_color_from_desc(prod_desc)

        try:
            raw_cost = norm.get("cost") or norm.get("cost price") or ""
            raw_wholesale = (
                norm.get("wholesale")
                or norm.get("wholesale price")
                or norm.get("selling price")
                or norm.get("price")
                or ""
            )
            cost, cost_blank = _parse_money_cell(raw_cost)
            wholesale, sell_blank = _parse_money_cell(raw_wholesale)
            if cost_blank and sell_blank:
                missing_price_count += 1

            raw_ppc = norm.get("units per degen") or norm.get("units degen") or norm.get("pairs per carton") or ""
            raw_dozen = (
                norm.get("carton per dozen")
                or norm.get("dozens per carton")
                or norm.get("dozen per carton")
                or norm.get("dozen")
                or norm.get("dozens")
                or ""
            )
            if raw_ppc:
                units_per_degen = _parse_int_cell(raw_ppc, default_ppc)
            elif raw_dozen:
                units_per_degen = max(_parse_int_cell(raw_dozen, 1) * 12, 12)
            else:
                units_per_degen = default_ppc

            reorder = _parse_int_cell(norm.get("reorder level") or norm.get("reorder") or "", 10)
            opening = _parse_int_cell(
                norm.get("carton qty")
                or norm.get("carton")
                or norm.get("cartons")
                or norm.get("opening stock")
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
            raise ValidationError(f"Row {idx}: prices, pairs per carton, reorder level, and opening stock cannot be invalid.")

        raw_gender = (norm.get("gender") or "").upper()
        gender_val = raw_gender if raw_gender in Product.Gender.values else _detect_gender_from_desc(prod_desc)

        cat, _ = Category.objects.get_or_create(name=cat_name)
        brand = Brand.objects.get_or_create(name=brand_name)[0] if brand_name else None
        product, prod_created = Product.objects.get_or_create(
            description=prod_desc[:255],
            style_code=model_no[:64],
            defaults={
                "category": cat,
                "brand": brand,
                "units_per_degen": units_per_degen,
                "gender": gender_val,
            },
        )
        if prod_created:
            created_products += 1
        elif product.is_deleted:
            product.is_deleted = False
            product.deleted_at = None
            product.units_per_degen = units_per_degen
            product.save(update_fields=["is_deleted", "deleted_at", "units_per_degen", "updated_at"])

        barcode = norm.get("barcode") or None

        existing = None
        if sku:
            existing = ProductVariant.all_objects.filter(sku=sku).first()
        elif model_no:
            existing = ProductVariant.all_objects.filter(
                product=product,
                color=color,
                size=size,
            ).first()

        is_new_variant = False
        if existing:
            if existing.product.is_deleted:
                existing.product.is_deleted = False
                existing.product.deleted_at = None
                existing.product.save(update_fields=["is_deleted", "deleted_at", "updated_at"])
            # Do not wipe out existing prices if the uploaded Excel left price cells blank
            if not cost_blank:
                existing.cost_price = cost
            if not sell_blank:
                existing.wholesale_price = wholesale
            existing.reorder_level = reorder
            if barcode:
                existing.barcode = barcode
            existing.is_deleted = False
            existing.deleted_at = None
            existing.save()
            variant = existing
            updated_variants += 1
        else:
            variant = ProductVariant.objects.create(
                product=product,
                size=size,
                color=color,
                sku=sku,
                barcode=barcode,
                cost_price=cost,
                wholesale_price=wholesale,
                reorder_level=reorder,
            )
            created_variants += 1
            is_new_variant = True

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
                        reference="IMPORT-SYNC",
                        reason="Excel stock sheet reconciliation",
                        user=user,
                        request=request,
                    )
                    if delta > 0:
                        total_cartons_added += delta
                        total_pairs_added += delta * variant.units_per_degen
            else:
                record_stock_movement(
                    variant=variant,
                    location=loc,
                    movement_type=StockMovement.MovementType.OPENING_STOCK,
                    quantity=opening,
                    pair_quantity=opening_pairs,
                    reference="IMPORT",
                    reason="Catalog Excel import opening stock",
                    user=user,
                    request=request,
                )
                total_cartons_added += opening
                total_pairs_added += opening_pairs if opening_pairs is not None else opening * variant.units_per_degen

    return {
        "created": created_variants,
        "updated": updated_variants,
        "products_created": created_products,
        "skipped_blank": skipped_blank,
        "stock_cartons_added": total_cartons_added,
        "stock_pairs_added": total_pairs_added,
        "missing_price_count": missing_price_count,
    }


def get_low_stock_variants():
    return ProductVariant.objects.select_related("product", "product__category").low_stock()


def get_out_of_stock_variants():
    return ProductVariant.objects.select_related("product", "product__category").out_of_stock()


def get_out_of_stock_count() -> int:
    return ProductVariant.objects.with_stock().filter(is_active=True, calculated_stock__lte=0).count()


def get_total_stock_value() -> Decimal:
    """Compute total inventory valuation at cost price from active variants."""
    total = Decimal("0.000")
    for v in ProductVariant.objects.with_stock().only("cost_price"):
        qty = max(int(v.calculated_stock or 0), 0)
        total += Decimal(qty) * v.cost_price
    return money_round(total)


def get_stock_value_by_category() -> list[dict]:
    """Compute stock units and cost valuation grouped by product category."""
    buckets: dict[str, dict] = {}
    grand_total = Decimal("0.000")
    qs = ProductVariant.objects.select_related("product__category").with_stock().only(
        "cost_price", "product__category__name"
    )
    for v in qs:
        qty = max(int(v.calculated_stock or 0), 0)
        val = Decimal(qty) * v.cost_price
        cat_name = v.product.category.name if v.product and v.product.category else "Uncategorized"
        if cat_name not in buckets:
            buckets[cat_name] = {"category": cat_name, "units": 0, "value": Decimal("0.000")}
        buckets[cat_name]["units"] += qty
        buckets[cat_name]["value"] += val
        grand_total += val

    rows = []
    for row in buckets.values():
        row["value"] = money_round(row["value"])
        row["pct"] = round(float((row["value"] / grand_total) * Decimal("100")), 1) if grand_total > Decimal("0.000") else 0.0
        rows.append(row)
    rows.sort(key=lambda r: r["value"], reverse=True)
    return rows
