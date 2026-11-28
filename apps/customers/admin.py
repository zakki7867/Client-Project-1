from django.contrib import admin
from .models import Customer


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    list_display = ("name", "phone", "state_code", "credit_limit", "is_deleted")
    list_filter = ("is_deleted",)
    search_fields = ("name", "phone", "city")
