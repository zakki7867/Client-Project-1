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
from apps.core.utils import amount_in_words_kwd, kd_fils_parts
from apps.core.validators import validate_image_upload, validate_receipt_upload
from apps.customers.models import Customer
from apps.inventory.models import Brand, Category, Product, ProductVariant
from apps.invoicing.services import create_invoice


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
def test_kuwait_wholesale_no_tax_kwd_3_decimals_and_words(owner_user):
    assert not hasattr(StoreSettings, "gstin")
    assert not hasattr(StoreSettings, "tax_registration_no")
    assert not hasattr(StoreSettings, "default_tax_mode")
    assert not hasattr(settings, "DEFAULT_STATE_CODE")

    for model in django_apps.get_models():
        if not model._meta.app_label.startswith(("core", "customers", "expenses", "inventory", "invoicing", "payments", "purchases", "sales")):
            continue
        for field in model._meta.fields:
            if isinstance(field, models.DecimalField) and field.name != "discount_percent":
                assert field.decimal_places == 3, f"{model.__name__}.{field.name} must have decimal_places=3"

    cat = Category.objects.create(name="KWD Test")
    brand = Brand.objects.create(name="KWD Brand")
    prod = Product.objects.create(name="Men's Shoes", style_code="HA-11", category=cat, brand=brand, units_per_degen=24)
    var = ProductVariant.objects.create(
        product=prod,
        size="40-44",
        color="Black",
        sku="HA-11-BLK",
        cost_price=Decimal("20.000"),
        wholesale_price=Decimal("26.000"),
    )
    cust = Customer.objects.create(name="KWD Wholesale Buyer", phone="+96550009999")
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
        items_data=[{"variant": var, "quantity": 2}],
        user=owner_user,
    )
    assert isinstance(inv.grand_total, Decimal)
    assert inv.grand_total == Decimal("52.000")
    assert inv.grand_total.as_tuple().exponent == -3
    assert inv.items.first().pair_quantity == 48
    assert amount_in_words_kwd(Decimal("268.000")) == "Two Hundred and Sixty-Eight Kuwaiti Dinars Only"
    assert amount_in_words_kwd(Decimal("52.250")) == "Fifty-Two Kuwaiti Dinars and Two Hundred and Fifty Fils Only"
    assert kd_fils_parts(Decimal("268.000")) == ("268", "000")
