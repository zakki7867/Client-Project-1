from django import forms
from apps.customers.models import Customer
from apps.invoicing.models import Invoice
from .models import CustomerPayment


class InvoiceChoiceField(forms.ModelChoiceField):
    """Display invoice number, customer name, total, and paid amount with zero extra queries."""

    def label_from_instance(self, obj):
        return f"{obj.invoice_number or obj.pk} — {obj.customer.name} (Total: KD {obj.grand_total}, Paid: KD {obj.amount_paid})"


class CustomerChoiceField(forms.ModelChoiceField):
    """Display customer name, code, and phone so search works on all three."""

    def label_from_instance(self, obj):
        parts = [obj.name]
        if obj.customer_code:
            parts.append(f"({obj.customer_code})")
        if obj.phone:
            parts.append(f"· {obj.phone}")
        return " ".join(parts)


class CustomerPaymentForm(forms.Form):
    customer = CustomerChoiceField(queryset=Customer.objects.filter(is_active=True).order_by("name"))
    invoice = InvoiceChoiceField(
        queryset=Invoice.objects.filter(status__in=[Invoice.Status.ISSUED, Invoice.Status.PARTIAL])
        .select_related("customer")
        .order_by("-invoice_date", "-id"),
        required=False,
        help_text="Optional: search & select an invoice, or leave blank to auto-allocate oldest open invoices.",
    )
    payment_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    amount = forms.DecimalField(
        max_digits=13,
        decimal_places=3,
        min_value=0.001,
        widget=forms.NumberInput(attrs={"step": "0.001", "min": "0.001", "placeholder": "0.000"}),
    )
    payment_mode = forms.ChoiceField(choices=CustomerPayment.PaymentMode.choices)
    is_advance = forms.BooleanField(required=False, label="Keep as unallocated customer advance")
    reference_no = forms.CharField(max_length=80, required=False)
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))
