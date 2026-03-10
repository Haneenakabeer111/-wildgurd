import json
import base64
import logging
import cv2
import numpy as np
import time
import socket
from datetime import datetime, timedelta
import re
from urllib.parse import urlsplit, urlunsplit
from urllib.request import urlopen

from django.shortcuts import render, redirect, get_object_or_404
from django.http import JsonResponse, HttpResponse, HttpResponseBadRequest, StreamingHttpResponse, HttpResponseForbidden
from django.contrib.auth import login, logout
from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.db import transaction
from django.db.models import Count, Q
from django.db.models.functions import TruncDate
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.conf import settings

from .models import (
    ForestOfficer, Complaint, DetectionEvent, Profile,
    AlertZone, CameraDevice, Alert, Animal, ForestDistrict, ForestDivision, ForestStation,
    AnimalTrack, LiveLocation, Village
)
from .forms import (
    AnimalForm, ComplaintForm, UserRegistrationForm, UserLoginForm,
    ForestOfficerForm, ForestOfficerUpdateForm, CameraDeviceForm, AlertZoneForm, UserProfileUpdateForm,
    ForestDistrictForm, ForestDivisionForm, ForestStationForm
)
from .utils import is_dangerous_detection_label
from offices.models import Office
from ai_module.detection import (
    predict_animal as ai_predict_animal,
    save_detection_event as ai_save_detection_event,
)
from run_detection import ConsensusWindow, CONFIDENCE_THRESHOLD as RUNNER_CONFIDENCE_THRESHOLD

logger = logging.getLogger(__name__)
security_logger = logging.getLogger("security.audit")

# =========================================================
# ⚙️ CONFIGURATION CONSTANTS
# =========================================================
FRAME_SKIP = max(1, int(getattr(settings, "LIVE_FRAME_SKIP", 2)))
ALERT_COOLDOWN_SECONDS = 300
LIVE_EVENT_COOLDOWN_SECONDS = 20
LIVE_CONSENSUS_WINDOW_SIZE = max(1, int(getattr(settings, "LIVE_CONSENSUS_WINDOW_SIZE", 3)))
LIVE_CONSENSUS_MIN_COUNT = max(1, int(getattr(settings, "LIVE_CONSENSUS_MIN_COUNT", 2)))


def _client_ip(request):
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "unknown")


def _audit_action(request, action, target="", status="ok", details=""):
    security_logger.warning(
        "action=%s status=%s user=%s role=%s ip=%s target=%s details=%s",
        action,
        status,
        request.user.username if request.user.is_authenticated else "anonymous",
        getattr(getattr(request.user, "profile", None), "role", "n/a"),
        _client_ip(request),
        target,
        details,
    )


def _to_bool(value, default=False):
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _recommended_action_for_risk(risk_level):
    action_map = {
        "CRITICAL": "Trigger immediate evacuation advisory and dispatch nearest response unit.",
        "HIGH": "Issue warning to nearby residents and assign officer patrol.",
        "MEDIUM": "Increase area watch and notify local field officers.",
        "LOW": "Record event and continue monitoring.",
    }
    return action_map.get(risk_level, "Continue monitoring.")

# =========================================================
# 🔐 ROLE CHECK HELPERS
# =========================================================

def _get_user_role(user):
    profile = getattr(user, "profile", None)
    return (getattr(profile, "role", "") or "").strip().lower()

def is_admin(user):
    return user.is_superuser

def is_office(user):
    return _get_user_role(user) == "office"

def is_officer(user):
    return _get_user_role(user) == "officer"

def is_farmer(user):
    return _get_user_role(user) == "farmer"

def is_resident(user):
    role = _get_user_role(user)
    return role in {"resident", "local resident"}

def can_manage_complaints(user):
    return is_officer(user) or is_office(user)


def _get_office_scope(user):
    """
    Returns (office_obj, scope_text) for office users.
    Scope prefers office station/location first, then district, then profile location.
    """
    office = Office.objects.filter(user=user).first()
    scope = None
    if office and office.location:
        scope = office.location
    elif office and office.district:
        scope = office.district
    elif hasattr(user, "profile") and user.profile.location:
        scope = user.profile.location
    return office, scope


def _get_station_queryset_for_office(office):
    """
    Returns stations mapped to an office using district/location/coverage hints.
    This function is intentionally tolerant because naming can differ across
    office records, divisions, and station masters.
    """
    if not office:
        return ForestStation.objects.none()

    def _tokens(value):
        text = (value or "").strip().lower()
        if not text:
            return []
        return [token for token in re.split(r"[^a-z0-9]+", text) if len(token) >= 3]

    district = (office.district or "").strip()
    location = (office.location or "").strip()
    coverage = (office.coverage_area or "").strip()
    office_name = (office.name or "").strip()

    scope_candidates = [value for value in [district, location, coverage, office_name] if value]
    if not scope_candidates:
        return ForestStation.objects.order_by("division__district__name", "division__name", "name")

    # 1) Strong match: district ~= district/division name
    if district:
        strict_qs = ForestStation.objects.filter(
            Q(division__district__name__iexact=district) |
            Q(division__district__name__icontains=district) |
            Q(division__name__iexact=district) |
            Q(division__name__icontains=district)
        ).order_by("division__district__name", "division__name", "name").distinct()
        if strict_qs.exists():
            return strict_qs

    # 2) Broad match using full scope values
    station_query = Q()
    for scope in scope_candidates:
        station_query |= (
            Q(name__icontains=scope) |
            Q(division__name__icontains=scope) |
            Q(division__district__name__icontains=scope)
        )
    broad_qs = ForestStation.objects.filter(station_query).order_by(
        "division__district__name", "division__name", "name"
    ).distinct()
    if broad_qs.exists():
        return broad_qs

    # 3) Token match for mixed formatting (e.g., "North Circle, Nilgiri")
    token_query = Q()
    for token in {
        token
        for source in scope_candidates
        for token in _tokens(source)
    }:
        token_query |= (
            Q(name__icontains=token) |
            Q(division__name__icontains=token) |
            Q(division__district__name__icontains=token)
        )
    token_qs = ForestStation.objects.filter(token_query).order_by(
        "division__district__name", "division__name", "name"
    ).distinct()
    if token_qs.exists():
        return token_qs

    # 4) Safe fallback for data onboarding stage:
    # keep registration operational even when mapping metadata is incomplete.
    return ForestStation.objects.order_by("division__district__name", "division__name", "name")


def _get_primary_station_queryset_for_office(office):
    """
    Strict office scope for officer management:
    only the office's mapped primary station (office.location).
    """
    if not office:
        return ForestStation.objects.none()

    station_name = (office.location or "").strip()
    if not station_name:
        return ForestStation.objects.none()

    return ForestStation.objects.filter(name__iexact=station_name).order_by(
        "division__district__name", "division__name", "name"
    )


def _ensure_default_station_for_office(office):
    """
    Bootstrap a default station for an office when station master data is missing.
    This keeps officer registration operational in fresh deployments.
    """
    if not office:
        return

    if ForestStation.objects.exists():
        return

    district_name = (office.district or "Default District").strip()
    division_name = (office.name or "Default Division").strip()
    station_name = (office.location or office.name or "Main Station").strip()

    district, _ = ForestDistrict.objects.get_or_create(name=district_name)
    division, _ = ForestDivision.objects.get_or_create(district=district, name=division_name)
    ForestStation.objects.get_or_create(division=division, name=station_name)


def _get_officer_station(user):
    profile = getattr(user, "officer_profile", None)
    return getattr(profile, "station", None)


def _is_detection_active_for_user(user):
    profile = getattr(user, "profile", None)
    return bool(getattr(profile, "detection_active", False))


def _get_office_scoped_data(user):
    """
    Build office-scoped querysets once and reuse across office views.
    """
    office, office_scope = _get_office_scope(user)

    officers = ForestOfficer.objects.none()
    detections = DetectionEvent.objects.select_related("camera", "office")
    alerts = Alert.objects.select_related(
        "detection_event",
        "detection_event__camera",
        "user",
    )
    complaints = Complaint.objects.select_related(
        "user",
        "assigned_officer",
        "assigned_officer__station",
    )
    cameras = CameraDevice.objects.select_related("station", "zone")

    station_ids = []
    if office:
        station_ids = list(_get_station_queryset_for_office(office).values_list("id", flat=True))

    if station_ids:
        officers = ForestOfficer.objects.filter(
            station_id__in=station_ids
        ).select_related("user", "station").distinct()

        detections = detections.filter(
            Q(office=office) |
            Q(camera__station_id__in=station_ids)
        ).distinct()

        alerts = alerts.filter(
            Q(detection_event__office=office) |
            Q(detection_event__camera__station_id__in=station_ids)
        ).distinct()

        complaints_filter = Q(assigned_officer__station_id__in=station_ids)
        if office_scope:
            complaints_filter |= Q(user__profile__location__icontains=office_scope)
        complaints = complaints.filter(complaints_filter).distinct()

        cameras_filter = Q(station_id__in=station_ids)
        if office_scope:
            cameras_filter |= Q(location_name__icontains=office_scope)
        cameras = cameras.filter(cameras_filter).distinct()

    elif office_scope:
        officers = ForestOfficer.objects.filter(
            station__name__icontains=office_scope
        ).select_related("user", "station")

        detections = detections.filter(
            Q(office=office) |
            Q(camera__station__name__icontains=office_scope)
        )

        alerts = alerts.filter(
            Q(detection_event__office=office) |
            Q(detection_event__camera__station__name__icontains=office_scope)
        )

        complaints = complaints.filter(
            Q(assigned_officer__station__name__icontains=office_scope) |
            Q(user__profile__location__icontains=office_scope)
        )

        cameras = cameras.filter(
            Q(station__name__icontains=office_scope) |
            Q(location_name__icontains=office_scope)
        )
    else:
        detections = detections.filter(office=office)
        alerts = alerts.filter(detection_event__office=office)
        complaints = complaints.none()
        cameras = cameras.none()

    return {
        "office": office,
        "office_scope": office_scope,
        "officers": officers,
        "detections": detections,
        "alerts": alerts,
        "complaints": complaints,
        "cameras": cameras,
    }


