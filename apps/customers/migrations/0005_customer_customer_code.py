from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("customers", "0004_remove_customer_customers_c_name_afb07f_idx_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="customer",
            name="customer_code",
            field=models.CharField(
                blank=True,
                db_index=True,
                help_text="Optional customer number / account reference shown on invoices.",
                max_length=40,
                verbose_name="Customer No.",
            ),
        ),
    ]
