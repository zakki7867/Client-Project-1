from datetime import timedelta
from decimal import Decimal
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.template.loader import render_to_string
from django.utils import timezone

from apps.accounts.models import User
from apps.audit.models import AuditLog
from apps.audit.services import log_audit
from apps.core.models import StoreLocation, StoreSettings
from apps.core.utils import get_financial_year, money_round, next_sequence_number
from apps.customers.models import Customer
from apps.inventory.models import PAIRS_PER_DOZEN, StockMovement
from apps.inventory.services import record_stock_movement
from apps.sales.models import SalesOrder
from .models import CreditNote, CreditNoteItem, FinancialYearSequence, Invoice, InvoiceItem, Refund


class CreditLimitExceededError(ValidationError):
    """Raised when issuing a credit invoice exceeds a wholesale customer's credit limit."""


def generate_next_invoice_number(invoice_date, store_settings: StoreSettings) -> tuple[str, str]:
    """Atomically increment per-financial-year invoice sequence using StoreSettings format."""
    fy = get_financial_year(invoice_date, start_month=store_settings.financial_year_start_month)
    FinancialYearSequence.objects.get_or_create(financial_year=fy)
    seq = FinancialYearSequence.objects.select_for_update().get(financial_year=fy)
    seq.last_number += 1
    seq.save(update_fields=["last_number"])
    fmt = store_settings.invoice_number_format or "{prefix}/{fy}/{seq:04d}"
    try:
        number = fmt.format(prefix=store_settings.invoice_prefix, fy=fy, seq=seq.last_number)
    except (KeyError, ValueError):
        number = f"{store_settings.invoice_prefix}/{fy}/{seq.last_number:04d}"
    return number, fy


def _build_invoice_lines(
    *,
    invoice: Invoice,
    items_data: list[dict],
    invoice_discount: Decimal,
    user,
    enforce_price_permission: bool = False,
) -> tuple[Decimal, Decimal, Decimal]:
    """Compute tax-free Dozen wholesale line totals and create InvoiceItem rows on a draft invoice."""
    prepared_lines = []
    subtotal = Decimal("0.000")
    line_discount_total = Decimal("0.000")
    total_net_after_line_disc = Decimal("0.000")

    for row in items_data:
        variant = row["variant"]
        if not variant.is_active or variant.is_deleted or variant.product.is_deleted or variant.product.status != "ACTIVE":
            raise ValidationError(f"Variant {variant.sku} is inactive or archived and cannot be billed.")
        dozen_qty = int(row["quantity"])
        if dozen_qty <= 0:
            raise ValidationError("Sales quantity (Dozens) must be at least 1.")

        default_price = variant.wholesale_price
        raw_unit_price = row.get("unit_price")
        unit_price = money_round(raw_unit_price if raw_unit_price not in (None, "") else default_price)
        if unit_price < Decimal("0.000"):
            raise ValidationError(f"Price per Dozen for {variant.sku} cannot be negative.")

        if enforce_price_permission and unit_price != money_round(default_price):
            if not user.has_any_role(User.Role.OWNER, User.Role.MANAGER):
                raise PermissionDenied("Custom price override requires Owner or Manager permission.")

        line_gross = money_round(Decimal(dozen_qty) * unit_price)

        if row.get("discount_amount") is not None:
            line_discount = money_round(row["discount_amount"])
            disc_pct = (
                ((line_discount / line_gross) * Decimal("100.00")).quantize(Decimal("0.01"))
                if line_gross > Decimal("0.000")
                else Decimal("0.00")
            )
        elif row.get("discount_percent") is not None:
            disc_pct = Decimal(str(row["discount_percent"])).quantize(Decimal("0.01"))
            if disc_pct < Decimal("0.00") or disc_pct > Decimal("100.00"):
                raise ValidationError(f"Invalid discount percentage for {variant.sku}.")
            line_discount = money_round(line_gross * disc_pct / Decimal("100.00"))
        else:
            disc_pct = Decimal("0.00")
            line_discount = Decimal("0.000")

        if line_discount < Decimal("0.000") or line_discount > line_gross:
            raise ValidationError(f"Invalid discount for {variant.sku}.")

        net_after_disc = money_round(line_gross - line_discount)
        prepared_lines.append({
            "variant": variant,
            "qty": dozen_qty,
            "unit_price": unit_price,
            "line_gross": line_gross,
            "disc_pct": disc_pct,
            "line_discount": line_discount,
            "net_after_disc": net_after_disc,
        })
        subtotal += line_gross
        line_discount_total += line_discount
        total_net_after_line_disc += net_after_disc

    inv_disc = money_round(invoice_discount)
    if inv_disc < Decimal("0.000") or inv_disc > total_net_after_line_disc:
        raise ValidationError("Invalid invoice-level discount.")

    remaining_inv_disc = inv_disc
    grand_total = Decimal("0.000")

    for idx, line in enumerate(prepared_lines):
        if inv_disc > Decimal("0.000") and total_net_after_line_disc > Decimal("0.000"):
            if idx == len(prepared_lines) - 1:
                alloc_disc = remaining_inv_disc
            else:
                alloc_disc = money_round(inv_disc * line["net_after_disc"] / total_net_after_line_disc)
                alloc_disc = min(alloc_disc, remaining_inv_disc, line["net_after_disc"])
                remaining_inv_disc = money_round(remaining_inv_disc - alloc_disc)
        else:
            alloc_disc = Decimal("0.000")

        variant = line["variant"]
        effective_disc = money_round(line["line_discount"] + alloc_disc)
        line_total = money_round(line["net_after_disc"] - alloc_disc)
        # Sales unit is ALWAYS Dozen (1 Dozen = 12 pairs), independent of purchase carton size.
        pair_qty = line["qty"] * PAIRS_PER_DOZEN
        model_no = variant.product.style_code or variant.sku

        InvoiceItem.objects.create(
            invoice=invoice,
            variant=variant,
            description=variant.product.description,
            model_no=model_no,
            units_per_degen=PAIRS_PER_DOZEN,
            quantity=line["qty"],
            pair_quantity=pair_qty,
            unit_price=line["unit_price"],
            discount_percent=line["disc_pct"],
            item_discount_amount=line["line_discount"],
            discount_amount=effective_disc,
            line_total=line_total,
        )
        grand_total += line_total

    return money_round(subtotal), money_round(line_discount_total + inv_disc), money_round(grand_total)


