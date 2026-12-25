from decimal import Decimal
from django.core.files.uploadedfile import SimpleUploadedFile
import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from apps.audit.models import AuditLog
from apps.core.models import StoreLocation
from apps.inventory.models import Category, Product, ProductVariant, StockBalance, StockMovement
from apps.inventory.services import (
    InsufficientStockError,
    get_low_stock_variants,
    import_products_from_file,
    record_stock_count,
    record_stock_movement,
    set_variant_stock_levels,
    transfer_stock,
)


@pytest.fixture
def sample_variant(db):
    cat = Category.objects.create(name="Loafers")
    product = Product.objects.create(
        description="Suede Penny Loafer",
        style_code="MS-LP-01",
        category=cat,
        units_per_degen=24,
    )
    return ProductVariant.objects.create(
        product=product,
        sku="MS-LP01-42-TAN",
        barcode="890123456001",
        cost_price=Decimal("15.000"),
        wholesale_price=Decimal("22.000"),
        reorder_level=5,
    )


@pytest.mark.django_db
def test_stock_calculation_from_movements(sample_variant, storekeeper_user, store_settings):
    assert sample_variant.current_stock == 0

    record_stock_movement(
        variant=sample_variant,
        movement_type=StockMovement.MovementType.PURCHASE,
        quantity=20,
        reference="GRN-001",
        user=storekeeper_user,
    )
    record_stock_movement(
        variant=sample_variant,
        movement_type=StockMovement.MovementType.SALE,
        quantity=7,
        reference="INV-001",
        user=storekeeper_user,
    )
    record_stock_movement(
        variant=sample_variant,
        movement_type=StockMovement.MovementType.SALE_RETURN,
        quantity=2,
        reference="RET-001",
        user=storekeeper_user,
    )
    record_stock_movement(
        variant=sample_variant,
        movement_type=StockMovement.MovementType.DAMAGE,
        quantity=1,
        reference="DMG-001",
        user=storekeeper_user,
    )
    record_stock_movement(
        variant=sample_variant,
        movement_type=StockMovement.MovementType.PURCHASE_RETURN,
        quantity=3,
        reference="PRET-001",
        user=storekeeper_user,
    )
    record_stock_movement(
        variant=sample_variant,
        movement_type=StockMovement.MovementType.ADJUSTMENT,
        direction=StockMovement.Direction.IN,
        quantity=4,
        reference="ADJ-001",
        user=storekeeper_user,
    )

    # 20 - 7 + 2 - 1 - 3 + 4 = 15
    assert sample_variant.current_stock == 15
    assert AuditLog.objects.filter(model_name="StockMovement", action=AuditLog.Action.ADJUST).count() == 2


@pytest.mark.django_db
def test_prevent_negative_stock_unless_owner_allows(sample_variant, storekeeper_user, store_settings):
    record_stock_movement(
        variant=sample_variant,
        movement_type=StockMovement.MovementType.PURCHASE,
        quantity=5,
        user=storekeeper_user,
    )

    with pytest.raises(InsufficientStockError):
        record_stock_movement(
            variant=sample_variant,
            movement_type=StockMovement.MovementType.SALE,
            quantity=6,
            user=storekeeper_user,
        )
    assert sample_variant.current_stock == 5

    store_settings.allow_negative_stock = True
    store_settings.save()

    record_stock_movement(
        variant=sample_variant,
        movement_type=StockMovement.MovementType.SALE,
        quantity=6,
        user=storekeeper_user,
    )
    assert sample_variant.current_stock == -1


@pytest.mark.django_db
def test_stock_movement_is_immutable(sample_variant, storekeeper_user, store_settings):
    mv = record_stock_movement(
        variant=sample_variant,
        movement_type=StockMovement.MovementType.PURCHASE,
        quantity=10,
        user=storekeeper_user,
    )
    mv.quantity = 99
    with pytest.raises(ValidationError):
        mv.save()
    with pytest.raises(ValidationError):
        mv.delete()


