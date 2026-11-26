from django.contrib.auth.models import AbstractUser
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower
from django.utils.translation import gettext_lazy as _


class User(AbstractUser):
    """Custom user model with 4-role RBAC enforcement, verified-email tracking, and module scoping."""

    class Role(models.TextChoices):
        OWNER = "OWNER", _("Owner")
        MANAGER = "MANAGER", _("Manager")
        BILLING_STAFF = "BILLING_STAFF", _("Billing Staff")
        STOREKEEPER = "STOREKEEPER", _("Storekeeper")

    MODULE_KEYS = (
        "dashboard",
        "inventory",
        "sales",
        "customers",
        "invoicing",
        "payments",
        "purchases",
        "expenses",
        "finance",
        "reports",
    )

    MODULE_CHOICES = [
        ("dashboard", _("Dashboard")),
        ("inventory", _("Inventory & Stock")),
        ("sales", _("Sales & POS")),
        ("customers", _("Customers")),
        ("invoicing", _("Invoicing & Credit Notes")),
        ("payments", _("Payments & Receivables")),
        ("purchases", _("Purchases & Suppliers")),
        ("expenses", _("Expenses")),
        ("finance", _("Finance & Cashbook")),
        ("reports", _("Reports")),
    ]

    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.BILLING_STAFF,
        db_index=True,
    )
    phone = models.CharField(max_length=30, blank=True)
    assigned_location = models.ForeignKey(
        "core.StoreLocation",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="staff_members",
    )
    email_verified = models.BooleanField(default=True, db_index=True)
    email_verified_at = models.DateTimeField(null=True, blank=True)
    accepted_terms_at = models.DateTimeField(null=True, blank=True)
    verification_token_nonce = models.CharField(max_length=64, blank=True)
    assigned_modules = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["username"]
        constraints = [
            models.UniqueConstraint(
                Lower("email"),
                condition=~Q(email=""),
                name="uniq_accounts_user_nonempty_email_ci",
            )
        ]

    def save(self, *args, **kwargs):
        if self.email:
            self.email = self.email.strip().lower()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.get_full_name() or self.email or self.username} ({self.get_role_display()})"

    @property
    def is_super_admin(self) -> bool:
        return bool(self.is_superuser or self.role == self.Role.OWNER)

    @property
    def is_owner(self) -> bool:
        return self.is_super_admin

    @property
    def is_manager(self) -> bool:
        return self.role == self.Role.MANAGER

    @property
    def is_billing_staff(self) -> bool:
        return self.role == self.Role.BILLING_STAFF

    @property
    def is_storekeeper(self) -> bool:
        return self.role == self.Role.STOREKEEPER

    def has_any_role(self, *roles: str) -> bool:
        if self.is_super_admin:
            return True
        return self.role in roles

    def has_module_access(self, module_key: str) -> bool:
        if self.is_super_admin:
            return True
        if not module_key:
            return False
        if self.assigned_modules:
            if module_key in ("core", "audit", "users"):
                return False
            return module_key in self.assigned_modules
        if self.role == self.Role.MANAGER:
            return module_key not in ("core", "audit", "users")
        if self.role == self.Role.BILLING_STAFF:
            return module_key in ("dashboard", "sales", "customers", "invoicing", "payments", "inventory")
        if self.role == self.Role.STOREKEEPER:
            return module_key in ("dashboard", "inventory", "purchases", "reports")
        return False

    @property
    def can_manage_users(self) -> bool:
        return self.is_owner

    @property
    def can_manage_system(self) -> bool:
        return self.is_owner

    @property
    def can_access_sales(self) -> bool:
        if self.assigned_modules and not self.is_owner:
            return any(self.has_module_access(m) for m in ("sales", "customers", "invoicing", "payments"))
        return self.is_owner or self.is_manager or self.is_billing_staff

    @property
    def can_access_customers(self) -> bool:
        return self.has_module_access("customers")

    @property
    def can_access_invoicing(self) -> bool:
        return self.has_module_access("invoicing")

    @property
    def can_access_payments(self) -> bool:
        return self.has_module_access("payments")

    @property
    def can_access_pos(self) -> bool:
        if self.assigned_modules and not self.is_owner:
            return self.has_module_access("sales")
        return self.is_owner or self.is_manager or self.is_billing_staff

    @property
    def can_access_inventory(self) -> bool:
        if self.assigned_modules and not self.is_owner:
            return self.has_module_access("inventory")
        return self.is_owner or self.is_manager or self.is_storekeeper or self.is_billing_staff

    @property
    def can_access_purchases(self) -> bool:
        if self.assigned_modules and not self.is_owner:
            return self.has_module_access("purchases")
        return self.is_owner or self.is_manager or self.is_storekeeper

    @property
    def can_access_finance(self) -> bool:
        if self.assigned_modules and not self.is_owner:
            return self.has_module_access("finance") or self.has_module_access("expenses")
        return self.is_owner or self.is_manager

    @property
    def can_access_reports(self) -> bool:
        if self.assigned_modules and not self.is_owner:
            return self.has_module_access("reports")
        return self.is_owner or self.is_manager or self.is_storekeeper
