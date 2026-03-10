from django.contrib import admin
from django.utils.html import format_html
from .models import Office, Officer


# =========================================================
# 🔹 OFFICER INLINE
# =========================================================

class OfficerInline(admin.TabularInline):
    model = Officer
    extra = 0
    show_change_link = True
    readonly_fields = []
    fields = ("name", "badge_number", "phone_number", "is_active")
    ordering = ("name",)


# =========================================================
# 🔹 OFFICE ADMIN
# =========================================================

@admin.register(Office)
class OfficeAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "office_code",
        "district",
        "phone_number",
        "email",
        "officer_count",
    )

    search_fields = (
        "name",
        "district",
        "office_code",
        "email",
    )

    list_filter = (
        "district",
    )

    ordering = ("name",)

    inlines = [OfficerInline]

    list_per_page = 25

    # If you have created_at field in model, uncomment:
    # date_hierarchy = "created_at"

    # Optimize queries
    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        return queryset.prefetch_related("officers")

    # Custom column
    def officer_count(self, obj):
        return obj.officers.count()

    officer_count.short_description = "Total Officers"


# =========================================================
# 🔹 OFFICER ADMIN (Standalone View)
# =========================================================

@admin.register(Officer)
class OfficerAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "office",
        "badge_number",
        "phone_number",
        "is_active",
    )

    search_fields = (
        "name",
        "badge_number",
        "office__name",
    )

    list_filter = (
        "office",
        "is_active",
    )

    ordering = ("name",)

    list_select_related = ("office",)

    list_per_page = 25
