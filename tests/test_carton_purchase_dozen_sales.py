"""Tests for Carton Purchase & Dozen Sales dual-UOM inventory and billing system."""

import io
from decimal import Decimal
import openpyxl
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.customers.models import Customer
from apps.inventory.models import (
    Category,
    Product,
    ProductVariant,
    StockMovement,
    parse_purchase_uom_dozens,
)
from apps.inventory.services import InsufficientStockError, get_total_stock_value
from apps.invoicing.models import Invoice
from apps.invoicing.services import create_invoice
from apps.purchases.models import Supplier
from apps.purchases.services import receive_goods
from apps.reports.services import report_stock


@pytest.mark.django_db
def test_1_2_3_6_purchase_10_ctn2_sell_3_doz_remaining_17_doz_204_pairs_and_invoice(
    client, owner_user
):
    """Test 1 (Purchase), Test 2 (Sales), Test 3 (Remaining Stock), and Test 6 (Invoice)."""
    cat = Category.objects.create(name="Sports Shoes")
    product = Product.objects.create(
        description="Men's Sports Shoes",
        style_code="621-1",
        category=cat,
        purchase_uom="CTN-2 Dozen",
        sale_uom="DOZEN",
        units_per_degen=24,  # 1 carton = 2 dozen = 24 pairs
    )
    variant = ProductVariant.objects.create(
        product=product,
        sku="621-1-TEST",
        cost_price=Decimal("20.000"),       # per dozen
        wholesale_price=Decimal("36.000"),  # per dozen
        reorder_level=10,
    )
    supplier = Supplier.objects.create(name="Kuwait Footwear Supplier", phone="+96550001000")
    customer = Customer.objects.create(name="Al-Rai Shoes", phone="+96550002000")

    # Test 1: Purchase 10 cartons of CTN-2 Dozen -> 20 dozen = 240 pairs @ 20.000 KD/dozen = 400.000 KD
    grn = receive_goods(
        supplier=supplier,
        items_data=[{"variant": variant, "quantity_received": 10, "unit_cost": Decimal("20.000")}],
        user=owner_user,
    )
    assert grn.total_amount == Decimal("400.000")
    assert variant.cost_per_dozen == Decimal("20.000")
    assert variant.cost_per_carton == Decimal("40.000")
    assert variant.current_pairs == 240
    assert variant.available_dozens == 20
    assert variant.available_stock_display == "20 Dozen (240 Pairs)"
    assert get_total_stock_value() == Decimal("400.000")  # 20 dozen * 20.000 KD/dozen

    # Test 2: Sell 3 dozen -> 36 pairs deducted, price = 3 * 36.000 = 108.000 KD
    invoice = create_invoice(
        customer=customer,
        invoice_type=Invoice.InvoiceType.CREDIT,
        items_data=[{"variant": variant, "quantity": 3}],
        user=owner_user,
        issue_now=True,
    )
    # Test 3: Remaining stock -> 17 dozen = 204 pairs
    assert variant.current_pairs == 204
    assert variant.available_dozens == 17
    assert variant.loose_pairs == 0
    assert variant.available_stock_display == "17 Dozen (204 Pairs)"
    assert get_total_stock_value() == Decimal("340.000")  # 17 dozen * 20.000 KD/dozen

    totals = variant.stock_totals()
    assert totals["total_cartons_purchased"] == 10
    assert totals["total_dozens_purchased"] == 20
    assert totals["total_pairs_purchased"] == 240
    assert totals["total_dozens_sold"] == 3
    assert totals["total_pairs_sold"] == 36
    assert totals["available_dozens"] == 17
    assert totals["available_pairs"] == 204

    # Test 6: Invoice displays 3 dozen, 36 pairs, and correct total (108.000 KD)
    item = invoice.items.first()
    assert item.quantity == 3
    assert item.pair_quantity == 36
    assert item.units_per_degen == 12
    assert item.unit_price == Decimal("36.000")
    assert item.line_total == Decimal("108.000")
    assert invoice.grand_total == Decimal("108.000")

    client.force_login(owner_user)
    print_html = client.get(reverse("invoicing:invoice_print", args=[invoice.pk])).content.decode()
    assert "Men&#x27;s Sports Shoes" in print_html or "Men's Sports Shoes" in print_html
    assert "621-1" in print_html
    assert ">36<" in print_html
    assert ">3<" in print_html
    assert "108" in print_html

    # Report shows consistent conversion numbers
    _, headers, rows = report_stock()
    row = next(r for r in rows if r[2] == "621-1-TEST")
    assert "Cartons Purchased" in headers
    assert "Available Dozens" in headers
    assert row[6] == 10   # Cartons Purchased
    assert row[7] == 20   # Dozens Purchased
    assert row[8] == 3    # Dozens Sold
    assert row[9] == 17   # Available Dozens
    assert row[10] == 204 # Available Pairs