def _get_community_scope_data(user):
    """
    Shared scope builder for farmer/resident role dashboards.
    """
    profile = getattr(user, "profile", None)
    location_scope = (getattr(profile, "location", "") or "").strip()

    detections = DetectionEvent.objects.select_related("camera", "office")
    alerts = Alert.objects.filter(user=user).select_related(
        "detection_event",
        "detection_event__camera",
    ).order_by("-created_at")
    complaints = Complaint.objects.filter(user=user).select_related(
        "assigned_officer",
        "assigned_officer__station",
    ).order_by("-created_at")

    if location_scope:
        detections = detections.filter(
            Q(camera__location_name__icontains=location_scope) |
            Q(camera__station__name__icontains=location_scope)
        )
        officers = ForestOfficer.objects.filter(
            station__name__icontains=location_scope
        ).select_related("user", "station")
    else:
        detections = detections.none()
        officers = ForestOfficer.objects.none()

    return {
        "location_scope": location_scope,
        "detections": detections,
        "alerts": alerts,
        "complaints": complaints,
        "officers": officers,
    }


def _get_farmer_scope_data(user):
    return _get_community_scope_data(user)


def _get_resident_scope_data(user):
    return _get_community_scope_data(user)


# =========================================================
# 🔐 AUTH
# =========================================================

def redirect_to_dashboard(user):
    if user.is_superuser:
        return redirect("admin_section")

    role = _get_user_role(user)

    role_map = {
        "officer": "officer_section",
        "office": "office_dashboard",
        "farmer": "farmer_section",
        "resident": "resident_section",
    }

    return redirect(role_map.get(role, "login"))


def login_view(request):
    if request.user.is_authenticated:
        return redirect_to_dashboard(request.user)

    form = UserLoginForm(request, data=request.POST or None)

    if request.method == "POST" and form.is_valid():
        user = form.get_user()
        login(request, user)
        return redirect_to_dashboard(user)

    return render(request, "login.html", {"form": form})


def logout_view(request):
    logout(request)
    return redirect("login")


@transaction.atomic
def register_view(request):
    if request.user.is_authenticated:
        return redirect_to_dashboard(request.user)

    form = UserRegistrationForm(request.POST or None, request.FILES or None)

    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user)
        messages.success(request, "Registration successful.")
        return redirect_to_dashboard(user)

    station_catalog = list(
        ForestStation.objects.select_related("division", "division__district")
        .values("id", "name", "division__name", "division__district__name")
        .order_by("division__district__name", "division__name", "name")
    )
    return render(request, "register.html", {
        "form": form,
        "station_catalog": station_catalog,
    })


# =========================================================
# 📊 DASHBOARDS
# =========================================================

@login_required
@user_passes_test(is_admin)
def admin_dashboard(request):
    # Single admin landing page: keep /dashboard/admin/ as a friendly alias.
    return redirect("admin_section")


@login_required
@user_passes_test(is_admin)
def admin_section(request):
    monitor_cameras = CameraDevice.objects.select_related("station", "zone").order_by("-updated_at")[:8]
    recent_offices = Office.objects.all().order_by("-created_at")[:8]
    context = {
        "total_users": Profile.objects.count(),
        "total_offices": Office.objects.count(),
        "total_officers": ForestOfficer.objects.count(),
        "total_detections": DetectionEvent.objects.count(),
        "total_alerts": Alert.objects.count(),
        "total_complaints": Complaint.objects.count(),
        "pending_complaints": Complaint.objects.filter(is_resolved=False).count(),
        "total_cameras": CameraDevice.objects.count(),
        "active_cameras": CameraDevice.objects.filter(is_active=True).count(),
        "total_zones": AlertZone.objects.count(),
        "total_villages": Village.objects.count(),
        "recent_detections": DetectionEvent.objects.select_related("camera").order_by("-created_at")[:10],
        "recent_complaints": Complaint.objects.select_related("user").order_by("-created_at")[:10],
        "monitor_cameras": monitor_cameras,
        "recent_offices": recent_offices,
    }
    return render(request, "admin_section.html", context)


@login_required
@user_passes_test(is_office)
def office_dashboard(request):
    # Keep /dashboard/office/ as a stable alias while using a single office page.
    return redirect("office_section")


@login_required
@user_passes_test(is_office)
def office_section(request):
    scoped = _get_office_scoped_data(request.user)
    office = scoped["office"]
    office_scope = scoped["office_scope"]
    officers = scoped["officers"]
    detections = scoped["detections"]
    alerts = scoped["alerts"]
    complaints = scoped["complaints"]
    cameras = scoped["cameras"]

    context = {
        "office": office,
        "office_scope": office_scope,
        "officer_count": officers.count(),
        "camera_count": cameras.count(),
        "active_camera_count": cameras.filter(is_active=True).count(),
        "detection_count": detections.count(),
        "critical_detection_count": detections.filter(risk_level="CRITICAL").count(),
        "high_detection_count": detections.filter(risk_level="HIGH").count(),
        "pending_alert_count": alerts.filter(status="pending").count(),
        "pending_complaint_count": complaints.filter(is_resolved=False).count(),
        "resolved_complaint_count": complaints.filter(is_resolved=True).count(),
        "on_duty_officer_count": officers.filter(is_on_duty=True).count(),
        "officers": officers[:12],
        "recent_cameras": cameras.order_by("-updated_at")[:12],
        "recent_detections": detections.order_by("-created_at")[:12],
        "recent_alerts": alerts.order_by("-created_at")[:12],
        "recent_complaints": complaints.order_by("-created_at")[:12],
    }
    return render(request, "office_section.html", context)


@login_required
@user_passes_test(is_officer)
def officer_dashboard(request):
    return redirect("officer_section")


@login_required
@user_passes_test(is_officer)
def officer_section(request):
    station = _get_officer_station(request.user)
    if not station:
        messages.error(request, "Officer station is not configured.")
        return redirect("profile")

    cameras = CameraDevice.objects.filter(station=station).select_related("zone").order_by("device_id")
    detections = DetectionEvent.objects.select_related("camera", "office").filter(
        camera__station=station
    ).distinct().order_by("-created_at")
    complaints = Complaint.objects.select_related("user", "assigned_officer", "assigned_officer__station").filter(
        Q(assigned_officer=request.user.officer_profile) |
        Q(user__profile__location__icontains=station.name)
    ).distinct().order_by("-created_at")
    assigned_camera = cameras.filter(is_active=True).first()
    farmers = Profile.objects.filter(
        role="farmer",
        location__icontains=station.name
    ).select_related("user").order_by("user__username")
    residents = Profile.objects.filter(
        role="resident",
        location__icontains=station.name
    ).select_related("user").order_by("user__username")

    context = {
        "station": station,
        "detection_active": _is_detection_active_for_user(request.user),
        "camera_count": cameras.count(),
        "active_camera_count": cameras.filter(is_active=True).count(),
        "detection_count": detections.count(),
        "critical_detection_count": detections.filter(risk_level="CRITICAL").count(),
        "high_detection_count": detections.filter(risk_level="HIGH").count(),
        "pending_detection_count": detections.filter(is_action_taken=False).count(),
        "pending_complaint_count": complaints.filter(is_resolved=False).count(),
        "resolved_complaint_count": complaints.filter(is_resolved=True).count(),
        "assigned_camera": assigned_camera,
        "recent_cameras": cameras[:12],
        "recent_detections": detections[:12],
        "recent_complaints": complaints[:12],
        "farmers": farmers[:10],
        "residents": residents[:10],
    }
    return render(request, "officer_section.html", context)


@login_required
@user_passes_test(is_farmer)
def farmer_dashboard(request):
    return redirect("farmer_section")


@login_required
@user_passes_test(is_farmer)
def farmer_section(request):
    scoped = _get_farmer_scope_data(request.user)
    detections = scoped["detections"]
    alerts = scoped["alerts"]
    complaints = scoped["complaints"]

    context = {
        "location_scope": scoped["location_scope"],
        "officer_contacts": scoped["officers"][:12],
        "recent_alerts": alerts[:12],
        "recent_detections": detections.order_by("-created_at")[:12],
        "recent_complaints": complaints[:12],
        "dangerous_detections": detections.filter(
            Q(risk_level="CRITICAL") | Q(risk_level="HIGH"),
            image__isnull=False,
        ).order_by("-created_at")[:8],
        "detection_count": detections.count(),
        "pending_alert_count": alerts.filter(status="pending").count(),
        "complaint_count": complaints.count(),
        "pending_complaint_count": complaints.filter(is_resolved=False).count(),
        "resolved_complaint_count": complaints.filter(is_resolved=True).count(),
        "in_progress_complaint_count": complaints.filter(status="in_progress").count(),
        "critical_detection_count": detections.filter(risk_level="CRITICAL").count(),
        "high_detection_count": detections.filter(risk_level="HIGH").count(),
        "live_location": getattr(request.user, "live_location", None),
    }
    return render(request, "farmer_section.html", context)