@pytest.mark.django_db
def test_low_stock_alert_and_soft_delete(sample_variant, storekeeper_user, store_settings):
    # 2 cartons of CTN-2 = 4 dozen (48 pairs) <= reorder_level (5 dozen = 60 pairs)
    record_stock_movement(
        variant=sample_variant,
        movement_type=StockMovement.MovementType.PURCHASE,
        quantity=2,
        user=storekeeper_user,
    )
    assert get_low_stock_variants().filter(pk=sample_variant.pk).exists()

    sample_variant.soft_delete()
    assert not ProductVariant.objects.filter(pk=sample_variant.pk).exists()
    assert ProductVariant.all_objects.filter(pk=sample_variant.pk).exists()


@pytest.mark.django_db
def test_inventory_role_permissions(client, api_client, sample_variant, billing_user, storekeeper_user):
    # Billing staff can read inventory, cannot create/adjust
    client.force_login(billing_user)
    assert client.get(reverse("inventory:product_list")).status_code == 200
    assert client.get(reverse("inventory:product_create")).status_code == 403
    assert client.get(reverse("inventory:stock_movement")).status_code == 403

    api_client.force_authenticate(user=billing_user)
    assert api_client.get("/api/v1/inventory/variants/").status_code == 200
    assert api_client.post("/api/v1/inventory/stock-movements/", {"variant": sample_variant.pk, "movement_type": "PURCHASE", "quantity": 5}).status_code == 403

    # Storekeeper can access and post stock movements
    client.force_login(storekeeper_user)
    assert client.get(reverse("inventory:stock_movement")).status_code == 200
    api_client.force_authenticate(user=storekeeper_user)
    resp = api_client.post(
        "/api/v1/inventory/stock-movements/",
        {"variant": sample_variant.pk, "movement_type": "PURCHASE", "quantity": 5},
    )
    assert resp.status_code == 201
    assert sample_variant.current_stock == 5


@pytest.mark.django_db
def test_multi_location_transfer_stock_count_and_csv_import(sample_variant, storekeeper_user, store_settings):
    main = StoreLocation.get_default()
    warehouse = StoreLocation.objects.create(code="WH1", name="Bhiwandi Warehouse", location_type=StoreLocation.LocationType.WAREHOUSE)

    record_stock_movement(
        variant=sample_variant,
        location=main,
        movement_type=StockMovement.MovementType.OPENING_STOCK,
        quantity=12,
        user=storekeeper_user,
    )
    assert sample_variant.current_stock_at(main) == 12

    transfer_stock(
        from_location=main,
        to_location=warehouse,
        items_data=[{"variant": sample_variant, "quantity": 5}],
        user=storekeeper_user,
    )
    assert sample_variant.current_stock_at(main) == 7
    assert sample_variant.current_stock_at(warehouse) == 5
    assert sample_variant.current_stock == 12
    assert StockBalance.objects.get(variant=sample_variant, location=main).quantity == 7

    # Physical count at main finds 6 instead of 7 -> posts -1 adjustment
    sc = record_stock_count(
        location=main,
        items_data=[{"variant": sample_variant, "counted_quantity": 6}],
        user=storekeeper_user,
    )
    assert sample_variant.current_stock_at(main) == 6
    assert sc.items.first().variance_quantity == -1

    # CSV import creates wholesale product with configurable Units/Degen, auto-generates SKU, and posts opening stock
    csv_bytes = (
        b"Description,Model Number,Category,Units Per Degen,Gender,SKU,Cost,Wholesale,Reorder Level,Opening Stock\n"
        b"Metro Slip-On,HA-88,Loafers,12,MEN,,18.000,24.000,3,8\n"
    )
    res = import_products_from_file(SimpleUploadedFile("catalog.csv", csv_bytes, content_type="text/csv"), user=storekeeper_user)
    assert res["created"] == 1
    imported = ProductVariant.objects.get(product__description="Metro Slip-On")
    assert imported.sku != ""
    assert imported.units_per_degen == 12
    assert imported.current_stock == 8
    assert imported.current_pairs == 96


