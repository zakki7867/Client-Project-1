from decimal import Decimal
import io
import pytest
from django.apps import apps as django_apps
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import models
from django.urls import reverse
from PIL import Image

from apps.core.models import StoreLocation, StoreSettings
from apps.core.utils import money_round
from apps.core.validators import validate_image_upload, validate_receipt_upload
from apps.customers.models import Customer
from apps.inventory.models import Brand, Category, Product, ProductVariant
from apps.invoicing.services import calculate_gst_line, create_invoice


def test_upload_validators_reject_invalid_files():
    bad_ext = SimpleUploadedFile("malware.exe", b"MZ...", content_type="application/octet-stream")
    with pytest.raises(ValidationError):
        validate_image_upload(bad_ext)
    with pytest.raises(ValidationError):
        validate_receipt_upload(bad_ext)

    fake_png = SimpleUploadedFile("fake.png", b"not-a-real-image", content_type="image/png")
    with pytest.raises(ValidationError):
        validate_image_upload(fake_png)

    buf = io.BytesIO()
    Image.new("RGB", (10, 10), color="red").save(buf, format="PNG")
    valid_png = SimpleUploadedFile("shoe.png", buf.getvalue(), content_type="image/png")
    validate_image_upload(valid_png)

    valid_pdf = SimpleUploadedFile("bill.pdf", b"%PDF-1.4", content_type="application/pdf")
    validate_receipt_upload(valid_pdf)


@pytest.mark.django_db
def test_store_location_owner_only(client, owner_user, manager_user):
    client.force_login(manager_user)
    assert client.get(reverse("core:locations")).status_code == 403

    client.force_login(owner_user)
    resp = client.post(
        reverse("core:locations"),
        {"code": "WH2", "name": "Hawally Hub", "location_type": "WAREHOUSE", "state_code": "KW", "is_active": True},
    )
    assert resp.status_code == 302
    assert StoreLocation.objects.filter(code="WH2").exists()


@pytest.mark.django_db
def test_kuwait_cleanup_kwd_3_decimals_and_tax_registration_no(owner_user):
    assert not hasattr(StoreSettings, "gstin")
    assert hasattr(StoreSettings, "tax_registration_no")
    assert not hasattr(settings, "DEFAULT_STATE_CODE")

    store = StoreSettings.get_settings()
    store.tax_registration_no = "KW-CR-551100"
    store.save()
    assert StoreSettings.get_settings().tax_registration_no == "KW-CR-551100"

    percentage_fields = {"tax_rate", "gst_rate", "discount_percent"}
    for model in django_apps.get_models():
        if not model._meta.app_label.startswith(("core", "customers", "expenses", "inventory", "invoicing", "payments", "purchases", "sales")):
            continue
        for field in model._meta.fields:
            if isinstance(field, models.DecimalField) and field.name not in percentage_fields:
                assert field.decimal_places == 3, f"{model.__name__}.{field.name} must have decimal_places=3"

    # Decimal arithmetic + 0.001 KWD invoice rounding
    cat = Category.objects.create(name="KWD Test")
    brand = Brand.objects.create(name="KWD Brand")
    prod = Product.objects.create(name="KWD Shoe", category=cat, brand=brand, tax_rate=Decimal("5.00"))
    var = ProductVariant.objects.create(
        product=prod,
        size="42",
        color="Black",
        sku="KWD-42-BLK",
        cost_price=Decimal("5.125"),
        wholesale_price=Decimal("9.335"),
        retail_price=Decimal("12.345"),
    )
    cust = Customer.objects.create(name="KWD Buyer", phone="+96550009999", customer_type=Customer.CustomerType.RETAIL)
    loc = StoreLocation.get_default()
    from apps.inventory.models import StockMovement
    from apps.inventory.services import record_stock_movement
    record_stock_movement(
        variant=var,
        location=loc,
        movement_type=StockMovement.MovementType.OPENING_STOCK,
        quantity=10,
        user=owner_user,
    )
    inv = create_invoice(
        customer=cust,
        location=loc,
        items_data=[{"variant": var, "quantity": 3, "unit_price": Decimal("12.345"), "discount_percent": Decimal("3.33")}],
        user=owner_user,
    )
    assert isinstance(inv.grand_total, Decimal)
    assert inv.grand_total.as_tuple().exponent == -3
    taxable, cgst, sgst, igst, total = calculate_gst_line(
        gross_after_discount=Decimal("10.005"),
        tax_rate=Decimal("5.00"),
        place_of_supply_state="KW",
        store_state="KW",
    )
    assert total == money_round(taxable + cgst + sgst + igst)
    assert total.as_tuple().exponent == -3
