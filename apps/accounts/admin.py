from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from .models import User


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    list_display = ("email", "username", "first_name", "last_name", "role", "email_verified", "is_active")
    list_filter = ("role", "email_verified", "is_active", "is_staff")
    search_fields = ("email", "username", "first_name", "last_name")
    fieldsets = BaseUserAdmin.fieldsets + (
        ("Business Role & Verification", {"fields": ("role", "phone", "assigned_location", "assigned_modules", "email_verified", "email_verified_at")}),
    )
    add_fieldsets = BaseUserAdmin.add_fieldsets + (
        ("Business Role & Verification", {"fields": ("email", "role", "phone", "assigned_location", "assigned_modules", "email_verified")}),
    )
