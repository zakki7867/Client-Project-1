import csv
import io
from datetime import date, timedelta
from decimal import Decimal
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncMonth
from django.http import HttpResponse
from django.utils import timezone
import openpyxl

from apps.core.utils import money_round
from apps.customers.models import Customer
from apps.expenses.models import Expense
from apps.finance.services import get_profit_and_loss
from apps.inventory.models import ProductVariant, StockBalance, StockMovement
from apps.invoicing.models import Invoice, InvoiceItem
from apps.payments.services import get_customer_aging, get_supplier_aging
from apps.purchases.models import Supplier


def export_csv_response(filename: str, headers: list[str], rows: list[list]) -> HttpResponse:
    resp = HttpResponse(content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="{filename}.csv"'
    writer = csv.writer(resp)
    writer.writerow(headers)
    for row in rows:
        writer.writerow(row)
    return resp


def export_excel_response(filename: str, title: str, headers: list[str], rows: list[list]) -> HttpResponse:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = title[:31]
    ws.append(headers)
    for row in rows:
        clean_row = [float(v) if isinstance(v, Decimal) else v for v in row]
        ws.append(clean_row)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    resp = HttpResponse(
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resp["Content-Disposition"] = f'attachment; filename="{filename}.xlsx"'
    return resp


def report_stock() -> tuple[str, list[str], list[list]]:
    headers = [
        "Model No",
        "SKU",
        "Product Name",
        "Category",
        "Pairs/Carton",
        "Carton",
        "Pairs",
        "Cost Price / Carton",
        "Wholesale Price / Carton",
        "Stock Value (KD)",
    ]
    rows = []
    for v in ProductVariant.objects.select_related("product", "product__brand", "product__category").with_stock():
        qty = int(v.calculated_stock or 0)
        upd = v.units_per_degen
        pairs = int(v.calculated_pairs if v.calculated_pairs is not None else qty * upd)
        val = money_round(Decimal(max(qty, 0)) * v.cost_price)
        rows.append([
            v.product.style_code or v.sku,
            v.sku,
            v.product.name,
            v.product.category.name,
            upd,
            qty,
            pairs,
            v.cost_price,
            v.wholesale_price,
            val,
        ])
    return "Wholesale Stock Report", headers, rows


def report_stock_by_dimension(dim: str) -> tuple[str, list[str], list[list]]:
    totals: dict[str, int] = {}
    for v in ProductVariant.objects.with_stock():
        key = getattr(v, dim)
        totals[key] = totals.get(key, 0) + int(v.calculated_stock or 0)
    label = dim.capitalize()
    rows = [[k, qty] for k, qty in sorted(totals.items())]
    return f"Stock by {label}", [label, "Stock (Degen)"], rows


def report_stock_by_location() -> tuple[str, list[str], list[list]]:
    headers = ["Location Code", "Location Name", "Model No.", "SKU", "Product", "Stock (Degen)"]
    rows = [
        [b.location.code, b.location.name, b.variant.product.style_code or b.variant.sku, b.variant.sku, b.variant.product.name, b.quantity]
        for b in StockBalance.objects.select_related("location", "variant", "variant__product").order_by("location__code", "variant__sku")
    ]
    return "Stock by Location", headers, rows


def report_low_stock() -> tuple[str, list[str], list[list]]:
    headers = ["Model No.", "SKU", "Product", "Category", "Stock (Degen)", "Total Pairs", "Alert Threshold (Degen)", "Shortfall (Degen)"]
    rows = []
    for v in ProductVariant.objects.select_related("product", "product__brand", "product__category").low_stock():
        qty = int(v.calculated_stock or 0)
        rows.append([
            v.product.style_code or v.sku,
            v.sku,
            v.product.name,
            v.product.category.name,
            qty,
            qty * v.units_per_degen,
            v.reorder_level,
            max(v.reorder_level - qty, 0),
        ])
    return "Low-Stock Report", headers, rows


def report_out_of_stock() -> tuple[str, list[str], list[list]]:
    headers = ["Model No.", "SKU", "Product", "Category", "Stock (Degen)", "Alert Threshold (Degen)"]
    rows = []
    for v in ProductVariant.objects.select_related("product", "product__category").out_of_stock():
        qty = int(v.calculated_stock or 0)
        rows.append([
            v.product.style_code or v.sku,
            v.sku,
            v.product.name,
            v.product.category.name,
            qty,
            v.reorder_level,
        ])
    return "Out-of-Stock Report", headers, rows


def report_stock_movements(start_date: date | None = None, end_date: date | None = None, movement_type: str | None = None) -> tuple[str, list[str], list[list]]:
    qs = StockMovement.objects.select_related("variant", "variant__product", "location", "user").all()
    if start_date:
        qs = qs.filter(created_at__date__gte=start_date)
    if end_date:
        qs = qs.filter(created_at__date__lte=end_date)
    if movement_type:
        qs = qs.filter(movement_type=movement_type)
    title = "Damaged Stock Report" if movement_type == StockMovement.MovementType.DAMAGE else "Stock Movement Report"
    headers = [
        "Date & Time",
        "Product",
        "Model No.",
        "Movement Type",
        "Qty Added (Degen)",
        "Qty Removed (Degen)",
        "Previous Stock",
        "New Stock",
        "Reference",
        "Reason",
        "User",
    ]
    rows = [
        [
            m.created_at.strftime("%Y-%m-%d %H:%M"),
            m.variant.product.name,
            m.variant.product.style_code or m.variant.sku,
            m.get_movement_type_display(),
            m.quantity_added,
            m.quantity_removed,
            m.previous_stock,
            m.new_stock,
            m.reference,
            m.reason,
            m.user.username,
        ]
        for m in qs[:500]
    ]
    return title, headers, rows


def _valid_invoices_qs(start_date: date | None = None, end_date: date | None = None):
    qs = Invoice.objects.filter(status__in=[Invoice.Status.ISSUED, Invoice.Status.PARTIAL, Invoice.Status.PAID])
    if start_date:
        qs = qs.filter(invoice_date__gte=start_date)
    if end_date:
        qs = qs.filter(invoice_date__lte=end_date)
    return qs


def report_sales_overview(start_date: date | None = None, end_date: date | None = None) -> tuple[str, list[str], list[list]]:
    qs = _valid_invoices_qs(start_date, end_date).select_related("customer")
    headers = ["Invoice #", "Type", "Date", "Customer", "Phone", "Status", "Subtotal", "Discount", "Grand Total", "Paid", "Balance Due"]
    rows = [
        [
            inv.invoice_number,
            inv.get_invoice_type_display(),
            inv.invoice_date.isoformat(),
            inv.customer.name,
            inv.customer.phone,
            inv.get_status_display(),
            inv.subtotal,
            inv.discount_total,
            inv.grand_total,
            inv.amount_paid,
            inv.balance_due,
        ]
        for inv in qs.order_by("-invoice_date", "-id")
    ]
    return "Wholesale Sales Report", headers, rows


def report_invoice_history(start_date: date | None = None, end_date: date | None = None, invoice_type: str | None = None) -> tuple[str, list[str], list[list]]:
    qs = Invoice.objects.select_related("customer", "created_by").all()
    if start_date:
        qs = qs.filter(invoice_date__gte=start_date)
    if end_date:
        qs = qs.filter(invoice_date__lte=end_date)
    if invoice_type:
        qs = qs.filter(invoice_type=invoice_type)
    title = (
        "Cash Sales Report"
        if invoice_type == Invoice.InvoiceType.CASH
        else "Credit Sales Report"
        if invoice_type == Invoice.InvoiceType.CREDIT
        else "Invoice History"
    )
    headers = ["Invoice #", "Type", "Date", "Due Date", "Customer", "Status", "Grand Total", "Paid", "Balance Due", "Salesman"]
    rows = [
        [
            inv.invoice_number or f"DRAFT-{inv.pk}",
            inv.get_invoice_type_display(),
            inv.invoice_date.isoformat(),
            inv.due_date.isoformat(),
            inv.customer.name,
            inv.get_status_display(),
            inv.grand_total,
            inv.amount_paid,
            inv.balance_due,
            inv.salesman_name or inv.created_by.username,
        ]
        for inv in qs.order_by("-invoice_date", "-id")
    ]
    return title, headers, rows


def report_daily_or_monthly_sales(monthly: bool = False, start_date: date | None = None, end_date: date | None = None) -> tuple[str, list[str], list[list]]:
    qs = _valid_invoices_qs(start_date, end_date)
    if monthly:
        agg = qs.annotate(period=TruncMonth("invoice_date")).values("period").annotate(cnt=Count("id"), subtotal=Sum("subtotal"), discount=Sum("discount_total"), total=Sum("grand_total")).order_by("-period")
        headers = ["Month", "Invoices", "Subtotal", "Discounts", "Grand Total"]
        rows = [[r["period"].strftime("%Y-%m"), r["cnt"], money_round(r["subtotal"] or 0), money_round(r["discount"] or 0), money_round(r["total"] or 0)] for r in agg]
        return "Monthly Sales Report", headers, rows
    agg = qs.values("invoice_date").annotate(cnt=Count("id"), subtotal=Sum("subtotal"), discount=Sum("discount_total"), total=Sum("grand_total")).order_by("-invoice_date")
    headers = ["Date", "Invoices", "Subtotal", "Discounts", "Grand Total"]
    rows = [[r["invoice_date"].isoformat(), r["cnt"], money_round(r["subtotal"] or 0), money_round(r["discount"] or 0), money_round(r["total"] or 0)] for r in agg]
    return "Daily Sales Report", headers, rows


def report_sales_by_product(start_date: date | None = None, end_date: date | None = None) -> tuple[str, list[str], list[list]]:
    qs = InvoiceItem.objects.filter(invoice__status__in=[Invoice.Status.ISSUED, Invoice.Status.PARTIAL, Invoice.Status.PAID]).select_related("variant", "variant__product")
    if start_date:
        qs = qs.filter(invoice__invoice_date__gte=start_date)
    if end_date:
        qs = qs.filter(invoice__invoice_date__lte=end_date)
    agg = qs.values("variant__product__style_code", "variant__sku", "variant__product__name", "variant__color", "variant__size").annotate(
        degen_sold=Sum("quantity"),
        pairs_sold=Sum("pair_quantity"),
        total=Sum("line_total"),
    ).order_by("-total")
    headers = ["Model No.", "SKU", "Product", "Color", "Size", "Degen Sold", "Pairs Sold", "Total Sales (KD)"]
    rows = [
        [
            r["variant__product__style_code"] or r["variant__sku"],
            r["variant__sku"],
            r["variant__product__name"],
            r["variant__color"],
            r["variant__size"],
            r["degen_sold"] or 0,
            r["pairs_sold"] or 0,
            money_round(r["total"] or 0),
        ]
        for r in agg
    ]
    return "Product Sales Report", headers, rows


def report_sales_by_group(group_field: str, title: str, label: str) -> tuple[str, list[str], list[list]]:
    qs = InvoiceItem.objects.filter(invoice__status__in=[Invoice.Status.ISSUED, Invoice.Status.PARTIAL, Invoice.Status.PAID])
    agg = qs.values(group_field).annotate(qty=Sum("quantity"), total=Sum("line_total")).order_by("-total")
    return title, [label, "Degen Sold", "Total Sales"], [[r[group_field], r["qty"] or 0, money_round(r["total"] or 0)] for r in agg]


def report_slow_moving() -> tuple[str, list[str], list[list]]:
    cutoff = timezone.localdate() - timedelta(days=30)
    sold_map = {
        r["variant_id"]: r["qty"]
        for r in InvoiceItem.objects.filter(
            invoice__status__in=[Invoice.Status.ISSUED, Invoice.Status.PARTIAL, Invoice.Status.PAID],
            invoice__invoice_date__gte=cutoff,
        ).values("variant_id").annotate(qty=Sum("quantity"))
    }
    rows = []
    for v in ProductVariant.objects.select_related("product").with_stock():
        stock = int(v.calculated_stock or 0)
        sold_30d = int(sold_map.get(v.id, 0) or 0)
        if stock > 0:
            rows.append([v.product.style_code or v.sku, v.sku, v.product.name, stock, sold_30d])
    rows.sort(key=lambda r: (r[4], -r[3]))
    return "Slow-Moving Stock (30 Days)", ["Model No.", "SKU", "Product", "Stock (Degen)", "Degen Sold (30d)"], rows


def report_sales_by_customer(top_only: bool = False) -> tuple[str, list[str], list[list]]:
    headers = ["Customer", "Telephone", "Invoices", "Total Invoiced", "Credited", "Paid", "Outstanding Balance"]
    rows = []
    for c in Customer.objects.with_balances().annotate(
        inv_count=Count("invoices", filter=Q(invoices__status__in=[Invoice.Status.ISSUED, Invoice.Status.PARTIAL, Invoice.Status.PAID]), distinct=True)
    ):
        rows.append([c.name, c.phone, c.inv_count, c.total_invoiced, c.total_credit_notes, c.total_paid, c.outstanding_balance])
    if top_only:
        rows.sort(key=lambda r: r[3], reverse=True)
        return "Top Wholesale Customers", headers, rows[:20]
    rows.sort(key=lambda r: r[0])
    return "Outstanding Customer Balances", headers, rows


def report_pending_payments() -> tuple[str, list[str], list[list]]:
    today = timezone.localdate()
    headers = ["Invoice #", "Customer", "Telephone", "Invoice Date", "Due Date", "Days Overdue", "Grand Total", "Balance Due"]
    rows = []
    for inv in Invoice.objects.select_related("customer").filter(status__in=[Invoice.Status.ISSUED, Invoice.Status.PARTIAL]).order_by("due_date"):
        bal = inv.balance_due
        if bal > Decimal("0.000"):
            rows.append([inv.invoice_number, inv.customer.name, inv.customer.phone, inv.invoice_date.isoformat(), inv.due_date.isoformat(), max((today - inv.due_date).days, 0), inv.grand_total, bal])
    return "Pending Customer Payments", headers, rows


def report_supplier_outstanding() -> tuple[str, list[str], list[list]]:
    headers = ["Supplier", "Telephone", "Opening", "Purchased", "Returned", "Paid", "Outstanding Payable"]
    rows = [[s.name, s.phone, s.opening_balance, s.total_purchased, s.total_returned, s.total_paid, s.outstanding_balance] for s in Supplier.objects.with_balances()]
    return "Supplier Outstanding", headers, rows


def report_aging(is_supplier: bool = False) -> tuple[str, list[str], list[list]]:
    if is_supplier:
        rows = [[r["supplier"].name, r["b_0_30"], r["b_31_60"], r["b_61_90"], r["b_90_plus"], r["total"]] for r in get_supplier_aging()]
        return "Supplier Aging Report", ["Supplier", "0-30 Days", "31-60 Days", "61-90 Days", "90+ Days", "Total"], rows
    rows = [[r["customer"].name, r["b_0_30"], r["b_31_60"], r["b_61_90"], r["b_90_plus"], r["total"]] for r in get_customer_aging()]
    return "Customer Aging Report", ["Customer", "0-30 Days", "31-60 Days", "61-90 Days", "90+ Days", "Total"], rows


def report_expenses(start_date: date | None = None, end_date: date | None = None) -> tuple[str, list[str], list[list]]:
    qs = Expense.objects.all()
    if start_date:
        qs = qs.filter(expense_date__gte=start_date)
    if end_date:
        qs = qs.filter(expense_date__lte=end_date)
    headers = ["Date", "Category", "Payment Mode", "Reference", "Notes", "Amount"]
    rows = [[e.expense_date.isoformat(), e.get_category_display(), e.get_payment_mode_display(), e.reference_no, e.notes, e.amount] for e in qs]
    return "Expense Report", headers, rows


def report_profit(start_date: date | None = None, end_date: date | None = None) -> tuple[str, list[str], list[list]]:
    pnl = get_profit_and_loss(start_date=start_date, end_date=end_date)
    headers = ["Metric", "Amount"]
    rows = [
        ["Gross Wholesale Sales", pnl["gross_sales"]],
        ["Less Credit Notes", pnl["returns_total"]],
        ["Net Revenue", pnl["net_revenue"]],
        ["Cost of Goods Sold (COGS)", pnl["cogs"]],
        ["Gross Profit", pnl["gross_profit"]],
        ["Operating Expenses", pnl["total_expenses"]],
        ["Net Profit", pnl["net_profit"]],
    ]
    return "Profit Report", headers, rows