@transaction.atomic
def create_invoice(
    *,
    customer: Customer,
    items_data: list[dict],
    user,
    location: StoreLocation | None = None,
    invoice_type: str = Invoice.InvoiceType.CREDIT,
    invoice_discount: Decimal = Decimal("0.000"),
    invoice_date=None,
    due_date=None,
    place_of_supply_state: str | None = None,
    billing_address: str | None = None,
    shipping_address: str | None = None,
    sales_order: SalesOrder | None = None,
    received_by: str = "",
    salesman_name: str = "",
    payment_terms: str = "",
    lpo_number: str = "",
    customer_signature: str = "",
    amount_paid: Decimal | None = None,
    payment_mode: str = "CASH",
    payment_reference: str = "",
    notes: str = "",
    issue_now: bool = True,
    override_credit_limit: bool = False,
    enforce_price_permission: bool = False,
    request=None,
) -> Invoice:
    if not items_data:
        raise ValidationError("Invoice must contain at least one item.")
    if not customer.is_active or customer.is_deleted:
        raise ValidationError("Cannot issue an invoice for an inactive or archived customer.")
    if invoice_type not in (Invoice.InvoiceType.CASH, Invoice.InvoiceType.CREDIT):
        raise ValidationError("Invoice type must be CASH or CREDIT.")

    store_settings = StoreSettings.get_settings()
    resolved_loc = location or StoreLocation.get_default()
    inv_date = invoice_date or timezone.localdate()
    resolved_due_date = due_date or (
        inv_date if invoice_type == Invoice.InvoiceType.CASH else inv_date + timedelta(days=customer.payment_terms_days)
    )
    pos_state = (place_of_supply_state or customer.state_code or resolved_loc.state_code or store_settings.state_code).strip().upper()

    invoice = Invoice.objects.create(
        customer=customer,
        location=resolved_loc,
        sales_order=sales_order,
        invoice_type=invoice_type,
        invoice_date=inv_date,
        due_date=resolved_due_date,
        place_of_supply_state=pos_state,
        billing_address=billing_address if billing_address is not None else customer.address,
        shipping_address=shipping_address if shipping_address is not None else (customer.shipping_address or customer.address),
        status=Invoice.Status.DRAFT,
        received_by=received_by,
        salesman_name=salesman_name or user.get_full_name() or user.username,
        payment_terms=payment_terms,
        lpo_number=lpo_number,
        customer_signature=customer_signature,
        notes=notes,
        terms_and_conditions=store_settings.invoice_terms,
        created_by=user,
    )

    inv_disc = money_round(invoice_discount)
    subtotal, discount_total, grand_total = _build_invoice_lines(
        invoice=invoice,
        items_data=items_data,
        invoice_discount=inv_disc,
        user=user,
        enforce_price_permission=enforce_price_permission,
    )
    invoice.subtotal = subtotal
    invoice.discount_total = discount_total
    invoice.invoice_discount = inv_disc
    invoice.grand_total = grand_total
    invoice.save()

    if issue_now:
        return issue_invoice(
            invoice=invoice,
            user=user,
            override_credit_limit=override_credit_limit,
            amount_paid=amount_paid,
            payment_mode=payment_mode,
            payment_reference=payment_reference,
            request=request,
        )

    return invoice


