"""Complete ERP Audit automated verification suite covering Tests A–J, API dual-UOM, and reports."""

import threading
from decimal import Decimal
import pytest
from django.db import connections
from django.urls import reverse
from django.utils import timezone

from apps.core.models import StoreLocation, StoreSettings
from apps.customers.models import Customer
from apps.inventory.models import Category, Product, ProductVariant, StockBalance, StockMovement
from apps.inventory.services import InsufficientStockError, get_total_stock_value
from apps.invoicing.models import Invoice
from apps.invoicing.services import create_invoice
from apps.payments.models import CustomerPayment
from apps.payments.services import record_customer_payment
from apps.purchases.models import GoodsReceipt, PurchaseOrder, Supplier, SupplierPayment
from apps.purchases.services import receive_goods
from apps.reports.services import report_purchases, report_weekly_sales
from apps.sales.services import process_sales_return


def _make_variant(cat, desc, style, uom, ppc, cost_doz, sell_doz, sku=None):
    prod = Product.objects.create(
        description=desc,
        style_code=style,
        category=cat,
        purchase_uom=uom,
        sale_uom="DOZEN",
        units_per_degen=ppc,
    )
    return ProductVariant.objects.create(
        product=prod,
        sku=sku or f"{style}-SKU",
        cost_price=Decimal(cost_doz),
        wholesale_price=Decimal(sell_doz),
        reorder_level=5,
    )


@pytest.mark.django_db
def test_a_b_c_d_e_conversions_mixed_cartons_and_pricing(owner_user):
    cat = Category.objects.create(name="Audit Footwear")
    sup = Supplier.objects.create(name="Audit Supplier", phone="+96550000101")
    cust = Customer.objects.create(name="Audit Retail Shop", phone="+96550000102")

    # Test A: Purchase 10 cartons of CTN-2 -> 10 cartons, 20 dozens, 240 pairs
    v2 = _make_variant(cat, "Men's Casual Shoes", "AUD-C2", "CTN-2 Dozen", 24, "800.000", "1200.000")
    grn_a = receive_goods(
        supplier=sup,
        items_data=[{"variant": v2, "quantity_received": 10, "unit_cost": Decimal("800.000")}],
        user=owner_user,
    )
    assert grn_a.total_amount == Decimal("16000.000")  # 20 doz * 800
    assert v2.stock_totals()["total_cartons_purchased"] == 10
    assert v2.stock_totals()["total_dozens_purchased"] == 20
    assert v2.current_pairs == 240

    # Test B & E: Sell 3 dozens @ 1,200.000 per dozen -> total 3,600.000, -36 pairs, 17 dozens / 204 pairs left
    inv = create_invoice(
        customer=cust,
        invoice_type=Invoice.InvoiceType.CREDIT,
        items_data=[{"variant": v2, "quantity": 3}],
        user=owner_user,
        issue_now=True,
    )
    assert inv.grand_total == Decimal("3600.000")
    assert inv.items.first().pair_quantity == 36
    assert v2.current_pairs == 204
    assert v2.available_dozens == 17

    # Test C: Purchase 5 cartons of CTN-3 -> 5 cartons, 15 dozens, 180 pairs
    v3 = _make_variant(cat, "Men's Sports", "AUD-C3", "CTN-3 Dozen", 36, "500.000", "900.000")
    receive_goods(
        supplier=sup,
        items_data=[{"variant": v3, "quantity_received": 5, "unit_cost": Decimal("500.000")}],
        user=owner_user,
    )
    assert v3.stock_totals()["total_cartons_purchased"] == 5
    assert v3.stock_totals()["total_dozens_purchased"] == 15
    assert v3.current_pairs == 180

    # Test D: Mixed carton purchase (2 CTN-1 + 3 CTN-2 + 1 CTN-3 + 2 CTN-4) -> 19 dozens, 228 pairs
    m1 = _make_variant(cat, "Mix 1", "MIX-1", "CTN-1 Dozen", 12, "10.000", "20.000")
    m2 = _make_variant(cat, "Mix 2", "MIX-2", "CTN-2 Dozen", 24, "10.000", "20.000")
    m3 = _make_variant(cat, "Mix 3", "MIX-3", "CTN-3 Dozen", 36, "10.000", "20.000")
    m4 = _make_variant(cat, "Mix 4", "MIX-4", "CTN-4 Dozen", 48, "10.000", "20.000")
    grn_mix = receive_goods(
        supplier=sup,
        items_data=[
            {"variant": m1, "quantity_received": 2, "unit_cost": Decimal("10.000")},
            {"variant": m2, "quantity_received": 3, "unit_cost": Decimal("10.000")},
            {"variant": m3, "quantity_received": 1, "unit_cost": Decimal("10.000")},
            {"variant": m4, "quantity_received": 2, "unit_cost": Decimal("10.000")},
        ],
        user=owner_user,
    )
    total_mix_doz = sum(v.available_dozens for v in (m1, m2, m3, m4))
    total_mix_pairs = sum(v.current_pairs for v in (m1, m2, m3, m4))
    assert total_mix_doz == 19     # 2 + 6 + 3 + 8
    assert total_mix_pairs == 228  # 19 * 12
    assert grn_mix.total_amount == Decimal("190.000")  # 19 doz * 10.000


