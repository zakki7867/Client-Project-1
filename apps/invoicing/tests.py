from datetime import date
from decimal import Decimal
import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from apps.audit.models import AuditLog
from apps.core.models import StoreLocation
from apps.customers.models import Customer
from apps.inventory.models import Category, Product, ProductVariant, StockMovement
from apps.inventory.services import InsufficientStockError, record_stock_movement
from apps.invoicing.models import Invoice
from apps.invoicing.services import (
    CreditLimitExceededError,
    cancel_invoice,
    create_credit_note,
    create_invoice,
    update_draft_invoice,
)
from apps.sales.models import SalesReturn
from apps.sales.services import (
    convert_sales_order_to_invoice,
    create_sales_order,
    process_sales_exchange,
    process_sales_return,
)


@pytest.fixture
def billing_setup(db, store_settings, owner_user):
    cat = Category.objects.create(name="Men's Shoes")
    product = Product.objects.create(
        description="Oxford Brogue",
        style_code="HA-11",
        category=cat,
        units_per_degen=24,
    )
    variant = ProductVariant.objects.create(
        product=product,
        sku="HA-11-BLK",
        cost_price=Decimal("20.000"),
        wholesale_price=Decimal("26.000"),
        reorder_level=10,
    )
    record_stock_movement(
        variant=variant,
        movement_type=StockMovement.MovementType.PURCHASE,
        quantity=50,
        reference="OPENING",
        user=owner_user,
    )
    local_wholesale = Customer.objects.create(
        name="Salmiya Footwear Hub",
        phone="+96598200011",
        state_code="KW",
        address="Salem Al Mubarak St, Salmiya",
        credit_limit=Decimal("500.000"),
        payment_terms_days=30,
    )
    interstate_wholesale = Customer.objects.create(
        name="Hawalli Shoe Palace",
        phone="+96598110022",
        state_code="HAWALLI",
        credit_limit=Decimal("0.000"),
    )
    return variant, local_wholesale, interstate_wholesale


@pytest.mark.django_db
def test_wholesale_no_tax_degen_billing_and_fy_numbering(billing_setup, billing_user):
    variant, local_cust, inter_cust = billing_setup

    # 10 Dozen @ 26.000 KD = 260.000 KD (0 tax, 120 pairs deducted from 50 cartons = 1200 pairs)
    inv1 = create_invoice(
        customer=local_cust,
        invoice_type=Invoice.InvoiceType.CREDIT,
        items_data=[{"variant": variant, "quantity": 10}],
        invoice_date=date(2026, 11, 20),
        user=billing_user,
    )
    assert inv1.invoice_number == "MS/2026-27/0001"
    assert inv1.subtotal == Decimal("260.000")
    assert inv1.grand_total == Decimal("260.000")
    assert inv1.items.first().pair_quantity == 120
    assert inv1.items.first().model_no == "HA-11"
    assert variant.current_pairs == 1080  # 1200 - 120
    assert variant.available_dozens == 90

    # Cash invoice with 10% discount in next FY (May 2027 -> 2027-28):
    # 5 Dozen * 26.000 = 130.000, 10% disc = 13.000 => grand total 117.000, auto-paid
    inv2 = create_invoice(
        customer=inter_cust,
        invoice_type=Invoice.InvoiceType.CASH,
        items_data=[{"variant": variant, "quantity": 5, "discount_percent": Decimal("10.00")}],
        invoice_date=date(2027, 5, 10),
        user=billing_user,
    )
    assert inv2.invoice_number == "MS/2027-28/0001"
    assert inv2.grand_total == Decimal("117.000")
    assert inv2.amount_paid == Decimal("117.000")
    assert inv2.balance_due == Decimal("0.000")
    assert inv2.status == Invoice.Status.PAID
    assert variant.current_pairs == 1020  # 1080 - 60
    assert variant.available_dozens == 85


@pytest.mark.django_db
def test_credit_limit_enforcement_and_insufficient_stock(billing_setup, billing_user, manager_user):
    variant, local_cust, _ = billing_setup

    # 20 Degen * 26.000 = 520.000 > credit limit 500.000
    with pytest.raises(CreditLimitExceededError):
        create_invoice(
            customer=local_cust,
            invoice_type=Invoice.InvoiceType.CREDIT,
            items_data=[{"variant": variant, "quantity": 20}],
            user=billing_user,
        )
    # Manager override succeeds
    inv = create_invoice(
        customer=local_cust,
        invoice_type=Invoice.InvoiceType.CREDIT,
        items_data=[{"variant": variant, "quantity": 20}],
        user=manager_user,
        override_credit_limit=True,
    )
    assert inv.status == Invoice.Status.ISSUED
    assert variant.available_dozens == 80  # 100 doz - 20 doz
    assert variant.current_pairs == 960

    # Exceeds remaining stock (80 Dozen = 960 pairs)
    with pytest.raises(InsufficientStockError):
        create_invoice(
            customer=local_cust,
            items_data=[{"variant": variant, "quantity": 81}],
            user=manager_user,
            override_credit_limit=True,
        )


