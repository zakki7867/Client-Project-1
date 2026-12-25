import re
from decimal import Decimal, ROUND_HALF_UP
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _

from apps.core.models import (
    AllObjectsManager,
    SoftDeleteModel,
    SoftDeleteQuerySet,
    StoreLocation,
    TimeStampedModel,
)
from apps.core.validators import validate_image_upload

PAIRS_PER_DOZEN = 12


def parse_purchase_uom_dozens(raw) -> int | None:
    """Parse any configurable carton UOM string such as 'CTN-2 Dozen', 'CTN 4', '3 doz', or '2'."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(\.0+)?", text):
        val = int(float(text))
        return val if val >= 1 else None
    match = re.search(r"ctn\s*[-_/]?\s*(\d+)\s*(?:doz(?:en)?s?|dzn)?", text, flags=re.IGNORECASE)
    if match:
        val = int(match.group(1))
        return val if val >= 1 else None
    match = re.search(r"(\d+)\s*(?:doz(?:en)?s?|dzn)", text, flags=re.IGNORECASE)
    if match:
        val = int(match.group(1))
        return val if val >= 1 else None
    return None


def format_purchase_uom(dozens_per_carton: int) -> str:
    return f"CTN-{int(dozens_per_carton)} Dozen"


def format_pairs_as_dozens(pairs: int) -> str:
    """Format an exact pair count as 'X Dozen (Y Pairs)' or 'X Dozen + R Pairs (Y Pairs)'."""
    total = int(pairs or 0)
    sign = "-" if total < 0 else ""
    abs_pairs = abs(total)
    dozens, rem = divmod(abs_pairs, PAIRS_PER_DOZEN)
    if rem:
        return f"{sign}{dozens} Dozen + {rem} Pair{'s' if rem != 1 else ''} ({total} Pairs)"
    return f"{sign}{dozens} Dozen ({total} Pairs)"


class Category(TimeStampedModel):
    name = models.CharField(max_length=100, unique=True)
    slug = models.SlugField(max_length=120, unique=True, blank=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "Categories"

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class Brand(TimeStampedModel):
    name = models.CharField(max_length=100, unique=True)
    slug = models.SlugField(max_length=120, unique=True, blank=True)

    class Meta:
        ordering = ["name"]

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class Product(SoftDeleteModel):
    """Master wholesale footwear item (e.g., Description + Model Number HA-11) with configurable Degen pack size."""

    class Gender(models.TextChoices):
        MEN = "MEN", _("Men")
        WOMEN = "WOMEN", _("Women")
        KIDS = "KIDS", _("Kids")
        UNISEX = "UNISEX", _("Unisex")

    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", _("Active")
        INACTIVE = "INACTIVE", _("Inactive")

    description = models.CharField(max_length=255, db_index=True, verbose_name="Description")
    product_code = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_index=True,
        verbose_name="Product Code",
        help_text="Optional internal product code (never auto-invented on import).",
    )
    style_code = models.CharField(
        max_length=50,
        blank=True,
        db_index=True,
        verbose_name="Model Number",
        help_text="Model or item reference number (e.g., HA-11, HA-02).",
    )
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="products")
    brand = models.ForeignKey(Brand, on_delete=models.SET_NULL, related_name="products", null=True, blank=True)
    gender = models.CharField(max_length=10, choices=Gender.choices, default=Gender.UNISEX, db_index=True)
    purchase_uom = models.CharField(
        max_length=32,
        blank=True,
        default="",
        verbose_name="Purchase UOM",
        help_text="Configurable carton pack unit (e.g., CTN-1 Dozen, CTN-2 Dozen, CTN-3 Dozen, CTN-4 Dozen).",
    )
    sale_uom = models.CharField(
        max_length=20,
        blank=True,
        default="DOZEN",
        verbose_name="Default Sale UOM",
        help_text="Default wholesale selling unit (DOZEN = 12 pairs).",
    )
    units_per_degen = models.PositiveIntegerField(
        default=24,
        validators=[MinValueValidator(1)],
        verbose_name="Pairs per Carton",
        help_text="Configurable number of shoe pairs in 1 Carton (e.g., 12 = 1 Dozen, 24 = 2 Dozen, 36 = 3 Dozen, 48 = 4 Dozen).",
    )
    unit = models.CharField(max_length=20, default="DEGEN")
    image = models.ImageField(upload_to="products/", blank=True, null=True, validators=[validate_image_upload])
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE, db_index=True)
    notes = models.TextField(blank=True, verbose_name="Notes")

    class Meta:
        ordering = ["description"]

    def __str__(self):
        return f"{self.description} ({self.style_code})" if self.style_code else self.description

    @property
    def name(self) -> str:
        return self.description

    @name.setter
    def name(self, value: str) -> None:
        self.description = value

    @property
    def model_number(self) -> str:
        return self.style_code

    @model_number.setter
    def model_number(self, value: str) -> None:
        self.style_code = value

    @property
    def dozens_per_carton(self) -> int | float:
        """Number of dozens in 1 purchased carton (exact int when divisible by 12)."""
        ppc = int(self.units_per_degen or PAIRS_PER_DOZEN)
        if ppc % PAIRS_PER_DOZEN == 0:
            return ppc // PAIRS_PER_DOZEN
        return round(ppc / PAIRS_PER_DOZEN, 2)

    @property
    def purchase_uom_display(self) -> str:
        if self.purchase_uom:
            return self.purchase_uom
        dpc = self.dozens_per_carton
        return f"CTN-{dpc} Dozen" if isinstance(dpc, int) else f"CTN-{dpc:g} Dozen"

    def save(self, *args, **kwargs):
        if self.purchase_uom:
            parsed = parse_purchase_uom_dozens(self.purchase_uom)
            if parsed and not self.units_per_degen:
                self.units_per_degen = parsed * PAIRS_PER_DOZEN
        elif self.units_per_degen and self.units_per_degen % PAIRS_PER_DOZEN == 0:
            self.purchase_uom = format_purchase_uom(self.units_per_degen // PAIRS_PER_DOZEN)
        if not self.sale_uom:
            self.sale_uom = "DOZEN"
        super().save(*args, **kwargs)


class ProductVariantQuerySet(SoftDeleteQuerySet):
    def with_stock(self):
        return self.annotate(
            calculated_stock=Coalesce(Sum("stock_movements__signed_quantity"), Value(0)),
            calculated_pairs=Coalesce(Sum("stock_movements__signed_pair_quantity"), Value(0)),
        )

    def low_stock(self):
        # Alert threshold (reorder_level) is evaluated in available dozens (pairs <= reorder_level * 12).
        return self.with_stock().filter(calculated_pairs__lte=F("reorder_level") * PAIRS_PER_DOZEN)

    def out_of_stock(self):
        return self.with_stock().filter(calculated_pairs__lte=0)


class ActiveVariantManager(models.Manager):
    def get_queryset(self):
        return ProductVariantQuerySet(self.model, using=self._db).filter(is_deleted=False)

    def with_stock(self):
        return self.get_queryset().with_stock()

    def low_stock(self):
        return self.get_queryset().low_stock()

    def out_of_stock(self):
        return self.get_queryset().out_of_stock()


class ProductVariant(SoftDeleteModel):
    """Specific wholesale pack/SKU of a Product. Stock & pricing are tracked per Degen/Carton."""

    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="variants")
    size = models.CharField(max_length=20, db_index=True, blank=True, default="")
    color = models.CharField(max_length=50, db_index=True, blank=True, default="")
    sku = models.CharField(max_length=64, unique=True, blank=True, db_index=True)
    barcode = models.CharField(max_length=64, unique=True, null=True, blank=True, db_index=True)
    cost_price = models.DecimalField(
        max_digits=13,
        decimal_places=3,
        validators=[MinValueValidator(Decimal("0.000"))],
        verbose_name="Purchase Cost Price per Dozen (KD)",
    )
    wholesale_price = models.DecimalField(
        max_digits=13,
        decimal_places=3,
        validators=[MinValueValidator(Decimal("0.000"))],
        verbose_name="Selling Price per Dozen (KD)",
    )
    reorder_level = models.PositiveIntegerField(
        default=10,
        verbose_name="Low Stock Alert Threshold (Dozen)",
    )
    is_active = models.BooleanField(default=True, db_index=True)

    objects = ActiveVariantManager()
    all_objects = AllObjectsManager()

    class Meta:
        ordering = ["product__description", "sku"]
        indexes = [
            models.Index(fields=["sku"]),
            models.Index(fields=["barcode"]),
        ]

    def clean(self):
        if self.barcode == "":
            self.barcode = None

    def save(self, *args, **kwargs):
        if self.barcode == "":
            self.barcode = None
        if not self.sku:
            raw_code = slugify(self.product.style_code).replace("-", "").upper()
            raw_desc = slugify(self.product.description).replace("-", "").upper()[:6]
            prefix = raw_code or raw_desc or "ITEM"
            parts = [prefix]
            sz = slugify(self.size).upper()
            col = slugify(self.color)[:3].upper()
            if sz:
                parts.append(sz)
            if col:
                parts.append(col)
            base_sku = "-".join(parts)
            candidate = base_sku
            suffix = 1
            while ProductVariant.all_objects.filter(sku=candidate).exclude(pk=self.pk).exists():
                suffix += 1
                candidate = f"{base_sku}-{suffix}"
            self.sku = candidate
        super().save(*args, **kwargs)

    def __str__(self):
        model_ref = f" [{self.product.style_code}]" if self.product.style_code else ""
        return f"{self.product.description}{model_ref} ({self.sku})"

    @property
    def model_no(self) -> str:
        return self.product.style_code

    @property
    def model_number(self) -> str:
        return self.product.style_code

    @property
    def units_per_degen(self) -> int:
        return int(self.product.units_per_degen or 1)

    @property
    def current_stock(self) -> int:
        if hasattr(self, "calculated_stock") and self.calculated_stock is not None:
            return int(self.calculated_stock)
        total = self.stock_movements.aggregate(total=Coalesce(Sum("signed_quantity"), Value(0)))["total"]
        return int(total or 0)

    @property
    def carton_stock(self) -> int:
        return self.current_stock

    @property
    def current_pairs(self) -> int:
        if hasattr(self, "calculated_pairs") and self.calculated_pairs is not None:
            return int(self.calculated_pairs)
        total = self.stock_movements.aggregate(total=Coalesce(Sum("signed_pair_quantity"), Value(0)))["total"]
        return int(total or 0)

    @property
    def pairs_stock(self) -> int:
        return self.current_pairs

    def current_stock_at(self, location: StoreLocation | None = None) -> int:
        if location is None:
            return self.current_stock
        bal = self.location_balances.filter(location=location).first()
        if bal is not None:
            return int(bal.quantity)
        total = self.stock_movements.filter(location=location).aggregate(
            total=Coalesce(Sum("signed_quantity"), Value(0))
        )["total"]
        return int(total or 0)

    def current_pairs_at(self, location: StoreLocation | None = None) -> int:
        if location is None:
            return self.current_pairs
        bal = self.location_balances.filter(location=location).first()
        if bal is not None:
            return int(bal.pair_quantity)
        total = self.stock_movements.filter(location=location).aggregate(
            total=Coalesce(Sum("signed_pair_quantity"), Value(0))
        )["total"]
        return int(total or 0)

    @property
    def is_out_of_stock(self) -> bool:
        return self.current_pairs <= 0

    @property
    def is_low_stock(self) -> bool:
        return self.current_pairs <= int(self.reorder_level) * PAIRS_PER_DOZEN

    @property
    def dozens_per_carton(self) -> int | float:
        return self.product.dozens_per_carton

    @property
    def purchase_uom_display(self) -> str:
        return self.product.purchase_uom_display

    @property
    def available_dozens(self) -> int:
        total = self.current_pairs
        return total // PAIRS_PER_DOZEN if total >= 0 else -((-total) // PAIRS_PER_DOZEN)

    @property
    def loose_pairs(self) -> int:
        return abs(self.current_pairs) % PAIRS_PER_DOZEN

    @property
    def available_cartons_equiv(self) -> int:
        ppc = max(int(self.units_per_degen or PAIRS_PER_DOZEN), 1)
        total = self.current_pairs
        return total // ppc if total >= 0 else -((-total) // ppc)

    @property
    def available_stock_display(self) -> str:
        return format_pairs_as_dozens(self.current_pairs)

    @property
    def cost_per_dozen(self) -> Decimal:
        """Purchase cost price is stored directly per Dozen (12 pairs)."""
        return self.cost_price.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)

    @property
    def cost_per_carton(self) -> Decimal:
        """Derived purchase cost for 1 full carton based on its configured dozens per carton."""
        ppc = Decimal(max(int(self.units_per_degen or PAIRS_PER_DOZEN), 1))
        return (self.cost_price * ppc / Decimal(PAIRS_PER_DOZEN)).quantize(
            Decimal("0.001"), rounding=ROUND_HALF_UP
        )

    @property
    def cost_per_pair(self) -> Decimal:
        return (self.cost_price / Decimal(PAIRS_PER_DOZEN)).quantize(
            Decimal("0.001"), rounding=ROUND_HALF_UP
        )

    def stock_totals(self) -> dict:
        """Compute exact carton-purchased, dozen-purchased, dozen-sold, and remaining stock rollups from the ledger."""
        inbound_purchase_types = (
            StockMovement.MovementType.OPENING_STOCK,
            StockMovement.MovementType.PURCHASE,
        )
        pur_agg = self.stock_movements.filter(movement_type__in=inbound_purchase_types).aggregate(
            cartons=Coalesce(Sum("quantity"), Value(0)),
            pairs=Coalesce(Sum("pair_quantity"), Value(0)),
        )
        sale_agg = self.stock_movements.filter(movement_type=StockMovement.MovementType.SALE).aggregate(
            pairs=Coalesce(Sum("pair_quantity"), Value(0)),
        )
        ret_agg = self.stock_movements.filter(
            movement_type__in=(
                StockMovement.MovementType.SALE_RETURN,
                StockMovement.MovementType.CANCELLED_INVOICE,
            )
        ).aggregate(pairs=Coalesce(Sum("pair_quantity"), Value(0)))

        pur_cartons = int(pur_agg["cartons"] or 0)
        pur_pairs = int(pur_agg["pairs"] or 0)
        net_sold_pairs = max(int(sale_agg["pairs"] or 0) - int(ret_agg["pairs"] or 0), 0)
        avail_pairs = self.current_pairs
        return {
            "total_cartons_purchased": pur_cartons,
            "total_dozens_purchased": pur_pairs // PAIRS_PER_DOZEN,
            "total_pairs_purchased": pur_pairs,
            "total_dozens_sold": net_sold_pairs // PAIRS_PER_DOZEN,
            "total_pairs_sold": net_sold_pairs,
            "available_dozens": avail_pairs // PAIRS_PER_DOZEN if avail_pairs >= 0 else -((-avail_pairs) // PAIRS_PER_DOZEN),
            "available_pairs": avail_pairs,
            "loose_pairs": abs(avail_pairs) % PAIRS_PER_DOZEN,
        }


class StockBalance(TimeStampedModel):
    """Synchronized per-variant per-location stock balance locked during ledger mutations."""

    variant = models.ForeignKey(ProductVariant, on_delete=models.PROTECT, related_name="location_balances")
    location = models.ForeignKey(StoreLocation, on_delete=models.PROTECT, related_name="stock_balances")
    quantity = models.IntegerField(default=0)
    pair_quantity = models.IntegerField(default=0)

    class Meta:
        unique_together = [("variant", "location")]
        indexes = [
            models.Index(fields=["location", "variant"]),
        ]

    def __str__(self):
        return f"{self.variant.sku} @ {self.location.code}: {self.quantity}"


class StockMovement(models.Model):
    """Append-only stock ledger. Stock is never edited directly."""

    class MovementType(models.TextChoices):
        OPENING_STOCK = "OPENING_STOCK", _("Opening Stock (+)")
        PURCHASE = "PURCHASE", _("Stock Received (+)")
        SALE = "SALE", _("Wholesale Sale (-)")
        SALE_RETURN = "SALE_RETURN", _("Sales Return (+)")
        PURCHASE_RETURN = "PURCHASE_RETURN", _("Purchase Return (-)")
        CANCELLED_INVOICE = "CANCELLED_INVOICE", _("Cancelled Invoice Stock Restoration (+)")
        DAMAGE = "DAMAGE", _("Damage (-)")
        ADJUSTMENT = "ADJUSTMENT", _("Stock Adjustment (+/-)")
        TRANSFER_IN = "TRANSFER_IN", _("Transfer In (+)")
        TRANSFER_OUT = "TRANSFER_OUT", _("Transfer Out (-)")

    class Direction(models.TextChoices):
        IN = "IN", _("Stock In (+)")
        OUT = "OUT", _("Stock Out (-)")

    INBOUND_TYPES = {
        MovementType.OPENING_STOCK,
        MovementType.PURCHASE,
        MovementType.SALE_RETURN,
        MovementType.CANCELLED_INVOICE,
        MovementType.TRANSFER_IN,
    }
    OUTBOUND_TYPES = {
        MovementType.SALE,
        MovementType.PURCHASE_RETURN,
        MovementType.DAMAGE,
        MovementType.TRANSFER_OUT,
    }

    variant = models.ForeignKey(ProductVariant, on_delete=models.PROTECT, related_name="stock_movements")
    location = models.ForeignKey(
        StoreLocation,
        on_delete=models.PROTECT,
        related_name="stock_movements",
        null=True,
        blank=True,
    )
    movement_type = models.CharField(max_length=25, choices=MovementType.choices, db_index=True)
    direction = models.CharField(max_length=5, choices=Direction.choices, default=Direction.IN)
    quantity = models.PositiveIntegerField(default=0)
    signed_quantity = models.IntegerField(editable=False)
    previous_stock = models.IntegerField(default=0)
    new_stock = models.IntegerField(default=0)
    pair_quantity = models.PositiveIntegerField(default=0)
    signed_pair_quantity = models.IntegerField(default=0, editable=False)
    previous_pairs = models.IntegerField(default=0)
    new_pairs = models.IntegerField(default=0)
    reference = models.CharField(max_length=120, blank=True, db_index=True)
    reason = models.CharField(max_length=120, blank=True)
    notes = models.TextField(blank=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="stock_movements")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    @property
    def quantity_added(self) -> int:
        return self.quantity if self.direction == self.Direction.IN else 0

    @property
    def quantity_removed(self) -> int:
        return self.quantity if self.direction == self.Direction.OUT else 0

    @property
    def pairs_added(self) -> int:
        return self.pair_quantity if self.direction == self.Direction.IN else 0

    @property
    def pairs_removed(self) -> int:
        return self.pair_quantity if self.direction == self.Direction.OUT else 0

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["variant", "created_at"]),
            models.Index(fields=["location", "variant"]),
            models.Index(fields=["movement_type", "created_at"]),
        ]

    def __str__(self):
        sign = "+" if self.signed_quantity >= 0 else ""
        return f"{self.variant.sku} {self.movement_type} {sign}{self.signed_quantity}"

    def clean(self):
        qty = int(self.quantity or 0)
        pqty = int(self.pair_quantity or 0)
        if qty < 0 or pqty < 0 or (qty == 0 and pqty == 0):
            raise ValidationError("Carton or Pairs quantity must be greater than zero.")
        if self.location_id is None:
            self.location = StoreLocation.get_default()
        if self.movement_type in self.INBOUND_TYPES:
            self.direction = self.Direction.IN
        elif self.movement_type in self.OUTBOUND_TYPES:
            self.direction = self.Direction.OUT
        elif self.movement_type == self.MovementType.ADJUSTMENT:
            if self.direction not in (self.Direction.IN, self.Direction.OUT):
                raise ValidationError("Adjustment must specify IN or OUT direction.")
        self.signed_quantity = qty if self.direction == self.Direction.IN else -qty
        self.signed_pair_quantity = pqty if self.direction == self.Direction.IN else -pqty

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("StockMovement rows are immutable and cannot be edited.")
        self.clean()
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("StockMovement rows cannot be deleted.")


class StockTransfer(TimeStampedModel):
    transfer_number = models.CharField(max_length=40, unique=True, db_index=True)
    from_location = models.ForeignKey(StoreLocation, on_delete=models.PROTECT, related_name="transfers_out")
    to_location = models.ForeignKey(StoreLocation, on_delete=models.PROTECT, related_name="transfers_in")
    transfer_date = models.DateField(default=timezone.localdate, db_index=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="stock_transfers")

    class Meta:
        ordering = ["-transfer_date", "-id"]

    def __str__(self):
        return f"{self.transfer_number}: {self.from_location.code} -> {self.to_location.code}"


class StockTransferItem(models.Model):
    transfer = models.ForeignKey(StockTransfer, on_delete=models.CASCADE, related_name="items")
    variant = models.ForeignKey(ProductVariant, on_delete=models.PROTECT, related_name="transfer_items")
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])


class StockCount(TimeStampedModel):
    count_number = models.CharField(max_length=40, unique=True, db_index=True)
    location = models.ForeignKey(StoreLocation, on_delete=models.PROTECT, related_name="stock_counts")
    count_date = models.DateField(default=timezone.localdate, db_index=True)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="stock_counts")

    class Meta:
        ordering = ["-count_date", "-id"]

    def __str__(self):
        return f"{self.count_number} ({self.location.code})"


class StockCountItem(models.Model):
    stock_count = models.ForeignKey(StockCount, on_delete=models.CASCADE, related_name="items")
    variant = models.ForeignKey(ProductVariant, on_delete=models.PROTECT, related_name="count_items")
    system_quantity = models.IntegerField()
    counted_quantity = models.PositiveIntegerField()
    variance_quantity = models.IntegerField()
