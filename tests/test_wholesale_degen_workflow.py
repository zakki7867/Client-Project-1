"""End-to-end verification tests for Kuwait Wholesale Footwear & Degen ERP workflow."""

from decimal import Decimal
import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from apps.audit.models import AuditLog
from apps.core.utils import amount_in_words_kwd, kd_fils_parts
from apps.customers.models import Customer
from apps.inventory.models import Category, Product, ProductVariant, StockMovement
from apps.inventory.services import InsufficientStockError, record_stock_movement
from apps.invoicing.models import Invoice
from apps.invoicing.services import cancel_invoice, create_invoice, render_invoice_pdf_bytes
from apps.payments.services import record_customer_payment
from apps.purchases.models import Supplier
from apps.purchases.services import receive_goods
from apps.reports.views import REPORT_CARDS


@pytest.mark.django_db
def test_one_step_product_create_degen_math_and_stock_movements(client, owner_user):
    cat = Category.objects.create(name="Men's Footwear")
    client.force_login(owner_user)

    # Create HA-11 with 24 pairs/degen and 50 Degen opening stock in one step
    resp = client.post(
        reverse("inventory:product_create"),
        {
            "description": "Men's Formal Shoes",
            "style_code": "HA-11",
            "category": cat.pk,
            "gender": Product.Gender.MEN,
            "units_per_degen": "24",
            "status": Product.Status.ACTIVE,
            "initial_sku": "HA-11-BLK",
            "cost_price": "20.000",
            "wholesale_price": "26.000",
            "reorder_level": "10",
            "opening_stock": "50",
        },
    )
    assert resp.status_code == 302
    prod = Product.objects.get(style_code="HA-11")
    var = prod.variants.get(sku="HA-11-BLK")
    assert var.units_per_degen == 24
    assert var.current_stock == 50
    assert var.current_pairs == 1200  # 50 Degen * 24 pairs/degen

    # Configurable pairs/degen (12 pairs/degen)
    prod12 = Product.objects.create(
        description="Boys Loafers",
        style_code="HA-12",
        category=cat,
        units_per_degen=12,
    )
    var12 = ProductVariant.objects.create(
        product=prod12,
        sku="HA-12-BRN",
        cost_price=Decimal("12.000"),
        wholesale_price=Decimal("18.000"),
        reorder_level=10,
    )
    record_stock_movement(variant=var12, movement_type=StockMovement.MovementType.OPENING_STOCK, quantity=5, user=owner_user)
    assert var12.current_pairs == 60  # 5 * 12

    # Receive 10 Degen via GRN (+10 -> 60), sell 2 Degen (-2 -> 58)
    sup = Supplier.objects.create(name="Gulf Shoemakers", phone="+96522223333")
    receive_goods(
        supplier=sup,
        items_data=[{"variant": var, "quantity_received": 10, "unit_cost": Decimal("20.000")}],
        user=owner_user,
    )
    assert var.current_stock == 60

    cust = Customer.objects.create(name="Al-Rai Footwear Co.", phone="+96599887766")
    create_invoice(customer=cust, items_data=[{"variant": var, "quantity": 2}], user=owner_user, issue_now=True)
    # 60 cartons * 24 pairs = 1440 pairs; sold 2 dozen = 24 pairs -> 1416 pairs (118 dozen)
    assert var.current_pairs == 1416
    assert var.available_dozens == 118

    # Adjustment logs previous_stock and new_stock accurately
    mv_adj = record_stock_movement(
        variant=var,
        movement_type=StockMovement.MovementType.ADJUSTMENT,
        quantity=3,
        direction="OUT",
        reason="Box damage write-off",
        user=owner_user,
    )
    assert mv_adj.previous_stock == 60
    assert mv_adj.new_stock == 57
    assert mv_adj.new_pairs == 1344
    assert var.current_stock == 57
    assert var.current_pairs == 1344

    # Low-stock vs Out-of-stock filters (var12 has 5 <= reorder_level 10 -> low; var_zero has 0 -> out)
    var_zero = ProductVariant.objects.create(
        product=prod, size="46", color="Tan", sku="HA-11-TAN",
        cost_price=Decimal("20.000"), wholesale_price=Decimal("26.000"), reorder_level=10,
    )
    assert var12 in ProductVariant.objects.low_stock()
    assert var_zero in ProductVariant.objects.out_of_stock()

    resp_low = client.get(reverse("inventory:low_stock"))
    resp_out = client.get(reverse("inventory:low_stock"), {"filter": "out"})
    assert resp_low.status_code == 200 and "HA-12-BRN" in resp_low.content.decode()
    assert resp_out.status_code == 200 and "HA-11-TAN" in resp_out.content.decode()
    assert "HA-12-BRN" not in resp_out.content.decode()

    # Negative stock prevention
    with pytest.raises(InsufficientStockError):
        record_stock_movement(variant=var_zero, movement_type=StockMovement.MovementType.SALE, quantity=1, user=owner_user)


