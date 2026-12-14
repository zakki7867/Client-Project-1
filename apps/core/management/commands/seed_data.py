from datetime import timedelta
from decimal import Decimal
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.core.models import StoreLocation, StoreSettings
from apps.customers.models import Customer
from apps.expenses.models import Expense
from apps.inventory.models import Category, Product, ProductVariant
from apps.inventory.services import transfer_stock
from apps.invoicing.models import Invoice
from apps.invoicing.services import create_invoice
from apps.payments.services import record_customer_payment
from apps.purchases.models import Supplier
from apps.purchases.services import receive_goods, record_supplier_payment


class Command(BaseCommand):
    help = "Seed Marina Shoes Kuwait wholesale demo data (locations, users, products, Degen stock, wholesale customers, invoices, payments)."

    @transaction.atomic
    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("Refusing to run seed_data when DEBUG=False.")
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
        store.fax = "22495391"
        store.return_notice = "GOODS ONCE SOLD WILL NOT BE TAKEN BACK OR EXCHANGED."
        store.return_notice_ar = "البضاعة المباعة لا ترد ولا تستبدل"
        store.save()

        main_loc = StoreLocation.get_default()
        main_loc.name = "Salmiya Main Wholesale Store"
        main_loc.state_code = "KW"
        main_loc.address = "Salem Al Mubarak St, Salmiya, Kuwait"
        main_loc.phone = "+965 2571 8400"
        main_loc.save()

        warehouse, _ = StoreLocation.objects.get_or_create(
            code="WH1",
            defaults={
                "name": "Shuwaikh Industrial Godown",
                "location_type": StoreLocation.LocationType.WAREHOUSE,
                "state_code": "KW",
                "address": "Block 2, Shuwaikh Industrial Area, Kuwait",
                "phone": "+965 2483 1900",
                "is_default": False,
                "is_active": True,
            },
        )

        users = {}
        role_specs = [
            ("owner", "owner@marinashoes.kw", User.Role.OWNER, "Owner1234!", "Marina", "Owner"),
            ("manager", "manager@marinashoes.kw", User.Role.MANAGER, "Manager1234!", "Tariq", "Manager"),
            ("billing", "billing@marinashoes.kw", User.Role.BILLING_STAFF, "Billing1234!", "Sara", "Billing"),
            ("storekeeper", "storekeeper@marinashoes.kw", User.Role.STOREKEEPER, "Store1234!", "Hassan", "Storekeeper"),
        ]
        for uname, email, role, pwd, first, last in role_specs:
            user, created = User.objects.get_or_create(
                username=uname,
                defaults={
                    "email": email,
                    "role": role,
                    "first_name": first,
                    "last_name": last,
                    "assigned_location": main_loc,
                    "email_verified": True,
                    "is_staff": role == User.Role.OWNER,
                    "is_superuser": role == User.Role.OWNER,
                },
            )
            if not user.email:
                user.email = email
                user.save(update_fields=["email"])
            if created:
                user.set_password(pwd)
                user.save()
            users[uname] = user

        if ProductVariant.objects.exists():
            self.stdout.write(self.style.WARNING("Products/variants already exist; skipping duplicate demo seed."))
            return

        owner = users["owner"]
        manager = users["manager"]
        billing = users["billing"]
        storekeeper = users["storekeeper"]

        cats = {name: Category.objects.get_or_create(name=name)[0] for name in ["Men's Shoes", "Loafers", "Sandals", "Formal", "Sports"]}

        product_specs = [
            ("Men's Shoes Classic", "HA-11", "Men's Shoes", "MEN", 24, [
                ("HA-11-01", "20.000", "26.000", 10, 50),
                ("HA-11-02", "20.000", "26.000", 10, 20),
            ]),
            ("Comfort Slip-On", "HA-02", "Loafers", "MEN", 24, [
                ("HA-02-01", "21.000", "27.000", 10, 25),
            ]),
            ("Gulf Comfort Sandal", "HA-04", "Sandals", "MEN", 12, [
                ("HA-04-01", "18.000", "27.000", 8, 8),
            ]),
            ("Executive Oxford Brogue", "HA-05", "Formal", "MEN", 24, [
                ("HA-05-01", "22.000", "27.000", 10, 30),
            ]),
            ("Pro Court Trainer", "HA-21", "Sports", "UNISEX", 12, [
                ("HA-21-01", "19.500", "27.000", 10, 15),
            ]),
        ]

        variants_map = {}
        grn_items = []
        for pdesc, scode, cname, gender, upd, vlist in product_specs:
            prod = Product.objects.create(
                description=pdesc,
                style_code=scode,
                category=cats[cname],
                gender=gender,
                units_per_degen=upd,
            )
            for sku, cost, wprice, reorder, init_qty in vlist:
                var = ProductVariant.objects.create(
                    product=prod,
                    sku=sku,
                    barcode=f"629{len(variants_map) + 100001}",
                    cost_price=Decimal(cost),
                    wholesale_price=Decimal(wprice),
                    reorder_level=reorder,
                )
                variants_map[sku] = var
                grn_items.append({"variant": var, "quantity_received": init_qty, "unit_cost": Decimal(cost)})

        sup1 = Supplier.objects.create(name="Gulf Footwear Import Co.", contact_person="Faisal", phone="+96524810011", state_code="KW")
        Supplier.objects.create(name="Al-Rai Leather Distributors", contact_person="Khalid", phone="+96524720022", state_code="KW")

        receive_goods(
            supplier=sup1,
            location=main_loc,
            items_data=grn_items,
            supplier_invoice_no="GFI-2026-101",
            user=storekeeper,
        )
        transfer_stock(
            from_location=main_loc,
            to_location=warehouse,
            items_data=[{"variant": variants_map["HA-11-01"], "quantity": 5}],
            notes="Initial Shuwaikh warehouse allocation",
            user=storekeeper,
        )
        record_supplier_payment(supplier=sup1, amount=Decimal("500.000"), payment_mode="BANK", user=manager, reference_no="KFAST-8821")

        c1 = Customer.objects.create(
            customer_code="C-1001",
            name="Hawalli Footwear Gallery",
            phone="+96599112233",
            whatsapp_number="+96599112233",
            address="Tunis St, Block 5",
            city="Hawalli",
            state_code="HAWALLI",
            credit_limit=Decimal("1500.000"),
            payment_terms_days=30,
        )
        c2 = Customer.objects.create(
            customer_code="C-1002",
            name="Farwaniya Shoe Mart",
            phone="+96599334455",
            whatsapp_number="+96599334455",
            address="Habib Munawer St",
            city="Farwaniya",
            state_code="FARWANIYA",
            credit_limit=Decimal("1200.000"),
            payment_terms_days=15,
        )
        c3 = Customer.objects.create(
            customer_code="C-1003",
            name="Fahaheel Footwear Palace",
            phone="+96599556677",
            address="Makkah St",
            city="Fahaheel",
            state_code="AHMADI",
            credit_limit=Decimal("2000.000"),
            payment_terms_days=30,
        )

        today = timezone.localdate()
        inv1 = create_invoice(
            customer=c1,
            location=main_loc,
            invoice_type=Invoice.InvoiceType.CREDIT,
            payment_terms="Net 30 Days",
            lpo_number="LPO-2026-01",
            items_data=[
                {"variant": variants_map["HA-11-01"], "quantity": 2},
                {"variant": variants_map["HA-02-01"], "quantity": 2},
                {"variant": variants_map["HA-04-01"], "quantity": 2},
                {"variant": variants_map["HA-05-01"], "quantity": 2},
                {"variant": variants_map["HA-21-01"], "quantity": 2},
            ],
            invoice_date=today - timedelta(days=2),
            user=billing,
        )
        record_customer_payment(customer=c1, invoice=inv1, amount=Decimal("100.000"), payment_mode="KNET", reference_no="KNET-4412", user=billing)

        create_invoice(
            customer=c2,
            location=main_loc,
            invoice_type=Invoice.InvoiceType.CREDIT,
            items_data=[{"variant": variants_map["HA-11-02"], "quantity": 4}],
            invoice_date=today - timedelta(days=35),
            due_date=today - timedelta(days=20),
            user=billing,
        )

        create_invoice(
            customer=c3,
            location=main_loc,
            invoice_type=Invoice.InvoiceType.CASH,
            items_data=[{"variant": variants_map["HA-05-01"], "quantity": 3}],
            invoice_date=today,
            user=billing,
        )

        Expense.objects.create(expense_date=today - timedelta(days=5), location=main_loc, category=Expense.Category.RENT, amount=Decimal("450.000"), payment_mode="BANK", notes="Salmiya wholesale showroom rent", created_by=owner)
        Expense.objects.create(expense_date=today, location=main_loc, category=Expense.Category.PACKAGING, amount=Decimal("18.500"), payment_mode="CASH", notes="Carton strapping & packing tape", created_by=manager)

        self.stdout.write(
            self.style.SUCCESS(
                "Seeded Marina Shoes Kuwait wholesale demo data! Users: owner/Owner1234!, manager/Manager1234!, billing/Billing1234!, storekeeper/Store1234!"
            )
        )
