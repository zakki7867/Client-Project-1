from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import quote
from django.contrib import messages
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.views import View
from django.views.generic import CreateView, DetailView, ListView, UpdateView

from apps.accounts.models import User
from apps.accounts.permissions import RoleRequiredMixin
from apps.audit.models import AuditLog
from apps.audit.services import log_audit
from apps.core.models import StoreSettings
from apps.core.utils import money_round
from apps.invoicing.models import Refund
from apps.reports.services import export_csv_response, export_excel_response
from .forms import CustomerForm, CustomerImportForm
from .models import Customer
from .services import import_customers_from_file

CUSTOMER_ROLES = (User.Role.OWNER, User.Role.MANAGER, User.Role.BILLING_STAFF)


class CustomerListView(RoleRequiredMixin, ListView):
    allowed_roles = CUSTOMER_ROLES
    model = Customer
    template_name = "customers/customer_list.html"
    context_object_name = "customers"
    paginate_by = 25

    def get_queryset(self):
        qs = Customer.objects.with_balances()
        q = self.request.GET.get("q", "").strip()
        if q:
            qs = qs.filter(
                Q(customer_code__icontains=q)
                | Q(name__icontains=q)
                | Q(phone__icontains=q)
                | Q(address__icontains=q)
                | Q(city__icontains=q)
            )
        return qs


class CustomerCreateView(RoleRequiredMixin, CreateView):
    allowed_roles = CUSTOMER_ROLES
    model = Customer
    form_class = CustomerForm
    template_name = "customers/customer_form.html"
    success_url = reverse_lazy("customers:customer_list")

    def form_valid(self, form):
        resp = super().form_valid(form)
        log_audit(
            user=self.request.user,
            action=AuditLog.Action.CREATE,
            instance=self.object,
            changes={"name": self.object.name, "phone": self.object.phone},
            request=self.request,
            notes="Created wholesale customer",
        )
        messages.success(self.request, f"Customer '{self.object.name}' added.")
        return resp


class CustomerQuickCreateView(RoleRequiredMixin, View):
    """AJAX quick-create endpoint allowing billing staff to add a new customer directly from POS/Invoice."""

    allowed_roles = CUSTOMER_ROLES

    def post(self, request):
        name = request.POST.get("name", "").strip()
        phone = request.POST.get("phone", "").strip()
        address = request.POST.get("address", "").strip()
        city = request.POST.get("city", "").strip()
        notes = request.POST.get("notes", "").strip()
        if not name or not phone:
            return JsonResponse({"error": "Customer Name and Telephone Number are required."}, status=400)
        customer = Customer.objects.create(
            name=name,
            phone=phone,
            address=address,
            city=city,
            notes=notes,
        )
        log_audit(
            user=request.user,
            action=AuditLog.Action.CREATE,
            instance=customer,
            changes={"name": customer.name, "phone": customer.phone},
            request=request,
            notes="Quick-created customer from billing",
        )
        return JsonResponse(
            {
                "id": customer.pk,
                "name": customer.name,
                "phone": customer.phone,
                "address": customer.address,
                "city": customer.city,
            },
            status=201,
        )


class CustomerUpdateView(RoleRequiredMixin, UpdateView):
    allowed_roles = CUSTOMER_ROLES
    model = Customer
    form_class = CustomerForm
    template_name = "customers/customer_form.html"
    success_url = reverse_lazy("customers:customer_list")

    def form_valid(self, form):
        resp = super().form_valid(form)
        log_audit(
            user=self.request.user,
            action=AuditLog.Action.UPDATE,
            instance=self.object,
            changes={"name": self.object.name, "credit_limit": self.object.credit_limit},
            request=self.request,
            notes="Updated customer",
        )
        return resp


class CustomerDetailView(RoleRequiredMixin, DetailView):
    allowed_roles = CUSTOMER_ROLES
    model = Customer
    template_name = "customers/customer_detail.html"
    context_object_name = "customer"


class CustomerSoftDeleteView(RoleRequiredMixin, View):
    allowed_roles = (User.Role.OWNER, User.Role.MANAGER)

    def post(self, request, pk):
        customer = get_object_or_404(Customer, pk=pk)
        customer.soft_delete()
        log_audit(
            user=request.user,
            action=AuditLog.Action.DELETE,
            instance=customer,
            request=request,
            notes="Soft-deleted customer",
        )
        messages.success(request, f"Customer '{customer.name}' archived.")
        return redirect("customers:customer_list")