@pytest.mark.django_db
@pytest.mark.parametrize(
    "uom_label,expected_dozens,expected_pairs_per_ctn",
    [
        ("CTN-1 Dozen", 1, 12),
        ("CTN-2 Dozen", 2, 24),
        ("CTN-3 Dozen", 3, 36),
        ("CTN-4 Dozen", 4, 48),
        ("CTN-6 Dozen", 6, 72),
    ],
)
def test_4_configurable_carton_sizes(owner_user, uom_label, expected_dozens, expected_pairs_per_ctn):
    """Test 4: Different Carton Sizes (CTN-1, CTN-2, CTN-3, CTN-4, CTN-6 — not hardcoded)."""
    parsed = parse_purchase_uom_dozens(uom_label)
    assert parsed == expected_dozens
    cat = Category.objects.create(name="Multi UOM")
    product = Product.objects.create(
        description=f"Shoe {uom_label}",
        style_code=f"UOM-{expected_dozens}",
        category=cat,
        purchase_uom=uom_label,
        units_per_degen=parsed * 12,
    )
    variant = ProductVariant.objects.create(
        product=product,
        cost_price=Decimal("10.000"),
        wholesale_price=Decimal("20.000"),
    )
    sup = Supplier.objects.create(name=f"Sup-{expected_dozens}", phone=f"+9655111000{expected_dozens}")
    receive_goods(
        supplier=sup,
        items_data=[{"variant": variant, "quantity_received": 5, "unit_cost": Decimal("10.000")}],
        user=owner_user,
    )
    assert product.dozens_per_carton == expected_dozens
    assert variant.current_pairs == 5 * expected_pairs_per_ctn
    assert variant.available_dozens == 5 * expected_dozens


@pytest.mark.django_db
def test_5_insufficient_stock_sale_rejected_cleanly(owner_user):
    """Test 5: Selling more dozens than available fails with InsufficientStockError and keeps stock unchanged."""
    cat = Category.objects.create(name="Guard Test")
    product = Product.objects.create(
        description="Guard Shoe",
        style_code="GRD-1",
        category=cat,
        purchase_uom="CTN-2 Dozen",
        units_per_degen=24,
    )
    variant = ProductVariant.objects.create(
        product=product,
        sku="GRD-1-SKU",
        cost_price=Decimal("12.000"),
        wholesale_price=Decimal("20.000"),
    )
    sup = Supplier.objects.create(name="Sup Guard", phone="+96552220000")
    cust = Customer.objects.create(name="Cust Guard", phone="+96553330000")
    receive_goods(
        supplier=sup,
        items_data=[{"variant": variant, "quantity_received": 2, "unit_cost": Decimal("12.000")}],
        user=owner_user,
    )
    assert variant.available_dozens == 4  # 48 pairs

    with pytest.raises(InsufficientStockError) as exc_info:
        create_invoice(
            customer=cust,
            items_data=[{"variant": variant, "quantity": 5}],  # requests 60 pairs > 48
            user=owner_user,
            issue_now=True,
        )
    assert "4 Dozen (48 Pairs)" in str(exc_info.value)
    assert "5 Dozen (60 Pairs)" in str(exc_info.value)
    assert variant.current_pairs == 48
    assert StockMovement.objects.filter(variant=variant, movement_type=StockMovement.MovementType.SALE).count() == 0


