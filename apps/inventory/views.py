import os
import tempfile
import uuid
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.db.models import F, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import CreateView, DetailView, ListView, UpdateView

from apps.accounts.models import User
from apps.accounts.permissions import RoleRequiredMixin
from apps.audit.models import AuditLog
from apps.audit.services import log_audit
from apps.core.models import StoreLocation
from apps.reports.services import export_csv_response, export_excel_response, report_stock
from .forms import (
    BrandForm,
    CategoryForm,
    CountLineFormSet,
    ProductCreateForm,
    ProductForm,
    ProductImportForm,
    ProductVariantForm,
    StockCountForm,
    StockMovementForm,
    StockTransferForm,
    TransferLineFormSet,
)
from .models import PAIRS_PER_DOZEN, Brand, Category, Product, ProductVariant, StockCount, StockMovement, StockTransfer
from .services import (
    InsufficientStockError,
    get_low_stock_variants,
    get_out_of_stock_variants,
    import_products_from_file,
    preview_products_from_file,
    record_stock_count,
    record_stock_movement,
    set_variant_stock_levels,
    transfer_stock,
)


class _FormStockRollback(Exception):
    """Sentinel exception to cleanly unwind transaction.atomic() before rendering form_invalid."""


INVENTORY_READ_ROLES = (
    User.Role.OWNER,
    User.Role.MANAGER,
    User.Role.STOREKEEPER,
    User.Role.BILLING_STAFF,
)
INVENTORY_WRITE_ROLES = (
    User.Role.OWNER,
    User.Role.MANAGER,
    User.Role.STOREKEEPER,
)


class ProductListView(RoleRequiredMixin, ListView):
    allowed_roles = INVENTORY_READ_ROLES
    model = ProductVariant
    template_name = "inventory/product_list.html"
    context_object_name = "variants"
    paginate_by = 30

    def get_queryset(self):
        qs = ProductVariant.objects.select_related("product", "product__category").with_stock()
        q = self.request.GET.get("q", "").strip()
        category_id = self.request.GET.get("category", "").strip()
        stock_filter = self.request.GET.get("stock_status", "").strip()
        if q:
            qs = qs.filter(
                Q(product__description__icontains=q)
                | Q(product__style_code__icontains=q)
                | Q(product__category__name__icontains=q)
                | Q(sku__icontains=q)
                | Q(barcode__icontains=q)
            )
        if category_id:
            qs = qs.filter(product__category_id=category_id)
        if stock_filter == "low":
            qs = qs.filter(calculated_pairs__gt=0, calculated_pairs__lte=F("reorder_level") * PAIRS_PER_DOZEN)
        elif stock_filter == "out":
            qs = qs.filter(calculated_pairs__lte=0)
        return qs.order_by("product__description", "product__style_code", "sku")

    def get_template_names(self):
        if self.request.headers.get("HX-Request"):
            return ["inventory/partials/product_table.html"]
        return [self.template_name]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["categories"] = Category.objects.all()
        ctx["low_stock_count"] = get_low_stock_variants().count()
        ctx["out_of_stock_count"] = get_out_of_stock_variants().count()
        return ctx


class ProductCreateView(RoleRequiredMixin, CreateView):
    allowed_roles = INVENTORY_WRITE_ROLES
    model = Product
    form_class = ProductCreateForm
    template_name = "inventory/product_form.html"

    def get_success_url(self):
        return reverse("inventory:product_detail", kwargs={"pk": self.object.pk})

    @transaction.atomic
    def form_valid(self, form):
        resp = super().form_valid(form)
        cd = form.cleaned_data
        cost_price = cd.get("cost_price")
        wholesale_price = cd.get("wholesale_price")
        opening_cartons = int(cd.get("opening_stock") or 0)
        opening_pairs = cd.get("opening_pairs")
        variant = ProductVariant.objects.create(
            product=self.object,
            sku=(cd.get("initial_sku") or "").strip(),
            cost_price=cost_price or 0,
            wholesale_price=wholesale_price or 0,
            reorder_level=cd.get("reorder_level") if cd.get("reorder_level") is not None else 10,
        )
        if opening_cartons > 0 or (opening_pairs is not None and int(opening_pairs) > 0):
            record_stock_movement(
                variant=variant,
                location=StoreLocation.get_default(),
                movement_type=StockMovement.MovementType.OPENING_STOCK,
                quantity=opening_cartons,
                pair_quantity=int(opening_pairs) if opening_pairs is not None else None,
                reference=f"INIT:{self.object.style_code or variant.sku}",
                reason="Initial Opening Stock (Carton / Pairs)",
                user=self.request.user,
                request=self.request,
            )
        log_audit(
            user=self.request.user,
            action=AuditLog.Action.CREATE,
            instance=self.object,
            changes={
                "description": self.object.description,
                "style_code": self.object.style_code,
                "units_per_degen": self.object.units_per_degen,
            },
            request=self.request,
            notes="Created wholesale product",
        )
        messages.success(self.request, f"Product '{self.object.description}' saved successfully.")
        return resp