@login_required
@user_passes_test(is_resident)
def user_dashboard(request):
    return redirect("resident_section")


@login_required
@user_passes_test(is_resident)
def resident_section(request):
    scoped = _get_resident_scope_data(request.user)
    detections = scoped["detections"]
    alerts = scoped["alerts"]
    complaints = scoped["complaints"]

    context = {
        "location_scope": scoped["location_scope"],
        "officer_contacts": scoped["officers"][:12],
        "recent_alerts": alerts[:12],
        "recent_detections": detections.order_by("-created_at")[:12],
        "recent_complaints": complaints[:12],
        "dangerous_detections": detections.filter(
            Q(risk_level="CRITICAL") | Q(risk_level="HIGH"),
            image__isnull=False,
        ).order_by("-created_at")[:8],
        "detection_count": detections.count(),
        "pending_alert_count": alerts.filter(status="pending").count(),
        "complaint_count": complaints.count(),
        "pending_complaint_count": complaints.filter(is_resolved=False).count(),
        "resolved_complaint_count": complaints.filter(is_resolved=True).count(),
        "in_progress_complaint_count": complaints.filter(status="in_progress").count(),
        "critical_detection_count": detections.filter(risk_level="CRITICAL").count(),
        "high_detection_count": detections.filter(risk_level="HIGH").count(),
        "live_location": getattr(request.user, "live_location", None),
    }
    return render(request, "resident_section.html", context)


# =========================================================
# 👤 PROFILE
# =========================================================

@login_required
def profile_view(request):
    """
    Display and update user profile page.
    """
    profile, _ = Profile.objects.get_or_create(user=request.user, defaults={"role": "resident"})

    if request.method == "POST":
        form = UserProfileUpdateForm(request.POST, user=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, "Profile updated successfully.")
            return redirect("profile")
    else:
        form = UserProfileUpdateForm(user=request.user)

    context = {
        'profile': profile,
        'user': request.user,
        'form': form,
    }
    return render(request, 'profile.html', context)


@login_required
@user_passes_test(is_officer)
def officer_profile(request):
    """
    Display forest officer's specific profile page.
    """
    officer_profile = get_object_or_404(ForestOfficer, user=request.user)
    context = {
        'officer': officer_profile,
        'user': request.user
    }
    return render(request, 'officer_profile.html', context)


@login_required
@user_passes_test(lambda u: is_admin(u) or is_office(u))
def view_officer_profile(request, user_id):
    """
    Display a specific forest officer's profile page, for admins/office staff.
    """
    officer_user = get_object_or_404(User, id=user_id, officer_profile__isnull=False)
    officer_profile = officer_user.officer_profile
    context = {
        'officer': officer_profile,
        'user': officer_user
    }
    return render(request, 'officer_profile.html', context)


# =========================================================
# 🛠️ MANAGEMENT (ADMIN)
# =========================================================

def can_manage_stations(user):
    return is_admin(user) or is_office(user)

@login_required
@user_passes_test(is_admin)
def add_animal_view(request):
    form = AnimalForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Animal added successfully.")
        return redirect("admin_dashboard")
    return render(request, "add_animal.html", {"form": form})


@login_required
@user_passes_test(is_admin)
def view_animals(request):
    animals = Animal.objects.all().order_by("-is_dangerous", "-severity_level", "name")
    return render(request, "animal_list.html", {"animals": animals})


@login_required
@user_passes_test(can_manage_stations)
def view_stations(request):
    query = (request.GET.get("q") or "").strip()
    districts = ForestDistrict.objects.all().order_by("name")
    divisions = ForestDivision.objects.select_related("district").all().order_by("district__name", "name")
    stations = ForestStation.objects.select_related("division", "division__district").all()

    if is_office(request.user):
        _, office_scope = _get_office_scope(request.user)
        if office_scope:
            districts = districts.filter(name__icontains=office_scope)
            divisions = divisions.filter(
                Q(district__name__icontains=office_scope) |
                Q(name__icontains=office_scope)
            )
            stations = stations.filter(
                Q(division__district__name__icontains=office_scope) |
                Q(division__name__icontains=office_scope) |
                Q(name__icontains=office_scope)
            )
        else:
            districts = districts.none()
            divisions = divisions.none()
            stations = stations.none()

    if query:
        districts = districts.filter(name__icontains=query)
        divisions = divisions.filter(
            Q(district__name__icontains=query) |
            Q(name__icontains=query)
        )
        stations = stations.filter(
            Q(name__icontains=query) |
            Q(division__name__icontains=query) |
            Q(division__district__name__icontains=query)
        )

    context = {
        "query": query,
        "districts": districts,
        "divisions": divisions,
        "stations": stations.order_by("division__district__name", "division__name", "name"),
        "district_count": districts.count(),
        "division_count": divisions.count(),
        "station_count": stations.count(),
    }
    return render(request, "stations_management.html", context)


@login_required
@user_passes_test(can_manage_stations)
@transaction.atomic
def add_district(request):
    form = ForestDistrictForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Forest district added successfully.")
        return redirect("view_stations")
    return render(request, "division_form.html", {"form": form, "title": "Add District"})


@login_required
@user_passes_test(can_manage_stations)
@transaction.atomic
def add_division(request):
    form = ForestDivisionForm(request.POST or None)
    if is_office(request.user):
        _, office_scope = _get_office_scope(request.user)
        if office_scope:
            form.fields["district"].queryset = ForestDistrict.objects.filter(name__icontains=office_scope)
        else:
            form.fields["district"].queryset = ForestDistrict.objects.none()
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Forest division added successfully.")
        return redirect("view_stations")
    return render(request, "division_form.html", {"form": form, "title": "Add Division"})


@login_required
@user_passes_test(can_manage_stations)
@transaction.atomic
def add_station(request):
    form = ForestStationForm(request.POST or None)
    if is_office(request.user):
        _, office_scope = _get_office_scope(request.user)
        if office_scope:
            form.fields["division"].queryset = ForestDivision.objects.filter(
                Q(district__name__icontains=office_scope) |
                Q(name__icontains=office_scope)
            )
        else:
            form.fields["division"].queryset = ForestDivision.objects.none()

    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Forest station added successfully.")
        return redirect("view_stations")
    return render(request, "station_form.html", {"form": form, "title": "Add Station"})


@login_required
@user_passes_test(can_manage_stations)
@transaction.atomic
def edit_station(request, station_id):
    station = get_object_or_404(ForestStation, id=station_id)

    if is_office(request.user):
        _, office_scope = _get_office_scope(request.user)
        district_name = (station.division.district.name or "").lower()
        division_name = (station.division.name or "").lower()
        if not office_scope or (
            office_scope.lower() not in district_name and
            office_scope.lower() not in division_name
        ):
            return HttpResponseForbidden("Not allowed for this station.")

    form = ForestStationForm(request.POST or None, instance=station)
    if is_office(request.user):
        _, office_scope = _get_office_scope(request.user)
        form.fields["division"].queryset = ForestDivision.objects.filter(
            Q(district__name__icontains=office_scope) |
            Q(name__icontains=office_scope)
        )

    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Forest station updated successfully.")
        return redirect("view_stations")
    return render(request, "station_form.html", {"form": form, "title": "Edit Station", "station": station})


@login_required
@user_passes_test(can_manage_stations)
@transaction.atomic
def delete_station(request, station_id):
    station = get_object_or_404(ForestStation, id=station_id)
    if request.method != "POST":
        return HttpResponseBadRequest("Invalid request method.")

    if is_office(request.user):
        _, office_scope = _get_office_scope(request.user)
        district_name = (station.division.district.name or "").lower()
        division_name = (station.division.name or "").lower()
        if not office_scope or (
            office_scope.lower() not in district_name and
            office_scope.lower() not in division_name
        ):
            return HttpResponseForbidden("Not allowed for this station.")

    station_name = station.name
    station.delete()
    messages.success(request, f"Station '{station_name}' deleted successfully.")
    return redirect("view_stations")


@login_required
@user_passes_test(is_office)
@transaction.atomic
def add_officer(request):
    office_qs = Office.objects.filter(user=request.user, is_active=True)
    selected_office = office_qs.first()
    if selected_office is None:
        messages.error(request, "Your office profile is not configured. Contact administrator.")
        return redirect("office_dashboard")

    _ensure_default_station_for_office(selected_office)
    selected_office_id = str(selected_office.id)
    posted_office_id = request.POST.get("office") if request.method == "POST" else None
    if posted_office_id:
        selected_office = office_qs.filter(id=posted_office_id).first() or selected_office
        selected_office_id = str(selected_office.id)

    station_qs = _get_primary_station_queryset_for_office(selected_office)
    if not station_qs.exists():
        messages.warning(
            request,
            "No station master data found for this office. Please create forest stations first."
        )

    if request.method == 'POST':
        form = ForestOfficerForm(
            request.POST,
            station_queryset=station_qs,
            office_queryset=office_qs,
            office_initial=selected_office_id,
        )
        if form.is_valid():
            form.save()
            messages.success(request, "Officer registered successfully.")
            return redirect('view_officers')
    else:
        form = ForestOfficerForm(
            station_queryset=station_qs,
            office_queryset=office_qs,
            office_initial=selected_office_id,
        )

    return render(request, 'add_officer.html', {
        'form': form,
        'is_office_user': is_office(request.user),
    })