@pytest.mark.django_db
def test_exact_268_kwd_wholesale_billing_words_print_pdf_and_signature(client, owner_user):
    cat = Category.objects.create(name="Wholesale Sandals")
    models_spec = [
        ("HA-11", Decimal("26.000"), 2),  # 52.000
        ("HA-02", Decimal("27.000"), 2),  # 54.000
        ("HA-04", Decimal("27.000"), 2),  # 54.000
        ("HA-05", Decimal("27.000"), 2),  # 54.000
        ("HA-21", Decimal("27.000"), 2),  # 54.000
    ]
    variants = []
    for code, price, qty in models_spec:
        prod = Product.objects.create(description=f"Model {code}", style_code=code, category=cat, units_per_degen=24)
        var = ProductVariant.objects.create(
            product=prod, sku=f"{code}-BLK",
            cost_price=Decimal("20.000"), wholesale_price=price, reorder_level=5,
        )
        record_stock_movement(variant=var, movement_type=StockMovement.MovementType.OPENING_STOCK, quantity=20, user=owner_user)
        variants.append((var, qty, price))

    cust = Customer.objects.create(customer_code="C-101", name="Mubarakiya Shoes", phone="+96550001111")
    inv = create_invoice(
        customer=cust,
        invoice_type=Invoice.InvoiceType.CREDIT,
        items_data=[{"variant": v, "quantity": q, "unit_price": p} for v, q, p in variants],
        received_by="Ahmed Ali",
        salesman_name="Tariq",
        payment_terms="Net 30 Days",
        lpo_number="LPO-268",
        user=owner_user,
        issue_now=True,
    )

    # 2*26 + 4*(2*27) = 52 + 216 = 268.000 KD (no double multiplication by 24 pairs!)
    assert inv.subtotal == Decimal("268.000")
    assert inv.grand_total == Decimal("268.000")
    assert kd_fils_parts(inv.grand_total) == ("268", "000")
    assert amount_in_words_kwd(Decimal("268.000")) == "Two Hundred and Sixty-Eight Kuwaiti Dinars Only"
    assert amount_in_words_kwd(Decimal("125.500")) == "One Hundred and Twenty-Five Kuwaiti Dinars and Five Hundred Fils Only"

    first_item = inv.items.get(model_no="HA-11")
    assert first_item.units_per_degen == 12
    assert first_item.pair_quantity == 24  # 2 Dozen * 12 pairs/dozen
    assert first_item.line_total == Decimal("52.000")

    # Print HTML verification
    client.force_login(owner_user)
    resp_print = client.get(reverse("invoicing:invoice_print", args=[inv.pk]))
    assert resp_print.status_code == 200
    html = resp_print.content.decode()
    for expected in (
        "MARINA SHOES",
        "مارينا شوز",
        "CREDIT INVOICE",
        "HA-11",
        "C-101",
        "Net 30 Days",
        "LPO-268",
        "K.D.",
        "Fils",
        "Total Amount",
        "Total Item Disc.",
        "Invoice Disc.",
        "Net.",
        "Two Hundred and Sixty-Eight Kuwaiti Dinars Only",
        "GOODS ONCE SOLD WILL NOT BE TAKEN BACK OR EXCHANGED.",
        "البضاعة المباعة لا ترد ولا تستبدل",
        "Signature",
        "Receiver Name",
    ):
        assert expected in html

    # Digital signature save endpoint updates issued invoice safely
    sig_b64 = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    resp_sign = client.post(
        reverse("invoicing:invoice_sign", args=[inv.pk]),
        {"received_by": "Khalid", "salesman_name": "Tariq", "customer_signature": sig_b64},
    )
    assert resp_sign.status_code == 302
    inv.refresh_from_db()
    assert inv.received_by == "Khalid"
    assert inv.customer_signature == sig_b64

    # PDF render works (or raises clear WeasyPrint error if GTK missing)
    try:
        pdf_bytes = render_invoice_pdf_bytes(inv)
        assert pdf_bytes.startswith(b"%PDF")
    except RuntimeError as exc:
        assert "WeasyPrint" in str(exc)