class ProductUpdateView(RoleRequiredMixin, UpdateView):
    allowed_roles = INVENTORY_WRITE_ROLES
    model = Product
    form_class = ProductForm
    template_name = "inventory/product_form.html"

    def get_success_url(self):
        return reverse("inventory:product_detail", kwargs={"pk": self.object.pk})

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["variants"] = self.object.variants.with_stock()
        return ctx

    def form_valid(self, form):
        try:
            with transaction.atomic():
                resp = super().form_valid(form)
                cd = form.cleaned_data
                variants = list(self.object.variants.with_stock())
                if len(variants) == 1 and ("carton_stock" in cd or "pairs_stock" in cd):
                    var = variants[0]
                    raw_c = cd.get("carton_stock")
                    raw_p = cd.get("pairs_stock")
                    if raw_c is not None or raw_p is not None:
                        target_c = int(raw_c) if raw_c is not None else var.current_stock
                        if raw_p is not None:
                            target_p = int(raw_p)
                        else:
                            target_p = target_c * self.object.units_per_degen
                        try:
                            set_variant_stock_levels(
                                variant=var,
                                target_cartons=target_c,
                                target_pairs=target_p,
                                reason="Product edit stock update",
                                user=self.request.user,
                                request=self.request,
                            )
                        except (InsufficientStockError, ValidationError) as exc:
                            form.add_error(None, str(exc))
                            raise _FormStockRollback() from exc
                log_audit(
                    user=self.request.user,
                    action=AuditLog.Action.UPDATE,
                    instance=self.object,
                    changes={
                        "description": self.object.description,
                        "style_code": self.object.style_code,
                        "status": self.object.status,
                    },
                    request=self.request,
                    notes="Updated product",
                )
                messages.success(self.request, f"Product '{self.object.description}' updated.")
                return resp
        except _FormStockRollback:
            self.object = self.get_object()
            return self.form_invalid(form)


class ProductSoftDeleteView(RoleRequiredMixin, View):
    allowed_roles = INVENTORY_WRITE_ROLES

    def get(self, request, pk):
        return redirect("inventory:product_list")

    def post(self, request, pk):
        product = get_object_or_404(Product, pk=pk)
        product.soft_delete()
        for variant in product.variants.all():
            variant.soft_delete()
        log_audit(
            user=request.user,
            action=AuditLog.Action.DELETE,
            instance=product,
            request=request,
            notes="Soft-deleted product and variants",
        )
        messages.success(request, f"Product '{product.description}' archived.")
        return redirect("inventory:product_list")


class ProductDetailView(RoleRequiredMixin, DetailView):
    allowed_roles = INVENTORY_READ_ROLES
    model = Product
    template_name = "inventory/product_detail.html"
    context_object_name = "product"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["variants"] = self.object.variants.with_stock().prefetch_related("location_balances__location")
        ctx["variant_form"] = ProductVariantForm(product=self.object)
        return ctx


