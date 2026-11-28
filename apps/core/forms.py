from django import forms
from .models import StoreLocation, StoreSettings


class StoreSettingsForm(forms.ModelForm):
    class Meta:
        model = StoreSettings
        fields = [
            "store_name",
            "tagline",
            "state_code",
            "address",
            "phone",
            "email",
            "currency_code",
            "currency_symbol",
            "allow_negative_stock",
            "financial_year_start_month",
            "invoice_prefix",
            "invoice_number_format",
            "invoice_terms",
            "default_credit_days",
            "default_pairs_per_carton",
        ]
        widgets = {
            "address": forms.Textarea(attrs={"rows": 2}),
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
