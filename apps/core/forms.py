from django import forms
from .models import StoreLocation, StoreSettings


class StoreSettingsForm(forms.ModelForm):
    class Meta:
        model = StoreSettings
        fields = [
            "store_name",
            "store_name_ar",
            "tagline",
            "tagline_ar",
            "state_code",
            "phone",
            "secondary_phone",
            "fax",
            "email",
            "address",
            "address_ar",
            "currency_code",
            "currency_symbol",
            "allow_negative_stock",
            "financial_year_start_month",
            "invoice_prefix",
            "invoice_number_format",
            "invoice_terms",
            "return_notice",
            "return_notice_ar",
            "default_credit_days",
            "default_pairs_per_carton",
        ]
        widgets = {
            "address": forms.Textarea(attrs={"rows": 2}),
            "address_ar": forms.Textarea(attrs={"rows": 2, "dir": "rtl"}),
            "store_name_ar": forms.TextInput(attrs={"dir": "rtl"}),
            "tagline_ar": forms.TextInput(attrs={"dir": "rtl"}),
            "return_notice_ar": forms.TextInput(attrs={"dir": "rtl"}),
            "invoice_terms": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["default_pairs_per_carton"].required = False

    def clean_default_pairs_per_carton(self):
        val = self.cleaned_data.get("default_pairs_per_carton")
        if val is None:
            return getattr(self.instance, "default_pairs_per_carton", None) or 24
        return val


class StoreLocationForm(forms.ModelForm):
    class Meta:
        model = StoreLocation
        fields = ["code", "name", "location_type", "state_code", "phone", "address", "is_default", "is_active"]
        widgets = {"address": forms.Textarea(attrs={"rows": 2})}
