from decimal import Decimal
from django.db import migrations, models


def backfill_item_discounts(apps, schema_editor):
    InvoiceItem = apps.get_model("invoicing", "InvoiceItem")
    for item in InvoiceItem.objects.select_related("invoice").all():
        inv = item.invoice
        gross = Decimal(item.quantity or 0) * Decimal(item.unit_price or 0)
        if inv and Decimal(inv.invoice_discount or 0) == Decimal("0.000") and Decimal(item.discount_amount or 0) > Decimal("0.000"):
            disc = Decimal(item.discount_amount)
            pct = ((disc / gross) * Decimal("100.00")).quantize(Decimal("0.01")) if gross > 0 else Decimal("0.00")
            InvoiceItem.objects.filter(pk=item.pk).update(
                item_discount_amount=disc,
                discount_percent=pct,
            )


class Migration(migrations.Migration):

    dependencies = [
        ("invoicing", "0005_remove_creditnote_cgst_total_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="invoice",
            name="lpo_number",
            field=models.CharField(blank=True, max_length=60, verbose_name="L.P.O. No."),
        ),
        migrations.AddField(
            model_name="invoice",
            name="payment_terms",
            field=models.CharField(blank=True, max_length=100, verbose_name="Payment Terms"),
        ),
        migrations.AddField(
            model_name="invoiceitem",
            name="discount_percent",
            field=models.DecimalField(decimal_places=2, default=Decimal("0.00"), max_digits=5),
        ),
        migrations.AddField(
            model_name="invoiceitem",
            name="item_discount_amount",
            field=models.DecimalField(decimal_places=3, default=Decimal("0.000"), max_digits=13),
        ),
        migrations.AlterField(
            model_name="invoiceitem",
            name="description",
            field=models.CharField(max_length=255),
        ),
        migrations.AlterField(
            model_name="invoiceitem",
            name="model_no",
            field=models.CharField(blank=True, max_length=64, verbose_name="Model No."),
        ),
        migrations.RunPython(backfill_item_discounts, migrations.RunPython.noop),
    ]
