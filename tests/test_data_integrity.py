from decimal import Decimal
import pytest
from django.core.exceptions import ValidationError
from django.db import OperationalError

from apps.core.models import StoreLocation, StoreSettings
from apps.customers.models import Customer
from apps.inventory.models import Brand, Category, Product, ProductVariant, StockBalance, StockMovement
from apps.inventory.services import (
    InsufficientStockError,
    record_stock_count,
    record_stock_movement,
    transfer_stock,
)
from apps.invoicing.models import Invoice
from apps.invoicing.services import cancel_invoice, create_invoice
from apps.payments.services import record_customer_payment
from apps.purchases.models import Supplier
from apps.purchases.services import create_purchase_return
from apps.sales.models import SalesReturn
from apps.sales.services import process_sales_return


@pytest.fixture
def stock_world(db, owner_user):
    store = StoreSettings.get_settings()
    store.allow_negative_stock = False
    store.save()

    loc_main = StoreLocation.get_default()
    loc_wh = StoreLocation.objects.create(code="WH-CONC", name="Shuwaikh Godown", state_code="KW")
    cat = Category.objects.create(name="Safety Shoes")
    brand = Brand.objects.create(name="Marina Pro")
    prod = Product.objects.create(name="Marina Boot", category=cat, brand=brand, tax_rate=Decimal("0.00"))
    var = ProductVariant.objects.create(
        product=prod,
        size="42",
        color="Black",
        sku="BOOT-42-BLK",
        cost_price=Decimal("10.000"),
        wholesale_price=Decimal("15.000"),
        retail_price=Decimal("20.000"),
    )
    cust = Customer.objects.create(name="Integrity Buyer", phone="+96591112222", customer_type=Customer.CustomerType.WHOLESALE)
    sup = Supplier.objects.create(name="Integrity Supplier", phone="+96522223333")
    record_stock_movement(
        variant=var,
        location=loc_main,
        movement_type=StockMovement.MovementType.OPENING_STOCK,
        quantity=10,
        user=owner_user,
    )
    return {
        "store": store,
        "main": loc_main,
        "wh": loc_wh,
        "var": var,
        "cust": cust,
        "sup": sup,
        "owner": owner_user,
    }


@pytest.mark.django_db
def test_stock_services_use_atomic_and_select_for_update_on_stockbalance(stock_world, monkeypatch):
    # Verify all stock-mutating functions wrap with transaction.atomic / call select_for_update on StockBalance
    assert hasattr(record_stock_movement, "__wrapped__")
    assert hasattr(transfer_stock, "__wrapped__")
    assert hasattr(record_stock_count, "__wrapped__")
    assert hasattr(process_sales_return, "__wrapped__")
    assert hasattr(create_purchase_return, "__wrapped__")

    lock_calls = []
    orig_sfu = StockBalance.objects.select_for_update

    def spying_sfu(*args, **kwargs):
        lock_calls.append("StockBalance.select_for_update")
        return orig_sfu(*args, **kwargs)

    monkeypatch.setattr(StockBalance.objects, "select_for_update", spying_sfu)

    var = stock_world["var"]
    main = stock_world["main"]
    wh = stock_world["wh"]
    owner = stock_world["owner"]

    # 1. Movement
    record_stock_movement(
        variant=var,
        location=main,
        movement_type=StockMovement.MovementType.ADJUSTMENT,
        direction=StockMovement.Direction.IN,
        quantity=2,
        user=owner,
    )
    assert len(lock_calls) >= 1

    # 2. Transfer locks source + destination StockBalance rows before moving
    lock_calls.clear()
    transfer_stock(
        from_location=main,
        to_location=wh,
        items_data=[{"variant": var, "quantity": 4}],
        user=owner,
    )
    assert len(lock_calls) >= 4
    assert var.current_stock_at(main) == 8
    assert var.current_stock_at(wh) == 4

    # 3. Physical count locks StockBalance before computing variance
    lock_calls.clear()
    sc = record_stock_count(
        location=main,
        items_data=[{"variant": var, "counted_quantity": 7}],
        user=owner,
    )
    assert len(lock_calls) >= 2
    assert sc.items.get(variant=var).variance_quantity == -1
    assert var.current_stock_at(main) == 7

    # 4. Sales return + Purchase return lock StockBalance cleanly
    inv = create_invoice(
        customer=stock_world["cust"],
        location=main,
        items_data=[{"variant": var, "quantity": 2}],
        user=owner,
    )
    assert var.current_stock_at(main) == 5
    lock_calls.clear()
    process_sales_return(
        invoice=inv,
        items_data=[{"variant": var, "quantity": 1}],
        user=owner,
        condition=SalesReturn.Condition.RESTOCK,
    )
    assert len(lock_calls) >= 1
    assert var.current_stock_at(main) == 6

    lock_calls.clear()
    create_purchase_return(
        supplier=stock_world["sup"],
        location=main,
        items_data=[{"variant": var, "quantity": 1, "unit_cost": Decimal("10.000")}],
        user=owner,
    )
    assert len(lock_calls) >= 1
    assert var.current_stock_at(main) == 5