@pytest.mark.django_db
def test_cash_vs_credit_invoice_quick_add_draft_edit_cancel_and_reports(client, owner_user, billing_user):
    cat = Category.objects.create(name="Wholesale Casual")
    prod = Product.objects.create(description="Casual Slip-On", style_code="HA-99", category=cat, units_per_degen=24)
    var = ProductVariant.objects.create(
        product=prod, sku="HA-99-NVY",
        cost_price=Decimal("15.000"), wholesale_price=Decimal("25.000"),
    )
    record_stock_movement(variant=var, movement_type=StockMovement.MovementType.OPENING_STOCK, quantity=30, user=owner_user)

    client.force_login(billing_user)

    # 1. Quick-add customer AJAX endpoint during billing
    resp_qcust = client.post(
        reverse("customers:customer_quick_create"),
        {"name": "Quick Buyer Co.", "phone": "+96591234567", "city": "Farwaniya"},
    )
    assert resp_qcust.status_code == 201
    qcust_data = resp_qcust.json()
    cust = Customer.objects.get(pk=qcust_data["id"])
    assert cust.name == "Quick Buyer Co."

    # 2. CASH invoice automatically pays in full -> PAID, balance 0.000
    inv_cash = create_invoice(
        customer=cust,
        invoice_type=Invoice.InvoiceType.CASH,
        items_data=[{"variant": var, "quantity": 2}],
        user=billing_user,
        issue_now=True,
    )
    assert inv_cash.grand_total == Decimal("50.000")
    assert inv_cash.amount_paid == Decimal("50.000")
    assert inv_cash.balance_due == Decimal("0.000")
    assert inv_cash.status == Invoice.Status.PAID
    assert cust.outstanding_balance == Decimal("0.000")

    # 3. CREDIT invoice leaves balance open until paid
    inv_credit = create_invoice(
        customer=cust,
        invoice_type=Invoice.InvoiceType.CREDIT,
        items_data=[{"variant": var, "quantity": 4}],
        user=billing_user,
        issue_now=True,
    )
    assert inv_credit.grand_total == Decimal("100.000")
    assert inv_credit.balance_due == Decimal("100.000")
    assert inv_credit.status == Invoice.Status.ISSUED
    assert cust.outstanding_balance == Decimal("100.000")

    record_customer_payment(customer=cust, invoice=inv_credit, amount=Decimal("40.000"), payment_mode="KNET", user=billing_user)
    inv_credit.refresh_from_db()
    assert inv_credit.status == Invoice.Status.PARTIAL
    assert inv_credit.balance_due == Decimal("60.000")
    assert cust.outstanding_balance == Decimal("60.000")

    # 4. Duplicate invoice submission token guard on invoicing:invoice_create
    form_get = client.get(reverse("invoicing:invoice_create"))
    sub_token = form_get.context["submission_token"]
    payload = {
        "submission_token": sub_token,
        "customer": cust.pk,
        "location": inv_credit.location_id,
        "invoice_type": "CREDIT",
        "invoice_date": timezone.localdate().isoformat(),
        "issue_now": "on",
        "items-TOTAL_FORMS": "1",
        "items-INITIAL_FORMS": "0",
        "items-MIN_NUM_FORMS": "1",
        "items-MAX_NUM_FORMS": "1000",
        "items-0-variant": var.pk,
        "items-0-quantity": "1",
        "items-0-unit_price": "",
        "items-0-discount_percent": "",
    }
    assert client.post(reverse("invoicing:invoice_create"), payload).status_code == 302
    count_after_first = Invoice.objects.count()
    assert client.post(reverse("invoicing:invoice_create"), payload).status_code == 302
    assert Invoice.objects.count() == count_after_first  # no duplicate created

    # 5. Draft invoice can be edited via invoicing:invoice_edit before issuing
    draft = create_invoice(customer=cust, items_data=[{"variant": var, "quantity": 1}], user=billing_user, issue_now=False)
    assert draft.status == Invoice.Status.DRAFT
    resp_edit = client.post(
        reverse("invoicing:invoice_edit", args=[draft.pk]),
        {
            "customer": cust.pk,
            "location": inv_credit.location_id,
            "invoice_type": "CREDIT",
            "invoice_date": timezone.localdate().isoformat(),
            "items-TOTAL_FORMS": "1",
            "items-INITIAL_FORMS": "0",
            "items-MIN_NUM_FORMS": "1",
            "items-MAX_NUM_FORMS": "1000",
            "items-0-variant": var.pk,
            "items-0-quantity": "3",
            "items-0-unit_price": "",
            "items-0-discount_percent": "",
        },
    )
    assert resp_edit.status_code == 302
    draft.refresh_from_db()
    assert draft.grand_total == Decimal("75.000")

    # 6. Cancelled invoice restores stock with CANCELLED_INVOICE movement
    pairs_before_cancel = var.current_pairs
    inv_to_cancel = create_invoice(customer=cust, items_data=[{"variant": var, "quantity": 2}], user=owner_user, issue_now=True)
    assert var.current_pairs == pairs_before_cancel - 24
    cancel_invoice(invoice=inv_to_cancel, user=owner_user, reason="Order cancelled by buyer")
    assert var.current_pairs == pairs_before_cancel
    assert StockMovement.objects.filter(
        variant=var,
        movement_type=StockMovement.MovementType.CANCELLED_INVOICE,
        reference=f"CANCEL:{inv_to_cancel.invoice_number}",
    ).exists()

    # 7. Ensure all Wholesale Report Cards render cleanly and exclude GST / Retail
    client.force_login(owner_user)
    keys = {c["key"] for c in REPORT_CARDS}
    assert "gst_summary" not in keys
    assert "wholesale_vs_retail" not in keys
    for key in ("cash_sales", "credit_sales", "daily_sales", "monthly_sales", "sales_by_customer", "pending_payments", "sales_by_product"):
        assert key in keys
        assert client.get(reverse("reports:detail", args=[key])).status_code == 200

    with pytest.raises(ValidationError):
        inv_credit.delete()
    draft_pk = draft.pk
    draft.delete()
    assert not Invoice.objects.filter(pk=draft_pk).exists()