@login_required
@user_passes_test(lambda u: is_admin(u) or is_office(u))
@transaction.atomic
def edit_officer(request, officer_id):
    officer = get_object_or_404(
        ForestOfficer.objects.select_related("user", "station", "station__division"),
        id=officer_id
    )

    station_queryset = ForestStation.objects.select_related("division", "division__district").order_by(
        "division__district__name", "division__name", "name"
    )
    if is_office(request.user):
        office, office_scope = _get_office_scope(request.user)
        if office_scope:
            allowed_qs = _get_primary_station_queryset_for_office(office)
            station_queryset = allowed_qs
            if not allowed_qs.filter(id=officer.station_id).exists():
                return HttpResponseForbidden("Not allowed to edit officers outside your office scope.")
        else:
            return HttpResponseForbidden("Office scope is not configured.")

    form = ForestOfficerUpdateForm(
        request.POST or None,
        instance=officer,
        station_queryset=station_queryset,
    )

    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Officer details updated successfully.")
        return redirect("view_officers")

    return render(request, "edit_officer.html", {
        "form": form,
        "officer": officer,
    })


@login_required
@user_passes_test(lambda u: is_admin(u) or is_office(u))
@transaction.atomic
def delete_officer(request, officer_id):
    officer = get_object_or_404(ForestOfficer, id=officer_id)

    if is_office(request.user):
        office, office_scope = _get_office_scope(request.user)
        if office_scope:
            allowed_qs = _get_primary_station_queryset_for_office(office)
            if not allowed_qs.filter(id=officer.station_id).exists():
                return HttpResponseForbidden("Not allowed to delete officers outside your office scope.")
        else:
            return HttpResponseForbidden("Office scope is not configured.")

    if request.method != "POST":
        return HttpResponseBadRequest("Delete must be submitted via POST.")

    if officer.user == request.user:
        messages.error(request, "You cannot delete your own account.")
        return redirect('view_officers')

    username = officer.user.username
    officer.user.delete()
    _audit_action(request, "delete_officer", target=f"officer:{officer_id}", details=f"username:{username}")
    messages.success(request, f"Officer '{username}' has been deleted.")
    return redirect("view_officers")


@login_required
@user_passes_test(is_office)
def get_stations_for_office(request, office_id):
    office_qs = Office.objects.filter(user=request.user, is_active=True)

    office = get_object_or_404(office_qs, id=office_id)
    _ensure_default_station_for_office(office)
    stations = _get_primary_station_queryset_for_office(office).values(
        "id", "name", "division__name", "division__district__name"
    )

    return JsonResponse({
        "status": "success",
        "stations": [
            {
                "id": station["id"],
                "name": station["name"],
                "district": station["division__district__name"],
                "division": station["division__name"],
            }
            for station in stations
        ],
    })



# =========================================================
# 🧠 AI DETECTION (SECURE VERSION)
# =========================================================


@login_required
def detect_animal_view(request):
    """
    Renders the detection command center.
    """
    recent_detections = DetectionEvent.objects.select_related("camera", "office").order_by("-created_at")
    if is_officer(request.user):
        station = _get_officer_station(request.user)
        recent_detections = recent_detections.filter(camera__station=station) if station else recent_detections.none()
    elif is_office(request.user):
        office, office_scope = _get_office_scope(request.user)
        if office_scope:
            recent_detections = recent_detections.filter(
                Q(office=office) |
                Q(camera__station__name__icontains=office_scope)
            )
        else:
            recent_detections = recent_detections.filter(office=office)

    active_cameras = CameraDevice.objects.filter(is_active=True).order_by("device_id")
    context = {
        "recent_detections": recent_detections[:12],
        "active_cameras": active_cameras[:20],
        "dangerous_animals": Animal.objects.filter(is_dangerous=True).order_by("name"),
    }
    return render(request, "detect_animal.html", context)


@login_required
def process_image_view(request):
    """
    Handles standard form upload for detection.
    """
    if request.method == "POST" and request.FILES.get("image"):
        image_file = request.FILES["image"]
        fs = FileSystemStorage()
        filename = fs.save(image_file.name, image_file)
        file_path = fs.path(filename)
        latitude = request.POST.get("latitude")
        longitude = request.POST.get("longitude")

        try:
            latitude = float(latitude) if latitude else None
            longitude = float(longitude) if longitude else None
        except (TypeError, ValueError):
            latitude = None
            longitude = None

        camera = None
        if is_officer(request.user):
            station = _get_officer_station(request.user)
            if station:
                camera, _ = CameraDevice.objects.get_or_create(
                    device_id=f"manual_upload_station_{station.id}",
                    defaults={
                        "location_name": f"{station.name} Manual Upload",
                        "station": station,
                        "is_active": False,
                    },
                )

        result = ai_predict_animal(
            file_path,
            latitude=latitude,
            longitude=longitude,
            create_event=True,
            camera=camera,
            source="manual_upload",
        )

        if result.get("alert"):
            messages.error(
                request,
                f"Danger alert: {result.get('label')} detected "
                f"({result.get('confidence', 0)}%). Response team has been notified.",
            )
        elif result.get("label", "").lower() != "no animal":
            messages.info(
                request,
                f"Detection recorded: {result.get('label')} ({result.get('confidence', 0)}%).",
            )

        return render(request, "detect_animal.html", {
            "result": result,
            "uploaded_file_url": fs.url(filename),
            "recent_detections": DetectionEvent.objects.select_related("camera", "office").order_by("-created_at")[:12],
            "active_cameras": CameraDevice.objects.filter(is_active=True).order_by("device_id")[:20],
            "dangerous_animals": Animal.objects.filter(is_dangerous=True).order_by("name"),
        })
    return redirect("detect_animal")


@login_required
def process_image(request):
    if request.method != "POST":
        return JsonResponse({"status": "error", "message": "Invalid request"})

    try:
        data = json.loads(request.body)
        image_data = data.get("image")
        if not image_data:
            return JsonResponse({"status": "error", "message": "No image provided"})
        latitude = data.get("latitude")
        longitude = data.get("longitude")
        save_event = _to_bool(data.get("save_event"), default=False)

        try:
            latitude = float(latitude) if latitude not in ("", None) else None
            longitude = float(longitude) if longitude not in ("", None) else None
        except (TypeError, ValueError):
            latitude = None
            longitude = None

        _, encoded = image_data.split(",", 1)
        image_bytes = base64.b64decode(encoded)
        np_arr = np.frombuffer(image_bytes, np.uint8)
        frame = cv2.imdecode(np_arr, cv2.IMREAD_COLOR)

        detection_result = ai_predict_animal(
            frame,
            latitude=latitude,
            longitude=longitude,
            create_event=False,
            source="web_live",
        )

        event_id = None
        should_persist = save_event or bool(detection_result.get("alert"))
        if should_persist and detection_result.get("label", "").lower() != "no animal":
            station = _get_officer_station(request.user) if is_officer(request.user) else None
            device_id = f"web_live_station_{station.id}" if station else "web_live"
            location_name = f"{station.name} Web Live Detection" if station else "Web Live Detection"

            camera_defaults = {"location_name": location_name}
            if station:
                camera_defaults["station"] = station

            camera, _ = CameraDevice.objects.get_or_create(
                device_id=device_id,
                defaults=camera_defaults,
            )
            if latitude is not None:
                camera.latitude = latitude
            if longitude is not None:
                camera.longitude = longitude
            if station and camera.station_id != station.id:
                camera.station = station

            update_fields = []
            if latitude is not None:
                update_fields.append("latitude")
            if longitude is not None:
                update_fields.append("longitude")
            if station:
                update_fields.append("station")
            if update_fields:
                camera.save(update_fields=[*update_fields, "updated_at"])

            event, _ = ai_save_detection_event(
                camera=camera,
                img_input=frame,
                inference=detection_result,
                latitude=latitude,
                longitude=longitude,
                source="web_live",
            )
            if event:
                event_id = event.id

        return JsonResponse({
            "status": "success",
            "label": detection_result.get("label"),
            "confidence": detection_result.get("confidence", 0),
            "alert": detection_result.get("alert", False),
            "risk_level": detection_result.get("risk_level", "LOW"),
            "recommended_action": _recommended_action_for_risk(detection_result.get("risk_level", "LOW")),
            "distance_to_village_km": detection_result.get("distance_to_village_km"),
            "office_assigned": detection_result.get("office_assigned"),
            "event_id": event_id,
            "auto_saved": should_persist and bool(detection_result.get("alert")),
            "box": detection_result.get("box"),
            "top_candidates": detection_result.get("top_candidates", []),
        })
    except Exception as e:
        return JsonResponse({"status": "error", "message": str(e)})


@login_required
def view_detections(request):
    detections = DetectionEvent.objects.select_related('camera', 'office')

    if is_office(request.user):
        office, office_scope = _get_office_scope(request.user)
        if office_scope:
            detections = detections.filter(
                Q(office=office) |
                Q(camera__station__name__icontains=office_scope)
            )
        else:
            detections = detections.filter(office=office)
    elif is_officer(request.user):
        station = _get_officer_station(request.user)
        detections = detections.filter(camera__station=station) if station else detections.none()

    detections = detections.order_by("-created_at")
    return render(request, "view_detections.html", {"detections": detections})