@pytest.mark.django_db
def test_f_g_h_insufficient_stock_payment_and_sales_return(owner_user):
    cat = Category.objects.create(name="Recon Cat")
    sup = Supplier.objects.create(name="Recon Sup", phone="+96550000201")
    cust = Customer.objects.create(name="Recon Cust", phone="+96550000202")
    var = _make_variant(cat, "Recon Shoe", "REC-1", "CTN-2 Dozen", 24, "600.000", "1000.000")

    receive_goods(
        supplier=sup,
        items_data=[{"variant": var, "quantity_received": 6, "unit_cost": Decimal("600.000")}],
        user=owner_user,
    )
    assert var.available_dozens == 12  # 144 pairs

    # Test F: Insufficient stock rejected, stock unchanged
    with pytest.raises(InsufficientStockError):
        create_invoice(
            customer=cust,
            items_data=[{"variant": var, "quantity": 13}],
            user=owner_user,
            issue_now=True,
        )
    assert var.current_pairs == 144

    # Test G: Sale of 10,000 + payment of 6,000 -> paid 6,000, balance 4,000
    inv = create_invoice(
        customer=cust,
        invoice_type=Invoice.InvoiceType.CREDIT,
        items_data=[{"variant": var, "quantity": 10}],  # 10 * 1000 = 10,000.000
        user=owner_user,
        issue_now=True,
    )
    record_customer_payment(
        customer=cust,
        invoice=inv,
        amount=Decimal("6000.000"),
        payment_mode="CASH",
        user=owner_user,
    )
    inv.refresh_from_db()
    assert inv.grand_total == Decimal("10000.000")
    assert inv.amount_paid == Decimal("6000.000")
    assert inv.balance_due == Decimal("4000.000")
    assert inv.status == Invoice.Status.PARTIAL
    assert var.current_pairs == 24  # 2 dozen remaining

    # Test H: Sales return of 2 dozen restores +24 pairs, reduces balance to 2,000, preserves original invoice
    sr = process_sales_return(
        invoice=inv,
        items_data=[{"variant": var, "quantity": 2}],
        user=owner_user,
        reason="Size swap return",
    )
    inv.refresh_from_db()
    assert sr.total_amount == Decimal("2000.000")
    assert var.current_pairs == 48  # 4 dozen
    assert inv.balance_due == Decimal("2000.000")
    assert inv.grand_total == Decimal("10000.000")  # original invoice preserved!
    assert Invoice.objects.filter(pk=inv.pk).exists()
    assert get_total_stock_value() == Decimal("2400.000")  # 4 dozen * 600.000


