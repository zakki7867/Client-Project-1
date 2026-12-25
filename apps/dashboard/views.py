from decimal import Decimal
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Sum, Value
from django.db.models.functions import Coalesce
from django.views.generic import TemplateView

from apps.accounts.models import User
from apps.core.utils import money_round
from apps.finance.services import get_ledger_book, get_period_summary, get_profit_and_loss
from apps.inventory.models import PAIRS_PER_DOZEN, Product, ProductVariant, StockMovement
from apps.inventory.services import (
    get_low_stock_variants,
    get_out_of_stock_count,
    get_stock_value_by_category,
    get_total_stock_value,
)
from apps.invoicing.models import Invoice, InvoiceItem
from apps.payments.services import get_overdue_invoices, get_total_pending_receivables
from apps.purchases.models import Supplier


class DashboardHomeView(LoginRequiredMixin, TemplateView):
    template_name = "dashboard/home.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        can_view_finance = self.request.user.has_any_role(User.Role.OWNER, User.Role.MANAGER)
        can_view_stock_value = self.request.user.has_any_role(
            User.Role.OWNER, User.Role.MANAGER, User.Role.STOREKEEPER
        )
        can_view_receivables = self.request.user.has_any_role(
            User.Role.OWNER, User.Role.MANAGER, User.Role.BILLING_STAFF
        )

        summary = get_period_summary()
        pnl = get_profit_and_loss() if can_view_finance else None
        cash_book = get_ledger_book(modes=("CASH",)) if can_view_finance else None
        bank_book = get_ledger_book(modes=("BANK", "KNET", "CHEQUE", "OTHER")) if can_view_finance else None

        monthly_desc = list(summary["monthly_sales"]) if can_view_receivables else []
        monthly_asc = list(reversed(monthly_desc))
        max_sales = max([money_round(m.get("total") or 0) for m in monthly_asc], default=Decimal("0.000"))
        chart_bars = []
        for m in monthly_asc:
            m_total = money_round(m.get("total") or 0)
            chart_bars.append(
                {
                    "label": m["month"].strftime("%b %Y") if m.get("month") else "",
                    "total": m_total,
                    "pct": max(int((m_total / max_sales) * 100), 6) if (max_sales > 0 and m_total > 0) else 0,
                }
            )

        total_products = Product.objects.count()
        total_cartons_purchased = (
            StockMovement.objects.filter(
                movement_type__in=[
                    StockMovement.MovementType.OPENING_STOCK,
                    StockMovement.MovementType.PURCHASE,
                ]
            ).aggregate(t=Coalesce(Sum("quantity"), Value(0)))["t"]
            or 0
        )
        total_pairs = sum(
            max(int(v.calculated_pairs or 0), 0)
            for v in ProductVariant.objects.with_stock()
        )
        total_dozens_in_stock = total_pairs // PAIRS_PER_DOZEN
        total_dozens_sold = (
            InvoiceItem.objects.filter(
                invoice__status__in=[Invoice.Status.ISSUED, Invoice.Status.PARTIAL, Invoice.Status.PAID]
            ).aggregate(t=Coalesce(Sum("quantity"), Value(0)))["t"]
            or 0
        )
        total_qty = total_dozens_in_stock
        today = summary["target_date"]
        todays_invoices_count = (
            Invoice.objects.filter(
                status__in=[Invoice.Status.ISSUED, Invoice.Status.PARTIAL, Invoice.Status.PAID],
                invoice_date=today,
            ).count()
            if can_view_receivables
            else 0
        )

        top_products = list(
            InvoiceItem.objects.filter(invoice__status__in=[Invoice.Status.ISSUED, Invoice.Status.PARTIAL, Invoice.Status.PAID])
            .values("variant__sku", "variant__product__description", "variant__product__style_code")
            .annotate(units=Sum("quantity"), rev=Sum("line_total"))
            .order_by("-units")[:5]
        )
        for tp in top_products:
            tp["rev"] = money_round(tp["rev"] or 0) if can_view_receivables else Decimal("0.000")

        recent_invoices = (
            Invoice.objects.select_related("customer")
            .filter(status__in=[Invoice.Status.ISSUED, Invoice.Status.PARTIAL, Invoice.Status.PAID])
            .order_by("-id")[:5]
            if can_view_receivables
            else []
        )

        todays_pnl = get_profit_and_loss(start_date=today, end_date=today) if can_view_finance else None

        suppliers_with_bal = list(Supplier.objects.with_balances()) if can_view_finance else []
        supplier_payables = (
            money_round(sum((max(s.outstanding_balance, Decimal("0.000")) for s in suppliers_with_bal), Decimal("0.000")))
            if can_view_finance
            else None
        )
        upcoming_suppliers = (
            sorted(
                [s for s in suppliers_with_bal if s.outstanding_balance > Decimal("0.000")],
                key=lambda s: s.outstanding_balance,
                reverse=True,
            )[:6]
            if can_view_finance
            else []
        )

        low_stock_qs = get_low_stock_variants()
        low_stock_items = list(low_stock_qs.order_by("calculated_pairs", "sku")[:6])

        pending_customer_invoices = []
        if can_view_receivables:
            open_invoices = (
                Invoice.objects.select_related("customer")
                .filter(status__in=[Invoice.Status.ISSUED, Invoice.Status.PARTIAL])
                .order_by("due_date", "-id")[:25]
            )
            for inv in open_invoices:
                if inv.balance_due > Decimal("0.000"):
                    inv.is_overdue_flag = bool(inv.due_date and inv.due_date < today)
                    pending_customer_invoices.append(inv)
                if len(pending_customer_invoices) >= 6:
                    break

        ctx.update(
            {
                "can_view_finance": can_view_finance,
                "can_view_stock_value": can_view_stock_value,
                "can_view_receivables": can_view_receivables,
                "todays_sales": summary["daily_sales"] if can_view_receivables else None,
                "yesterday_sales": summary["yesterday_sales"] if can_view_receivables else None,
                "sales_vs_yesterday_diff": summary["sales_vs_yesterday_diff"] if can_view_receivables else None,
                "sales_vs_yesterday_pct": summary["sales_vs_yesterday_pct"] if can_view_receivables else None,
                "todays_collections": summary["daily_collections"] if can_view_receivables else None,
                "monthly_sales_total": summary["monthly_sales_total"] if can_view_receivables else None,
                "last_month_sales_total": summary["last_month_sales_total"] if can_view_receivables else None,
                "sales_vs_last_month_diff": summary["sales_vs_last_month_diff"] if can_view_receivables else None,
                "sales_vs_last_month_pct": summary["sales_vs_last_month_pct"] if can_view_receivables else None,
                "todays_expenses": summary["daily_expenses"] if can_view_finance else None,
                "todays_purchases": summary["daily_purchases"] if can_view_finance else None,
                "monthly_expenses": summary["monthly_expenses"] if can_view_finance else None,
                "knet_collections": summary["knet_collections"] if can_view_receivables else None,
                "gross_profit_estimate": pnl["gross_profit"] if pnl else None,
                "todays_gross_profit": todays_pnl["gross_profit"] if todays_pnl else None,
                "todays_net_profit": todays_pnl["net_profit"] if todays_pnl else None,
                "total_products": total_products,
                "total_cartons_purchased": int(total_cartons_purchased),
                "total_dozens_in_stock": int(total_dozens_in_stock),
                "total_dozens_sold": int(total_dozens_sold),
                "inventory_qty": int(total_qty),
                "inventory_pairs": int(total_pairs),
                "todays_invoices_count": todays_invoices_count,
                "stock_value": get_total_stock_value() if can_view_stock_value else None,
                "stock_by_category": get_stock_value_by_category()[:6] if can_view_stock_value else [],
                "pending_receivables": get_total_pending_receivables() if can_view_receivables else None,
                "supplier_payables": supplier_payables,
                "upcoming_suppliers": upcoming_suppliers,
                "cash_balance": cash_book["closing_balance"] if cash_book else None,
                "bank_balance": bank_book["closing_balance"] if bank_book else None,
                "low_stock_count": low_stock_qs.count(),
                "out_of_stock_count": get_out_of_stock_count(),
                "low_stock_items": low_stock_items,
                "overdue_count": len(get_overdue_invoices()) if can_view_receivables else 0,
                "pending_customer_invoices": pending_customer_invoices,
                "top_products": top_products,
                "recent_invoices": recent_invoices,
                "chart_bars": chart_bars,
            }
        )
        return ctx
