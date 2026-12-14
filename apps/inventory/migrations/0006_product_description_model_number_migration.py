from django.db import migrations, models
import django.db.models.deletion


def migrate_product_names_to_description(apps, schema_editor):
    Product = apps.get_model("inventory", "Product")
    for prod in Product._base_manager.all():
        old_name = (prod.name or "").strip()
        old_desc = (prod.description or "").strip()
        updates = {}
        if old_desc and old_desc != old_name:
            existing_notes = (prod.notes or "").strip()
            updates["notes"] = f"{existing_notes}\n{old_desc}".strip() if existing_notes else old_desc
        new_desc = (old_name or old_desc or f"Product #{prod.pk}")[:255]
        if prod.description != new_desc:
            updates["description"] = new_desc
        if updates:
            Product._base_manager.filter(pk=prod.pk).update(**updates)


def reverse_migrate_description_to_names(apps, schema_editor):
    Product = apps.get_model("inventory", "Product")
    for prod in Product._base_manager.all():
        desc_val = (prod.description or "").strip()
        notes_val = (prod.notes or "").strip()
        Product._base_manager.filter(pk=prod.pk).update(
            name=desc_val[:160],
            description=notes_val,
        )


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0005_stockbalance_pair_quantity_stockmovement_new_pairs_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="product",
            name="notes",
            field=models.TextField(blank=True, verbose_name="Notes"),
        ),
        migrations.AlterField(
            model_name="product",
            name="brand",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="products",
                to="inventory.brand",
            ),
        ),
        migrations.RunPython(migrate_product_names_to_description, reverse_migrate_description_to_names),
        migrations.AlterField(
            model_name="product",
            name="description",
            field=models.CharField(db_index=True, max_length=255, verbose_name="Description"),
        ),
        migrations.RemoveField(
            model_name="product",
            name="name",
        ),
        migrations.AlterField(
            model_name="product",
            name="style_code",
            field=models.CharField(
                blank=True,
                db_index=True,
                help_text="Model or item reference number (e.g., HA-11, HA-02).",
                max_length=50,
                verbose_name="Model Number",
            ),
        ),
        migrations.RemoveConstraint(
            model_name="productvariant",
            name="uniq_active_variant_size_color",
        ),
        migrations.AlterField(
            model_name="productvariant",
            name="color",
            field=models.CharField(blank=True, db_index=True, default="", max_length=50),
        ),
        migrations.AlterField(
            model_name="productvariant",
            name="size",
            field=models.CharField(blank=True, db_index=True, default="", max_length=20),
        ),
        migrations.AlterModelOptions(
            name="product",
            options={"ordering": ["description"]},
        ),
        migrations.AlterModelOptions(
            name="productvariant",
            options={"ordering": ["product__description", "sku"]},
        ),
    ]