@transaction.atomic
def update_draft_invoice(
    *,
    invoice: Invoice,
    items_data: list[dict],
    user,
    customer: Customer | None = None,
    location: StoreLocation | None = None,
    invoice_date=None,
    invoice_discount: Decimal | None = None,
    invoice_type: str | None = None,
    due_date=None,
    received_by: str | None = None,
    salesman_name: str | None = None,
    payment_terms: str | None = None,
    lpo_number: str | None = None,
    notes: str | None = None,
    enforce_price_permission: bool = False,
) -> Invoice:
    """Edit and recalculate a DRAFT invoice safely before it is issued."""
    locked = Invoice.objects.select_for_update().get(pk=invoice.pk)
    if locked.status != Invoice.Status.DRAFT:
        raise ValidationError("Only draft invoices can be edited directly.")
    if not items_data:
        raise ValidationError("Invoice must contain at least one item.")

    if customer is not None:
        if not customer.is_active or customer.is_deleted:
            raise ValidationError("Cannot assign an inactive or archived customer.")
        locked.customer = customer
        locked.billing_address = customer.address
        locked.shipping_address = customer.shipping_address or customer.address
    if location is not None:
        locked.location = location
    if invoice_date is not None:
        locked.invoice_date = invoice_date
    if invoice_type in (Invoice.InvoiceType.CASH, Invoice.InvoiceType.CREDIT):
        locked.invoice_type = invoice_type
    if due_date is not None:
        locked.due_date = due_date
    if received_by is not None:
        locked.received_by = received_by
    if salesman_name is not None:
        locked.salesman_name = salesman_name
    if payment_terms is not None:
        locked.payment_terms = payment_terms
    if lpo_number is not None:
        locked.lpo_number = lpo_number
    if notes is not None:
        locked.notes = notes

    inv_disc = money_round(invoice_discount if invoice_discount is not None else locked.invoice_discount)
    locked.items.all().delete()
    subtotal, discount_total, grand_total = _build_invoice_lines(
        invoice=locked,
        items_data=items_data,
        invoice_discount=inv_disc,
        user=user,
        enforce_price_permission=enforce_price_permission,
    )
    locked.subtotal = subtotal
    locked.discount_total = discount_total
    locked.invoice_discount = inv_disc
    locked.grand_total = grand_total
    locked.save()
    return locked


