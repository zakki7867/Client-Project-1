from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0007_storesettings_default_pairs_per_carton"),
    ]

    operations = [
        migrations.AddField(
            model_name="storesettings",
            name="address_ar",
            field=models.TextField(
                blank=True,
                default="الكويت - شارع الجزائر - عمارة الحميدي",
                verbose_name="Address (Arabic)",
            ),
        ),
        migrations.AddField(
            model_name="storesettings",
            name="fax",
            field=models.CharField(blank=True, default="22495391", max_length=40, verbose_name="Tel / Fax"),
        ),
        migrations.AddField(
            model_name="storesettings",
            name="return_notice",
            field=models.CharField(
                blank=True,
                default="GOODS ONCE SOLD WILL NOT BE TAKEN BACK OR EXCHANGED.",
                max_length=255,
                verbose_name="Return / Exchange Notice (English)",
            ),
        ),
        migrations.AddField(
            model_name="storesettings",
            name="return_notice_ar",
            field=models.CharField(
                blank=True,
                default="البضاعة المباعة لا ترد ولا تستبدل",
                max_length=255,
                verbose_name="Return / Exchange Notice (Arabic)",
            ),
        ),
        migrations.AddField(
            model_name="storesettings",
            name="secondary_phone",
            field=models.CharField(blank=True, default="55870005", max_length=40, verbose_name="Secondary Phone"),
        ),
        migrations.AddField(
            model_name="storesettings",
            name="store_name_ar",
            field=models.CharField(blank=True, default="مارينا شوز", max_length=150, verbose_name="Store Name (Arabic)"),
        ),
        migrations.AddField(
            model_name="storesettings",
            name="tagline_ar",
            field=models.CharField(
                blank=True,
                default="لبيع كافة أنواع الأحذية (جملة ومفرق)",
                max_length=200,
                verbose_name="Tagline (Arabic)",
            ),
        ),
        migrations.AlterField(
            model_name="storesettings",
            name="address",
            field=models.TextField(
                blank=True,
                default="Kuwait - Al-Jazaer Street - Al-Hamidi Bldg.",
                verbose_name="Address (English)",
            ),
        ),
        migrations.AlterField(
            model_name="storesettings",
            name="phone",
            field=models.CharField(blank=True, default="99768427", max_length=40, verbose_name="Primary Phone / Mobile"),
        ),
        migrations.AlterField(
            model_name="storesettings",
            name="store_name",
            field=models.CharField(default="MARINA SHOES", max_length=150, verbose_name="Store Name (English)"),
        ),
        migrations.AlterField(
            model_name="storesettings",
            name="tagline",
            field=models.CharField(
                blank=True,
                default="Sales All Kinds of Shoes (Wholesale & Retails)",
                max_length=200,
                verbose_name="Tagline (English)",
            ),
        ),
    ]