class VariantCreateView(RoleRequiredMixin, View):
    allowed_roles = INVENTORY_WRITE_ROLES

    def get(self, request, product_pk):
        return redirect("inventory:product_detail", pk=product_pk)

    def post(self, request, product_pk):
        product = get_object_or_404(Product, pk=product_pk)
        form = ProductVariantForm(request.POST, product=product)
        if form.is_valid():
            cd = form.cleaned_data
            variant = form.save(commit=False)
            variant.product = product
            try:
                with transaction.atomic():
                    new_model = (cd.get("model_no") or "").strip()
                    if new_model and new_model != product.style_code:
                        product.style_code = new_model
                        product.save(update_fields=["style_code", "updated_at"])
                    variant.full_clean()
                    variant.save()
                    c_qty = int(cd.get("carton_stock") or 0)
                    p_qty = cd.get("pairs_stock")
                    if c_qty > 0 or (p_qty is not None and int(p_qty) > 0):
                        record_stock_movement(
                            variant=variant,
                            location=StoreLocation.get_default(),
                            movement_type=StockMovement.MovementType.OPENING_STOCK,
                            quantity=c_qty,
                            pair_quantity=int(p_qty) if p_qty is not None else None,
                            reference=f"INIT:{variant.sku}",
                            reason="Initial Variant Stock (Carton / Pairs)",
                            user=request.user,
                            request=request,
                        )
                log_audit(
                    user=request.user,
                    action=AuditLog.Action.CREATE,
                    instance=variant,
                    changes={"sku": variant.sku, "model_number": product.style_code},
                    request=request,
                    notes="Added variant",
                )
                messages.success(request, f"Variant '{variant.sku}' added.")
                return redirect("inventory:product_detail", pk=product.pk)
            except (InsufficientStockError, ValidationError) as exc:
                form.add_error(None, exc)
        variants = product.variants.with_stock()
        return render(
            request,
            "inventory/product_detail.html",
            {"product": product, "variants": variants, "variant_form": form},
        )


class VariantUpdateView(RoleRequiredMixin, UpdateView):
    allowed_roles = INVENTORY_WRITE_ROLES
    model = ProductVariant
    form_class = ProductVariantForm
    template_name = "inventory/variant_form.html"

    def get_queryset(self):
        return ProductVariant.objects.select_related("product", "product__category").with_stock()

    def get_success_url(self):
        return reverse("inventory:product_detail", kwargs={"pk": self.object.product_id})

    def form_valid(self, form):
        try:
            with transaction.atomic():
                resp = super().form_valid(form)
                cd = form.cleaned_data
                new_model = (cd.get("model_no") or "").strip()
                if new_model and new_model != self.object.product.style_code:
                    self.object.product.style_code = new_model
                    self.object.product.save(update_fields=["style_code", "updated_at"])

                raw_c = cd.get("carton_stock")
                raw_p = cd.get("pairs_stock")
                if raw_c is not None or raw_p is not None:
                    curr_c = self.object.current_stock
                    target_c = int(raw_c) if raw_c is not None else curr_c
                    if raw_p is not None:
                        target_p = int(raw_p)
                    else:
                        target_p = target_c * self.object.units_per_degen
                    try:
                        set_variant_stock_levels(
                            variant=self.object,
                            target_cartons=target_c,
                            target_pairs=target_p,
                            reason="Variant edit stock update",
                            user=self.request.user,
                            request=self.request,
                        )
                    except (InsufficientStockError, ValidationError) as exc:
                        form.add_error(None, str(exc))
                        raise _FormStockRollback() from exc

                log_audit(
                    user=self.request.user,
                    action=AuditLog.Action.UPDATE,
                    instance=self.object,
                    changes={"sku": self.object.sku, "wholesale_price": self.object.wholesale_price},
                    request=self.request,
                    notes="Updated variant",
                )
                messages.success(self.request, f"Variant '{self.object.sku}' updated.")
                return resp
        except _FormStockRollback:
            self.object = self.get_object()
            return self.form_invalid(form)


class VariantSoftDeleteView(RoleRequiredMixin, View):
    allowed_roles = INVENTORY_WRITE_ROLES

    def get(self, request, pk):
        variant = get_object_or_404(ProductVariant, pk=pk)
        return redirect("inventory:product_detail", pk=variant.product_id)

    def post(self, request, pk):
        variant = get_object_or_404(ProductVariant, pk=pk)
        product_pk = variant.product_id
        variant.soft_delete()
        log_audit(
            user=request.user,
            action=AuditLog.Action.DELETE,
            instance=variant,
            request=request,
            notes="Soft-deleted product variant",
        )
        messages.success(request, f"Variant '{variant.sku}' archived.")
        return redirect("inventory:product_detail", pk=product_pk)