@login_required
def mark_action_taken(request, event_id):
    if request.method != "POST":
        return redirect("view_detections")

    event = get_object_or_404(DetectionEvent, id=event_id)
    if is_officer(request.user):
        station = _get_officer_station(request.user)
        if not station or event.camera.station_id != station.id:
            return HttpResponseForbidden("Not allowed for this detection event.")
    event.is_action_taken = True
    event.save(update_fields=["is_action_taken"])
    _audit_action(request, "mark_action_taken", target=f"detection:{event.id}")
    messages.success(request, "Action marked as taken.")

    next_url = request.POST.get("next") or request.META.get("HTTP_REFERER")
    if next_url and url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(next_url)
    return redirect("view_detections")



# =========================================================
# 📄 COMPLAINTS
# =========================================================

@login_required
def add_complaint_view(request):
    form = ComplaintForm(request.POST or None, request.FILES or None)

    if request.method == "POST" and form.is_valid():
        complaint = form.save(commit=False)
        complaint.user = request.user
        complaint.save()
        messages.success(request, "Complaint submitted successfully.")
        return redirect_to_dashboard(request.user)

    return render(request, "add_complaint.html", {"form": form})


@login_required
def view_complaints(request):
    if request.user.is_superuser or is_officer(request.user):
        if is_officer(request.user):
            station = _get_officer_station(request.user)
            complaints = Complaint.objects.filter(
                Q(assigned_officer=request.user.officer_profile) |
                Q(user__profile__location__icontains=station.name)
            ) if station else Complaint.objects.none()
        else:
            complaints = Complaint.objects.all()
    elif is_office(request.user):
        office, office_scope = _get_office_scope(request.user)
        complaints = Complaint.objects.all()
        if office_scope:
            complaints = complaints.filter(
                Q(assigned_officer__station__name__icontains=office_scope) |
                Q(user__profile__location__icontains=office_scope)
            )
        else:
            complaints = complaints.none()
    else:
        complaints = Complaint.objects.filter(user=request.user)

    return render(request, "view_complaints.html", {
        "complaints": complaints.order_by("-created_at"),
        "can_edit_complaints": can_manage_complaints(request.user),
        "is_admin_view": is_admin(request.user),
        "is_officer_view": is_officer(request.user),
        "is_office_view": is_office(request.user),
    })


@login_required
@user_passes_test(can_manage_complaints)
def resolve_complaint(request, complaint_id):
    if request.method != "POST":
        return HttpResponseForbidden("Resolve must be submitted via POST.")

    complaint = get_object_or_404(Complaint, id=complaint_id)
    if is_officer(request.user):
        station = _get_officer_station(request.user)
        if not station:
            return HttpResponseForbidden("Station not configured.")
        complaint_location = getattr(getattr(complaint.user, "profile", None), "location", "") or ""
        allowed = (
            complaint.assigned_officer_id == request.user.officer_profile.id
            or station.name.lower() in complaint_location.lower()
        )
        if not allowed:
            return HttpResponseForbidden("Not allowed for this complaint.")
    complaint.mark_resolved()
    _audit_action(request, "resolve_complaint", target=f"complaint:{complaint.id}")
    messages.success(request, f"Complaint #{complaint.id} has been marked as resolved.")
    return redirect("view_complaints")


@login_required
@user_passes_test(can_manage_complaints)
def delete_complaint(request, complaint_id):
    complaint = get_object_or_404(Complaint, id=complaint_id)
    if is_officer(request.user):
        station = _get_officer_station(request.user)
        if not station:
            return HttpResponseForbidden("Station not configured.")
        complaint_location = getattr(getattr(complaint.user, "profile", None), "location", "") or ""
        allowed = (
            complaint.assigned_officer_id == request.user.officer_profile.id
            or station.name.lower() in complaint_location.lower()
        )
        if not allowed:
            return HttpResponseForbidden("Not allowed for this complaint.")

    if request.method != "POST":
        return HttpResponseForbidden("Delete must be submitted via POST.")

    complaint_id_str = str(complaint.id)
    complaint.delete()
    _audit_action(request, "delete_complaint", target=f"complaint:{complaint_id_str}")
    messages.success(request, f"Complaint #{complaint_id_str} has been deleted.")
    return redirect("view_complaints")


@login_required
@user_passes_test(can_manage_complaints)
def assign_officer(request, complaint_id):
    complaint = get_object_or_404(Complaint, id=complaint_id)
    officer_station = _get_officer_station(request.user) if is_officer(request.user) else None
    office_scope = None
    if is_office(request.user):
        _, office_scope = _get_office_scope(request.user)

        complaint_location = getattr(getattr(complaint.user, "profile", None), "location", "") or ""
        assigned_station_name = getattr(getattr(complaint.assigned_officer, "station", None), "name", "") or ""
        in_scope = (
            office_scope
            and (
                office_scope.lower() in complaint_location.lower()
                or office_scope.lower() in assigned_station_name.lower()
            )
        )
        if not in_scope:
            return HttpResponseForbidden("Not allowed for this complaint.")

    if request.method == 'POST':
        officer_id = request.POST.get('officer')
        if officer_id:
            officer = get_object_or_404(ForestOfficer, id=officer_id)
            if officer_station and officer.station_id != officer_station.id:
                return HttpResponseForbidden("Officer assignment must stay within your station.")
            if is_office(request.user):
                officer_station_name = getattr(officer.station, "name", "") or ""
                if not office_scope or office_scope.lower() not in officer_station_name.lower():
                    return HttpResponseForbidden("Officer assignment must stay within your office scope.")
            complaint.assigned_officer = officer
            complaint.status = 'assigned'
            complaint.save()
            _audit_action(
                request,
                "assign_officer",
                target=f"complaint:{complaint.id}",
                details=f"officer_id:{officer.id}"
            )
            messages.success(request, f"Officer {officer.name} assigned to complaint #{complaint.id}.")
            return redirect('view_complaints')
        else:
            _audit_action(
                request,
                "assign_officer",
                target=f"complaint:{complaint.id}",
                status="failed",
                details="missing_officer_id"
            )
            messages.error(request, "No officer selected.")

    if is_office(request.user):
        officers = (
            ForestOfficer.objects.filter(station__name__icontains=office_scope)
            if office_scope else ForestOfficer.objects.none()
        )
    elif is_officer(request.user):
        officers = ForestOfficer.objects.filter(station=officer_station) if officer_station else ForestOfficer.objects.none()
    else:
        officers = ForestOfficer.objects.all()

    return render(request, 'assign_officer.html', {
        'complaint': complaint,
        'officers': officers
    })


@login_required
@user_passes_test(can_manage_complaints)
def send_alert_complaint(request, complaint_id):
    complaint = get_object_or_404(Complaint, id=complaint_id)
    _audit_action(request, "send_alert_complaint", target=f"complaint:{complaint.id}")
    messages.info(request, f"Alert for complaint #{complaint.id} has been broadcasted.")
    return redirect('view_complaints')

# =========================================================
# 👥 USERS & OFFICERS (ADMIN)
# =========================================================

@login_required
@user_passes_test(is_admin)
def view_users(request):
    """
    Displays only community users (farmers/residents) for admin management.
    """
    users = (
        Profile.objects.select_related("user")
        .filter(user__is_superuser=False, role__in=["farmer", "resident"])
        .order_by("-user__date_joined")
    )
    return render(request, 'view_users.html', {'users': users})


@login_required
@user_passes_test(is_admin)
@transaction.atomic
def delete_user(request, user_id):
    """
    Deletes a user. Prevents self-deletion and superuser deletion.
    """
    if request.method != "POST":
        messages.error(request, "Delete must be submitted via POST.")
        return redirect("users_list")

    user_to_delete = get_object_or_404(User, id=user_id)
    if user_to_delete == request.user:
        _audit_action(
            request,
            "delete_user",
            target=f"user:{user_to_delete.id}",
            status="blocked",
            details="self_delete_attempt"
        )
        messages.error(request, "You cannot delete your own account.")
        return redirect('users_list')

    if user_to_delete.is_superuser:
        _audit_action(
            request,
            "delete_user",
            target=f"user:{user_to_delete.id}",
            status="blocked",
            details="superuser_delete_attempt"
        )
        messages.error(request, "Superuser accounts cannot be deleted from here.")
        return redirect('users_list')

    username = user_to_delete.username
    user_to_delete.delete()
    _audit_action(request, "delete_user", target=f"user:{user_id}", details=f"username:{username}")
    messages.success(request, f"User '{username}' has been deleted.")
    return redirect('users_list')


@login_required
@user_passes_test(lambda u: is_admin(u) or is_office(u))
def view_officers(request):
    """
    Displays a list of all forest officers.
    """
    if is_office(request.user):
        office, _ = _get_office_scope(request.user)
        allowed_stations = _get_primary_station_queryset_for_office(office)
        officers = (
            ForestOfficer.objects.filter(station__in=allowed_stations)
            .select_related("user", "station", "station__division", "station__division__district")
            .order_by("user__username")
        )
    else:
        officers = (
            ForestOfficer.objects.select_related("user", "station", "station__division", "station__division__district")
            .order_by("user__username")
        )
    return render(request, 'view_officers.html', {
        'officers': officers,
        'can_add_officer': is_office(request.user),
        'can_manage_officer': is_admin(request.user) or is_office(request.user),
    })


