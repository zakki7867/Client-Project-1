from django import forms
from django.forms import formset_factory
from apps.core.models import StoreLocation, StoreSettings
from .models import Brand, Category, Product, ProductVariant, StockMovement


class CategoryForm(forms.ModelForm):
    class Meta:
        model = Category
        fields = ["name"]


class BrandForm(forms.ModelForm):
    class Meta:
        model = Brand
        fields = ["name"]


class ProductForm(forms.ModelForm):
    carton_stock = forms.IntegerField(min_value=0, required=False, label="Carton")
    pairs_stock = forms.IntegerField(min_value=0, required=False, label="Pairs")

    class Meta:
        model = Product
        fields = [
            "name",
            "style_code",
            "category",
            "brand",
            "gender",
            "units_per_degen",
            "image",
            "status",
            "description",
        ]
        labels = {
            "name": "Product Name",
            "style_code": "Model No",
            "category": "Category",
            "units_per_degen": "Pairs per Carton",
        }
        widgets = {
            "description": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance or not self.instance.pk:
            return
        variants = list(self.instance.variants.with_stock())
        if len(variants) == 1:
            v = variants[0]
            self.fields["carton_stock"].initial = v.current_stock
            self.fields["pairs_stock"].initial = v.current_pairs
        else:
            self.fields.pop("carton_stock", None)
            self.fields.pop("pairs_stock", None)


class ProductCreateForm(ProductForm):
    """Combined product + optional initial wholesale carton/SKU & opening stock form."""

    initial_size = forms.CharField(max_length=20, required=False, initial="Assorted", label="Pack / Size Range")
    initial_color = forms.CharField(max_length=50, required=False, initial="Standard", label="Color")
    initial_sku = forms.CharField(max_length=64, required=False, label="SKU / Code (Optional)")
    cost_price = forms.DecimalField(
        max_digits=13,
        decimal_places=3,
        min_value=0,
        required=False,
        label="Cost Price per Carton (KD)",
    )
    wholesale_price = forms.DecimalField(
        max_digits=13,
        decimal_places=3,
        min_value=0,
        required=False,
        label="Wholesale Selling Price per Carton (KD)",
    )
    reorder_level = forms.IntegerField(
        min_value=0,
        initial=10,
        required=False,
        label="Low Stock Alert Threshold (Carton)",
    )
    opening_stock = forms.IntegerField(
        min_value=0,
        initial=0,
        required=False,
        label="Carton",
    )
    opening_pairs = forms.IntegerField(
        min_value=0,
        required=False,
        label="Pairs",
        help_text="Auto-calculated as Carton × Pairs per Carton when left blank, or enter exact pairs.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields.pop("carton_stock", None)
        self.fields.pop("pairs_stock", None)
        if not self.is_bound and not self.initial.get("units_per_degen"):
            self.initial["units_per_degen"] = StoreSettings.get_settings().default_pairs_per_carton
            self.fields["units_per_degen"].initial = self.initial["units_per_degen"]


class ProductVariantForm(forms.ModelForm):
    model_no = forms.CharField(max_length=50, required=False, label="Model No")
    carton_stock = forms.IntegerField(min_value=0, required=False, label="Carton")
    pairs_stock = forms.IntegerField(min_value=0, required=False, label="Pairs")

    class Meta:
        model = ProductVariant
        fields = [
            "size",
            "color",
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
    variant = forms.ModelChoiceField(queryset=ProductVariant.objects.select_related("product", "product__brand"))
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
        help_text="Leave blank to convert Carton Qty × Pairs per Carton automatically, or enter exact pairs.",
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
    variant = forms.ModelChoiceField(queryset=ProductVariant.objects.select_related("product", "product__brand"))
    quantity = forms.IntegerField(min_value=1)


TransferLineFormSet = formset_factory(TransferLineForm, extra=1, min_num=1, validate_min=True)


class StockCountForm(forms.Form):
    location = forms.ModelChoiceField(queryset=StoreLocation.objects.filter(is_active=True))
    count_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))


class CountLineForm(forms.Form):
    variant = forms.ModelChoiceField(queryset=ProductVariant.objects.select_related("product", "product__brand"))
    counted_quantity = forms.IntegerField(min_value=0)


CountLineFormSet = formset_factory(CountLineForm, extra=1, min_num=1, validate_min=True)


class ProductImportForm(forms.Form):
    file = forms.FileField(
        help_text="Upload .csv or .xlsx with columns: Product Name, Model No, Category, Brand, Pairs Per Carton, Size, Color, SKU, Barcode, Cost, Wholesale, Reorder Level, Carton, Pairs"
    )
