import uuid
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import DetailView, ListView

from apps.accounts.models import User
from apps.accounts.permissions import RoleRequiredMixin
from apps.core.models import StoreLocation
from apps.inventory.services import InsufficientStockError
from .forms import InvoiceCreateForm, InvoiceLineFormSet
from .models import CreditNote, Invoice
from .services import (
    CreditLimitExceededError,
    cancel_invoice,
    create_invoice,
    issue_invoice,
    render_invoice_pdf_bytes,
    update_draft_invoice,
)

INVOICE_ROLES = (User.Role.OWNER, User.Role.MANAGER, User.Role.BILLING_STAFF)
INVOICE_ADMIN_ROLES = (User.Role.OWNER, User.Role.MANAGER)


class InvoiceListView(RoleRequiredMixin, ListView):
    allowed_roles = INVOICE_ROLES
    model = Invoice
    template_name = "invoicing/invoice_list.html"
    context_object_name = "invoices"
    paginate_by = 25

    def get_queryset(self):
        qs = Invoice.objects.select_related("customer", "created_by").all()
        q = self.request.GET.get("q", "").strip()
        status_filter = self.request.GET.get("status", "").strip()
        inv_type = self.request.GET.get("type", "").strip()
        if q:
            qs = qs.filter(
                Q(invoice_number__icontains=q)
                | Q(lpo_number__icontains=q)
                | Q(customer__customer_code__icontains=q)
                | Q(customer__name__icontains=q)
                | Q(customer__phone__icontains=q)
            )
        if status_filter:
            qs = qs.filter(status=status_filter)
        if inv_type in (Invoice.InvoiceType.CASH, Invoice.InvoiceType.CREDIT):
            qs = qs.filter(invoice_type=inv_type)
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["statuses"] = Invoice.Status.choices
        ctx["invoice_types"] = Invoice.InvoiceType.choices
        return ctx


class InvoiceCreateView(RoleRequiredMixin, View):
    allowed_roles = INVOICE_ROLES
    template_name = "invoicing/invoice_form.html"

    def get(self, request):
        submission_token = uuid.uuid4().hex
        form = InvoiceCreateForm(
            initial={
                "invoice_date": timezone.localdate(),
                "issue_now": True,
                "location": StoreLocation.get_default().pk,
                "invoice_type": Invoice.InvoiceType.CREDIT,
                "salesman_name": request.user.get_full_name() or request.user.username,
            }
        )
        formset = InvoiceLineFormSet(prefix="items")
        return render(
            request,
            self.template_name,
            {"form": form, "formset": formset, "submission_token": submission_token},
        )

    def post(self, request):
        posted_token = request.POST.get("submission_token", "").strip()
        used_tokens = request.session.get("used_invoice_tokens", [])
        if posted_token and posted_token in used_tokens:
            messages.warning(request, "Duplicate invoice submission prevented.")
            return redirect("invoicing:invoice_list")

        form = InvoiceCreateForm(request.POST)
        formset = InvoiceLineFormSet(request.POST, prefix="items")
        override = bool(request.POST.get("override_credit_limit")) and request.user.has_any_role(*INVOICE_ADMIN_ROLES)

        if form.is_valid() and formset.is_valid():
            items = [
                {
                    "variant": f.cleaned_data["variant"],
                    "quantity": f.cleaned_data["quantity"],
                    "unit_price": f.cleaned_data.get("unit_price"),
                    "discount_percent": f.cleaned_data.get("discount_percent") or 0,
                }
                for f in formset
                if f.cleaned_data
            ]
            cd = form.cleaned_data
            try:
                inv = create_invoice(
                    customer=cd["customer"],
                    location=cd["location"],
                    invoice_type=cd["invoice_type"],
                    invoice_discount=cd.get("invoice_discount") or 0,
                    invoice_date=cd["invoice_date"],
                    due_date=cd.get("due_date"),
                    place_of_supply_state=cd.get("place_of_supply_state") or None,
                    amount_paid=cd.get("amount_paid"),
                    payment_mode=cd.get("payment_mode") or "CASH",
                    received_by=cd.get("received_by", ""),
                    salesman_name=cd.get("salesman_name", ""),
                    payment_terms=cd.get("payment_terms", ""),
                    lpo_number=cd.get("lpo_number", ""),
                    notes=cd.get("notes", ""),
                    items_data=items,
                    issue_now=cd.get("issue_now", True),
                    override_credit_limit=override,
                    enforce_price_permission=True,
                    user=request.user,
                    request=request,
                )
                if posted_token:
                    used_tokens.append(posted_token)
                    request.session["used_invoice_tokens"] = used_tokens[-20:]
                messages.success(request, f"Wholesale invoice {inv} saved.")
                if request.POST.get("print_after_save") == "1":
                    fmt = "80mm" if request.POST.get("print_format") == "80mm" else "a4"
                    return redirect(f"{reverse('invoicing:invoice_print', args=[inv.pk])}?format={fmt}&autoprint=1")
                return redirect("invoicing:invoice_detail", pk=inv.pk)
            except (InsufficientStockError, CreditLimitExceededError, ValidationError) as exc:
                form.add_error(None, str(exc))
        return render(
            request,
            self.template_name,
            {"form": form, "formset": formset, "submission_token": posted_token or uuid.uuid4().hex},
        )