@pytest.mark.django_db
def test_i_duplicate_submissions_blocked_for_po_grn_and_payments(client, owner_user):
    cat = Category.objects.create(name="Idem Cat")
    sup = Supplier.objects.create(name="Idem Sup", phone="+96550000301")
    cust = Customer.objects.create(name="Idem Cust", phone="+96550000302")
    var = _make_variant(cat, "Idem Shoe", "IDM-1", "CTN-2 Dozen", 24, "15.000", "25.000")
    loc = StoreLocation.get_default()
    today = timezone.localdate().isoformat()
    client.force_login(owner_user)

    # 1. Duplicate PO blocked
    po_token = client.get(reverse("purchases:po_create")).context["submission_token"]
    po_payload = {
        "submission_token": po_token,
        "supplier": sup.pk,
        "location": loc.pk,
        "order_date": today,
        "items-TOTAL_FORMS": "1",
        "items-INITIAL_FORMS": "0",
        "items-MIN_NUM_FORMS": "1",
        "items-MAX_NUM_FORMS": "1000",
        "items-0-variant": var.pk,
        "items-0-quantity": "4",
        "items-0-unit_cost": "15.000",
    }
    assert client.post(reverse("purchases:po_create"), po_payload).status_code == 302
    assert client.post(reverse("purchases:po_create"), po_payload).status_code == 302
    assert PurchaseOrder.objects.count() == 1

    # 2. Duplicate GRN blocked (stock NOT double-added!)
    grn_token = client.get(reverse("purchases:grn_create")).context["submission_token"]
    grn_payload = {
        "submission_token": grn_token,
        "supplier": sup.pk,
        "location": loc.pk,
        "received_date": today,
        "items-TOTAL_FORMS": "1",
        "items-INITIAL_FORMS": "0",
        "items-MIN_NUM_FORMS": "1",
        "items-MAX_NUM_FORMS": "1000",
        "items-0-variant": var.pk,
        "items-0-quantity": "4",
        "items-0-damaged_quantity": "0",
        "items-0-missing_quantity": "0",
        "items-0-unit_cost": "15.000",
    }
    assert client.post(reverse("purchases:grn_create"), grn_payload).status_code == 302
    assert client.post(reverse("purchases:grn_create"), grn_payload).status_code == 302
    assert GoodsReceipt.objects.count() == 1
    assert var.current_pairs == 96  # 4 * 24 ONLY once!

    # 3. Duplicate Customer Payment blocked
    inv = create_invoice(customer=cust, items_data=[{"variant": var, "quantity": 2}], user=owner_user, issue_now=True)
    cp_token = client.get(reverse("payments:payment_list")).context["submission_token"]
    cp_payload = {
        "submission_token": cp_token,
        "customer": cust.pk,
        "invoice": inv.pk,
        "payment_date": today,
        "amount": "20.000",
        "payment_mode": "CASH",
    }
    assert client.post(reverse("payments:payment_list"), cp_payload).status_code == 302
    assert client.post(reverse("payments:payment_list"), cp_payload).status_code == 302
    assert CustomerPayment.objects.count() == 1

    # 4. Duplicate Supplier Payment blocked
    sp_token = client.get(reverse("purchases:supplier_payments")).context["submission_token"]
    sp_payload = {
        "submission_token": sp_token,
        "supplier": sup.pk,
        "payment_date": today,
        "amount": "50.000",
        "payment_mode": "BANK",
    }
    assert client.post(reverse("purchases:supplier_payments"), sp_payload).status_code == 302
    assert client.post(reverse("purchases:supplier_payments"), sp_payload).status_code == 302
    assert SupplierPayment.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_j_concurrent_sales_never_oversell(owner_user):
    """Test J: Two simultaneous sales against 2 dozen (24 pairs) allow at most 1 sale to succeed."""
    StoreSettings.get_settings().allow_negative_stock = False
    settings = StoreSettings.get_settings()
    settings.allow_negative_stock = False
    settings.save()
    loc = StoreLocation.get_default()
    cat = Category.objects.create(name="Race Cat")
    sup = Supplier.objects.create(name="Race Sup", phone="+96550000401")
    cust = Customer.objects.create(name="Race Cust", phone="+96550000402")
    var = _make_variant(cat, "Race Shoe", "RAC-1", "CTN-2 Dozen", 24, "10.000", "20.000")

    receive_goods(
        supplier=sup,
        location=loc,
        items_data=[{"variant": var, "quantity_received": 1, "unit_cost": Decimal("10.000")}],
        user=owner_user,
    )
    assert var.current_pairs == 24  # exactly 2 dozen

    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    lock = threading.Lock()

    def _sell_worker():
        try:
            barrier.wait()
            create_invoice(
                customer=cust,
                location=loc,
                items_data=[{"variant": var, "quantity": 2}],
                user=owner_user,
                issue_now=True,
            )
            with lock:
                outcomes.append("OK")
        except Exception as exc:
            with lock:
                outcomes.append(type(exc).__name__)
        finally:
            connections.close_all()

    t1 = threading.Thread(target=_sell_worker)
    t2 = threading.Thread(target=_sell_worker)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert outcomes.count("OK") == 1
    assert len(outcomes) == 2
    assert StockBalance.objects.get(variant=var, location=loc).pair_quantity == 0
    assert var.current_pairs == 0
    assert StockMovement.objects.filter(variant=var, movement_type=StockMovement.MovementType.SALE).count() == 1