@pytest.mark.django_db
def test_catalog_import_rejects_corrupted_xlsx_and_negative_prices(storekeeper_user, store_settings):
    bad_xlsx = SimpleUploadedFile("bad.xlsx", b"not-a-zip", content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    with pytest.raises(ValidationError):
        import_products_from_file(bad_xlsx, user=storekeeper_user)

    neg_csv = b"Product,Brand,Category,Size,Color,Cost,Wholesale\nBadShoe,Marina,Loafers,42,Black,-10,50\n"
    with pytest.raises(ValidationError):
        import_products_from_file(SimpleUploadedFile("neg.csv", neg_csv, content_type="text/csv"), user=storekeeper_user)


@pytest.mark.django_db
def test_carton_and_pairs_crud_edit_search_and_configurable_conversion(client, owner_user, storekeeper_user, store_settings):
    store_settings.default_pairs_per_carton = 12
    store_settings.save()

    cat_sandals = Category.objects.create(name="Wholesale Leather Sandals")
    cat_boots = Category.objects.create(name="Winter Boots")
    client.force_login(owner_user)

    # 1. product_create defaults units_per_degen from StoreSettings.default_pairs_per_carton
    get_create = client.get(reverse("inventory:product_create"))
    assert get_create.status_code == 200
    assert get_create.context["form"].fields["units_per_degen"].initial == 12
    for removed_field in ("brand", "initial_size", "initial_color"):
        assert removed_field not in get_create.context["form"].fields
    # category is optional (defaults to "General" when blank) to satisfy both workflows
    assert get_create.context["form"].fields["category"].required is False

    # 2. Creating with Carton=4 and blank Pairs computes 4 * 12 = 48 pairs without double counting
    resp_create = client.post(
        reverse("inventory:product_create"),
        {
            "description": "Cordova Sandal",
            "style_code": "MS-901",
            "category": cat_sandals.pk,
            "gender": Product.Gender.MEN,
            "units_per_degen": "12",
            "status": Product.Status.ACTIVE,
            "initial_sku": "MS-901-TAN",
            "cost_price": "14.000",
            "wholesale_price": "20.000",
            "reorder_level": "2",
            "opening_stock": "4",
            "opening_pairs": "",
        },
    )
    assert resp_create.status_code == 302
    prod = Product.objects.get(style_code="MS-901")
    assert prod.category.name == "Wholesale Leather Sandals"
    var = prod.variants.get(sku="MS-901-TAN")
    assert var.carton_stock == 4
    assert var.pairs_stock == 48
    assert StockMovement.objects.filter(variant=var, movement_type=StockMovement.MovementType.OPENING_STOCK).count() == 1

    # 3. Creating with explicit Carton=3 and Pairs=40 preserves both without multiplying twice
    resp_create_explicit = client.post(
        reverse("inventory:product_create"),
        {
            "description": "Desert Boot",
            "style_code": "MS-902",
            "category": cat_boots.pk,
            "gender": Product.Gender.MEN,
            "units_per_degen": "18",
            "status": Product.Status.ACTIVE,
            "initial_sku": "MS-902-BRN",
            "cost_price": "19.000",
            "wholesale_price": "28.000",
            "reorder_level": "3",
            "opening_stock": "3",
            "opening_pairs": "40",
        },
    )
    assert resp_create_explicit.status_code == 302
    var2 = ProductVariant.objects.get(sku="MS-902-BRN")
    assert var2.carton_stock == 3
    assert var2.pairs_stock == 40

    # 4. Product list table renders requested columns and filters by Description, Model Number, and Category
    list_all = client.get(reverse("inventory:product_list"))
    assert list_all.status_code == 200
    html_all = list_all.content.decode()
    for col in ("Description", "Model Number", "Carton Type", "Quantity (Cartons)", "Total Dozens", "Total Pairs"):
        assert col in html_all
    assert "Product Name" not in html_all

    # Category search still works for existing/imported categorized products
    prod.category = cat_sandals
    prod.save(update_fields=["category"])
    list_by_cat = client.get(reverse("inventory:product_list") + "?q=Wholesale Leather Sandals")
    html_cat = list_by_cat.content.decode()
    assert "Cordova Sandal" in html_cat
    assert "Desert Boot" not in html_cat

    # 5. Editing Product updates Description, Model Number, Carton, and Pairs via audited StockMovement
    client.force_login(storekeeper_user)
    resp_prod_edit = client.post(
        reverse("inventory:product_edit", args=[prod.pk]),
        {
            "description": "Cordova Sandal V2",
            "style_code": "MS-901-R",
            "category": cat_sandals.pk,
            "gender": Product.Gender.MEN,
            "units_per_degen": "12",
            "status": Product.Status.ACTIVE,
            "carton_stock": "7",
            "pairs_stock": "80",
        },
    )
    assert resp_prod_edit.status_code == 302
    prod.refresh_from_db()
    assert prod.description == "Cordova Sandal V2"
    assert prod.style_code == "MS-901-R"
    assert var.carton_stock == 7
    assert var.pairs_stock == 80

    # 6. Editing Variant updates Model Number, Carton, and Pairs cleanly and rejects negative quantities
    resp_var_edit = client.post(
        reverse("inventory:variant_edit", args=[var.pk]),
        {
            "model_no": "MS-901-FINAL",
            "sku": "MS-901-TAN",
            "barcode": "",
            "cost_price": "14.000",
            "wholesale_price": "20.000",
            "reorder_level": "2",
            "is_active": "on",
            "carton_stock": "5",
            "pairs_stock": "62",
        },
    )
    assert resp_var_edit.status_code == 302
    prod.refresh_from_db()
    assert prod.style_code == "MS-901-FINAL"
    assert var.carton_stock == 5
    assert var.pairs_stock == 62

    bad_neg = client.post(
        reverse("inventory:variant_edit", args=[var.pk]),
        {
            "model_no": "MS-901-FINAL",
            "sku": "MS-901-TAN",
            "barcode": "",
            "cost_price": "14.000",
            "wholesale_price": "20.000",
            "reorder_level": "2",
            "is_active": "on",
            "carton_stock": "-1",
            "pairs_stock": "62",
        },
    )
    assert bad_neg.status_code == 200
    assert var.carton_stock == 5


@pytest.mark.django_db
def test_stock_movement_loose_pairs_and_negative_protection(client, sample_variant, storekeeper_user, store_settings):
    client.force_login(storekeeper_user)
    loc = StoreLocation.get_default()
    record_stock_movement(
        variant=sample_variant,
        location=loc,
        movement_type=StockMovement.MovementType.OPENING_STOCK,
        quantity=2,
        user=storekeeper_user,
    )
    assert sample_variant.carton_stock == 2
    assert sample_variant.pairs_stock == 48

    # Loose-pair OUT adjustment (0 Carton, 8 Pairs) succeeds without Carton >= 1
    resp_loose = client.post(
        reverse("inventory:stock_movement"),
        {
            "location": loc.pk,
            "variant": sample_variant.pk,
            "movement_type": StockMovement.MovementType.ADJUSTMENT,
            "direction": StockMovement.Direction.OUT,
            "quantity": "0",
            "pair_quantity": "8",
            "reason": "Sample loose pairs issued",
        },
    )
    assert resp_loose.status_code == 302
    assert sample_variant.carton_stock == 2
    assert sample_variant.pairs_stock == 40

    # Zero Carton and Zero Pairs is rejected by form validation
    resp_zero = client.post(
        reverse("inventory:stock_movement"),
        {
            "location": loc.pk,
            "variant": sample_variant.pk,
            "movement_type": StockMovement.MovementType.ADJUSTMENT,
            "direction": StockMovement.Direction.OUT,
            "quantity": "0",
            "pair_quantity": "0",
        },
    )
    assert resp_zero.status_code == 200

    # Direct service helper and loose-pair sale reject negative resulting stock
    with pytest.raises(ValidationError):
        set_variant_stock_levels(
            variant=sample_variant,
            target_cartons=2,
            target_pairs=-5,
            user=storekeeper_user,
            location=loc,
        )
    with pytest.raises(InsufficientStockError):
        record_stock_movement(
            variant=sample_variant,
            location=loc,
            movement_type=StockMovement.MovementType.SALE,
            quantity=0,
            pair_quantity=50,
            user=storekeeper_user,
        )
    assert sample_variant.pairs_stock == 40


@pytest.mark.django_db
def test_inventory_variant_lifecycle_safe_redirects_and_atomic_rollback(
    client, sample_variant, storekeeper_user, store_settings, monkeypatch
):
    from django.utils import translation
    from apps.inventory import views as inv_views

    client.force_login(storekeeper_user)
    prod = sample_variant.product

    # 1. VariantCreateView POST creates second variant with configurable pairs & opening stock
    resp_add = client.post(
        reverse("inventory:variant_create", args=[prod.pk]),
        {
            "model_no": prod.style_code,
            "sku": "MS-LP01-43-BLK",
            "barcode": "",
            "cost_price": "15.000",
            "wholesale_price": "22.000",
            "reorder_level": "4",
            "is_active": "on",
            "carton_stock": "0",
            "pairs_stock": "10",
        },
    )
    assert resp_add.status_code == 302
    v2 = ProductVariant.objects.get(sku="MS-LP01-43-BLK")
    assert v2.carton_stock == 0
    assert v2.pairs_stock == 10

    # Loose-pair stock count on LowStockListView counts (0 Carton, 10 Pairs) as low stock (not out of stock)
    resp_low = client.get(reverse("inventory:low_stock"))
    assert resp_low.status_code == 200
    assert resp_low.context["low_count"] >= 1
    assert v2 not in ProductVariant.objects.out_of_stock()

    # 2. Simulated InsufficientStockError inside ProductUpdateView / VariantUpdateView rolls back cleanly without TransactionManagementError (500)
    def _boom(*args, **kwargs):
        raise InsufficientStockError("Simulated negative stock block")

    monkeypatch.setattr(inv_views, "set_variant_stock_levels", _boom)

    orig_price = v2.wholesale_price
    resp_v_err = client.post(
        reverse("inventory:variant_edit", args=[v2.pk]),
        {
            "model_no": prod.style_code,
            "sku": "MS-LP01-43-BLK",
            "barcode": "",
            "cost_price": "15.000",
            "wholesale_price": "99.000",
            "reorder_level": "4",
            "is_active": "on",
            "carton_stock": "5",
            "pairs_stock": "120",
        },
    )
    assert resp_v_err.status_code == 200
    v2.refresh_from_db()
    assert v2.wholesale_price == orig_price

    # Make prod single-variant via delete of v2 (and test safe GET redirects instead of 405)
    assert client.get(reverse("inventory:variant_create", args=[prod.pk])).status_code == 302
    assert client.get(reverse("inventory:variant_delete", args=[v2.pk])).status_code == 302
    assert client.get(reverse("inventory:product_delete", args=[prod.pk])).status_code == 302

    assert client.post(reverse("inventory:variant_delete", args=[v2.pk])).status_code == 302
    assert not ProductVariant.objects.filter(pk=v2.pk).exists()

    orig_desc = prod.description
    resp_p_err = client.post(
        reverse("inventory:product_edit", args=[prod.pk]),
        {
            "description": "ChangedProdShouldRollback",
            "style_code": prod.style_code,
            "category": prod.category_id,
            "gender": prod.gender,
            "units_per_degen": str(prod.units_per_degen),
            "status": prod.status,
            "carton_stock": "9",
            "pairs_stock": "216",
        },
    )
    assert resp_p_err.status_code == 200
    prod.refresh_from_db()
    assert prod.description == orig_desc

    # 3. Verify key routes render cleanly in Arabic ('ar' RTL) mode too
    translation.activate("ar")
    try:
        assert client.get(reverse("inventory:product_list")).status_code == 200
        assert client.get(reverse("inventory:product_detail", args=[prod.pk])).status_code == 200
        assert client.get(reverse("dashboard:home")).status_code == 200
    finally:
        translation.deactivate()

    # 4. Product soft delete POST archives product cleanly
    assert client.post(reverse("inventory:product_delete", args=[prod.pk])).status_code == 302
    assert not Product.objects.filter(pk=prod.pk).exists()


@pytest.mark.django_db
def test_arabic_and_punctuation_sku_generation_and_long_description(db):
    cat = Category.objects.create(name="Arabic Footwear")
    arabic_prod = Product.objects.create(
        description="حذاء جلدي فاخر للمناسبات الرسمية",
        style_code="---",
        category=cat,
        units_per_degen=24,
    )
    arabic_var = ProductVariant.objects.create(
        product=arabic_prod,
        cost_price=Decimal("10.000"),
        wholesale_price=Decimal("15.000"),
    )
    assert arabic_var.sku == "ITEM"
    assert arabic_prod.name == arabic_prod.description

    long_desc = "حذاء جلدي فاخر للمناسبات الرسمية " + ("A" * 200)
    assert len(long_desc) <= 255
    prod = Product.objects.create(
        description=long_desc[:255],
        style_code="---",
        category=cat,
        units_per_degen=24,
    )
    var = ProductVariant.objects.create(
        product=prod,
        cost_price=Decimal("10.000"),
        wholesale_price=Decimal("15.000"),
    )
    assert var.sku == "AAAAAA"
    assert prod.name == prod.description