@pytest.mark.django_db
def test_qa_privacy_audit_and_invoice_math_regressions(
    client, owner_user, billing_user, storekeeper_user
):
    """Regression coverage for dashboard context privacy, login/logout audits, and unknown report scoping."""
    cat = Category.objects.create(name="Regression Boots")
    prod = Product.objects.create(description="Reg Shoe", style_code="REG-01", category=cat, units_per_degen=24)
    var = ProductVariant.objects.create(
        product=prod, sku="REG-01-BLK",
        cost_price=Decimal("400.000"), wholesale_price=Decimal("600.000"),
    )
    record_stock_movement(variant=var, movement_type=StockMovement.MovementType.OPENING_STOCK, quantity=20, user=owner_user)
    cust = Customer.objects.create(name="Reg Customer", phone="+96591110000")
    create_invoice(customer=cust, items_data=[{"variant": var, "quantity": 2}], user=owner_user, issue_now=True)

    # 1. Billing Staff context must omit restricted financial metrics (None / empty)
    client.force_login(billing_user)
    resp_bill = client.get(reverse("dashboard:home"))
    assert resp_bill.status_code == 200
    for hidden_key in (
        "gross_profit_estimate",
        "todays_gross_profit",
        "todays_net_profit",
        "supplier_payables",
        "cash_balance",
        "bank_balance",
        "todays_expenses",
        "monthly_expenses",
        "stock_value",
    ):
        assert resp_bill.context[hidden_key] is None
    assert resp_bill.context["upcoming_suppliers"] == []

    # 2. Storekeeper context must omit both financial metrics AND customer sales/receivables metrics
    client.force_login(storekeeper_user)
    resp_sk = client.get(reverse("dashboard:home"))
    assert resp_sk.status_code == 200
    for hidden_sk in ("pending_receivables", "todays_sales", "todays_collections", "monthly_sales_total"):
        assert resp_sk.context[hidden_sk] is None
    assert resp_sk.context["overdue_count"] == 0
    assert resp_sk.context["pending_customer_invoices"] == []
    assert resp_sk.context["recent_invoices"] == []

    # 3. Unknown report key renders only role-authorized report groups
    resp_unk = client.get(reverse("reports:detail", args=["nonexistent_key"]))
    assert resp_unk.status_code == 200
    assert "Inventory Reports" in resp_unk.content.decode()
    assert "Financial Reports" not in resp_unk.content.decode()

    # 4. Login & Logout create immutable AuditLog events
    client.logout()
    resp_login = client.post(
        reverse("accounts:login"),
        {"email": owner_user.email, "password": "Password123!"},
    )
    assert resp_login.status_code == 302
    assert AuditLog.objects.filter(user=owner_user, model_name="User", notes="User signed in").exists()
    resp_logout = client.post(reverse("accounts:logout"))
    assert resp_logout.status_code == 302
    assert AuditLog.objects.filter(user=owner_user, model_name="User", notes="User signed out").exists()


