from django import forms
from .models import Customer


class CustomerForm(forms.ModelForm):
    class Meta:
        model = Customer
        fields = [
            "customer_code",
            "name",
            "phone",
            "whatsapp_number",
            "email",
            "state_code",
            "city",
            "address",
            "shipping_address",
            "credit_limit",
            "payment_terms_days",
            "opening_balance",
            "notes",
            "is_active",
        ]
        widgets = {
            "address": forms.Textarea(attrs={"rows": 2}),
            "shipping_address": forms.Textarea(attrs={"rows": 2}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }


class CustomerImportForm(forms.Form):
    DUPLICATE_MODES = [
        ("update", "Create new customers & update existing balance/details"),
        ("skip_existing", "Only add NEW customers (skip existing)"),
    ]
    file = forms.FileField(
        label="Customer Excel / CSV File",
        help_text="Upload .xlsx or .csv containing at least Customer Name and Balance (Phone, Address, Customer No., Credit Limit, Notes are optional).",
    )
    duplicate_mode = forms.ChoiceField(
        choices=DUPLICATE_MODES,
        initial="update",
        required=False,
        label="If Customer Already Exists",
    )