def build_customer_statement(customer: Customer, date_from: date | None = None, date_to: date | None = None) -> dict:
    """Build chronological customer account statement with opening/closing balances."""
    all_entries = []
    for inv in customer.invoices.filter(status__in=["ISSUED", "PARTIAL", "PAID"]):
        all_entries.append({
            "date": inv.invoice_date,
            "type": "Invoice",
            "ref": inv.invoice_number or f"INV-{inv.id}",
            "desc": inv.get_invoice_type_display(),
            "debit": money_round(inv.grand_total),
            "credit": Decimal("0.000"),
            "sort": (inv.invoice_date, 1, inv.id),
        })
    for cn in customer.credit_notes.select_related("invoice").all():
        all_entries.append({
            "date": cn.issue_date,
            "type": "Credit Note",
            "ref": cn.credit_note_number,
            "desc": f"Credit Note ({cn.invoice.invoice_number or cn.invoice_id})",
            "debit": Decimal("0.000"),
            "credit": money_round(cn.total_amount),
            "sort": (cn.issue_date, 2, cn.id),
        })
    for ref in Refund.objects.filter(customer=customer):
        all_entries.append({
            "date": ref.refund_date,
            "type": "Refund",
            "ref": ref.refund_number,
            "desc": f"Refund Paid ({ref.get_payment_mode_display()})",
            "debit": money_round(ref.amount),
            "credit": Decimal("0.000"),
            "sort": (ref.refund_date, 3, ref.id),
        })
    for pay in customer.customer_payments.filter(is_reversed=False):
        all_entries.append({
            "date": pay.payment_date,
            "type": "Payment",
            "ref": pay.receipt_number,
            "desc": f"Payment Received ({pay.get_payment_mode_display()})"
            + (f" #{pay.reference_no}" if pay.reference_no else ""),
            "debit": Decimal("0.000"),
            "credit": money_round(pay.amount),
            "sort": (pay.payment_date, 4, pay.id),
        })
    all_entries.sort(key=lambda e: e["sort"])

    period_opening = money_round(customer.opening_balance)
    entries = []
    total_debit = Decimal("0.000")
    total_credit = Decimal("0.000")
    running = period_opening

    for e in all_entries:
        if date_from and e["date"] < date_from:
            period_opening = money_round(period_opening + e["debit"] - e["credit"])
            running = period_opening
            continue
        if date_to and e["date"] > date_to:
            continue
        running = money_round(running + e["debit"] - e["credit"])
        e["balance"] = running
        total_debit = money_round(total_debit + e["debit"])
        total_credit = money_round(total_credit + e["credit"])
        entries.append(e)

    return {
        "entries": entries,
        "period_opening": period_opening,
        "total_debit": total_debit,
        "total_credit": total_credit,
        "closing_balance": running,
    }


def _parse_optional_date(raw: str) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(raw.strip())
    except ValueError:
        return None


class CustomerLedgerView(RoleRequiredMixin, View):
    allowed_roles = CUSTOMER_ROLES
    template_name = "customers/customer_ledger.html"

    def get(self, request, pk):
        customer = get_object_or_404(Customer, pk=pk)
        stmt = build_customer_statement(customer)
        return render(
            request,
            self.template_name,
            {
                "customer": customer,
                "entries": stmt["entries"],
                "closing_balance": stmt["closing_balance"],
            },
        )