class VariantStockHistoryView(RoleRequiredMixin, DetailView):
    allowed_roles = INVENTORY_READ_ROLES
    model = ProductVariant
    template_name = "inventory/variant_history.html"
    context_object_name = "variant"

    def get_queryset(self):
        return ProductVariant.objects.select_related("product", "product__category").with_stock()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["movements"] = self.object.stock_movements.select_related("user", "location").all()[:100]
        ctx["location_balances"] = self.object.location_balances.select_related("location").all()
        ctx["stock_totals"] = self.object.stock_totals()
        return ctx


class StockMovementCreateView(RoleRequiredMixin, View):
    allowed_roles = INVENTORY_WRITE_ROLES
    template_name = "inventory/stock_movement_form.html"

    def get(self, request):
        initial = {"location": StoreLocation.get_default().pk}
        variant_id = request.GET.get("variant")
        if variant_id:
            initial["variant"] = variant_id
        form = StockMovementForm(initial=initial)
        recent = StockMovement.objects.select_related("variant", "variant__product", "user", "location")[:25]
        units_map = {
            v.pk: v.units_per_degen
            for v in ProductVariant.objects.select_related("product").only("id", "product__units_per_degen")
        }
        return render(
            request,
            self.template_name,
            {"form": form, "recent_movements": recent, "variant_units_map": units_map},
        )

    def post(self, request):
        form = StockMovementForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                movement = record_stock_movement(
                    variant=cd["variant"],
                    location=cd["location"],
                    movement_type=cd["movement_type"],
                    quantity=cd["quantity"],
                    pair_quantity=cd.get("pair_quantity"),
                    direction=cd.get("direction") or None,
                    reference=cd.get("reference", ""),
                    reason=cd.get("reason", ""),
                    notes=cd.get("notes", ""),
                    user=request.user,
                    request=request,
                )
                messages.success(request, f"Recorded stock movement: {movement}")
                return redirect("inventory:stock_movement")
            except (InsufficientStockError, ValidationError) as exc:
                form.add_error(None, str(exc))
        recent = StockMovement.objects.select_related("variant", "variant__product", "user", "location")[:25]
        units_map = {
            v.pk: v.units_per_degen
            for v in ProductVariant.objects.select_related("product").only("id", "product__units_per_degen")
        }
        return render(
            request,
            self.template_name,
            {"form": form, "recent_movements": recent, "variant_units_map": units_map},
        )


class StockTransferListCreateView(RoleRequiredMixin, View):
    allowed_roles = INVENTORY_WRITE_ROLES
    template_name = "inventory/stock_transfers.html"

    def get(self, request):
        form = StockTransferForm(initial={"transfer_date": timezone.localdate(), "from_location": StoreLocation.get_default().pk})
        formset = TransferLineFormSet(prefix="items")
        transfers = StockTransfer.objects.select_related("from_location", "to_location", "created_by").prefetch_related("items__variant")[:25]
        return render(request, self.template_name, {"form": form, "formset": formset, "transfers": transfers})

    def post(self, request):
        form = StockTransferForm(request.POST)
        formset = TransferLineFormSet(request.POST, prefix="items")
        if form.is_valid() and formset.is_valid():
            items = [{"variant": f.cleaned_data["variant"], "quantity": f.cleaned_data["quantity"]} for f in formset if f.cleaned_data]
            try:
                trf = transfer_stock(
                    from_location=form.cleaned_data["from_location"],
                    to_location=form.cleaned_data["to_location"],
                    transfer_date=form.cleaned_data["transfer_date"],
                    notes=form.cleaned_data.get("notes", ""),
                    items_data=items,
                    user=request.user,
                    request=request,
                )
                messages.success(request, f"Stock transfer {trf.transfer_number} completed.")
                return redirect("inventory:stock_transfers")
            except (InsufficientStockError, ValidationError) as exc:
                form.add_error(None, str(exc))
        transfers = StockTransfer.objects.select_related("from_location", "to_location", "created_by").prefetch_related("items__variant")[:25]
        return render(request, self.template_name, {"form": form, "formset": formset, "transfers": transfers})


