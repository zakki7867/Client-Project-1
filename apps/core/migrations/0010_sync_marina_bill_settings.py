"""Sync existing StoreSettings row to match the current Marina Shoes bill image."""

from django.db import migrations


def sync_marina_bill_settings(apps, schema_editor):
    StoreSettings = apps.get_model("core", "StoreSettings")
    obj, _ = StoreSettings.objects.get_or_create(pk=1)
    obj.store_name = "MARINA SHOES"
    obj.store_name_ar = "مارينا شوز"
    obj.tagline = "Sales All Kinds of Shoes (Wholesale & Retails)"
    obj.tagline_ar = "لبيع كافة أنواع الأحذية (جملة ومفرق)"
    obj.address = "Kuwait - Al-Jazaer Street - Al-Hamidi Bldg."
    obj.address_ar = "الكويت - شارع الجزائر - عمارة الحميدي"
    obj.phone = "99768427"
    obj.secondary_phone = "55870005"
    obj.fax = ""
    obj.return_notice = "GOODS ONCE SOLD WILL NOT BE TAKEN BACK OR EXCHANGED."
    obj.return_notice_ar = "البضاعة المباعة لا ترد ولا تستبدل"
    obj.currency_code = "KWD"
    obj.currency_symbol = "KD"
    obj.state_code = "KW"
    obj.save()


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0009_alter_storesettings_fax"),
    ]

    operations = [
        migrations.RunPython(sync_marina_bill_settings, noop_reverse),
    ]