@pytest.mark.django_db
def test_direct_bill_printing_a4_thermal_pos_and_invoice_create(client, owner_user, billing_user):
    cat = Category.objects.create(name="Wholesale Boots")
    prod = Product.objects.create(description="Desert Boot", style_code="DB-77", category=cat, units_per_degen=18)
    var = ProductVariant.objects.create(
        product=prod,
        sku="DB-77-SND",
        cost_price=Decimal("16.000"),
        wholesale_price=Decimal("24.000"),
        reorder_level=3,
    )
    record_stock_movement(variant=var, movement_type=StockMovement.MovementType.OPENING_STOCK, quantity=20, user=owner_user)
    cust = Customer.objects.create(name="Salmiya Traders", phone="+96590001122")
    inv = create_invoice(
        customer=cust,
        invoice_type=Invoice.InvoiceType.CASH,
        items_data=[{"variant": var, "quantity": 3}],
        user=billing_user,
        issue_now=True,
    )

    client.force_login(billing_user)

    # 1. Invoice detail includes direct print controls, A4/80mm selector, and printable bill container
    detail_resp = client.get(reverse("invoicing:invoice_detail", args=[inv.pk]))
    assert detail_resp.status_code == 200
    detail_html = detail_resp.content.decode()
    assert "no-print" in detail_html
    assert "print-only" in detail_html
    assert "printBillDirect()" in detail_html
    assert "window.print()" in detail_html
    assert "A4 Standard" in detail_html
    assert "80mm Thermal" in detail_html

    for expected in (
        "MARINA SHOES",
        inv.invoice_number,
        cust.name,
        "Desert Boot",
        "DB-77",
        "Wholesale Boots",
        "36",  # 3 dozen * 12 pairs/dozen = 36 pairs
        "72.000",  # Grand Total
        "CASH INVOICE",
    ):
        assert expected in detail_html
    for forbidden in ("CGST", "SGST", "IGST", "GSTIN", "TAX INVOICE", "VAT"):
        assert forbidden not in detail_html

    # 2. Standalone print view supports A4 and 80mm thermal with optional autoprint=1
    a4_resp = client.get(reverse("invoicing:invoice_print", args=[inv.pk]) + "?format=a4")
    assert a4_resp.status_code == 200
    a4_html = a4_resp.content.decode()
    assert "paper-a4" in a4_html
    assert "@page { size: A4; margin: 10mm; }" in a4_html

    th_resp = client.get(reverse("invoicing:invoice_print", args=[inv.pk]) + "?format=80mm&autoprint=1")
    assert th_resp.status_code == 200
    th_html = th_resp.content.decode()
    assert "paper-80mm" in th_html
    assert "window.print()" in th_html

    # 3. Invoice Create "Save & Print Bill" redirects straight to print view with format & autoprint
    create_get = client.get(reverse("invoicing:invoice_create"))
    assert create_get.status_code == 200
    assert "Save & Print Bill" in create_get.content.decode()
    token = create_get.context["submission_token"]
    loc = inv.location_id
    post_create = client.post(
        reverse("invoicing:invoice_create"),
        {
            "submission_token": token,
            "customer": cust.pk,
            "location": loc,
            "invoice_type": "CASH",
            "invoice_date": timezone.localdate().isoformat(),
            "issue_now": "on",
            "print_after_save": "1",
            "print_format": "80mm",
            "items-TOTAL_FORMS": "1",
            "items-INITIAL_FORMS": "0",
            "items-MIN_NUM_FORMS": "1",
            "items-MAX_NUM_FORMS": "1000",
            "items-0-variant": var.pk,
            "items-0-quantity": "2",
            "items-0-unit_price": "",
            "items-0-discount_percent": "",
        },
    )
    assert post_create.status_code == 302
    assert "/print/" in post_create.url
    assert "format=80mm" in post_create.url
    assert "autoprint=1" in post_create.url

    # 4. POS Search matches Category and shows Carton/Pairs/Model/Category; POS "Issue & Print Bill" redirects to print
    search_resp = client.get(reverse("sales:pos_search") + "?q=Wholesale Boots")
    assert search_resp.status_code == 200
    search_html = search_resp.content.decode()
    assert "DB-77" in search_html
    assert "Wholesale Boots" in search_html
    assert "Dozen" in search_html
    assert "Pairs" in search_html

    pos_get = client.get(reverse("sales:pos"))
    pos_token = pos_get.context["pos_token"]
    pos_print = client.post(
        reverse("sales:pos"),
        {
            "pos_token": pos_token,
            "customer": cust.pk,
            "location": loc,
            "invoice_type": Invoice.InvoiceType.CASH,
            "invoice_discount": "0.000",
            "payment_mode": "CASH",
            "print_after_save": "1",
            "print_format": "a4",
            "variant_id": [str(var.pk)],
            "qty": ["1"],
            "unit_price": [""],
            "discount_percent": ["0"],
        },
    )
    assert pos_print.status_code == 302
    assert "/print/" in pos_print.url
    assert "format=a4" in pos_print.url
    assert "autoprint=1" in pos_print.url


@pytest.mark.django_db
def test_bilingual_invoice_discounts_rtl_and_multipage_print_rules(client, owner_user):
    from django.utils import translation

    cat = Category.objects.create(name="Formal")
    prod = Product.objects.create(description="حذاء جلدي كلاسيكي", style_code="AR-55", category=cat, units_per_degen=24)
    var = ProductVariant.objects.create(
        product=prod, sku="AR-55-01", cost_price=Decimal("15.000"), wholesale_price=Decimal("25.000"),
    )
    record_stock_movement(variant=var, movement_type=StockMovement.MovementType.OPENING_STOCK, quantity=50, user=owner_user)
    cust = Customer.objects.create(customer_code="CUST-88", name="شركة المارينا", phone="99768427", address="الكويت")

    inv = create_invoice(
        customer=cust,
        invoice_type=Invoice.InvoiceType.CREDIT,
        invoice_discount=Decimal("5.000"),
        payment_terms="Net 15 Days",
        lpo_number="PO-991",
        items_data=[{"variant": var, "quantity": 4, "discount_percent": Decimal("10.00")}],
        user=owner_user,
    )
    # 4 * 25.000 = 100.000 gross; item disc 10% = 10.000; invoice disc = 5.000 => net = 85.000
    assert inv.subtotal == Decimal("100.000")
    assert inv.total_item_discount == Decimal("10.000")
    assert inv.invoice_discount == Decimal("5.000")
    assert inv.grand_total == Decimal("85.000")

    client.force_login(owner_user)
    client.post(reverse("set_language"), {"language": "ar", "next": reverse("invoicing:invoice_print", args=[inv.pk])})
    try:
        resp = client.get(reverse("invoicing:invoice_print", args=[inv.pk]))
        assert resp.status_code == 200
        html = resp.content.decode()
        assert 'dir="rtl"' in html
        assert "table.items thead" in html
        assert "display: table-header-group" in html
        assert "CUST-88" in html
        assert "PO-991" in html
        assert "Net 15 Days" in html
        assert "حذاء جلدي كلاسيكي" in html
        assert "100" in html and "10" in html and "85" in html
    finally:
        client.post(reverse("set_language"), {"language": "en", "next": reverse("invoicing:invoice_print", args=[inv.pk])})
        translation.deactivate()