@pytest.mark.django_db
def test_issued_invoice_immutability_draft_edit_cancel_and_return_restore_stock(billing_setup, billing_user, manager_user):
    variant, local_cust, _ = billing_setup
    so = create_sales_order(
        customer=local_cust,
        items_data=[{"variant": variant, "quantity": 4}],
        user=billing_user,
    )
    inv = convert_sales_order_to_invoice(sales_order=so, user=billing_user)
    assert inv.grand_total == Decimal("104.000")  # 4 * 26.000
    assert variant.current_pairs == 1152  # 1200 - 48 (4 doz)

    with pytest.raises(ValidationError):
        inv.delete()

    # Sales return of 1 Dozen (12 pairs) restores stock & issues CreditNote
    sr = process_sales_return(
        invoice=inv,
        items_data=[{"variant": variant, "quantity": 1}],
        user=billing_user,
        reason="Carton mismatch",
    )
    assert sr.total_amount == Decimal("26.000")
    assert variant.current_pairs == 1164
    inv.refresh_from_db()
    assert inv.balance_due == Decimal("78.000")

    # Separate invoice cancel restores full stock via CANCELLED_INVOICE and logs audit
    inv2 = create_invoice(
        customer=local_cust,
        items_data=[{"variant": variant, "quantity": 2}],
        user=billing_user,
    )
    assert variant.current_pairs == 1140
    cancel_invoice(invoice=inv2, user=manager_user, reason="Customer changed order")
    inv2.refresh_from_db()
    assert inv2.status == Invoice.Status.CANCELLED
    assert variant.current_pairs == 1164
    assert StockMovement.objects.filter(
        reference=f"CANCEL:{inv2.invoice_number}",
        movement_type=StockMovement.MovementType.CANCELLED_INVOICE,
    ).exists()
    assert AuditLog.objects.filter(model_name="Invoice", action=AuditLog.Action.CANCEL).exists()

    # Draft invoice can be edited & recalculated before issuing
    draft = create_invoice(
        customer=local_cust,
        items_data=[{"variant": variant, "quantity": 2}],
        issue_now=False,
        user=billing_user,
    )
    assert draft.grand_total == Decimal("52.000")
    update_draft_invoice(
        invoice=draft,
        items_data=[{"variant": variant, "quantity": 3}],
        user=billing_user,
    )
    draft.refresh_from_db()
    assert draft.grand_total == Decimal("78.000")


@pytest.mark.django_db
def test_sales_invoicing_role_permissions_blueprint_print_and_whatsapp(client, api_client, billing_setup, billing_user, storekeeper_user):
    variant, local_cust, _ = billing_setup

    client.force_login(storekeeper_user)
    assert client.get(reverse("customers:customer_list")).status_code == 403
    assert client.get(reverse("sales:order_list")).status_code == 403
    assert client.get(reverse("invoicing:invoice_list")).status_code == 403

    api_client.force_authenticate(user=billing_user)
    resp = api_client.post(
        "/api/v1/invoicing/invoices/",
        {
            "customer": local_cust.pk,
            "invoice_type": "CREDIT",
            "items": [{"variant": variant.pk, "quantity": 2}],
        },
        format="json",
    )
    assert resp.status_code == 201
    inv_id = resp.data["id"]

    cancel_resp = api_client.post(f"/api/v1/invoicing/invoices/{inv_id}/cancel/", {"reason": "test"}, format="json")
    assert cancel_resp.status_code == 403

    client.force_login(billing_user)
    print_resp = client.get(reverse("invoicing:invoice_print", kwargs={"pk": inv_id}))
    assert print_resp.status_code == 200
    print_html = print_resp.content.decode()
    assert "MARINA SHOES" in print_html
    assert "مارينا شوز" in print_html
    assert "Sales All Kinds of Shoes" in print_html
    assert "Received the above goods in good condition" in print_html
    assert "Signature" in print_html
    assert "Fifty-Two Kuwaiti Dinars Only" in print_html
    assert "Tax" not in print_html

    detail_resp = client.get(reverse("invoicing:invoice_detail", kwargs={"pk": inv_id}))
    assert detail_resp.status_code == 200
    assert "https://wa.me/96598200011" in detail_resp.content.decode()


