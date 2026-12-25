from django import forms
from django.forms import formset_factory
from apps.core.models import StoreLocation, StoreSettings
from .models import (
    PAIRS_PER_DOZEN,
    Brand,
    Category,
    Product,
    ProductVariant,
    StockMovement,
    format_purchase_uom,
    parse_purchase_uom_dozens,
)


class CategoryForm(forms.ModelForm):
    class Meta:
        model = Category
        fields = ["name"]


class BrandForm(forms.ModelForm):
    class Meta:
        model = Brand
        fields = ["name"]


class ProductForm(forms.ModelForm):
    category = forms.ModelChoiceField(
        queryset=Category.objects.all(),
        required=False,
        empty_label="General (Default)",
        label="Product Category (Optional)",
    )
    dozens_per_carton = forms.IntegerField(
        min_value=1,
        required=False,
        label="Dozens per Carton",
        help_text="Number of dozens packed in 1 purchased carton (e.g., 2 for CTN-2 Dozen).",
    )
    pairs_per_dozen = forms.IntegerField(
        min_value=1,
        initial=PAIRS_PER_DOZEN,
        required=False,
        label="Pairs per Dozen",
        help_text="Standard wholesale dozen = 12 pairs (1 Carton = Dozens per Carton × Pairs per Dozen).",
    )
    carton_stock = forms.IntegerField(min_value=0, required=False, label="Number of Cartons")
    pairs_stock = forms.IntegerField(min_value=0, required=False, label="Total Pairs")

    class Meta:
        model = Product
        fields = [
            "description",
            "product_code",
            "style_code",
            "category",
            "purchase_uom",
            "dozens_per_carton",
            "pairs_per_dozen",
            "units_per_degen",
            "gender",
            "image",
            "status",
            "notes",
        ]
        labels = {
            "description": "Product Name / Description",
            "product_code": "Product Code (Optional)",
            "style_code": "Model Number",
            "purchase_uom": "Purchase Unit (e.g. CTN-2 Dozen)",
            "units_per_degen": "Pairs per Carton (Auto)",
            "notes": "Notes",
        }
        widgets = {
            "description": forms.TextInput(attrs={"placeholder": "e.g., Men's Sports Shoes"}),
            "product_code": forms.TextInput(attrs={"placeholder": "Leave blank if none"}),
            "style_code": forms.TextInput(attrs={"placeholder": "e.g., 621-1"}),
            "purchase_uom": forms.TextInput(attrs={"placeholder": "e.g., CTN-2 Dozen"}),
            "units_per_degen": forms.HiddenInput(),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance or not self.instance.pk:
            if not self.is_bound and not self.initial.get("dozens_per_carton"):
                ppc = self.initial.get("units_per_degen") or StoreSettings.get_settings().default_pairs_per_carton
                if ppc and int(ppc) % PAIRS_PER_DOZEN == 0:
                    self.fields["dozens_per_carton"].initial = int(ppc) // PAIRS_PER_DOZEN
                    if not self.initial.get("purchase_uom"):
                        self.fields["purchase_uom"].initial = format_purchase_uom(int(ppc) // PAIRS_PER_DOZEN)
            return
        if self.instance.units_per_degen and self.instance.units_per_degen % PAIRS_PER_DOZEN == 0:
            self.fields["dozens_per_carton"].initial = self.instance.units_per_degen // PAIRS_PER_DOZEN
        variants = list(self.instance.variants.with_stock())
        if len(variants) == 1:
            v = variants[0]
            self.fields["carton_stock"].initial = v.current_stock
            self.fields["pairs_stock"].initial = v.current_pairs
        else:
            self.fields.pop("carton_stock", None)
            self.fields.pop("pairs_stock", None)

    def clean(self):
        cleaned = super().clean()
        dpc = cleaned.get("dozens_per_carton")
        ppd = int(cleaned.get("pairs_per_dozen") or PAIRS_PER_DOZEN)
        puom = (cleaned.get("purchase_uom") or "").strip()
        ppc = cleaned.get("units_per_degen")
        if dpc:
            cleaned["units_per_degen"] = int(dpc) * ppd
            cleaned["purchase_uom"] = format_purchase_uom(int(dpc))
        elif puom:
            parsed = parse_purchase_uom_dozens(puom)
            if parsed:
                cleaned["units_per_degen"] = parsed * ppd
                cleaned["purchase_uom"] = puom
        elif ppc and int(ppc) % PAIRS_PER_DOZEN == 0:
            cleaned["purchase_uom"] = format_purchase_uom(int(ppc) // PAIRS_PER_DOZEN)
        return cleaned

    def save(self, commit=True):
        instance = super().save(commit=False)
        if not instance.category_id:
            default_cat, _ = Category.objects.get_or_create(name="General")
            instance.category = default_cat
        if not instance.sale_uom:
            instance.sale_uom = "DOZEN"
        if commit:
            instance.save()
            self.save_m2m()
        return instance


class ProductCreateForm(ProductForm):
    """Combined product + optional initial wholesale carton/SKU & opening stock form."""

    initial_sku = forms.CharField(max_length=64, required=False, label="SKU / Code (Optional)")
    cost_price = forms.DecimalField(
        max_digits=13,
        decimal_places=3,
        min_value=0,
        required=False,
        label="Purchase Cost Price per Dozen (KD)",
    )
    wholesale_price = forms.DecimalField(
        max_digits=13,
        decimal_places=3,
        min_value=0,
        required=False,
        label="Selling Price per Dozen (KD)",
    )
    reorder_level = forms.IntegerField(
        min_value=0,
        initial=10,
        required=False,
        label="Low Stock Alert Threshold (Dozen)",
    )
    opening_stock = forms.IntegerField(
        min_value=0,
        initial=0,
        required=False,
        label="Number of Cartons",
    )
    opening_pairs = forms.IntegerField(
        min_value=0,
        required=False,
        label="Total Pairs",
        help_text="Auto-calculated as Cartons × Dozens per Carton × Pairs per Dozen when left blank.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields.pop("carton_stock", None)
        self.fields.pop("pairs_stock", None)
        if not self.is_bound and not self.initial.get("units_per_degen"):
            default_ppc = StoreSettings.get_settings().default_pairs_per_carton
            self.initial["units_per_degen"] = default_ppc
            self.fields["units_per_degen"].initial = default_ppc
            if default_ppc % PAIRS_PER_DOZEN == 0:
                self.fields["dozens_per_carton"].initial = default_ppc // PAIRS_PER_DOZEN
                self.fields["purchase_uom"].initial = format_purchase_uom(default_ppc // PAIRS_PER_DOZEN)


class ProductVariantForm(forms.ModelForm):
    model_no = forms.CharField(max_length=50, required=False, label="Model Number")
    carton_stock = forms.IntegerField(min_value=0, required=False, label="Carton")
    pairs_stock = forms.IntegerField(min_value=0, required=False, label="Pairs")

    class Meta:
        model = ProductVariant
        fields = [
            "sku",
            "barcode",
            "cost_price",
            "wholesale_price",
            "reorder_level",
            "is_active",
        ]

    def __init__(self, *args, **kwargs):
        product = kwargs.pop("product", None)
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk:
            self.fields["model_no"].initial = self.instance.product.style_code
            self.fields["carton_stock"].initial = self.instance.current_stock
            self.fields["pairs_stock"].initial = self.instance.current_pairs
        elif product is not None:
            self.fields["model_no"].initial = product.style_code

    def clean_barcode(self):
        barcode = self.cleaned_data.get("barcode")
        return barcode.strip() if barcode else None


class StockMovementForm(forms.Form):
    location = forms.ModelChoiceField(queryset=StoreLocation.objects.filter(is_active=True))
    variant = forms.ModelChoiceField(queryset=ProductVariant.objects.select_related("product", "product__category"))
    movement_type = forms.ChoiceField(
        choices=[
            (StockMovement.MovementType.ADJUSTMENT, "Stock Adjustment (+/-)"),
            (StockMovement.MovementType.PURCHASE, "Stock Received (+)"),
            (StockMovement.MovementType.OPENING_STOCK, "Opening Stock (+)"),
            (StockMovement.MovementType.DAMAGE, "Damaged / Write-Off (-)"),
            (StockMovement.MovementType.SALE_RETURN, "Sales Return (+)"),
            (StockMovement.MovementType.PURCHASE_RETURN, "Purchase Return (-)"),
        ]
    )
    direction = forms.ChoiceField(
        choices=StockMovement.Direction.choices,
        required=False,
        help_text="Used for Stock Adjustment (+/-); automatic for other types.",
    )
    quantity = forms.IntegerField(min_value=0, initial=0, required=False, label="Carton Qty")
    pair_quantity = forms.IntegerField(
        min_value=0,
        required=False,
        label="Pairs Qty",
        help_text="Leave blank to convert Carton Qty × Dozens per Carton × Pairs per Dozen automatically, or enter exact pairs.",
    )
    reason = forms.CharField(max_length=120, required=False)
    reference = forms.CharField(max_length=120, required=False)
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def clean(self):
        cleaned = super().clean()
        carton_qty = int(cleaned.get("quantity") or 0)
        pair_qty = cleaned.get("pair_quantity")
        cleaned["quantity"] = carton_qty
        if carton_qty <= 0 and (pair_qty is None or int(pair_qty) <= 0):
            raise forms.ValidationError("Enter a positive Carton Qty or Pairs Qty.")
        return cleaned


class StockTransferForm(forms.Form):
    from_location = forms.ModelChoiceField(queryset=StoreLocation.objects.filter(is_active=True))
    to_location = forms.ModelChoiceField(queryset=StoreLocation.objects.filter(is_active=True))
    transfer_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))


class TransferLineForm(forms.Form):
    variant = forms.ModelChoiceField(queryset=ProductVariant.objects.select_related("product", "product__category"))
    quantity = forms.IntegerField(min_value=1)


TransferLineFormSet = formset_factory(TransferLineForm, extra=1, min_num=1, validate_min=True)


class StockCountForm(forms.Form):
    location = forms.ModelChoiceField(queryset=StoreLocation.objects.filter(is_active=True))
    count_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))


class CountLineForm(forms.Form):
    variant = forms.ModelChoiceField(queryset=ProductVariant.objects.select_related("product", "product__category"))
    counted_quantity = forms.IntegerField(min_value=0)


CountLineFormSet = formset_factory(CountLineForm, extra=1, min_num=1, validate_min=True)


class ProductImportForm(forms.Form):
    STOCK_MODE_CHOICES = [
        ("add", "Add imported cartons as Opening Stock"),
        ("skip_existing_stock", "Only add stock for NEW products (skip stock on existing)"),
        ("set", "Set / update stock count to match Excel exactly"),
    ]
    file = forms.FileField(
        label="Excel / CSV Product File",
        help_text="Supports your Stock List format (Article no, Carton / qty, Carton Per Dozen, Description, Cost price, selling price) or the full ERP template (.xlsx / .csv).",
    )
    location = forms.ModelChoiceField(
        queryset=StoreLocation.objects.filter(is_active=True),
        required=False,
        label="Target Store / Warehouse",
        help_text="Leave default to import stock into Main Store.",
    )
    stock_mode = forms.ChoiceField(
        choices=STOCK_MODE_CHOICES,
        initial="add",
        required=False,
        label="Stock Import Mode",
    )