class InvoiceDraftEditView(RoleRequiredMixin, View):
    """Edit a DRAFT wholesale invoice before it is issued."""

    allowed_roles = INVOICE_ROLES
    template_name = "invoicing/invoice_form.html"

    def get(self, request, pk):
        invoice = get_object_or_404(Invoice.objects.prefetch_related("items"), pk=pk)
        if invoice.status != Invoice.Status.DRAFT:
            messages.error(request, "Only draft invoices can be edited directly.")
            return redirect("invoicing:invoice_detail", pk=invoice.pk)
        form = InvoiceCreateForm(
            initial={
                "customer": invoice.customer_id,
                "location": invoice.location_id or StoreLocation.get_default().pk,
                "invoice_type": invoice.invoice_type,
                "invoice_date": invoice.invoice_date,
                "due_date": invoice.due_date,
                "place_of_supply_state": invoice.place_of_supply_state,
                "invoice_discount": invoice.invoice_discount,
                "received_by": invoice.received_by,
                "salesman_name": invoice.salesman_name,
                "payment_terms": invoice.payment_terms,
                "lpo_number": invoice.lpo_number,
                "notes": invoice.notes,
                "issue_now": False,
            }
        )
        initial_lines = [
            {
                "variant": it.variant_id,
                "quantity": it.quantity,
                "unit_price": it.unit_price,
                "discount_percent": it.effective_discount_percent,
            }
            for it in invoice.items.all()
        ]
        formset = InvoiceLineFormSet(prefix="items", initial=initial_lines)
        return render(request, self.template_name, {"form": form, "formset": formset, "editing_invoice": invoice})

    def post(self, request, pk):
        invoice = get_object_or_404(Invoice, pk=pk)
        form = InvoiceCreateForm(request.POST)
        formset = InvoiceLineFormSet(request.POST, prefix="items")
        if form.is_valid() and formset.is_valid():
            cd = form.cleaned_data
            items = [
                {
                    "variant": f.cleaned_data["variant"],
                    "quantity": f.cleaned_data["quantity"],
                    "unit_price": f.cleaned_data.get("unit_price"),
                    "discount_percent": f.cleaned_data.get("discount_percent") or 0,
                }
                for f in formset
                if f.cleaned_data
            ]
            try:
                update_draft_invoice(
                    invoice=invoice,
                    items_data=items,
                    user=request.user,
                    customer=cd["customer"],
                    location=cd["location"],
                    invoice_date=cd["invoice_date"],
                    invoice_discount=cd.get("invoice_discount") or 0,
                    invoice_type=cd["invoice_type"],
                    due_date=cd.get("due_date"),
                    received_by=cd.get("received_by", ""),
                    salesman_name=cd.get("salesman_name", ""),
                    payment_terms=cd.get("payment_terms", ""),
                    lpo_number=cd.get("lpo_number", ""),
                    notes=cd.get("notes", ""),
                    enforce_price_permission=True,
                )
                if cd.get("issue_now"):
                    override = bool(request.POST.get("override_credit_limit")) and request.user.has_any_role(*INVOICE_ADMIN_ROLES)
                    issue_invoice(
                        invoice=invoice,
                        user=request.user,
                        override_credit_limit=override,
                        amount_paid=cd.get("amount_paid"),
                        payment_mode=cd.get("payment_mode") or "CASH",
                        request=request,
                    )
                messages.success(request, f"Invoice {invoice} updated.")
                if request.POST.get("print_after_save") == "1":
                    fmt = "80mm" if request.POST.get("print_format") == "80mm" else "a4"
                    return redirect(f"{reverse('invoicing:invoice_print', args=[invoice.pk])}?format={fmt}&autoprint=1")
                return redirect("invoicing:invoice_detail", pk=invoice.pk)
            except (InsufficientStockError, CreditLimitExceededError, ValidationError) as exc:
                form.add_error(None, str(exc))
        return render(request, self.template_name, {"form": form, "formset": formset, "editing_invoice": invoice})


class InvoiceSignView(RoleRequiredMixin, View):
    """Capture optional customer acknowledgment details and touchscreen digital signature."""

    allowed_roles = INVOICE_ROLES

    def post(self, request, pk):
        invoice = get_object_or_404(Invoice, pk=pk)
        received_by = request.POST.get("received_by", "").strip()
        salesman_name = request.POST.get("salesman_name", "").strip()
        sig = request.POST.get("customer_signature", "").strip()
        update_fields = []
        if received_by:
            invoice.received_by = received_by
            update_fields.append("received_by")
        if salesman_name:
            invoice.salesman_name = salesman_name
            update_fields.append("salesman_name")
        if sig.startswith("data:image/png;base64,") and len(sig) < 200_000:
            invoice.customer_signature = sig
            update_fields.append("customer_signature")
        if update_fields:
            update_fields.append("updated_at")
            invoice.save(update_fields=update_fields)
            messages.success(request, "Customer acknowledgment and signature updated.")
        return redirect("invoicing:invoice_detail", pk=invoice.pk)


