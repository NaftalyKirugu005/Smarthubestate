from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import (
    Lease,
    MaintenanceComment,
    MaintenanceRequest,
    Notification,
    Payment,
    Property,
    Tenant,
    Unit,
    User,
)


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    fieldsets = UserAdmin.fieldsets + (("Role", {"fields": ("role", "phone", "created_by", "must_change_password")}),)
    add_fieldsets = UserAdmin.add_fieldsets + (("Role", {"fields": ("role", "phone", "created_by", "must_change_password")}),)
    list_display = ("username", "email", "role", "phone", "is_active")
    list_filter = UserAdmin.list_filter + ("role",)


@admin.register(Property)
class PropertyAdmin(admin.ModelAdmin):
    list_display = ("name", "address", "landlord", "caretaker")
    search_fields = ("name", "address")


@admin.register(Unit)
class UnitAdmin(admin.ModelAdmin):
    list_display = (
        "unit_number",
        "rental_property",
        "monthly_rent",
        "bedrooms",
        "occupied",
    )

    list_filter = ("rental_property",)

    search_fields = (
        "unit_number",
        "rental_property__name",
    )

    @admin.display(boolean=True, description="Occupied")
    def occupied(self, obj):
        return obj.is_occupied

    @admin.display(boolean=True, description="Occupied")
    def occupied(self, obj):
        return obj.is_occupied


@admin.register(Tenant)
class TenantAdmin(admin.ModelAdmin):
    list_display = ("__str__", "national_id", "emergency_contact_name", "registered_at")
    search_fields = ("user__username", "user__first_name", "user__last_name", "national_id")


@admin.register(Lease)
class LeaseAdmin(admin.ModelAdmin):
    list_display = ("tenant", "unit", "rent_amount", "due_day", "start_date", "is_active")
    list_filter = ("is_active",)


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ("lease", "amount", "period", "paid_on", "method", "reference")
    list_filter = ("method",)
    search_fields = ("reference",)
    date_hierarchy = "paid_on"


class MaintenanceCommentInline(admin.TabularInline):
    model = MaintenanceComment
    extra = 0


@admin.register(MaintenanceRequest)
class MaintenanceRequestAdmin(admin.ModelAdmin):
    list_display = ("title", "unit", "tenant", "priority", "status", "assigned_to", "created_at")
    list_filter = ("status", "priority")
    search_fields = ("title", "description")
    inlines = [MaintenanceCommentInline]


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ("recipient", "channel", "status", "created_at", "sent_at")
    list_filter = ("channel", "status")

from .models import MpesaRequest  # noqa: E402


@admin.register(MpesaRequest)
class MpesaRequestAdmin(admin.ModelAdmin):
    list_display = ("created_at", "lease", "phone", "amount", "status", "receipt")
    list_filter = ("status",)
    search_fields = ("receipt", "checkout_request_id", "phone")
    readonly_fields = ("created_at", "updated_at")