@transaction.atomic
def issue_invoice(
    *,
    invoice: Invoice,
    user,
    override_credit_limit: bool = False,
    amount_paid: Decimal | None = None,
    payment_mode: str = "CASH",
    payment_reference: str = "",
    request=None,
) -> Invoice:
    from apps.payments.services import record_customer_payment

    # Lock Invoice row directly without nullable outer joins so PostgreSQL FOR UPDATE never raises NotSupportedError
    locked = Invoice.objects.select_for_update().get(pk=invoice.pk)
    if locked.status != Invoice.Status.DRAFT:
        raise ValidationError("Only draft invoices can be issued.")

    store_settings = StoreSettings.get_settings()
    customer = locked.customer
    resolved_loc = locked.location or StoreLocation.get_default()

    if locked.invoice_type == Invoice.InvoiceType.CASH and amount_paid is None:
        paid_now = locked.grand_total
    elif amount_paid is not None:
        paid_now = money_round(amount_paid)
    else:
        paid_now = Decimal("0.000")

    if paid_now < Decimal("0.000") or paid_now > locked.grand_total:
        raise ValidationError("Amount paid cannot be negative or exceed invoice grand total.")

    unpaid_portion = max(money_round(locked.grand_total - paid_now), Decimal("0.000"))
    if (
        customer.credit_limit > Decimal("0.000")
        and unpaid_portion > Decimal("0.000")
        and not override_credit_limit
    ):
        projected = customer.outstanding_balance + unpaid_portion
        if projected > customer.credit_limit:
            raise CreditLimitExceededError(
                f"Credit limit exceeded for {customer.name}: limit {customer.credit_limit}, projected balance {projected}."
            )

    inv_number, fy = generate_next_invoice_number(locked.invoice_date, store_settings)
    locked.invoice_number = inv_number
    locked.financial_year = fy
    locked.status = Invoice.Status.ISSUED
    locked.issued_at = timezone.now()
    locked.save(update_fields=["invoice_number", "financial_year", "status", "issued_at", "updated_at"])

    for item in locked.items.select_related("variant").all():
        record_stock_movement(
            variant=item.variant,
            location=resolved_loc,
            movement_type=StockMovement.MovementType.SALE,
            quantity=0,
            pair_quantity=item.pair_quantity,
            reference=f"INV:{locked.invoice_number}",
            reason="Wholesale Sale (Dozen)",
            notes=f"Invoiced {item.quantity} Dozen ({item.pair_quantity} Pairs) to {customer.name}",
            user=user,
            request=request,
        )

    if paid_now > Decimal("0.000"):
        record_customer_payment(
            customer=customer,
            invoice=locked,
            amount=paid_now,
            payment_mode=payment_mode,
            payment_date=locked.invoice_date,
            reference_no=payment_reference,
            user=user,
            request=request,
        )
        locked.refresh_from_db()

    if locked.sales_order and locked.sales_order.status != SalesOrder.Status.INVOICED:
        locked.sales_order.status = SalesOrder.Status.INVOICED
        locked.sales_order.save(update_fields=["status", "updated_at"])

    log_audit(
        user=user,
        action=AuditLog.Action.ISSUE,
        instance=locked,
        changes={
            "invoice_number": locked.invoice_number,
            "invoice_type": locked.invoice_type,
            "grand_total": locked.grand_total,
            "customer": customer.name,
        },
        request=request,
        notes="Issued wholesale invoice",
    )
    return locked


@transaction.atomic
def cancel_invoice(*, invoice: Invoice, user, reason: str = "", request=None) -> Invoice:
    locked = Invoice.objects.select_for_update().get(pk=invoice.pk)
    if locked.status == Invoice.Status.CANCELLED:
        raise ValidationError("Invoice is already cancelled.")
    if locked.amount_paid > Decimal("0.00"):
        raise ValidationError("Cannot cancel an invoice with recorded payments. Issue a credit note instead.")
    if locked.credit_notes.exists():
        raise ValidationError("Cannot cancel an invoice that already has credit notes.")

    was_issued = locked.status != Invoice.Status.DRAFT
    locked.status = Invoice.Status.CANCELLED
    locked.cancelled_by = user
    locked.cancelled_at = timezone.now()
    locked.cancel_reason = reason
    locked.save(update_fields=["status", "cancelled_by", "cancelled_at", "cancel_reason", "updated_at"])

    if was_issued:
        loc = locked.location or StoreLocation.get_default()
        for item in locked.items.select_related("variant").all():
            record_stock_movement(
                variant=item.variant,
                location=loc,
                movement_type=StockMovement.MovementType.CANCELLED_INVOICE,
                quantity=0,
                pair_quantity=item.pair_quantity,
                reference=f"CANCEL:{locked.invoice_number}",
                reason=reason or "Cancelled Invoice Stock Restoration",
                notes=reason or f"Restored {item.quantity} Dozen ({item.pair_quantity} Pairs) from cancelled invoice",
                user=user,
                request=request,
            )

    log_audit(
        user=user,
        action=AuditLog.Action.CANCEL,
        instance=locked,
        changes={"reason": reason},
        request=request,
        notes=f"Cancelled invoice {locked.invoice_number or locked.pk}",
    )
    return locked