@pytest.mark.django_db
def test_long_invoice_pagination_long_description_and_draft_edit_metadata(client, owner_user):
    cat = Category.objects.create(name="Bulk Lot")
    long_desc = "Classic Wholesale Leather Shoe - " + ("X" * 210)
    prod = Product.objects.create(description=long_desc[:255], style_code="BLK-900", category=cat, units_per_degen=24)
    variants = []
    for idx in range(1, 36):
        v = ProductVariant.objects.create(
            product=prod,
            sku=f"BLK-900-{idx:02d}",
            cost_price=Decimal("10.000"),
            wholesale_price=Decimal("15.000"),
        )
        record_stock_movement(
            variant=v,
            movement_type=StockMovement.MovementType.OPENING_STOCK,
            quantity=10,
            user=owner_user,
        )
        variants.append(v)

    cust = Customer.objects.create(customer_code="C-LONG", name="Long Invoice Trader", phone="+96599881122")
    draft = create_invoice(
        customer=cust,
        invoice_type=Invoice.InvoiceType.CREDIT,
        payment_terms="Net 30 Days",
        lpo_number="LPO-INIT",
        received_by="Receiver One",
        salesman_name="Salesman One",
        items_data=[{"variant": v, "quantity": 1, "discount_percent": Decimal("5.00")} for v in variants],
        issue_now=False,
        user=owner_user,
    )
    assert len(draft.items.first().description) == 243

    client.force_login(owner_user)
    resp_edit = client.post(
        reverse("invoicing:invoice_edit", args=[draft.pk]),
        {
            "customer": cust.pk,
            "location": draft.location_id,
            "invoice_type": "CREDIT",
            "invoice_date": timezone.localdate().isoformat(),
            "payment_terms": "Net 45 Days",
            "lpo_number": "LPO-UPDATED",
            "received_by": "Receiver Two",
            "salesman_name": "Salesman Two",
            "issue_now": "on",
            "items-TOTAL_FORMS": str(len(variants)),
            "items-INITIAL_FORMS": "0",
            "items-MIN_NUM_FORMS": "1",
            "items-MAX_NUM_FORMS": "1000",
            **{f"items-{i}-variant": v.pk for i, v in enumerate(variants)},
            **{f"items-{i}-quantity": "1" for i in range(len(variants))},
            **{f"items-{i}-unit_price": "" for i in range(len(variants))},
            **{f"items-{i}-discount_percent": "5.00" for i in range(len(variants))},
        },
    )
    assert resp_edit.status_code == 302
    draft.refresh_from_db()
    assert draft.status == Invoice.Status.ISSUED
    assert draft.payment_terms == "Net 45 Days"
    assert draft.lpo_number == "LPO-UPDATED"
    assert draft.received_by == "Receiver Two"
    assert draft.salesman_name == "Salesman Two"

    print_resp = client.get(reverse("invoicing:invoice_print", args=[draft.pk]))
    assert print_resp.status_code == 200
    html = print_resp.content.decode()
    assert "35" in html
    assert "Net 45 Days" in html
    assert "LPO-UPDATED" in html
    assert "no-print" in html