@pytest.mark.django_db
def test_7_excel_preview_confirm_reconciliation_and_existing_data_intact(client, owner_user):
    """Test 7: Excel preview does not write, skips duplicates, preserves existing data/codes/prices, then confirms cleanly."""
    cat = Category.objects.create(name="Existing")
    existing_prod = Product.objects.create(
        description="Existing Runner",
        style_code="EX-100",
        category=cat,
        purchase_uom="CTN-2 Dozen",
        units_per_degen=24,
    )
    existing_var = ProductVariant.objects.create(
        product=existing_prod,
        sku="EX-100-SKU",
        cost_price=Decimal("18.000"),
        wholesale_price=Decimal("32.000"),
    )
    sup = Supplier.objects.create(name="Existing Sup", phone="+96554440000")
    cust = Customer.objects.create(name="Existing Cust", phone="+96555550000")
    receive_goods(
        supplier=sup,
        items_data=[{"variant": existing_var, "quantity_received": 5, "unit_cost": Decimal("18.000")}],
        user=owner_user,
    )

    # Build Inventy-New-3 style Excel workbook with NEW, MATCH EXISTING, DUPLICATE, and blank prices
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Product Name", "Purchase UOM", "Default Sale UOM", "Model Number", "Quantity", "Cost Price", "Selling Price"])
    ws.append(["New Sports Shoe", "CTN-4 Dozen", "DOZEN", "NS-400", 3, 25.0, 40.0])
    ws.append(["New Sports Shoe", "CTN-4 Dozen", "DOZEN", "NS-400", 3, 25.0, 40.0])  # in-file duplicate
    ws.append(["Existing Runner", "CTN-2 Dozen", "DOZEN", "EX-100", 2, None, None])  # match existing w/ blank prices
    buf = io.BytesIO()
    wb.save(buf)

    client.force_login(owner_user)
    upload = SimpleUploadedFile(
        "Inventy-New-3.xlsx",
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    # Step 1: Preview does NOT modify the database
    resp_prev = client.post(
        reverse("inventory:import_export"),
        {"file": upload, "stock_mode": "skip_existing_stock", "action": "preview"},
    )
    assert resp_prev.status_code == 200
    preview = resp_prev.context["preview"]
    assert preview["new_count"] == 1
    assert preview["duplicate_count"] == 1
    assert preview["match_existing_count"] == 1
    assert Product.objects.count() == 1  # untouched!

    # Step 2: Confirm imports NEW row, skips duplicate, reconciles existing WITHOUT wiping prices or history
    token = resp_prev.context["preview_token"]
    resp_confirm = client.post(
        reverse("inventory:import_export"),
        {"action": "confirm", "preview_token": token},
    )
    assert resp_confirm.status_code == 200
    assert Product.objects.count() == 2

    new_prod = Product.objects.get(style_code="NS-400")
    assert new_prod.product_code == ""  # never invented!
    assert new_prod.purchase_uom == "CTN-4 Dozen"
    assert new_prod.units_per_degen == 48
    new_var = new_prod.variants.first()
    assert new_var.current_pairs == 144  # 3 cartons * 48 pairs
    assert new_var.available_dozens == 12

    existing_var.refresh_from_db()
    assert existing_var.cost_price == Decimal("18.000")      # preserved!
    assert existing_var.wholesale_price == Decimal("32.000") # preserved!
    assert existing_var.current_pairs == 120                 # skip_existing_stock preserved!
    assert Customer.objects.filter(pk=cust.pk).exists()
    assert Supplier.objects.filter(pk=sup.pk).exists()
    assert owner_user.__class__.objects.filter(pk=owner_user.pk).exists()