class StockCountListCreateView(RoleRequiredMixin, View):
    allowed_roles = INVENTORY_WRITE_ROLES
    template_name = "inventory/stock_counts.html"

    def get(self, request):
        form = StockCountForm(initial={"count_date": timezone.localdate(), "location": StoreLocation.get_default().pk})
        formset = CountLineFormSet(prefix="items")
        counts = StockCount.objects.select_related("location", "created_by").prefetch_related("items__variant")[:25]
        return render(request, self.template_name, {"form": form, "formset": formset, "counts": counts})

    def post(self, request):
        form = StockCountForm(request.POST)
        formset = CountLineFormSet(request.POST, prefix="items")
        if form.is_valid() and formset.is_valid():
            items = [{"variant": f.cleaned_data["variant"], "counted_quantity": f.cleaned_data["counted_quantity"]} for f in formset if f.cleaned_data]
            try:
                sc = record_stock_count(
                    location=form.cleaned_data["location"],
                    count_date=form.cleaned_data["count_date"],
                    notes=form.cleaned_data.get("notes", ""),
                    items_data=items,
                    user=request.user,
                    request=request,
                )
                messages.success(request, f"Stock count {sc.count_number} posted and variances reconciled.")
                return redirect("inventory:stock_counts")
            except ValidationError as exc:
                form.add_error(None, str(exc))
        counts = StockCount.objects.select_related("location", "created_by").prefetch_related("items__variant")[:25]
        return render(request, self.template_name, {"form": form, "formset": formset, "counts": counts})


class ProductImportExportView(RoleRequiredMixin, View):
    allowed_roles = INVENTORY_WRITE_ROLES
    template_name = "inventory/import_export.html"

    def get(self, request):
        if request.GET.get("template") == "xlsx":
            headers = ["Product Name", "Purchase UOM", "Default Sale UOM", "Model Number", "Quantity", "Cost Price", "Selling Price"]
            sample_rows = [
                ["Men's Sports Shoes", "CTN-2 Dozen", "DOZEN", "621-1", 10, 20.000, 36.000],
                ["Ladies Casual Sandals", "CTN-1 Dozen", "DOZEN", "HA-014", 15, 18.000, 28.000],
                ["Plastic Men's Chappal", "CTN-3 Dozen", "DOZEN", "XF6-15", 8, 15.000, 22.500],
            ]
            return export_excel_response("marina_stock_import_template", "StockList", headers, sample_rows)
        fmt = request.GET.get("export", "").lower()
        if fmt in ("csv", "xlsx"):
            title, headers, rows = report_stock()
            if fmt == "csv":
                return export_csv_response("marina_catalog_stock", headers, rows)
            return export_excel_response("marina_catalog_stock", title, headers, rows)
        return render(
            request,
            self.template_name,
            {"form": ProductImportForm(initial={"location": StoreLocation.get_default().pk})},
        )

    def _preview_temp_path(self, token: str) -> str | None:
        try:
            parsed = uuid.UUID(str(token))
        except (ValueError, TypeError):
            return None
        return os.path.join(tempfile.gettempdir(), f"marina_import_{parsed.hex}")

    def post(self, request):
        action = request.POST.get("action", "import")
        if action == "confirm":
            token = request.POST.get("preview_token", "").strip()
            sess_info = request.session.get("pending_product_import")
            if not token or not sess_info or sess_info.get("token") != token:
                messages.error(request, "Import preview expired or invalid. Please upload the file again.")
                return redirect("inventory:import_export")
            tmp_path = self._preview_temp_path(token)
            if not tmp_path or not os.path.exists(tmp_path):
                messages.error(request, "Preview file is no longer available. Please upload again.")
                return redirect("inventory:import_export")
            try:
                loc = StoreLocation.objects.filter(pk=sess_info.get("location_id")).first() or StoreLocation.get_default()
                stock_mode = sess_info.get("stock_mode") or "skip_existing_stock"
                with open(tmp_path, "rb") as f:
                    content = f.read()
                uploaded = SimpleUploadedFile(sess_info.get("filename") or "import.xlsx", content)
                res = import_products_from_file(
                    uploaded,
                    user=request.user,
                    location=loc,
                    request=request,
                    stock_mode=stock_mode,
                    skip_duplicates=True,
                )
                msg = (
                    f"Import complete: {res['created']} variants created, {res['updated']} updated, "
                    f"{res['stock_cartons_added']} cartons ({res['stock_dozens_added']} dozen / {res['stock_pairs_added']} pairs) added."
                )
                if res.get("skipped_duplicates"):
                    msg += f" {res['skipped_duplicates']} duplicate row(s) skipped."
                messages.success(request, msg)
                return render(
                    request,
                    self.template_name,
                    {
                        "form": ProductImportForm(initial={"location": loc.pk, "stock_mode": stock_mode}),
                        "import_summary": res,
                    },
                )
            except Exception as exc:
                messages.error(request, f"Import failed: {exc}")
                return redirect("inventory:import_export")
            finally:
                request.session.pop("pending_product_import", None)
                if tmp_path and os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass

        form = ProductImportForm(request.POST, request.FILES)
        if form.is_valid():
            uploaded = form.cleaned_data["file"]
            loc = form.cleaned_data.get("location") or StoreLocation.get_default()
            stock_mode = form.cleaned_data.get("stock_mode") or "add"
            if action == "preview":
                try:
                    raw_bytes = uploaded.read()
                    preview_file = SimpleUploadedFile(uploaded.name, raw_bytes)
                    preview = preview_products_from_file(preview_file)
                    token = uuid.uuid4().hex
                    tmp_path = self._preview_temp_path(token)
                    with open(tmp_path, "wb") as f:
                        f.write(raw_bytes)
                    request.session["pending_product_import"] = {
                        "token": token,
                        "filename": uploaded.name,
                        "location_id": loc.pk,
                        "stock_mode": stock_mode,
                    }
                    return render(
                        request,
                        self.template_name,
                        {
                            "form": ProductImportForm(initial={"location": loc.pk, "stock_mode": stock_mode}),
                            "preview": preview,
                            "preview_token": token,
                            "preview_filename": uploaded.name,
                            "preview_stock_mode": stock_mode,
                            "preview_location": loc,
                        },
                    )
                except Exception as exc:
                    form.add_error("file", str(exc))
                    return render(request, self.template_name, {"form": form})
            try:
                res = import_products_from_file(
                    uploaded,
                    user=request.user,
                    location=loc,
                    request=request,
                    stock_mode=stock_mode,
                )
                msg = (
                    f"Import complete: {res['created']} variants created, {res['updated']} updated, "
                    f"{res['stock_cartons_added']} cartons ({res['stock_dozens_added']} dozen / {res['stock_pairs_added']} pairs) added."
                )
                if res["missing_price_count"]:
                    msg += f" Note: {res['missing_price_count']} rows had blank prices (set to 0.000 KD)."
                messages.success(request, msg)
                return render(
                    request,
                    self.template_name,
                    {
                        "form": ProductImportForm(initial={"location": loc.pk, "stock_mode": stock_mode}),
                        "import_summary": res,
                    },
                )
            except Exception as exc:
                form.add_error("file", str(exc))
        return render(request, self.template_name, {"form": form})


