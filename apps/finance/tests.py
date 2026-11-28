from decimal import Decimal
import pytest
from django.urls import reverse

from apps.customers.models import Customer
from apps.expenses.models import Expense
from apps.finance.services import get_ledger_book, get_profit_and_loss
from apps.inventory.models import Brand, Category, Product, ProductVariant, StockMovement
from apps.inventory.services import record_stock_movement
from apps.invoicing.services import create_invoice
from apps.payments.services import record_customer_payment
from apps.purchases.models import Supplier
from apps.purchases.services import record_supplier_payment


@pytest.mark.django_db
def test_cash_bank_books_and_pnl_without_tax(store_settings, owner_user, billing_user, manager_user):
    cat = Category.objects.create(name="Sneakers")
    brand = Brand.objects.create(name="Marina")
    prod = Product.objects.create(name="Runner", style_code="MR-10", category=cat, brand=brand, units_per_degen=24)
    var = ProductVariant.objects.create(
        product=prod,
        size="42",
        color="White",
        sku="MR-42-W",
        cost_price=Decimal("10.000"),
        wholesale_price=Decimal("25.000"),
    )
    record_stock_movement(variant=var, movement_type=StockMovement.MovementType.PURCHASE, quantity=20, user=owner_user)

    cust = Customer.objects.create(name="Wholesale Buyer", phone="+96598200123", state_code="KW")
    sup = Supplier.objects.create(name="SupCo", phone="+96598200999", state_code="KW")

    # 5 Degen @ 25.000 = 125.000 KD (no tax)
    inv = create_invoice(customer=cust, items_data=[{"variant": var, "quantity": 5}], user=billing_user)

    record_customer_payment(customer=cust, invoice=inv, amount=Decimal("100.000"), payment_mode="CASH", user=billing_user)
    record_customer_payment(customer=cust, invoice=inv, amount=Decimal("25.000"), payment_mode="BANK", user=billing_user)
    record_supplier_payment(supplier=sup, amount=Decimal("40.000"), payment_mode="CASH", user=manager_user)
    Expense.objects.create(category=Expense.Category.RENT, amount=Decimal("15.000"), payment_mode="CASH", created_by=manager_user)

    cash_book = get_ledger_book(modes=("CASH",))
    bank_book = get_ledger_book(modes=("BANK", "KNET", "CHEQUE"))
    assert cash_book["closing_balance"] == Decimal("45.000")  # 100 - 40 - 15
    assert bank_book["closing_balance"] == Decimal("25.000")

    pnl = get_profit_and_loss()
    # Net revenue = 125.000, COGS = 5 * 10 = 50.000, Gross = 75.000, Expenses = 15.000, Net Profit = 60.000
    assert pnl["net_revenue"] == Decimal("125.000")
    assert pnl["cogs"] == Decimal("50.000")
    assert pnl["net_profit"] == Decimal("60.000")


@pytest.mark.django_db
def test_finance_and_expenses_role_permissions(client, billing_user, storekeeper_user, manager_user):
    for user in (billing_user, storekeeper_user):
        client.force_login(user)
        assert client.get(reverse("expenses:expense_list")).status_code == 403
        assert client.get(reverse("finance:overview")).status_code == 403

    client.force_login(manager_user)
    assert client.get(reverse("expenses:expense_list")).status_code == 200
    assert client.get(reverse("finance:overview")).status_code == 200
