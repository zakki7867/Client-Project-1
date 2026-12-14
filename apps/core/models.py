from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class TimeStampedModel(models.Model):
    """Abstract base model with created and updated timestamps."""

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class SoftDeleteQuerySet(models.QuerySet):
    """QuerySet supporting soft deletion filtering."""

    def active(self):
        return self.filter(is_deleted=False)

    def deleted(self):
        return self.filter(is_deleted=True)

    def delete(self):
        return super().update(is_deleted=True, deleted_at=timezone.now())


class ActiveManager(models.Manager):
    """Default manager returning only non-deleted records."""

    def get_queryset(self):
        return SoftDeleteQuerySet(self.model, using=self._db).filter(is_deleted=False)


class AllObjectsManager(models.Manager):
    """Manager returning all records including soft-deleted ones."""

    def get_queryset(self):
        return SoftDeleteQuerySet(self.model, using=self._db)


class SoftDeleteModel(TimeStampedModel):
    """Abstract base model implementing soft deletion."""

    is_deleted = models.BooleanField(default=False, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    objects = ActiveManager()
    all_objects = AllObjectsManager()

    class Meta:
        abstract = True

    def soft_delete(self):
        self.is_deleted = True
        self.deleted_at = timezone.now()
        self.save(update_fields=["is_deleted", "deleted_at", "updated_at"])

    def restore(self):
        self.is_deleted = False
        self.deleted_at = None
        self.save(update_fields=["is_deleted", "deleted_at", "updated_at"])

    def delete(self, using=None, keep_parents=False):
        self.soft_delete()


class StoreLocation(TimeStampedModel):
    """Physical store or warehouse location for multi-location stock tracking."""

    class LocationType(models.TextChoices):
        STORE = "STORE", _("Store / Showroom")
        WAREHOUSE = "WAREHOUSE", _("Warehouse / Godown")

    code = models.CharField(max_length=20, unique=True, db_index=True)
    name = models.CharField(max_length=120)
    location_type = models.CharField(max_length=15, choices=LocationType.choices, default=LocationType.STORE)
    state_code = models.CharField(max_length=10, default="KW", verbose_name="Governorate / Region")
    address = models.TextField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    is_default = models.BooleanField(default=False, db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        ordering = ["-is_default", "name"]

    def __str__(self):
        return f"{self.name} ({self.code})"

    def save(self, *args, **kwargs):
        if self.is_default:
            StoreLocation.objects.exclude(pk=self.pk).filter(is_default=True).update(is_default=False)
        super().save(*args, **kwargs)

    @classmethod
    def get_default(cls):
        loc = cls.objects.filter(is_active=True, is_default=True).first() or cls.objects.filter(is_active=True).first()
        if loc:
            return loc
        return cls.objects.create(
            code="MAIN",
            name="Main Store",
            location_type=cls.LocationType.STORE,
            state_code="KW",
            is_default=True,
            is_active=True,
        )


class StoreSettings(TimeStampedModel):
    """Singleton configuration for wholesale store identity, numbering, and stock rules."""

    store_name = models.CharField(max_length=150, default="MARINA SHOES", verbose_name="Store Name (English)")
    store_name_ar = models.CharField(max_length=150, default="مارينا شوز", blank=True, verbose_name="Store Name (Arabic)")
    tagline = models.CharField(
        max_length=200,
        default="Sales All Kinds of Shoes (Wholesale & Retails)",
        blank=True,
        verbose_name="Tagline (English)",
    )
    tagline_ar = models.CharField(
        max_length=200,
        default="لبيع كافة أنواع الأحذية (جملة ومفرق)",
        blank=True,
        verbose_name="Tagline (Arabic)",
    )
    state_code = models.CharField(max_length=10, default="KW", verbose_name="Governorate / Region")
    address = models.TextField(blank=True, default="Kuwait - Al-Jazaer Street - Al-Hamidi Bldg.", verbose_name="Address (English)")
    address_ar = models.TextField(blank=True, default="الكويت - شارع الجزائر - عمارة الحميدي", verbose_name="Address (Arabic)")
    phone = models.CharField(max_length=40, blank=True, default="99768427", verbose_name="Primary Phone / Mobile")
    secondary_phone = models.CharField(max_length=40, blank=True, default="55870005", verbose_name="Secondary Phone")
    fax = models.CharField(max_length=40, blank=True, default="22495391", verbose_name="Tel / Fax")
    email = models.EmailField(blank=True)
    currency_code = models.CharField(max_length=10, default=settings.DEFAULT_CURRENCY_CODE)
    currency_symbol = models.CharField(max_length=10, default=settings.DEFAULT_CURRENCY_SYMBOL)
    allow_negative_stock = models.BooleanField(
        default=False,
        help_text="Owner-controlled setting allowing stock quantities to go below zero.",
    )
    financial_year_start_month = models.PositiveSmallIntegerField(default=4)
    invoice_prefix = models.CharField(max_length=10, default="MS")
    invoice_number_format = models.CharField(
        max_length=50,
        default="{prefix}/{fy}/{seq:04d}",
        help_text="Available placeholders: {prefix}, {fy}, {seq:04d}",
    )
    invoice_terms = models.TextField(
        blank=True,
        default="Received the above goods in good condition and I agree to pay the amount at the time of request.",
    )
    return_notice = models.CharField(
        max_length=255,
        blank=True,
        default="GOODS ONCE SOLD WILL NOT BE TAKEN BACK OR EXCHANGED.",
        verbose_name="Return / Exchange Notice (English)",
    )
    return_notice_ar = models.CharField(
        max_length=255,
        blank=True,
        default="البضاعة المباعة لا ترد ولا تستبدل",
        verbose_name="Return / Exchange Notice (Arabic)",
    )
    default_credit_days = models.PositiveIntegerField(default=30)
    default_pairs_per_carton = models.PositiveIntegerField(
        default=24,
        validators=[MinValueValidator(1)],
        verbose_name="Default Pairs per Carton",
        help_text="Default number of pairs in 1 Carton / Degen when adding new shoe products (can be overridden per product).",
    )

    class Meta:
        verbose_name = "Store Settings"
        verbose_name_plural = "Store Settings"

    def __str__(self):
        return self.store_name

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def get_settings(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class DocumentSequence(models.Model):
    """Atomic sequence counter for concurrency-safe document numbering."""

    prefix = models.CharField(max_length=20, unique=True)
    last_number = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f"{self.prefix}: {self.last_number}"