class LowStockListView(RoleRequiredMixin, ListView):
    allowed_roles = INVENTORY_READ_ROLES
    template_name = "inventory/low_stock_list.html"
    context_object_name = "variants"

    def get_queryset(self):
        status_filter = self.request.GET.get("filter", "").strip()
        if status_filter == "out":
            return get_out_of_stock_variants().order_by("product__description", "sku")
        return get_low_stock_variants().order_by("calculated_pairs", "product__description", "sku")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["low_count"] = get_low_stock_variants().filter(calculated_pairs__gt=0).count()
        ctx["out_count"] = get_out_of_stock_variants().count()
        return ctx


class CategoryBrandManageView(RoleRequiredMixin, View):
    allowed_roles = INVENTORY_WRITE_ROLES
    template_name = "inventory/categories_brands.html"

    def get(self, request):
        return render(
            request,
            self.template_name,
            {
                "categories": Category.objects.all(),
                "brands": Brand.objects.all(),
                "category_form": CategoryForm(),
                "brand_form": BrandForm(),
            },
        )

    def post(self, request):
        action = request.POST.get("form_type")
        cat_form = CategoryForm(request.POST if action == "category" else None)
        brand_form = BrandForm(request.POST if action == "brand" else None)
        if action == "category" and cat_form.is_valid():
            cat_form.save()
            messages.success(request, "Category added.")
            return redirect("inventory:categories_brands")
        if action == "brand" and brand_form.is_valid():
            brand_form.save()
            messages.success(request, "Brand added.")
            return redirect("inventory:categories_brands")
        return render(
            request,
            self.template_name,
            {
                "categories": Category.objects.all(),
                "brands": Brand.objects.all(),
                "category_form": cat_form,
                "brand_form": brand_form,
            },
        )
