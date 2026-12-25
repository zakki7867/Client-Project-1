from datetime import date
from decimal import Decimal
import io
import pytest
from django.apps import apps as django_apps
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import models
from django.test import RequestFactory
from django.urls import reverse
from django.views.defaults import server_error
from PIL import Image

from apps.audit.services import log_audit
from apps.core.models import StoreLocation, StoreSettings
from apps.core.utils import amount_in_words_kwd, get_client_ip, kd_fils_parts
from apps.core.validators import validate_image_upload, validate_receipt_upload
from apps.customers.models import Customer
from apps.inventory.models import Category, Product, ProductVariant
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
    prod = Product.objects.create(description="Men's Shoes", style_code="HA-11", category=cat, units_per_degen=24)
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
    assert inv.items.first().pair_quantity == 24  # 2 Dozen * 12 pairs/dozen
    assert amount_in_words_kwd(Decimal("268.000")) == "Two Hundred and Sixty-Eight Kuwaiti Dinars Only"
    assert amount_in_words_kwd(Decimal("52.250")) == "Fifty-Two Kuwaiti Dinars and Two Hundred and Fifty Fils Only"
    assert kd_fils_parts(Decimal("268.000")) == ("268", "000")


@pytest.mark.django_db
def test_client_ip_normalization_audit_json_safety_and_500_template(owner_user):
    rf = RequestFactory()
    assert get_client_ip(rf.get("/", HTTP_X_FORWARDED_FOR="198.51.100.10:54321, 10.0.0.1")) == "198.51.100.10"
    assert get_client_ip(rf.get("/", HTTP_X_FORWARDED_FOR="[2001:db8::1]:443")) == "2001:db8::1"
    assert get_client_ip(rf.get("/", HTTP_X_FORWARDED_FOR="unknown, 10.0.0.2")) == "10.0.0.2"
    assert get_client_ip(rf.get("/", REMOTE_ADDR="invalid-ip")) is None

    req_bad_ip = rf.get("/", HTTP_X_FORWARDED_FOR="not-an-ip", REMOTE_ADDR="also-bad")
    entry = log_audit(
        user=owner_user,
        action="UPDATE",
        instance=owner_user,
        changes={"as_of": date(2026, 11, 28), "amount": Decimal("12.345")},
        request=req_bad_ip,
        notes="IP & JSON normalization test",
    )
    assert entry.ip_address is None
    assert entry.changes == {"as_of": "2026-11-28", "amount": "12.345"}

    resp_500 = server_error(rf.get("/"))
    assert resp_500.status_code == 500
    body = resp_500.content.decode()
    assert "MARINA SHOES encountered an unexpected server error" in body
    assert "Traceback" not in body
    assert "SECRET_KEY" not in body


@pytest.mark.django_db
def test_reset_fresh_data_view_rbac_and_settings_sync(client, owner_user, billing_user):
    cust = Customer.objects.create(name="Temp Demo Customer", phone="99001122")
    cat = Category.objects.create(name="Temp Cat")
    prod = Product.objects.create(description="Temp Shoe", style_code="TMP-1", category=cat, units_per_degen=24)
    ProductVariant.objects.create(
        product=prod, sku="TMP-1-BLK", cost_price=Decimal("10.000"), wholesale_price=Decimal("15.000")
    )
    settings_obj = StoreSettings.get_settings()
    settings_obj.fax = "22495391"
    settings_obj.save()

    # Non-owner forbidden
    client.force_login(billing_user)
    resp_forbidden = client.post(reverse("core:reset_fresh_data"), {"confirm_reset": "RESET"})
    assert resp_forbidden.status_code == 403
    assert Customer.objects.filter(pk=cust.pk).exists()

    # Owner with wrong confirmation word does not wipe data
    client.force_login(owner_user)
    resp_bad = client.post(reverse("core:reset_fresh_data"), {"confirm_reset": "NO"})
    assert resp_bad.status_code == 302
    assert Customer.objects.filter(pk=cust.pk).exists()

    # Owner with RESET clears all business data and syncs exact bill image settings
    resp_ok = client.post(reverse("core:reset_fresh_data"), {"confirm_reset": "RESET"})
    assert resp_ok.status_code == 302
    assert Customer.all_objects.count() == 0
    assert Product.all_objects.count() == 0
    assert ProductVariant.all_objects.count() == 0
    settings_obj.refresh_from_db()
    assert settings_obj.fax == ""
    assert settings_obj.phone == "99768427"
    assert settings_obj.secondary_phone == "55870005"
    assert settings_obj.address == "Kuwait - Al-Jazaer Street - Al-Hamidi Bldg."
    assert settings_obj.address_ar == "الكويت - شارع الجزائر - عمارة الحميدي"
    assert owner_user.__class__.objects.filter(pk=owner_user.pk).exists()