@pytest.mark.django_db(transaction=True)
def test_concurrent_overdraw_serialized_and_negative_stock_policy_respected(stock_world):
    from django.db import connections

    var = stock_world["var"]
    main = stock_world["main"]
    owner = stock_world["owner"]

    # Current balance = 10 at main. StoreSettings.allow_negative_stock = False blocks overdraw
    with pytest.raises(InsufficientStockError):
        record_stock_movement(
            variant=var,
            location=main,
            movement_type=StockMovement.MovementType.SALE,
            quantity=11,
            user=owner,
        )
    assert StockBalance.objects.get(variant=var, location=main).quantity == 10

    # Concurrent threads trying to deduct 6 pairs each when 10 exist -> at most ONE succeeds!
    import threading

    results = []
    barrier = threading.Barrier(2)

    def attempt_sale():
        connections.close_all()
        try:
            barrier.wait(timeout=5)
            record_stock_movement(
                variant=var,
                location=main,
                movement_type=StockMovement.MovementType.SALE,
                quantity=6,
                user=owner,
            )
            results.append("ok")
        except (InsufficientStockError, OperationalError):
            results.append("blocked")
        finally:
            connections.close_all()

    t1 = threading.Thread(target=attempt_sale)
    t2 = threading.Thread(target=attempt_sale)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    assert len(results) == 2
    assert results.count("ok") <= 1
    final_qty = StockBalance.objects.get(variant=var, location=main).quantity
    assert final_qty >= 0

    # Enabling StoreSettings.allow_negative_stock allows negative deduction
    store = StoreSettings.get_settings()
    store.allow_negative_stock = True
    store.save()
    record_stock_movement(
        variant=var,
        location=main,
        movement_type=StockMovement.MovementType.SALE,
        quantity=final_qty + 3,
        user=owner,
    )
    assert StockBalance.objects.get(variant=var, location=main).quantity == -3


@pytest.mark.django_db
def test_issued_invoice_immutability_and_draft_editability(api_client, stock_world):
    var = stock_world["var"]
    main = stock_world["main"]
    cust = stock_world["cust"]
    owner = stock_world["owner"]

    # Draft invoice CAN be edited & deleted cleanly
    draft = create_invoice(
        customer=cust,
        location=main,
        items_data=[{"variant": var, "quantity": 1}],
        issue_now=False,
        user=owner,
    )
    assert draft.status == Invoice.Status.DRAFT
    draft.notes = "Draft note updated"
    draft.save()
    draft.delete()
    assert not Invoice.objects.filter(pk=draft.pk).exists()

    # Issued invoice CANNOT be edited or deleted (header, line items, or DRF PUT/PATCH/DELETE)
    inv = create_invoice(
        customer=cust,
        location=main,
        items_data=[{"variant": var, "quantity": 2}],
        issue_now=True,
        user=owner,
    )
    assert inv.status == Invoice.Status.ISSUED

    inv.grand_total = Decimal("1.000")
    with pytest.raises(ValidationError):
        inv.save()

    inv.refresh_from_db()
    with pytest.raises(ValidationError):
        inv.delete()

    line = inv.items.first()
    line.quantity = 99
    with pytest.raises(ValidationError):
        line.save()
    with pytest.raises(ValidationError):
        line.delete()

    api_client.force_authenticate(user=owner)
    assert api_client.put(f"/api/v1/invoicing/invoices/{inv.pk}/", {"notes": "tamper"}, format="json").status_code == 405
    assert api_client.patch(f"/api/v1/invoicing/invoices/{inv.pk}/", {"notes": "tamper"}, format="json").status_code == 405
    assert api_client.delete(f"/api/v1/invoicing/invoices/{inv.pk}/").status_code == 405

    # Legitimate payment & cancellation transitions remain functional
    record_customer_payment(
        customer=cust,
        amount=Decimal("5.000"),
        payment_mode="CASH",
        invoice=inv,
        user=owner,
    )
    inv.refresh_from_db()
    assert inv.status == Invoice.Status.PARTIAL

    inv2 = create_invoice(
        customer=cust,
        location=main,
        items_data=[{"variant": var, "quantity": 1}],
        issue_now=True,
        user=owner,
    )
    cancel_invoice(invoice=inv2, user=owner, reason="Test cancellation")
    inv2.refresh_from_db()
    assert inv2.status == Invoice.Status.CANCELLED