class CustomerStatementView(RoleRequiredMixin, View):
    """Printable & exportable Customer Statement report with customer selector and date range."""

    allowed_roles = CUSTOMER_ROLES
    template_name = "customers/customer_statement.html"

    def get(self, request):
        customers = Customer.objects.filter(is_active=True).order_by("name")
        cust_id = request.GET.get("customer", "").strip()
        date_from_str = request.GET.get("date_from", "").strip()
        date_to_str = request.GET.get("date_to", "").strip()
        preset = request.GET.get("preset", "").strip()

        today = timezone.localdate()
        if preset == "month":
            date_from_str = today.replace(day=1).isoformat()
            date_to_str = today.isoformat()
        elif preset == "30d":
            date_from_str = (today - timedelta(days=30)).isoformat()
            date_to_str = today.isoformat()
        elif preset == "year":
            date_from_str = today.replace(month=1, day=1).isoformat()
            date_to_str = today.isoformat()
        elif preset == "all":
            date_from_str = ""
            date_to_str = ""

        date_from = _parse_optional_date(date_from_str)
        date_to = _parse_optional_date(date_to_str)

        ctx = {
            "customers": customers,
            "selected_customer": None,
            "date_from": date_from_str if date_from else "",
            "date_to": date_to_str if date_to else "",
            "today": today,
        }

        if cust_id:
            customer = get_object_or_404(Customer, pk=cust_id)
            stmt = build_customer_statement(customer, date_from=date_from, date_to=date_to)
            export_fmt = request.GET.get("export", "").lower()
            if export_fmt in ("csv", "xlsx"):
                headers = ["Date", "Type", "Reference", "Particulars", "Debit (KD)", "Credit (KD)", "Balance (KD)"]
                rows = [
                    [
                        date_from.isoformat() if date_from else "",
                        "Opening",
                        "OPEN",
                        "Opening Balance",
                        Decimal("0.000"),
                        Decimal("0.000"),
                        stmt["period_opening"],
                    ]
                ]
                for e in stmt["entries"]:
                    rows.append([
                        e["date"].isoformat(),
                        e["type"],
                        e["ref"],
                        e["desc"],
                        e["debit"],
                        e["credit"],
                        e["balance"],
                    ])
                rows.append([
                    date_to.isoformat() if date_to else today.isoformat(),
                    "Total",
                    "CLOSING",
                    "Closing Balance Due",
                    stmt["total_debit"],
                    stmt["total_credit"],
                    stmt["closing_balance"],
                ])
                safe_name = f"statement_{customer.customer_code or customer.pk}"
                if export_fmt == "csv":
                    return export_csv_response(safe_name, headers, rows)
                return export_excel_response(safe_name, f"Statement {customer.name[:18]}", headers, rows)

            store = StoreSettings.get_settings()
            period_label = (
                f"{date_from.isoformat()} to {date_to.isoformat()}"
                if date_from and date_to
                else (f"From {date_from.isoformat()}" if date_from else (f"Up to {date_to.isoformat()}" if date_to else "All Time"))
            )
            wa_text = (
                f"Hello {customer.name}, here is your Account Statement from {store.store_name} ({period_label}). "
                f"Total Invoiced: {store.currency_symbol} {stmt['total_debit']} | "
                f"Total Paid/Credited: {store.currency_symbol} {stmt['total_credit']} | "
                f"Closing Balance Due: {store.currency_symbol} {stmt['closing_balance']}."
            )
            wa_digits = customer.whatsapp_digits
            wa_url = (f"https://wa.me/{wa_digits}" if wa_digits else "https://wa.me/") + f"?text={quote(wa_text)}"

            ctx.update({
                "selected_customer": customer,
                "entries": stmt["entries"],
                "period_opening": stmt["period_opening"],
                "total_debit": stmt["total_debit"],
                "total_credit": stmt["total_credit"],
                "closing_balance": stmt["closing_balance"],
                "period_label": period_label,
                "whatsapp_url": wa_url,
            })

        return render(request, self.template_name, ctx)


class CustomerImportExportView(RoleRequiredMixin, View):
    """Import previous customers & opening balances from Excel/CSV, download template, or export."""

    allowed_roles = CUSTOMER_ROLES
    template_name = "customers/customer_import.html"

    def get(self, request):
        if request.GET.get("template") == "xlsx":
            headers = ["Customer No.", "Customer Name", "Phone", "Address", "Opening Balance", "Credit Limit", "Notes"]
            sample_rows = [
                ["C-001", "Al-Mubarakiya Footwear Co.", "99887766", "Kuwait City", 450.500, 1000.000, "Previous ledger balance"],
                ["C-002", "Salmiya Shoes Center", "55443322", "Salmiya", 125.000, 500.000, ""],
            ]
            return export_excel_response("marina_customers_import_template", "Customers", headers, sample_rows)

        export_fmt = request.GET.get("export", "").lower()
        if export_fmt in ("csv", "xlsx"):
            headers = [
                "Customer No.",
                "Customer Name",
                "Phone",
                "Address",
                "Area / City",
                "Credit Limit (KD)",
                "Opening Balance (KD)",
                "Outstanding Balance (KD)",
                "Notes",
            ]
            rows = [
                [
                    c.customer_code,
                    c.name,
                    c.phone,
                    c.address,
                    c.city,
                    c.credit_limit,
                    c.opening_balance,
                    c.outstanding_balance,
                    c.notes,
                ]
                for c in Customer.objects.with_balances().order_by("name")
            ]
            if export_fmt == "csv":
                return export_csv_response("marina_customers", headers, rows)
            return export_excel_response("marina_customers", "Customers", headers, rows)

        return render(request, self.template_name, {"form": CustomerImportForm()})

    def post(self, request):
        form = CustomerImportForm(request.POST, request.FILES)
        if form.is_valid():
            try:
                mode = form.cleaned_data.get("duplicate_mode") or "update"
                summary = import_customers_from_file(
                    form.cleaned_data["file"],
                    user=request.user,
                    duplicate_mode=mode,
                    request=request,
                )
                messages.success(
                    request,
                    f"Customer import complete: {summary['created']} created, {summary['updated']} updated "
                    f"(Total Opening Balance: KD {summary['total_balance']}).",
                )
                return render(
                    request,
                    self.template_name,
                    {"form": CustomerImportForm(initial={"duplicate_mode": mode}), "import_summary": summary},
                )
            except Exception as exc:
                form.add_error("file", str(exc))
        return render(request, self.template_name, {"form": form})