@login_required
@user_passes_test(lambda u: is_admin(u) or is_officer(u) or is_office(u))
def view_farmers(request):
    farmers = Profile.objects.filter(role='farmer').select_related('user')
    if is_office(request.user):
        _, office_scope = _get_office_scope(request.user)
        farmers = farmers.filter(location__icontains=office_scope) if office_scope else farmers.none()
    elif is_officer(request.user):
        station = _get_officer_station(request.user)
        farmers = farmers.filter(location__icontains=station.name) if station else farmers.none()
    farmers = farmers.order_by('user__username')
    return render(request, 'view_farmers.html', {'farmers': farmers})


@login_required
@user_passes_test(lambda u: is_admin(u) or is_officer(u) or is_office(u))
def view_residents(request):
    residents = Profile.objects.filter(role='resident').select_related('user')
    if is_office(request.user):
        _, office_scope = _get_office_scope(request.user)
        residents = residents.filter(location__icontains=office_scope) if office_scope else residents.none()
    elif is_officer(request.user):
        station = _get_officer_station(request.user)
        residents = residents.filter(location__icontains=station.name) if station else residents.none()
    residents = residents.order_by('user__username')
    return render(request, 'view_residents.html', {'residents': residents})

# =========================================================
# � ANALYTICS
# =========================================================

@login_required
def analytics_dashboard(request):
    total_detections = DetectionEvent.objects.count()

    dangerous_labels = Animal.objects.filter(
        is_dangerous=True
    ).values_list("name", flat=True)

    dangerous_count = DetectionEvent.objects.filter(
        label__in=dangerous_labels
    ).count()

    return render(request, "analytics_dashboard.html", {
        "total_detections": total_detections,
        "dangerous_count": dangerous_count,
    })


@login_required
def get_dashboard_stats(request):
    last_week = timezone.now() - timedelta(days=7)

    stats = (
        DetectionEvent.objects.filter(created_at__gte=last_week)
        .annotate(day=TruncDate("created_at"))
        .values("day")
        .annotate(count=Count("id"))
        .order_by("day")
    )

    return JsonResponse({
        "status": "ok",
        "labels": [s["day"].strftime("%Y-%m-%d") for s in stats],
        "data": [s["count"] for s in stats],
    })


@login_required
def get_live_alerts(request):
    """
    API to fetch live, pending alerts for the logged-in user.
    Can be polled by JS on all pages to show popups.
    """
    alerts = Alert.objects.filter(
        user=request.user,
        status='pending'
    ).select_related('detection_event', 'detection_event__camera').order_by('-created_at')

    camera_id = request.GET.get("camera_id")
    if camera_id and camera_id.isdigit():
        alerts = alerts.filter(detection_event__camera_id=int(camera_id))

    # Only return very recent alerts so old pending records do not re-trigger
    # warning banners each time the live page is opened.
    try:
        recent_seconds = int(request.GET.get("recent_seconds", 120))
    except (TypeError, ValueError):
        recent_seconds = 120
    recent_seconds = max(30, min(recent_seconds, 3600))
    cutoff = timezone.now() - timedelta(seconds=recent_seconds)
    alerts = alerts.filter(created_at__gte=cutoff)[:50]

    data = []
    for alert in alerts:
        label = alert.detection_event.label
        is_dangerous = is_dangerous_detection_label(label)

        data.append({
            'id': alert.id,
            'label': label,
            'location': alert.detection_event.camera.location_name,
            'confidence': alert.detection_event.confidence,
            'timestamp': alert.created_at.strftime("%H:%M"),
            'image': alert.detection_event.image.url if alert.detection_event.image else None,
            'is_dangerous': is_dangerous,
            'play_sound': is_dangerous,
        })

    return JsonResponse({'status': 'success', 'alerts': data})


# =========================================================
# 🚨 LIVE SYSTEM
# =========================================================

@login_required
def alerts_live(request):
    alerts = Alert.objects.select_related(
        "detection_event", "user"
    ).order_by("-sent_at")[:50]

    return render(request, "alerts_live.html", {"alerts": alerts})


@login_required
def live_map(request):
    cameras = CameraDevice.objects.filter(is_active=True)
    zones = AlertZone.objects.all()
    return render(request, "live_map.html", {
        "cameras": cameras,
        "zones": zones,
    })


# =========================================================
# 📷 DEVICES & LOCATIONS
# =========================================================

@login_required
@user_passes_test(lambda u: is_admin(u) or is_officer(u) or is_office(u))
def view_cameras(request):
    cameras = CameraDevice.objects.select_related('zone', 'station')
    if is_office(request.user):
        _, office_scope = _get_office_scope(request.user)
        cameras = cameras.filter(
            Q(station__name__icontains=office_scope) |
            Q(location_name__icontains=office_scope)
        ) if office_scope else cameras.none()
    elif is_officer(request.user):
        station = _get_officer_station(request.user)
        cameras = cameras.filter(station=station) if station else cameras.none()
    cameras = cameras.order_by('device_id')
    return render(request, "cameras_list.html", {"cameras": cameras})


@login_required
@user_passes_test(lambda u: is_admin(u) or is_officer(u))
def add_camera(request):
    officer_station = None
    form = CameraDeviceForm(request.POST or None)
    if is_officer(request.user):
        officer_station = _get_officer_station(request.user)
        if not officer_station:
            messages.error(request, "You are not mapped to a station.")
            return redirect("view_cameras")
        form.fields["station"].queryset = form.fields["station"].queryset.filter(id=officer_station.id)
        form.fields["station"].initial = officer_station
        form.fields["station"].disabled = True

    if request.method == 'POST' and form.is_valid():
        camera = form.save(commit=False)
        if officer_station is not None:
            camera.station = officer_station
        camera.save()
        messages.success(request, "Camera device added successfully.")
        return redirect('view_cameras')
    return render(request, 'add_camera.html', {'form': form})


@login_required
@user_passes_test(lambda u: is_admin(u) or is_officer(u))
def edit_camera(request, camera_id):
    camera = get_object_or_404(CameraDevice, id=camera_id)
    if is_officer(request.user):
        station = _get_officer_station(request.user)
        if not station or camera.station_id != station.id:
            return HttpResponseForbidden("Not allowed to edit this camera.")

    form = CameraDeviceForm(request.POST or None, instance=camera)
    if is_officer(request.user):
        # Officers can tune camera/feed settings but cannot remap station ownership.
        form.fields["station"].disabled = True

    if request.method == 'POST' and form.is_valid():
        updated_camera = form.save(commit=False)
        if is_officer(request.user):
            updated_camera.station_id = camera.station_id
        updated_camera.save()
        messages.success(request, "Camera device updated successfully.")
        return redirect(request.META.get("HTTP_REFERER", "view_cameras"))
    return render(request, 'edit_camera.html', {'form': form, 'camera': camera})


@login_required
@user_passes_test(lambda u: is_admin(u) or is_officer(u))
def test_camera_feed(request):
    raw_feed_url = (request.GET.get("feed_url") or "").strip()
    android_host = (request.GET.get("android_webcam_host") or "").strip()
    stream_path = (request.GET.get("android_stream_path") or "/video").strip() or "/video"

    source_value = raw_feed_url
    if not source_value and android_host:
        source_value = android_host

    if not source_value:
        return JsonResponse(
            {"status": "error", "message": "Enter feed URL or Android host first."},
            status=400,
        )

    if source_value.isdigit():
        cap = cv2.VideoCapture(int(source_value))
        ok, _ = cap.read()
        cap.release()
        if ok:
            return JsonResponse(
                {"status": "success", "normalized_url": source_value, "message": "Local camera device is readable."}
            )
        return JsonResponse(
            {"status": "error", "normalized_url": source_value, "message": "Unable to read from local camera id."},
            status=400,
        )

    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", source_value):
        if re.match(r"^[A-Za-z0-9\.\-\[\]:]+(?:/.*)?$", source_value):
            source_value = f"http://{source_value}"
        else:
            return JsonResponse(
                {"status": "error", "message": "Invalid URL format."},
                status=400,
            )

    parts = urlsplit(source_value)
    if parts.scheme in {"http", "https"} and parts.netloc:
        path = (parts.path or "").strip()
        if path in {"", "/"} and stream_path:
            path = stream_path if stream_path.startswith("/") else f"/{stream_path}"
        normalized_url = urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))

        if not _is_host_reachable(normalized_url, timeout=2.0):
            return JsonResponse(
                {"status": "error", "normalized_url": normalized_url, "message": "Camera host unreachable from server."},
                status=400,
            )

        candidates = []
        for item in [normalized_url, *_candidate_http_feed_urls(normalized_url)]:
            if item not in candidates:
                candidates.append(item)

        for candidate in candidates:
            if candidate.endswith("/shot.jpg"):
                frame = _read_snapshot_frame(candidate)
                if frame is not None:
                    return JsonResponse(
                        {"status": "success", "normalized_url": candidate, "message": "Snapshot endpoint is reachable."}
                    )
            else:
                try:
                    with urlopen(candidate, timeout=4) as response:
                        code = getattr(response, "status", 200) or 200
                        if code < 400:
                            return JsonResponse(
                                {"status": "success", "normalized_url": candidate, "message": f"HTTP stream reachable ({code})."}
                            )
                except Exception:
                    continue

        return JsonResponse(
            {"status": "error", "normalized_url": normalized_url, "message": "Camera URL not reachable."},
            status=400,
        )

    if parts.scheme == "rtsp" and parts.netloc:
        if _is_host_reachable(source_value, timeout=2.0):
            return JsonResponse(
                {"status": "success", "normalized_url": source_value, "message": "RTSP host reachable."}
            )
        return JsonResponse(
            {"status": "error", "normalized_url": source_value, "message": "RTSP host unreachable from server."},
            status=400,
        )

    return JsonResponse(
        {"status": "error", "message": "Unsupported feed URL."},
        status=400,
    )