@pytest.mark.django_db
def test_custom_price_permission_damaged_return_exchange_and_pos_checkout(client, billing_setup, billing_user, manager_user):
    variant, local_cust, _ = billing_setup

    with pytest.raises(PermissionDenied):
        create_invoice(
            customer=local_cust,
            items_data=[{"variant": variant, "quantity": 1, "unit_price": Decimal("30.000")}],
            enforce_price_permission=True,
            user=billing_user,
        )

    inv = create_invoice(
        customer=local_cust,
        items_data=[{"variant": variant, "quantity": 2, "unit_price": Decimal("27.000")}],
        enforce_price_permission=True,
        user=manager_user,
    )
    assert inv.grand_total == Decimal("54.000")
    assert variant.current_pairs == 1176  # 1200 - 24 (2 doz)

    # Damaged return of 1 Dozen + refund 27.000 -> salable stock remains 1176 pairs
    sr = process_sales_return(
        invoice=inv,
        items_data=[{"variant": variant, "quantity": 1}],
        condition=SalesReturn.Condition.DAMAGED,
        refund_amount=Decimal("27.000"),
        refund_mode="CASH",
        user=manager_user,
    )
    assert variant.current_pairs == 1176
    assert sr.refund_amount == Decimal("27.000")

    replacement = ProductVariant.objects.create(
        product=variant.product,
        size="41-45",
        color="Brown",
        sku="HA-11-BRN",
        cost_price=Decimal("20.000"),
        wholesale_price=Decimal("26.000"),
    )
    record_stock_movement(variant=replacement, movement_type=StockMovement.MovementType.PURCHASE, quantity=10, user=manager_user)

    ex = process_sales_exchange(
        original_invoice=inv,
        return_items=[{"variant": variant, "quantity": 1}],
        replacement_items=[{"variant": replacement, "quantity": 1}],
        user=manager_user,
        reason="Color swap",
    )
    assert variant.current_pairs == 1188  # +12 pairs returned
    assert replacement.current_pairs == 228  # 240 - 12 pairs sold
    assert ex.replacement_invoice.status == Invoice.Status.ISSUED

    # Wholesale POS Cash Invoice checkout
    client.force_login(billing_user)
    assert client.get(reverse("sales:pos")).status_code == 200
    assert client.get(reverse("sales:pos_search") + "?q=HA-11-BRN").status_code == 200
    loc = StoreLocation.get_default()
    pos_resp = client.post(
        reverse("sales:pos"),
        {
            "customer": local_cust.pk,
            "location": loc.pk,
            "invoice_type": Invoice.InvoiceType.CASH,
            "invoice_discount": "0.000",
            "payment_mode": "KNET",
            "variant_id": [str(replacement.pk)],
            "qty": ["1"],
            "unit_price": [""],
            "discount_percent": ["0"],
        },
    )
    assert pos_resp.status_code == 302
    assert replacement.current_pairs == 216  # 10 ctn (240p) - 1 doz exchange (12p) - 1 doz POS (12p)


@pytest.mark.django_db
def test_invoice_discount_api_price_guard_and_pos_idempotency(
    client, api_client, billing_setup, billing_user, manager_user
):
    variant, local_cust, _ = billing_setup

    # 10 Degen * 26.000 = 260.000 gross, invoice_discount = 50.000 -> grand_total = 210.000
    inv = create_invoice(
        customer=local_cust,
        items_data=[{"variant": variant, "quantity": 10}],
        invoice_discount=Decimal("50.000"),
        user=manager_user,
    )
    assert inv.grand_total == Decimal("210.000")
    assert inv.items.first().line_total == inv.grand_total

    with pytest.raises(ValidationError):
        create_credit_note(
            invoice=inv,
            items_data=[{"variant": variant, "quantity": 12, "unit_price": Decimal("26.000")}],
            user=manager_user,
        )

    api_client.force_authenticate(user=billing_user)
    resp = api_client.post(
        "/api/v1/invoicing/invoices/",
        {"customer": local_cust.pk, "items": [{"variant": variant.pk, "quantity": 1, "unit_price": "5.000"}]},
        format="json",
    )
    assert resp.status_code == 403

    client.force_login(billing_user)
    get_resp = client.get(reverse("sales:pos"))
    token = get_resp.context["pos_token"]
    loc = StoreLocation.get_default()
    payload = {
        "pos_token": token,
        "customer": local_cust.pk,
        "location": loc.pk,
        "invoice_type": Invoice.InvoiceType.CREDIT,
        "invoice_discount": "0.000",
        "amount_paid": "0.000",
        "payment_mode": "CASH",
        "variant_id": [str(variant.pk)],
        "qty": ["1"],
        "unit_price": [""],
        "discount_percent": ["0"],
    }
    first_post = client.post(reverse("sales:pos"), payload)
    assert first_post.status_code == 302
    assert "/invoicing/" in first_post.url

    count_before = Invoice.objects.count()
    dup_post = client.post(reverse("sales:pos"), payload)
    assert dup_post.status_code == 302
    assert dup_post.url == reverse("sales:pos")
    assert Invoice.objects.count() == count_before
