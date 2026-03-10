from django.contrib import admin
from django.utils import timezone
from django.utils.html import format_html

from .models import (
    Alert,
    AlertZone,
    Animal,
    AnimalTrack,
    CameraDevice,
    Complaint,
    DetectionEvent,
    ForestDistrict,
    ForestDivision,
    ForestOfficer,
    ForestStation,
    LiveLocation,
    Profile,
    Village,
)


@admin.register(ForestDistrict)
class ForestDistrictAdmin(admin.ModelAdmin):
    list_display = ("name", "division_count")
    search_fields = ("name",)
    ordering = ("name",)

    def division_count(self, obj):
        return obj.divisions.count()

    division_count.short_description = "Divisions"


@admin.register(ForestDivision)
class ForestDivisionAdmin(admin.ModelAdmin):
    list_display = ("name", "district", "station_count")
    search_fields = ("name", "district__name")
    ordering = ("district__name", "name")
    list_select_related = ("district",)

    def station_count(self, obj):
        return obj.stations.count()

    station_count.short_description = "Stations"


@admin.register(ForestStation)
class ForestStationAdmin(admin.ModelAdmin):
    list_display = ("name", "division", "district", "officer_count")
    search_fields = ("name", "division__name", "division__district__name")
    list_filter = ("division__district", "division")
    ordering = ("division__district__name", "division__name", "name")
    list_select_related = ("division", "division__district")

    def district(self, obj):
        return obj.division.district.name

    district.short_description = "District"

    def officer_count(self, obj):
        return obj.officers.count()

    officer_count.short_description = "Officers"


@admin.register(ForestOfficer)
class ForestOfficerAdmin(admin.ModelAdmin):
    list_display = ("username", "station", "badge_number", "is_on_duty", "phone")
    list_filter = ("is_on_duty", "station")
    search_fields = (
        "user__username",
        "user__first_name",
        "user__last_name",
        "badge_number",
        "station__name",
    )
    ordering = ("user__username",)
    list_select_related = ("user", "station")

    def username(self, obj):
        return obj.user.username

    username.short_description = "Officer"

    def phone(self, obj):
        profile = getattr(obj.user, "profile", None)
        return getattr(profile, "phone_number", "")

    phone.short_description = "Phone"


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "role", "phone_number", "location", "is_verified", "detection_active")
    list_filter = ("role", "is_verified", "detection_active")
    search_fields = ("user__username", "user__email", "location", "phone_number")
    ordering = ("user__username",)
    list_select_related = ("user",)


@admin.register(Animal)
class AnimalAdmin(admin.ModelAdmin):
    list_display = ("name", "is_dangerous", "severity_level", "created_at")
    list_filter = ("is_dangerous", "severity_level")
    search_fields = ("name",)
    ordering = ("-severity_level", "name")
    readonly_fields = ("created_at", "updated_at")


@admin.register(Complaint)
class ComplaintAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "user",
        "priority",
        "status",
        "assigned_officer",
        "is_resolved",
        "created_at",
    )
    list_filter = ("priority", "status", "is_resolved", "created_at")
    search_fields = ("user__username", "message", "assigned_officer__user__username")
    ordering = ("-created_at",)
    list_select_related = ("user", "assigned_officer", "assigned_officer__user")
    date_hierarchy = "created_at"
    readonly_fields = ("created_at", "updated_at", "resolved_at")
    actions = ("mark_selected_resolved",)

    @admin.action(description="Mark selected complaints as resolved")
    def mark_selected_resolved(self, request, queryset):
        now = timezone.now()
        queryset.update(
            is_resolved=True,
            status="resolved",
            resolved_at=now,
        )


@admin.register(AlertZone)
class AlertZoneAdmin(admin.ModelAdmin):
    list_display = ("name", "camera_count", "user_count")
    search_fields = ("name", "description")
    ordering = ("name",)
    filter_horizontal = ("users",)

    def camera_count(self, obj):
        return obj.cameras.count()

    camera_count.short_description = "Cameras"

    def user_count(self, obj):
        return obj.users.count()

    user_count.short_description = "Users"


@admin.register(CameraDevice)
class CameraDeviceAdmin(admin.ModelAdmin):
    list_display = (
        "device_id",
        "location_name",
        "station",
        "zone",
        "is_active",
        "last_seen",
    )
    list_filter = ("is_active", "station", "zone")
    search_fields = ("device_id", "location_name", "station__name", "zone__name")
    ordering = ("device_id",)
    list_select_related = ("station", "zone")
    readonly_fields = ("created_at", "updated_at", "last_seen")


@admin.register(DetectionEvent)
class DetectionEventAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "label",
        "confidence",
        "risk_level",
        "camera_location",
        "office",
        "is_action_taken",
        "created_at",
    )
    list_filter = ("risk_level", "is_action_taken", "camera__station", "created_at")
    search_fields = ("label", "camera__device_id", "camera__location_name", "office__name")
    ordering = ("-created_at",)
    list_select_related = ("camera", "office")
    date_hierarchy = "created_at"
    readonly_fields = ("created_at", "updated_at", "detected_at")

    def camera_location(self, obj):
        return obj.camera.location_name if obj.camera else "-"

    camera_location.short_description = "Camera"


@admin.register(Alert)
class AlertAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "user",
        "detection_event",
        "method",
        "status_badge",
        "created_at",
        "sent_at",
    )
    list_filter = ("method", "status", "created_at", "sent_at")
    search_fields = ("user__username", "detection_event__label")
    ordering = ("-created_at",)
    list_select_related = ("user", "detection_event")
    readonly_fields = ("created_at", "updated_at", "sent_at", "acknowledged_at")

    def status_badge(self, obj):
        color = {
            "pending": "#d97706",
            "sent": "#15803d",
            "failed": "#b91c1c",
            "acknowledged": "#1d4ed8",
        }.get(obj.status, "#374151")
        return format_html(
            '<span style="color:{};font-weight:700;">{}</span>',
            color,
            obj.status.title(),
        )

    status_badge.short_description = "Status"


@admin.register(AnimalTrack)
class AnimalTrackAdmin(admin.ModelAdmin):
    list_display = ("track_id", "detection_event", "latitude", "longitude", "speed", "timestamp")
    list_filter = ("timestamp",)
    search_fields = ("track_id", "detection_event__label")
    ordering = ("-timestamp",)
    list_select_related = ("detection_event",)


@admin.register(LiveLocation)
class LiveLocationAdmin(admin.ModelAdmin):
    list_display = ("user", "latitude", "longitude", "last_updated")
    search_fields = ("user__username", "user__email")
    ordering = ("-last_updated",)
    list_select_related = ("user",)
    readonly_fields = ("last_updated",)


@admin.register(Village)
class VillageAdmin(admin.ModelAdmin):
    list_display = ("name", "latitude", "longitude", "created_at")
    search_fields = ("name",)
    ordering = ("name",)
    readonly_fields = ("created_at", "updated_at")