@pytest.mark.django_db
def test_store_excel_stock_import_customer_statement_and_fresh_reset(client, owner_user):
    import io
    import openpyxl
    from datetime import date
    from django.core.files.uploadedfile import SimpleUploadedFile
    from django.core.management import call_command, CommandError
    from apps.core.models import StoreSettings
    from apps.inventory.models import StockMovement

    client.force_login(owner_user)

    # 1. Sample Excel template download matches client's 6-column format
    tpl_resp = client.get(reverse("inventory:import_export") + "?template=xlsx")
    assert tpl_resp.status_code == 200
    assert "spreadsheetml" in tpl_resp["Content-Type"]

    # 2. Upload client-style Excel file with blank rows, trailing spaces, duplicate Article no, blank prices
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Article no", "Carton / qty", "Carton Per Dozen", "Description", "Cost price", "selling price"])
    ws.append(["621-1 ", 20, 1, " Black-(w-Sports shoes)", None, None])
    ws.append(["621-1", 15, 1, "White(W-Sports Shoes)", None, None])
    ws.append([None, None, None, None, None, None])  # blank separator row
    ws.append(["621-11", 23, 2, "M-Sports Shoes", None, None])
    ws.append(["XF6-15", 32, 3, "Plastics Mens Cheppal", 15.0, 22.5])
    buf = io.BytesIO()
    wb.save(buf)
    upload = SimpleUploadedFile(
        "store_stock.xlsx",
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    resp_imp = client.post(reverse("inventory:import_export"), {"file": upload, "stock_mode": "add"})
    assert resp_imp.status_code == 200
    assert resp_imp.context["import_summary"]["created"] == 4
    assert resp_imp.context["import_summary"]["skipped_blank"] == 1
    assert resp_imp.context["import_summary"]["missing_price_count"] == 3
    assert resp_imp.context["import_summary"]["stock_cartons_added"] == 90  # 20+15+23+32

    black = ProductVariant.objects.get(product__style_code="621-1", color="Black")
    white = ProductVariant.objects.get(product__style_code="621-1", color="White")
    m_sport = ProductVariant.objects.get(product__style_code="621-11")
    cheppal = ProductVariant.objects.get(product__style_code="XF6-15")
    assert black.sku != white.sku
    assert black.units_per_degen == 12 and black.current_stock == 20 and black.current_pairs == 240
    assert white.units_per_degen == 12 and white.current_stock == 15 and white.current_pairs == 180
    assert black.product.gender == Product.Gender.WOMEN and black.product.category.name == "Sports Shoes"
    assert m_sport.units_per_degen == 24 and m_sport.current_stock == 23 and m_sport.current_pairs == 552
    assert cheppal.units_per_degen == 36 and cheppal.current_stock == 32 and cheppal.current_pairs == 1152
    assert cheppal.wholesale_price == Decimal("22.500")
    assert cheppal.product.category.name == "Chappal / Plastic"

    # Re-upload with skip_existing_stock does NOT double-count existing cartons
    buf.seek(0)
    upload2 = SimpleUploadedFile(
        "store_stock.xlsx",
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resp_reimp = client.post(
        reverse("inventory:import_export"),
        {"file": upload2, "stock_mode": "skip_existing_stock"},
    )
    assert resp_reimp.status_code == 200
    assert resp_reimp.context["import_summary"]["created"] == 0
    assert resp_reimp.context["import_summary"]["updated"] == 4
    assert black.current_stock == 20

    # 3. Customer Statement view, date filtering, print header, Excel & CSV export
    cust = Customer.objects.create(
        customer_code="CS-01",
        name="Gulf Statement Co.",
        phone="99112233",
        opening_balance=Decimal("10.000"),
    )
    inv_old = create_invoice(
        customer=cust,
        invoice_type=Invoice.InvoiceType.CREDIT,
        invoice_date=date(2026, 1, 10),
        items_data=[{"variant": cheppal, "quantity": 2}],  # 45.000
        user=owner_user,
        issue_now=True,
    )
    inv_new = create_invoice(
        customer=cust,
        invoice_type=Invoice.InvoiceType.CREDIT,
        invoice_date=date(2026, 2, 10),
        items_data=[{"variant": cheppal, "quantity": 4}],  # 90.000
        user=owner_user,
        issue_now=True,
    )
    record_customer_payment(
        customer=cust,
        invoice=inv_new,
        amount=Decimal("30.000"),
        payment_mode="CASH",
        payment_date=date(2026, 2, 15),
        user=owner_user,
    )
    stmt_resp = client.get(
        reverse("customers:customer_statement"),
        {"customer": cust.pk, "date_from": "2026-02-01", "date_to": "2026-02-28"},
    )
    assert stmt_resp.status_code == 200
    stmt_html = stmt_resp.content.decode()
    assert "STATEMENT OF ACCOUNT" in stmt_html
    assert "كشف حساب عميل" in stmt_html
    assert "Gulf Statement Co." in stmt_html
    assert inv_new.invoice_number in stmt_html
    assert inv_old.invoice_number not in stmt_html  # rolled into opening balance!
    assert stmt_resp.context["period_opening"] == Decimal("55.000")  # 10 + 45
    assert stmt_resp.context["total_debit"] == Decimal("90.000")
    assert stmt_resp.context["total_credit"] == Decimal("30.000")
    assert stmt_resp.context["closing_balance"] == Decimal("115.000")

    xlsx_resp = client.get(
        reverse("customers:customer_statement"),
        {"customer": cust.pk, "date_from": "2026-02-01", "date_to": "2026-02-28", "export": "xlsx"},
    )
    assert xlsx_resp.status_code == 200 and "spreadsheetml" in xlsx_resp["Content-Type"]
    csv_resp = client.get(
        reverse("customers:customer_statement"),
        {"customer": cust.pk, "export": "csv"},
    )
    assert csv_resp.status_code == 200 and "text/csv" in csv_resp["Content-Type"]

    # 4. Bill footer matches NEW uploaded image (no fax 22495391 when fax is blank)
    store = StoreSettings.get_settings()
    store.fax = ""
    store.save()
    print_resp = client.get(reverse("invoicing:invoice_print", args=[inv_new.pk]))
    assert print_resp.status_code == 200
    p_html = print_resp.content.decode()
    assert "Kuwait - Al-Jazaer Street - Al-Hamidi Bldg. - 99768427" in p_html
    assert "الكويت - شارع الجزائر - عمارة الحميدي" in p_html
    assert "22495391" not in p_html
    assert "تلفاكس" not in p_html

    # 5. reset_fresh_data refuses without --yes, then cleanly wipes all data while keeping users
    with pytest.raises(CommandError):
        call_command("reset_fresh_data")
    call_command("reset_fresh_data", "--yes")
    assert Product.all_objects.count() == 0
    assert ProductVariant.all_objects.count() == 0
    assert StockMovement.objects.count() == 0
    assert Customer.all_objects.count() == 0
    assert Invoice.objects.count() == 0
    assert StoreSettings.get_settings().fax == ""
    assert StoreSettings.get_settings().phone == "99768427"
    assert owner_user.__class__.objects.filter(pk=owner_user.pk).exists()


@pytest.mark.django_db
def test_customer_excel_import_balances_dedup_export_and_rbac(client, owner_user, storekeeper_user):
    import io
    import openpyxl
    from django.core.files.uploadedfile import SimpleUploadedFile

    # 1. Storekeeper cannot import customers
    client.force_login(storekeeper_user)
    assert client.get(reverse("customers:customer_import")).status_code == 403

    # 2. Owner downloads sample Excel template
    client.force_login(owner_user)
    tpl_resp = client.get(reverse("customers:customer_import") + "?template=xlsx")
    assert tpl_resp.status_code == 200
    assert "spreadsheetml" in tpl_resp["Content-Type"]

    # 3. Upload messy minimal Excel (title row, blank row, KD formatting, parentheses negative, Arabic, Total row)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Previous Customer Balances", ""])
    ws.append(["Customer Name", "Balance"])
    ws.append(["Al-Mubarakiya Shoes ", "1,250.500 KD"])
    ws.append([None, None])
    ws.append(["شركة المارينا", "320.250"])
    ws.append(["Advance Buyer Co.", "(50.000)"])
    ws.append(["Total", "1,520.750"])
    buf = io.BytesIO()
    wb.save(buf)
    upload = SimpleUploadedFile(
        "customers_old.xlsx",
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    resp = client.post(reverse("customers:customer_import"), {"file": upload, "duplicate_mode": "update"})
    assert resp.status_code == 200
    summary = resp.context["import_summary"]
    assert summary["created"] == 3
    assert summary["updated"] == 0
    assert summary["skipped_rows"] == 2  # blank row + Total row
    assert summary["total_balance"] == Decimal("1520.750")

    c1 = Customer.objects.get(name="Al-Mubarakiya Shoes")
    c2 = Customer.objects.get(name="شركة المارينا")
    c3 = Customer.objects.get(name="Advance Buyer Co.")
    assert c1.opening_balance == Decimal("1250.500")
    assert c1.outstanding_balance == Decimal("1250.500")
    assert c2.opening_balance == Decimal("320.250")
    assert c3.opening_balance == Decimal("-50.000")

    # 4. Imported balance shows immediately in Customer Statement & Customers list
    list_html = client.get(reverse("customers:customer_list")).content.decode()
    assert "Import Excel" in list_html and "1250.500" in list_html
    stmt_resp = client.get(reverse("customers:customer_statement"), {"customer": c1.pk})
    assert stmt_resp.status_code == 200
    assert stmt_resp.context["period_opening"] == Decimal("1250.500")
    assert stmt_resp.context["closing_balance"] == Decimal("1250.500")

    # 5. Re-upload with skip_existing creates 0 and skips all 3 without duplicating
    buf.seek(0)
    upload2 = SimpleUploadedFile(
        "customers_old.xlsx",
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resp2 = client.post(reverse("customers:customer_import"), {"file": upload2, "duplicate_mode": "skip_existing"})
    assert resp2.status_code == 200
    assert resp2.context["import_summary"]["created"] == 0
    assert resp2.context["import_summary"]["skipped_existing"] == 3
    assert Customer.objects.count() == 3

    # 6. Export Excel & CSV work
    assert client.get(reverse("customers:customer_import") + "?export=xlsx").status_code == 200
    assert client.get(reverse("customers:customer_import") + "?export=csv").status_code == 200
