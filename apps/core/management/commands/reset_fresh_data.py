"""Clear all previous/demo business data to prepare a fresh Marina Shoes installation."""

from django.core.management.base import BaseCommand, CommandError
from django.db import models, transaction

from apps.audit.models import AuditLog
from apps.core.models import DocumentSequence, StoreLocation, StoreSettings
from apps.customers.models import Customer
from apps.expenses.models import Expense
from apps.inventory.models import (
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
from apps.invoicing.models import (
    CreditNote,
    CreditNoteItem,
    FinancialYearSequence,
    Invoice,
    InvoiceItem,
    Refund,
)
from apps.payments.models import CustomerPayment, PaymentAllocation
from apps.purchases.models import (
    GoodsReceipt,
    GoodsReceiptItem,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReturn,
    PurchaseReturnItem,
    Supplier,
    SupplierPayment,
    SupplierPaymentAllocation,
)
from apps.sales.models import SalesExchange, SalesOrder, SalesOrderItem, SalesReturn, SalesReturnItem


def _hard_delete_all(model_cls) -> int:
    """Bypass custom soft-delete queryset overrides to wipe records during an explicit fresh reset."""
    deleted, _ = models.QuerySet.delete(model_cls._base_manager.all())
    return deleted


class Command(BaseCommand):
    help = (
        "Clear all previous business/demo data (products, stock, customers, invoices, payments, "
        "purchases, expenses, audit logs, sequences) while preserving user accounts and resetting "
        "StoreSettings to fresh MARINA SHOES defaults. Requires --yes."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--yes",
            action="store_true",
            help="Confirm clearing all transactional and catalog data.",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        if not options.get("yes"):
            raise CommandError("Refusing to wipe data without --yes flag.")

        # Delete child/transactional records in strict FK-safe order
        for model_cls in (
            Refund,
            CreditNoteItem,
            CreditNote,
            SalesExchange,
            SalesReturnItem,
            SalesReturn,
            PaymentAllocation,
            CustomerPayment,
            InvoiceItem,
            Invoice,
            SalesOrderItem,
            SalesOrder,
            StockCountItem,
            StockCount,
            StockTransferItem,
            StockTransfer,
            StockBalance,
            StockMovement,
            PurchaseReturnItem,
            PurchaseReturn,
            SupplierPaymentAllocation,
            SupplierPayment,
            GoodsReceiptItem,
            GoodsReceipt,
            PurchaseOrderItem,
            PurchaseOrder,
            Supplier,
            Expense,
            ProductVariant,
            Product,
            Brand,
            Category,
            Customer,
            AuditLog,
            DocumentSequence,
            FinancialYearSequence,
        ):
            _hard_delete_all(model_cls)

        # Reset StoreSettings to match the fresh MARINA SHOES bill image
        store = StoreSettings.get_settings()
        store.store_name = "MARINA SHOES"
        store.store_name_ar = "مارينا شوز"
        store.tagline = "Sales All Kinds of Shoes (Wholesale & Retails)"
        store.tagline_ar = "لبيع كافة أنواع الأحذية (جملة ومفرق)"
        store.state_code = "KW"
        store.currency_code = "KWD"
        store.currency_symbol = "KD"
        store.address = "Kuwait - Al-Jazaer Street - Al-Hamidi Bldg."
        store.address_ar = "الكويت - شارع الجزائر - عمارة الحميدي"
        store.phone = "99768427"
        store.secondary_phone = "55870005"
        store.fax = ""
        store.return_notice = "GOODS ONCE SOLD WILL NOT BE TAKEN BACK OR EXCHANGED."
        store.return_notice_ar = "البضاعة المباعة لا ترد ولا تستبدل"
        store.save()

        StoreLocation.get_default()

        self.stdout.write(
            self.style.SUCCESS(
                "Fresh reset complete: all previous business/demo data cleared. "
                "User accounts and fresh MARINA SHOES settings are preserved."
            )
        )
