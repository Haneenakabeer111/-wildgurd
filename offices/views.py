from django.shortcuts import render, redirect, get_object_or_404
from django.db.models import Q
from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.db import transaction
from django.http import HttpResponseForbidden
from .models import Office
from main.models import CameraDevice, ForestStation
from .forms import OfficeForm, OfficerFormSet


# =====================================================
# 🔐 ROLE CHECK (Only Admin Can Manage Offices)
# =====================================================
def is_admin(user):
    return user.is_superuser or (
        hasattr(user, "profile") and user.profile.role == "admin"
    )


# =====================================================
# OFFICE DASHBOARD
# =====================================================
@login_required
@user_passes_test(is_admin)
def dashboard(request):
    query = request.GET.get("q", "").strip()

    offices = Office.objects.all()

    if query:
        offices = offices.filter(
            Q(name__icontains=query) |
            Q(office_code__icontains=query) |
            Q(district__icontains=query)
        )

    offices = offices.prefetch_related("officers").order_by("-created_at")

    context = {
        "offices": offices,
        "total_offices": Office.objects.count(),
        "query": query,
    }

    return render(request, "dashboard.html", context)


# =====================================================
# CREATE OFFICE
# =====================================================
@login_required
@user_passes_test(is_admin)
@transaction.atomic
def create_office(request):

    if request.method == "POST":
        form = OfficeForm(request.POST)

        if form.is_valid():

            office = form.save()

            messages.success(request, "Office created successfully.")
            return redirect("offices:list")

        messages.error(request, "Please correct the errors below.")

    else:
        form = OfficeForm()

    return render(request, "add_office.html", {
        "form": form,
        "title": "Add New Office",
        "station_catalog": list(
            ForestStation.objects.select_related("division", "division__district")
            .values("id", "name", "division__name", "division__district__name")
            .order_by("division__district__name", "division__name", "name")
        ),
    })


# =====================================================
# EDIT OFFICE
# =====================================================
@login_required
@transaction.atomic
def edit_office(request, pk):

    office = get_object_or_404(Office, pk=pk)

    if not (request.user.is_superuser or office.user == request.user):
        return HttpResponseForbidden("You do not have permission to edit this office.")

    if request.method == "POST":
        form = OfficeForm(request.POST, instance=office)
        formset = OfficerFormSet(request.POST, instance=office)

        if form.is_valid() and formset.is_valid():

            form.save()
            formset.save()

            messages.success(request, "Office updated successfully.")
            return redirect("offices:list")

        messages.error(request, "Please correct the errors below.")

    else:
        form = OfficeForm(instance=office)
        formset = OfficerFormSet(instance=office)

    return render(request, "office_form.html", {
        "form": form,
        "formset": formset,
        "title": "Edit Office",
        "station_catalog": list(
            ForestStation.objects.select_related("division", "division__district")
            .values("id", "name", "division__name", "division__district__name")
            .order_by("division__district__name", "division__name", "name")
        ),
    })


# =====================================================
# DELETE OFFICE
# =====================================================
@login_required
@user_passes_test(is_admin)
@transaction.atomic
def delete_office(request, pk):

    office = get_object_or_404(Office, pk=pk)

    if request.method == "POST":
        office.delete()
        messages.success(request, "Office deleted successfully.")
        return redirect("offices:list")

    return render(request, "office_confirm_delete.html", {
        "office": office
    })


# =====================================================
# AI CAMERA LIST
# =====================================================
@login_required
def cameras_list(request):

    query = request.GET.get("q", "").strip()

    cameras = CameraDevice.objects.select_related(
        "station", "zone"
    ).all()

    if query:
        cameras = cameras.filter(
            Q(device_id__icontains=query) |
            Q(location_name__icontains=query)
        )

    cameras = cameras.order_by("-last_seen")

    return render(request, "cameras_list.html", {
        "cameras": cameras,
        "query": query,
    })