@login_required
@user_passes_test(lambda u: is_admin(u) or is_officer(u))
def delete_camera(request, camera_id):
    camera = get_object_or_404(CameraDevice, id=camera_id)
    if is_officer(request.user):
        station = _get_officer_station(request.user)
        if not station or camera.station_id != station.id:
            return HttpResponseForbidden("Not allowed to delete this camera.")
    camera_id_str = camera.device_id
    camera.delete()
    _audit_action(request, "delete_camera", target=f"camera:{camera_id_str}")
    messages.success(request, f"Camera device '{camera_id_str}' has been deleted.")
    return redirect('view_cameras')


@login_required
@user_passes_test(lambda u: is_admin(u) or is_officer(u) or is_office(u))
def camera_live(request, camera_id):
    camera = get_object_or_404(CameraDevice, id=camera_id)
    if is_officer(request.user):
        station = _get_officer_station(request.user)
        if not station or camera.station_id != station.id:
            return HttpResponseForbidden("Not allowed for this camera.")
    return render(request, 'camera_live.html', {
        'camera': camera,
        'detection_active': _is_detection_active_for_user(request.user),
    })


@login_required
@user_passes_test(lambda u: is_admin(u) or is_officer(u) or is_office(u))
def send_alert(request, camera_id):
    camera = get_object_or_404(CameraDevice, id=camera_id)
    if is_officer(request.user):
        station = _get_officer_station(request.user)
        if not station or camera.station_id != station.id:
            return HttpResponseForbidden("Not allowed for this camera.")
    _audit_action(request, "send_alert_camera", target=f"camera:{camera.device_id}")
    messages.warning(request, f"Manual alert triggered for camera '{camera.device_id}'.")
    return redirect('view_cameras')


@login_required
@user_passes_test(lambda u: is_admin(u) or is_officer(u) or is_office(u))
def view_locations(request):
    zones = AlertZone.objects.prefetch_related('cameras')
    if is_office(request.user):
        _, office_scope = _get_office_scope(request.user)
        if office_scope:
            zones = zones.filter(
                Q(cameras__station__name__icontains=office_scope) |
                Q(cameras__location_name__icontains=office_scope)
            ).distinct()
        else:
            zones = zones.none()
    elif is_officer(request.user):
        station = _get_officer_station(request.user)
        zones = zones.filter(cameras__station=station).distinct() if station else zones.none()
    zones = zones.order_by('name')
    return render(request, "view_locations.html", {"zones": zones})


@login_required
@user_passes_test(is_admin)
def add_zone(request):
    form = AlertZoneForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, "Alert zone added successfully.")
        return redirect('view_locations')
    return render(request, 'add_zone.html', {'form': form})


@login_required
@user_passes_test(is_admin)
def delete_zone(request, zone_id):
    zone = get_object_or_404(AlertZone, id=zone_id)
    zone_name = zone.name
    zone.delete()
    _audit_action(request, "delete_zone", target=f"zone:{zone_name}")
    messages.success(request, f"Alert zone '{zone_name}' has been deleted.")
    return redirect('view_locations')


# =========================================================
# 🚀 ADVANCED FEATURES IMPLEMENTATION
# =========================================================

# --- 1. TRACKING DASHBOARD ---
@login_required
def tracking_dashboard(request):
    """Shows the live map with moving animal paths."""
    return render(request, "tracking_map.html", {
        "google_maps_api_key": settings.GOOGLE_MAPS_API_KEY if hasattr(settings, 'GOOGLE_MAPS_API_KEY') else ""
    })

@login_required
def get_animal_tracks(request):
    """API to fetch recent movement tracks."""
    # Get tracks from last 1 hour
    cutoff = timezone.now() - timedelta(hours=1)
    tracks = AnimalTrack.objects.filter(timestamp__gte=cutoff).select_related('detection_event')
    
    data = []
    for t in tracks:
        data.append({
            "track_id": t.track_id,
            "animal": t.detection_event.label,
            "lat": t.latitude,
            "lng": t.longitude,
            "speed": t.speed,
            "timestamp": t.timestamp.isoformat()
        })
    return JsonResponse({"status": "success", "tracks": data})

# --- 2. HEATMAP SYSTEM ---
@login_required
def heatmap_dashboard(request):
    animals = Animal.objects.all()
    return render(request, "heatmap.html", {"animals": animals})

@login_required
def get_heatmap_data(request):
    """Returns detection density data for Leaflet Heatmap."""
    animal_type = request.GET.get('animal')
    try:
        days = int(request.GET.get('days', 30))
    except (TypeError, ValueError):
        days = 30
    
    start_date = timezone.now() - timedelta(days=days)
    
    qs = DetectionEvent.objects.filter(created_at__gte=start_date)
    if animal_type:
        qs = qs.filter(label__iexact=animal_type)
        
    # We need lat/lon. In this system, DetectionEvent -> Camera -> Lat/Lon
    data = []
    for event in qs.select_related('camera'):
        if event.camera.latitude is not None and event.camera.longitude is not None:
            data.append({
                "lat": float(event.camera.latitude),
                "lng": float(event.camera.longitude),
                "count": 1,  # Intensity
            })
            
    return JsonResponse({"status": "success", "data": data})

# --- 3. SEASONAL PREDICTION ---
@login_required
def seasonal_prediction(request):
    """
    Analyzes historical data to predict monthly risks.
    """
    # Aggregate detections by month
    from django.db.models.functions import ExtractMonth
    
    stats = DetectionEvent.objects.annotate(month=ExtractMonth('created_at')).values('month').annotate(count=Count('id')).order_by('month')
    
    # Simple Rule-Based Prediction (Mock ML)
    # If count > threshold, Risk = High
    months_data = []
    for i in range(1, 13):
        count = next((item['count'] for item in stats if item['month'] == i), 0)
        risk = "Low"
        if count > 50: risk = "High"
        elif count > 20: risk = "Medium"
        
        months_data.append({
            "month": i,
            "count": count,
            "risk": risk
        })
        
    return render(request, "seasonal_prediction.html", {"stats": months_data})

# --- 4. MOBILE GPS INTEGRATION ---
@login_required
def update_live_location(request):
    if request.method != "POST":
        return JsonResponse({"status": "error", "message": "POST required."}, status=405)

    payload = request.POST
    if not payload and request.content_type == "application/json":
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except (TypeError, ValueError, UnicodeDecodeError):
            payload = {}

    lat = payload.get("lat")
    lng = payload.get("lng")

    try:
        latitude = float(lat)
        longitude = float(lng)
    except (TypeError, ValueError):
        return JsonResponse({"status": "error", "message": "Valid latitude and longitude are required."}, status=400)

    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        return JsonResponse({"status": "error", "message": "Coordinates are out of range."}, status=400)

    LiveLocation.objects.update_or_create(
        user=request.user,
        defaults={"latitude": latitude, "longitude": longitude}
    )
    return JsonResponse({"status": "success"})

@login_required
def get_user_locations(request):
    # Only show officers and farmers
    locations = LiveLocation.objects.filter(
        user__profile__role__in=['officer', 'farmer']
    ).select_related('user')
    
    data = [{
        "username": loc.user.username,
        "role": loc.user.profile.role,
        "lat": loc.latitude,
        "lng": loc.longitude,
        "last_seen": loc.last_updated.isoformat()
    } for loc in locations]
    
    return JsonResponse({"status": "success", "users": data})

# =========================================================
# � OFFICER ACTIONS
# =========================================================
def _status_frame(message):
    frame = np.zeros((480, 854, 3), dtype=np.uint8)
    cv2.putText(
        frame,
        message,
        (30, 240),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.9,
        (0, 0, 255),
        2,
    )
    ok, buffer = cv2.imencode(".jpg", frame)
    if not ok:
        return b""
    return buffer.tobytes()


def _candidate_http_feed_urls(source_url):
    parts = urlsplit(source_url)
    path = (parts.path or "").strip()
    if path and path != "/":
        base = source_url.rstrip("/")
        candidates = [
            base,
            re.sub(r"/(video|videofeed|mjpegfeed|shot\.jpg)$", "/video", base),
            re.sub(r"/(video|videofeed|mjpegfeed|shot\.jpg)$", "/videofeed", base),
            re.sub(r"/(video|videofeed|mjpegfeed|shot\.jpg)$", "/mjpegfeed", base),
            re.sub(r"/(video|videofeed|mjpegfeed|shot\.jpg)$", "/shot.jpg", base),
        ]
    else:
        base_parts = (parts.scheme, parts.netloc, "", "", "")
        base = urlunsplit(base_parts).rstrip("/")
        candidates = [
            f"{base}/video",
            f"{base}/videofeed",
            f"{base}/mjpegfeed",
            f"{base}/shot.jpg",
        ]

    deduped = []
    for item in candidates:
        if item not in deduped:
            deduped.append(item)
    return deduped


