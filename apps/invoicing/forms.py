from django import forms
from django.forms import formset_factory
from apps.core.models import StoreLocation
from apps.customers.models import Customer
from apps.inventory.models import ProductVariant
from apps.payments.forms import CustomerChoiceField
from apps.payments.models import CustomerPayment
from .models import Invoice


class InvoiceCreateForm(forms.Form):
    customer = CustomerChoiceField(queryset=Customer.objects.filter(is_active=True).order_by("name"))
    location = forms.ModelChoiceField(queryset=StoreLocation.objects.filter(is_active=True))
    invoice_type = forms.ChoiceField(choices=Invoice.InvoiceType.choices, initial=Invoice.InvoiceType.CREDIT)
    invoice_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    due_date = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    place_of_supply_state = forms.CharField(
        max_length=10,
        required=False,
        label="Region / Governorate",
        help_text="Leave blank to use customer's governorate/region code.",
    )
    invoice_discount = forms.DecimalField(max_digits=13, decimal_places=3, min_value=0, initial=0, required=False)
    amount_paid = forms.DecimalField(
        max_digits=13,
        decimal_places=3,
        min_value=0,
        required=False,
        label="Amount Paid Now (KD)",
        help_text="Cash Invoice auto-pays full total when left blank; Credit Invoice defaults to 0.000.",
    )
    payment_mode = forms.ChoiceField(choices=CustomerPayment.PaymentMode.choices, required=False, initial=CustomerPayment.PaymentMode.CASH)
    received_by = forms.CharField(max_length=120, required=False, label="Received By")
    salesman_name = forms.CharField(max_length=120, required=False, label="Salesman")
    payment_terms = forms.CharField(
        max_length=100,
        required=False,
        label="Payment Terms",
        widget=forms.TextInput(attrs={"placeholder": "e.g., Cash / Net 30 Days"}),
    )
    lpo_number = forms.CharField(
        max_length=60,
        required=False,
        label="L.P.O. No.",
        widget=forms.TextInput(attrs={"placeholder": "Purchase order no. (optional)"}),
    )
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))
    issue_now = forms.BooleanField(initial=True, required=False, label="Issue immediately (deduct stock & generate invoice #)")


class VariantChoiceField(forms.ModelChoiceField):
    """Display product, model, carton type, available cartons/dozens/pairs, and price per dozen."""

    def label_from_instance(self, obj):
        model_ref = f" [{obj.product.style_code}]" if obj.product.style_code else ""
        return (
            f"{obj.product.description}{model_ref} — {obj.purchase_uom_display} (1 Doz = 12 Pairs) "
            f"| Avail: {obj.available_cartons_equiv} Ctn / {obj.available_dozens} Doz ({obj.current_pairs} Pairs) "
            f"| KD {obj.wholesale_price}/Doz"
        )


class InvoiceLineForm(forms.Form):
    variant = VariantChoiceField(
        queryset=ProductVariant.objects.filter(is_active=True, product__status="ACTIVE")
        .select_related("product", "product__category")
        .with_stock()
        .order_by("product__description", "product__style_code", "sku")
    )
    quantity = forms.IntegerField(min_value=1, label="Dozen Qty", widget=forms.NumberInput(attrs={"min": "1", "placeholder": "1"}))
    unit_price = forms.DecimalField(
        max_digits=13,
        decimal_places=3,
        min_value=0,
        required=False,
        label="Price / Dozen (KD)",
        help_text="Leave blank for automatic wholesale selling price per Dozen.",
    )
    discount_percent = forms.DecimalField(
        max_digits=5,
        decimal_places=2,
        min_value=0,
        max_value=100,
        required=False,
        widget=forms.NumberInput(attrs={"step": "0.01", "min": "0", "max": "100", "placeholder": "0"}),
    )


InvoiceLineFormSet = formset_factory(InvoiceLineForm, extra=1, min_num=1, validate_min=True)