class InvoiceDetailView(RoleRequiredMixin, DetailView):
    allowed_roles = INVOICE_ROLES
    model = Invoice
    template_name = "invoicing/invoice_detail.html"
    context_object_name = "invoice"

    def get_queryset(self):
        return Invoice.objects.select_related("customer", "sales_order", "created_by").prefetch_related(
            "items__variant__product__category",
            "credit_notes",
            "payment_allocations__payment",
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        abs_url = self.request.build_absolute_uri(self.request.path)
        ctx["whatsapp_url"] = self.object.get_whatsapp_url(abs_url)
        unallocated_adv = sum(
            p.unallocated_amount
            for p in self.object.customer.customer_payments.filter(is_reversed=False)
        )
        ctx["customer_unallocated_advance"] = unallocated_adv
        return ctx


class InvoiceApplyAdvanceView(RoleRequiredMixin, View):
    allowed_roles = INVOICE_ROLES

    def post(self, request, pk):
        from apps.payments.services import apply_customer_advance

        invoice = get_object_or_404(Invoice, pk=pk)
        try:
            applied = apply_customer_advance(customer=invoice.customer, invoice=invoice, user=request.user, request=request)
            if applied > 0:
                messages.success(request, f"Applied advance of {applied} to {invoice.invoice_number}.")
            else:
                messages.info(request, "No unallocated advance available to apply.")
        except ValidationError as exc:
            messages.error(request, str(exc))
        return redirect("invoicing:invoice_detail", pk=invoice.pk)


class InvoiceIssueView(RoleRequiredMixin, View):
    allowed_roles = INVOICE_ROLES

    def post(self, request, pk):
        invoice = get_object_or_404(Invoice, pk=pk)
        override = bool(request.POST.get("override_credit_limit")) and request.user.has_any_role(*INVOICE_ADMIN_ROLES)
        try:
            issue_invoice(invoice=invoice, user=request.user, override_credit_limit=override, request=request)
            messages.success(request, f"Invoice {invoice.invoice_number} issued.")
        except (InsufficientStockError, CreditLimitExceededError, ValidationError) as exc:
            messages.error(request, str(exc))
        return redirect("invoicing:invoice_detail", pk=invoice.pk)


class InvoiceCancelView(RoleRequiredMixin, View):
    allowed_roles = INVOICE_ADMIN_ROLES

    def post(self, request, pk):
        invoice = get_object_or_404(Invoice, pk=pk)
        reason = request.POST.get("cancel_reason", "").strip()
        try:
            cancel_invoice(invoice=invoice, user=request.user, reason=reason, request=request)
            messages.success(request, f"Invoice {invoice.invoice_number or invoice.pk} cancelled and stock restored.")
        except ValidationError as exc:
            messages.error(request, str(exc))
        return redirect("invoicing:invoice_detail", pk=invoice.pk)


class InvoicePrintView(RoleRequiredMixin, DetailView):
    allowed_roles = INVOICE_ROLES
    model = Invoice
    template_name = "invoicing/invoice_print.html"
    context_object_name = "invoice"

    def get_queryset(self):
        return Invoice.objects.select_related("customer", "created_by").prefetch_related(
            "items__variant__product__category",
            "payment_allocations__payment",
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        fmt = self.request.GET.get("format", "a4").lower()
        ctx["print_format"] = "80mm" if fmt == "80mm" else "a4"
        ctx["autoprint"] = self.request.GET.get("autoprint") == "1"
        return ctx


class InvoicePDFView(RoleRequiredMixin, View):
    allowed_roles = INVOICE_ROLES

    def get(self, request, pk):
        invoice = get_object_or_404(
            Invoice.objects.select_related("customer").prefetch_related("items__variant__product"),
            pk=pk,
        )
        try:
            pdf_bytes = render_invoice_pdf_bytes(invoice)
        except RuntimeError as exc:
            messages.error(request, str(exc))
            return redirect("invoicing:invoice_print", pk=invoice.pk)
        filename = (invoice.invoice_number or f"invoice-{invoice.pk}").replace("/", "-") + ".pdf"
        resp = HttpResponse(pdf_bytes, content_type="application/pdf")
        resp["Content-Disposition"] = f'attachment; filename="{filename}"'
        return resp


class CreditNoteListView(RoleRequiredMixin, ListView):
    allowed_roles = INVOICE_ROLES
    model = CreditNote
    template_name = "invoicing/credit_note_list.html"
    context_object_name = "credit_notes"
    paginate_by = 25

    def get_queryset(self):
        return CreditNote.objects.select_related("invoice", "customer", "created_by").all()