def _read_snapshot_frame(snapshot_url):
    try:
        with urlopen(snapshot_url, timeout=5) as response:
            data = response.read()
        arr = np.frombuffer(data, dtype=np.uint8)
        frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        return frame
    except Exception:
        return None


def _is_host_reachable(url_value, timeout=2.0):
    try:
        parsed = urlsplit(url_value)
        host = parsed.hostname
        if not host:
            return False
        port = parsed.port
        if port is None:
            port = 443 if parsed.scheme == "https" else 80
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


def _best_snapshot_candidate(source_url):
    for candidate_url in _candidate_http_feed_urls(source_url):
        if candidate_url.endswith("/shot.jpg"):
            test_frame = _read_snapshot_frame(candidate_url)
            if test_frame is not None:
                return candidate_url
    return None


def gen_frames(camera_id, user=None, force_ai=False):
    camera = get_object_or_404(CameraDevice, id=camera_id)

    source_value = (camera.feed_url or "").strip()
    if not source_value and (camera.device_id or "").strip().isdigit():
        source_value = (camera.device_id or "").strip()

    if not source_value:
        frame = _status_frame("Feed URL is not configured")
        if frame:
            yield (
                b"--frame\r\n"
                b"Content-Type: image/jpeg\r\n\r\n" + frame + b"\r\n"
            )
        return

    cap = None
    snapshot_url = None

    if source_value.isdigit():
        cap = cv2.VideoCapture(int(source_value))
    elif source_value.startswith(("http://", "https://")):
        if not _is_host_reachable(source_value, timeout=2.0):
            frame = _status_frame(f"Camera host unreachable: {source_value}")
            if frame:
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n\r\n" + frame + b"\r\n"
                )
            return

        # Keep a snapshot fallback ready for mobile/IP-camera servers that
        # expose MJPEG unreliably but support /shot.jpg.
        snapshot_url = _best_snapshot_candidate(source_value)

        for candidate_url in _candidate_http_feed_urls(source_value):
            trial_cap = cv2.VideoCapture(candidate_url)
            if trial_cap.isOpened():
                cap = trial_cap
                source_value = candidate_url
                break
            trial_cap.release()
        if cap is None and snapshot_url is not None:
            source_value = snapshot_url
    else:
        cap = cv2.VideoCapture(source_value)

    if cap is None and snapshot_url is None:
        frame = _status_frame(f"Unable to open camera feed: {source_value}")
        if frame:
            yield (
                b"--frame\r\n"
                b"Content-Type: image/jpeg\r\n\r\n" + frame + b"\r\n"
            )
        return

    last_alert_time = None
    last_event_time = None
    frame_count = 0
    last_overlay = None
    consensus = ConsensusWindow(
        window_size=LIVE_CONSENSUS_WINDOW_SIZE,
        min_count=LIVE_CONSENSUS_MIN_COUNT,
    )

    detection_active = True if force_ai else (_is_detection_active_for_user(user) if user else True)
    state_refresh_counter = 0

    while True:
        if cap is not None:
            success, frame = cap.read()
            if not success:
                if snapshot_url:
                    cap.release()
                    cap = None
                    time.sleep(0.1)
                    continue
                break
        else:
            frame = _read_snapshot_frame(snapshot_url)
            if frame is None:
                break
            success = True
            time.sleep(0.08)

        frame_count += 1
        state_refresh_counter += 1
        if user and state_refresh_counter >= 30 and not force_ai:
            detection_active = _is_detection_active_for_user(user)
            state_refresh_counter = 0
        do_detection = frame_count % FRAME_SKIP == 0

        try:
            if do_detection and detection_active:
                result = ai_predict_animal(
                    frame,
                    latitude=camera.latitude,
                    longitude=camera.longitude,
                    create_event=False,
                    source=camera.device_id or "camera_stream",
                )

                label = result.get("label", "")
                confidence_percent = float(result.get("confidence", 0))
                is_dangerous = bool(result.get("alert", False))
                risk_level = result.get("risk_level", "LOW")
                box = result.get("box")

                if label and label.lower() not in {"no animal", "image not found"}:
                    if confidence_percent < RUNNER_CONFIDENCE_THRESHOLD:
                        continue

                    accepted = consensus.push(result)
                    if not accepted:
                        continue

                    label = accepted.get("label", label)
                    confidence_percent = float(accepted.get("confidence", confidence_percent))
                    is_dangerous = bool(accepted.get("alert", is_dangerous))
                    risk_level = accepted.get("risk_level", risk_level)
                    box = accepted.get("box", box)
                    result = accepted

                    text = f"{label}: {confidence_percent:.1f}% | {risk_level}"
                    color = (0, 0, 255) if is_dangerous else (0, 255, 0)
                    last_overlay = {
                        "text": text,
                        "color": color,
                        "box": box,
                        # Persist overlay between detection frames so labels remain visible.
                        "expires_at": frame_count + (FRAME_SKIP * 4),
                    }

                    now = timezone.now()
                    can_save_regular_event = (
                        last_event_time is None
                        or (now - last_event_time).total_seconds() >= LIVE_EVENT_COOLDOWN_SECONDS
                    )
                    can_send_alert_event = (
                        last_alert_time is None
                        or (now - last_alert_time).total_seconds() >= ALERT_COOLDOWN_SECONDS
                    )
                    should_save_event = can_save_regular_event or (is_dangerous and can_send_alert_event)

                    if should_save_event:
                        event, _ = ai_save_detection_event(
                            camera=camera,
                            img_input=frame,
                            inference=result,
                            latitude=camera.latitude,
                            longitude=camera.longitude,
                            source=camera.device_id or "camera_stream",
                        )
                        if event:
                            last_event_time = now
                            if is_dangerous:
                                last_alert_time = now
                            if camera.latitude and camera.longitude:
                                AnimalTrack.objects.create(
                                    detection_event=event,
                                    track_id=1,
                                    latitude=camera.latitude,
                                    longitude=camera.longitude,
                                    speed=5.0,
                                    direction="N"
                                )
                else:
                    # Clear stale captions shortly after "no animal" responses.
                    last_overlay = None

        except Exception as e:
            logger.error(f"Live detection error: {e}")

        if last_overlay and frame_count <= last_overlay.get("expires_at", 0):
            overlay_box = last_overlay.get("box") or {}
            x = int(overlay_box.get("x", 0))
            y = int(overlay_box.get("y", 0))
            w = int(overlay_box.get("w", 0))
            h = int(overlay_box.get("h", 0))
            color = last_overlay.get("color", (0, 255, 0))
            text = last_overlay.get("text", "")

            if w > 0 and h > 0:
                cv2.rectangle(frame, (x, y), (x + w, y + h), color, 2)

            text_x = x if w > 0 else 10
            text_y = y - 10 if y > 30 else 30
            (text_w, text_h), baseline = cv2.getTextSize(
                text, cv2.FONT_HERSHEY_SIMPLEX, 0.7, 2
            )
            cv2.rectangle(
                frame,
                (text_x - 4, text_y - text_h - 8),
                (text_x + text_w + 4, text_y + baseline + 4),
                (0, 0, 0),
                -1,
            )
            cv2.putText(
                frame,
                text,
                (text_x, text_y),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.7,
                color,
                2,
            )

        ret, buffer = cv2.imencode(".jpg", frame)
        frame = buffer.tobytes()

        yield (
            b"--frame\r\n"
            b"Content-Type: image/jpeg\r\n\r\n" + frame + b"\r\n"
        )

    if cap is not None:
        cap.release()


@login_required
def video_feed(request, camera_id=None):
    if not camera_id:
        camera = CameraDevice.objects.filter(is_active=True).first()
        if not camera:
            return HttpResponse("No active cameras found.")
        camera_id = camera.id

    force_ai = _to_bool(request.GET.get("ai"), default=False)

    return StreamingHttpResponse(
        gen_frames(camera_id, request.user, force_ai=force_ai),
        content_type="multipart/x-mixed-replace; boundary=frame"
    )


@login_required
def start_detection(request):
    profile, _ = Profile.objects.get_or_create(user=request.user, defaults={"role": "resident"})
    profile.detection_active = True
    profile.save(update_fields=["detection_active"])
    _audit_action(request, "start_detection")
    messages.success(request, "Detection started. Live AI processing is now active.")
    return redirect(request.META.get("HTTP_REFERER", "officer_dashboard"))


@login_required
def stop_detection(request):
    profile, _ = Profile.objects.get_or_create(user=request.user, defaults={"role": "resident"})
    profile.detection_active = False
    profile.save(update_fields=["detection_active"])
    _audit_action(request, "stop_detection")
    messages.success(request, "Detection stopped. Live feed remains available without AI processing.")
    return redirect(request.META.get("HTTP_REFERER", "officer_dashboard"))


@login_required
def alert_farmers(request):
    _audit_action(request, "alert_farmers")
    messages.success(request, "Farmers alerted.")
    return redirect(request.META.get("HTTP_REFERER", "officer_dashboard"))


@login_required
def alert_residents(request):
    _audit_action(request, "alert_residents")
    messages.success(request, "Residents alerted.")
    return redirect(request.META.get("HTTP_REFERER", "officer_dashboard"))


@login_required
def call_rescue(request):
    _audit_action(request, "call_rescue")
    messages.success(request, "Rescue team called.")
    return redirect(request.META.get("HTTP_REFERER", "officer_dashboard"))