@pytest.mark.django_db
def test_api_dual_uom_rbac_and_new_reports(client, api_client, owner_user, billing_user):
    cat = Category.objects.create(name="API Cat")
    sup = Supplier.objects.create(name="API Sup", phone="+96550000501")
    cust = Customer.objects.create(name="API Cust", phone="+96550000502")
    var = _make_variant(cat, "API Shoe", "API-1", "CTN-2 Dozen", 24, "12.000", "25.000")

    receive_goods(
        supplier=sup,
        items_data=[{"variant": var, "quantity_received": 3, "unit_cost": Decimal("12.000")}],
        user=owner_user,
    )
    create_invoice(
        customer=cust,
        items_data=[{"variant": var, "quantity": 1}],
        user=owner_user,
        issue_now=True,
    )

    # Owner API sees full dual-UOM + cost fields
    api_client.force_authenticate(user=owner_user)
    resp_owner = api_client.get(f"/api/v1/inventory/variants/{var.pk}/")
    assert resp_owner.status_code == 200
    data_owner = resp_owner.json()
    assert data_owner["available_dozens"] == 5
    assert data_owner["current_pairs"] == 60
    assert data_owner["cost_per_dozen"] == "12.000"
    assert data_owner["cost_per_carton"] == "24.000"
    assert data_owner["purchase_uom_display"] == "CTN-2 Dozen"

    # Billing API MUST hide cost_price, cost_per_dozen, and cost_per_carton
    api_client.force_authenticate(user=billing_user)
    resp_bill = api_client.get(f"/api/v1/inventory/variants/{var.pk}/")
    assert resp_bill.status_code == 200
    data_bill = resp_bill.json()
    for secret in ("cost_price", "cost_per_dozen", "cost_per_carton"):
        assert secret not in data_bill

    # Weekly Sales & Purchase Reports return accurate rows and render via web view
    _, w_headers, w_rows = report_weekly_sales()
    assert w_headers[0] == "Week Starting"
    assert len(w_rows) == 1 and w_rows[0][4] == Decimal("25.000")

    _, p_headers, p_rows = report_purchases()
    assert "Dozens Received" in p_headers
    assert len(p_rows) == 1 and p_rows[0][5] == 6 and p_rows[0][6] == 72

    client.force_login(owner_user)
    assert client.get(reverse("reports:detail", args=["weekly_sales"])).status_code == 200
    assert client.get(reverse("reports:detail", args=["purchase_report"])).status_code == 200