@transaction.atomic
def create_credit_note(
    *,
    invoice: Invoice,
    items_data: list[dict],
    user,
    reason: str = "",
    sales_return=None,
    issue_date=None,
    request=None,
) -> CreditNote:
    invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
    if invoice.status in (Invoice.Status.DRAFT, Invoice.Status.CANCELLED):
        raise ValidationError("Credit notes can only be created against issued invoices.")
    if not items_data:
        raise ValidationError("Credit note must contain at least one item.")

    cn_num = next_sequence_number("CN", CreditNote)

    cn = CreditNote.objects.create(
        credit_note_number=cn_num,
        invoice=invoice,
        customer=invoice.customer,
        sales_return=sales_return,
        issue_date=issue_date or timezone.localdate(),
        reason=reason,
        created_by=user,
    )

    grand_total = Decimal("0.000")

    for row in items_data:
        variant = row["variant"]
        qty = int(row["quantity"])
        if qty <= 0:
            raise ValidationError("Credit note item quantity must be positive.")
        if row.get("gross_amount") is not None:
            line_total = money_round(row["gross_amount"])
            unit_price = money_round(row.get("unit_price") or (line_total / Decimal(qty)))
        else:
            unit_price = money_round(row["unit_price"])
            line_total = money_round(Decimal(qty) * unit_price)

        CreditNoteItem.objects.create(
            credit_note=cn,
            variant=variant,
            quantity=qty,
            unit_price=unit_price,
            line_total=line_total,
        )
        grand_total += line_total

    cn.total_amount = money_round(grand_total)
    prior_credited = invoice.credit_notes.exclude(pk=cn.pk).values_list("total_amount", flat=True)
    if money_round(sum(prior_credited, Decimal("0.00")) + cn.total_amount) > invoice.grand_total:
        raise ValidationError("Total credit notes cannot exceed the original invoice grand total.")
    cn.save()

    if invoice.balance_due <= Decimal("0.00") and invoice.status != Invoice.Status.PAID:
        invoice.status = Invoice.Status.PAID
        invoice.save(update_fields=["status", "updated_at"])

    log_audit(
        user=user,
        action=AuditLog.Action.CREATE,
        instance=cn,
        changes={"invoice_number": invoice.invoice_number, "total_amount": cn.total_amount},
        request=request,
        notes="Created credit note",
    )
    return cn


@transaction.atomic
def issue_refund(
    *,
    credit_note: CreditNote,
    amount: Decimal,
    payment_mode: str,
    user,
    refund_date=None,
    reference_no: str = "",
    notes: str = "",
    request=None,
) -> Refund:
    rounded = money_round(amount)
    already_refunded = money_round(sum(credit_note.refunds.values_list("amount", flat=True), Decimal("0.00")))
    if rounded <= Decimal("0.00") or (already_refunded + rounded) > credit_note.total_amount:
        raise ValidationError("Total refund amount cannot exceed the credit note total.")

    ref_num = next_sequence_number("REF", Refund)

    refund = Refund.objects.create(
        refund_number=ref_num,
        credit_note=credit_note,
        customer=credit_note.customer,
        refund_date=refund_date or timezone.localdate(),
        amount=rounded,
        payment_mode=payment_mode,
        reference_no=reference_no,
        notes=notes,
        created_by=user,
    )
    log_audit(
        user=user,
        action=AuditLog.Action.CREATE,
        instance=refund,
        changes={"credit_note": credit_note.credit_note_number, "amount": rounded, "mode": payment_mode},
        request=request,
        notes="Issued customer refund",
    )
    return refund


def render_invoice_pdf_bytes(invoice: Invoice) -> bytes:
    """Render an invoice PDF using WeasyPrint."""
    store = StoreSettings.get_settings()
    html_string = render_to_string(
        "invoicing/invoice_pdf.html",
        {"invoice": invoice, "store_settings": store},
    )
    try:
        import weasyprint

        return weasyprint.HTML(string=html_string).write_pdf()
    except (OSError, ImportError) as exc:
        raise RuntimeError(
            "WeasyPrint system libraries (GTK3/Pango) are not installed on this OS. "
            "See README.md for installation steps or use the Print View."
        ) from exc
