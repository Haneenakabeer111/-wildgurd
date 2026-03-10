from django import forms
from django.contrib.auth.models import User
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.password_validation import validate_password
from django.core.validators import RegexValidator
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.safestring import mark_safe
from django.utils.html import format_html
from urllib.parse import urlsplit, urlunsplit
import re

from .models import (
    Animal,
    ForestOfficer,
    Complaint,
    Profile,
    ForestDistrict,
    ForestDivision,
    ForestStation,
    CameraDevice,
    AlertZone,
)
from offices.models import Office

# ==========================================================
# GLOBAL HELPER – AUTO ADD BOOTSTRAP CLASSES
# ==========================================================

def apply_bootstrap(form):
    for field in form.fields.values():
        if not isinstance(field.widget, forms.CheckboxInput):
            field.widget.attrs.setdefault("class", "form-control")
        else:
            field.widget.attrs.setdefault("class", "form-check-input")


# ==========================================================
# PASSWORD TOGGLE WIDGET (IMPROVED)
# ==========================================================

class PasswordToggleWidget(forms.PasswordInput):
    template_name = "django/forms/widgets/password.html"

    def render(self, name, value, attrs=None, renderer=None):
        attrs = attrs or {}
        attrs["class"] = attrs.get("class", "") + " form-control"
        attrs["style"] = "padding-right:40px;"

        html = super().render(name, value, attrs, renderer)

        return mark_safe(format_html("""
        <div style="position:relative;">
            {}
            <span onclick="togglePassword(this)"
                  style="position:absolute;right:12px;top:8px;cursor:pointer;">
                👁
            </span>
        </div>
        """, html))


# ==========================================================
# LOGIN FORM
# ==========================================================

class UserLoginForm(AuthenticationForm):

    username = forms.CharField(
        widget=forms.TextInput(attrs={
            "placeholder": "Enter Username"
        })
    )

    password = forms.CharField(
        widget=PasswordToggleWidget(attrs={
            "placeholder": "Enter Password"
        })
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        apply_bootstrap(self)


# ==========================================================
# USER REGISTRATION FORM
# ==========================================================

class UserRegistrationForm(forms.ModelForm):

    password = forms.CharField(
        widget=PasswordToggleWidget(),
        help_text="Password must contain uppercase, lowercase, number & symbol."
    )

    confirm_password = forms.CharField(
        widget=PasswordToggleWidget(),
        label="Confirm Password"
    )

    email = forms.EmailField()

    phone_number = forms.CharField(
        validators=[RegexValidator(r'^\+?\d{7,15}$')],
        help_text="Include country code. Example: +911234567890"
    )

    role = forms.ChoiceField(
        choices=[c for c in Profile.USER_ROLE_CHOICES if c[0] in {"farmer", "resident"}],
        widget=forms.Select(attrs={"class": "form-select"})
    )

    district = forms.ChoiceField(
        choices=[],
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    division = forms.ChoiceField(
        choices=[],
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    station = forms.ModelChoiceField(
        queryset=ForestStation.objects.none(),
        required=True,
        empty_label="Select division first",
        widget=forms.Select(attrs={"class": "form-select"}),
        help_text="Select your nearest forest station for alert routing.",
    )

    class Meta:
        model = User
        fields = ["username", "email"]

    # -------------------------
    # INIT
    # -------------------------

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        apply_bootstrap(self)
        districts = ForestDistrict.objects.order_by("name")
        self.fields["district"].choices = [("", "Select district")] + [
            (district.name, district.name) for district in districts
        ]

        selected_district = ""
        selected_division = ""
        if self.is_bound:
            selected_district = (self.data.get("district") or "").strip()
            selected_division = (self.data.get("division") or "").strip()

        station_qs = ForestStation.objects.select_related("division", "division__district").order_by(
            "division__district__name", "division__name", "name"
        )
        division_qs = ForestDivision.objects.select_related("district").order_by("name")
        if selected_district:
            division_qs = division_qs.filter(district__name__iexact=selected_district)
            self.fields["division"].choices = [("", "Select division")] + [
                (division.name, division.name) for division in division_qs
            ]
            if selected_division:
                station_qs = station_qs.filter(
                    division__district__name__iexact=selected_district,
                    division__name__iexact=selected_division,
                )
                self.fields["station"].empty_label = "Select station"
            else:
                station_qs = ForestStation.objects.none()
                self.fields["station"].empty_label = "Select division first"
        else:
            self.fields["division"].choices = [("", "Select district first")]
            station_qs = ForestStation.objects.none()
            self.fields["station"].empty_label = "Select district first"
        self.fields["station"].queryset = station_qs

    # -------------------------
    # VALIDATION
    # -------------------------

    def clean_username(self):
        username = self.cleaned_data["username"].strip()
        if User.objects.filter(username__iexact=username).exists():
            raise ValidationError("Username already exists.")
        return username

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise ValidationError("Email already registered.")
        return email

    def clean_phone_number(self):
        phone = self.cleaned_data.get("phone_number", "").strip()
        if not phone:
            raise ValidationError("Phone number is required.")
        return phone

    def clean(self):
        cleaned_data = super().clean()
        password = cleaned_data.get("password")
        confirm_password = cleaned_data.get("confirm_password")
        district = (cleaned_data.get("district") or "").strip()
        division = (cleaned_data.get("division") or "").strip()
        station = cleaned_data.get("station")

        if not district:
            self.add_error("district", "District is required.")
        if not division:
            self.add_error("division", "Division is required.")
        if not station:
            self.add_error("station", "Station is required.")
        elif district and division:
            if station.division.district.name.lower() != district.lower():
                self.add_error("station", "Selected station does not belong to selected district.")
            if station.division.name.lower() != division.lower():
                self.add_error("station", "Selected station does not belong to selected division.")

        if password and confirm_password:
            if password != confirm_password:
                raise ValidationError("Passwords do not match.")

            validate_password(password)

        return cleaned_data

    # -------------------------
    # SAVE
    # -------------------------

    @transaction.atomic
    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data["password"])

        if commit:
            user.save()

            # Update the profile created by the signal directly on the user instance.
            # This ensures the user object has the latest data and prevents race conditions.
            if hasattr(user, 'profile'):
                profile = user.profile
                profile.phone_number = self.cleaned_data["phone_number"].strip()
                profile.role = self.cleaned_data["role"]
                selected_station = self.cleaned_data.get("station")
                profile.location = selected_station.name if selected_station else ""
                profile.save()
            else:
                # Fallback in case the signal didn't run
                selected_station = self.cleaned_data.get("station")
                Profile.objects.create(
                    user=user,
                    phone_number=self.cleaned_data["phone_number"].strip(),
                    role=self.cleaned_data["role"],
                    location=selected_station.name if selected_station else ""
                )

        return user


# ==========================================================
# PROFILE UPDATE FORM
# ==========================================================

class UserProfileUpdateForm(forms.Form):
    first_name = forms.CharField(max_length=150, required=False)
    last_name = forms.CharField(max_length=150, required=False)
    email = forms.EmailField(required=False)
    phone_number = forms.CharField(
        required=False,
        validators=[RegexValidator(r'^\+?\d{7,15}$')],
        help_text="Include country code. Example: +911234567890",
    )
    location = forms.CharField(required=False, max_length=150)

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop("user")
        super().__init__(*args, **kwargs)
        apply_bootstrap(self)

        profile = getattr(self.user, "profile", None)
        self.fields["first_name"].initial = self.user.first_name
        self.fields["last_name"].initial = self.user.last_name
        self.fields["email"].initial = self.user.email
        self.fields["phone_number"].initial = getattr(profile, "phone_number", "")
        self.fields["location"].initial = getattr(profile, "location", "")

    def clean_email(self):
        email = (self.cleaned_data.get("email") or "").strip().lower()
        if email and User.objects.filter(email__iexact=email).exclude(id=self.user.id).exists():
            raise ValidationError("Email already registered by another user.")
        return email

    @transaction.atomic
    def save(self):
        profile, _ = Profile.objects.get_or_create(
            user=self.user,
            defaults={"role": "resident"},
        )
        self.user.first_name = (self.cleaned_data.get("first_name") or "").strip()
        self.user.last_name = (self.cleaned_data.get("last_name") or "").strip()
        self.user.email = (self.cleaned_data.get("email") or "").strip()
        self.user.save(update_fields=["first_name", "last_name", "email"])

        profile.phone_number = (self.cleaned_data.get("phone_number") or "").strip()
        profile.location = (self.cleaned_data.get("location") or "").strip()
        profile.save(update_fields=["phone_number", "location"])

        return self.user


# ==========================================================
# OFFICER CREATION FORM
# ==========================================================

class ForestOfficerForm(forms.ModelForm):
    office = forms.ModelChoiceField(
        queryset=Office.objects.none(),
        required=True,
        widget=forms.Select(attrs={"class": "form-select"}),
        help_text="Select office to load corresponding stations.",
    )
    district = forms.ChoiceField(
        choices=[],
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    division = forms.ChoiceField(
        choices=[],
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    username = forms.CharField(max_length=150)
    first_name = forms.CharField(max_length=100)
    last_name = forms.CharField(max_length=100)
    email = forms.EmailField()
    phone_number = forms.CharField(
        validators=[RegexValidator(r'^\+?\d{7,15}$')],
        help_text="Include country code. Example: +911234567890"
    )
    password = forms.CharField(widget=forms.PasswordInput(attrs={"class": "form-control"}))
    confirm_password = forms.CharField(
        widget=forms.PasswordInput(attrs={"class": "form-control"}),
        label="Confirm Password"
    )

    class Meta:
        model = ForestOfficer
        fields = ['station', 'badge_number', 'is_on_duty']

        widgets = {
            'station': forms.Select(attrs={'class': 'form-select'}),
            'badge_number': forms.TextInput(attrs={'class': 'form-control'}),
            'is_on_duty': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def __init__(self, *args, **kwargs):
        station_queryset = kwargs.pop('station_queryset', None)
        office_queryset = kwargs.pop('office_queryset', None)
        office_initial = kwargs.pop('office_initial', None)
        super().__init__(*args, **kwargs)
        apply_bootstrap(self)
        if office_queryset is not None:
            self.fields["office"].queryset = office_queryset
        if office_initial:
            self.fields["office"].initial = office_initial
        base_station_qs = station_queryset if station_queryset is not None else ForestStation.objects.none()

        district_choices = sorted({
            station.division.district.name
            for station in base_station_qs.select_related("division", "division__district")
        })
        self.fields["district"].choices = [("", "Select district")] + [
            (name, name) for name in district_choices
        ]

        selected_district = ""
        selected_division = ""
        if self.is_bound:
            selected_district = (self.data.get("district") or "").strip()
            selected_division = (self.data.get("division") or "").strip()

        division_choices = []
        filtered_station_qs = base_station_qs
        if selected_district:
            division_choices = sorted({
                station.division.name
                for station in base_station_qs.filter(division__district__name__iexact=selected_district)
            })
            filtered_station_qs = filtered_station_qs.filter(division__district__name__iexact=selected_district)
        self.fields["division"].choices = [("", "Select division")] + [
            (name, name) for name in division_choices
        ]

        if selected_division:
            filtered_station_qs = filtered_station_qs.filter(division__name__iexact=selected_division)
            self.fields["station"].empty_label = "Select station"
        elif selected_district:
            filtered_station_qs = ForestStation.objects.none()
            self.fields["station"].empty_label = "Select division first"
        else:
            filtered_station_qs = ForestStation.objects.none()
            self.fields["station"].empty_label = "Select district first"

        self.fields["station"].queryset = filtered_station_qs


    # -------------------------
    # VALIDATION
    # -------------------------

    def clean_badge_number(self):
        badge = self.cleaned_data.get("badge_number", "").strip()
        if ForestOfficer.objects.filter(badge_number__iexact=badge).exists():
            raise ValidationError("Badge number already exists.")
        return badge

    def clean_username(self):
        username = self.cleaned_data.get("username", "").strip()
        if User.objects.filter(username__iexact=username).exists():
            raise ValidationError("Username already exists.")
        return username

    def clean_email(self):
        email = self.cleaned_data.get("email", "").strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise ValidationError("Email already registered.")
        return email

    def clean_phone_number(self):
        phone = self.cleaned_data.get("phone_number", "").strip()
        if not phone:
            raise ValidationError("Phone number is required.")
        return phone

    def clean_station(self):
        station = self.cleaned_data.get("station")
        if not station:
            raise ValidationError("Station assignment is required.")
        return station

    def clean(self):
        cleaned_data = super().clean()
        password = cleaned_data.get("password")
        confirm_password = cleaned_data.get("confirm_password")
        district = (cleaned_data.get("district") or "").strip()
        division = (cleaned_data.get("division") or "").strip()
        station = cleaned_data.get("station")

        if not district:
            self.add_error("district", "District is required.")
        if not division:
            self.add_error("division", "Division is required.")
        if station and district:
            if station.division.district.name.lower() != district.lower():
                self.add_error("station", "Selected station does not belong to selected district.")
        if station and division:
            if station.division.name.lower() != division.lower():
                self.add_error("station", "Selected station does not belong to selected division.")

        if password and confirm_password:
            if password != confirm_password:
                raise ValidationError("Passwords do not match.")

            validate_password(password)

        return cleaned_data

    # -------------------------
    # SAVE
    # -------------------------

    @transaction.atomic
    def save(self, commit=True):
        officer = super().save(commit=False)

        user = User(
            username=self.cleaned_data["username"].strip(),
            first_name=self.cleaned_data["first_name"].strip(),
            last_name=self.cleaned_data["last_name"].strip(),
            email=self.cleaned_data["email"].strip(),
            is_staff=True,
        )
        user.set_password(self.cleaned_data["password"])

        if commit:
            user.save()
            officer.user = user
            officer.station = self.cleaned_data["station"]
            officer.badge_number = self.cleaned_data["badge_number"]
            officer.is_on_duty = self.cleaned_data.get("is_on_duty", True)
            officer.save()

            Profile.objects.update_or_create(
                user=user,
                defaults={
                    "role": "officer",
                    "phone_number": self.cleaned_data["phone_number"].strip(),
                    "location": self.cleaned_data["station"].name,
                },
            )

        return officer


# ==========================================================
# OFFICER UPDATE FORM
# ==========================================================

class ForestOfficerUpdateForm(forms.ModelForm):
    first_name = forms.CharField(max_length=100)
    last_name = forms.CharField(max_length=100, required=False)
    email = forms.EmailField()
    phone_number = forms.CharField(
        validators=[RegexValidator(r'^\+?\d{7,15}$')],
        help_text="Include country code. Example: +911234567890",
    )

    class Meta:
        model = ForestOfficer
        fields = ["station", "badge_number", "is_on_duty"]
        widgets = {
            "station": forms.Select(attrs={"class": "form-select"}),
            "badge_number": forms.TextInput(attrs={"class": "form-control"}),
            "is_on_duty": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def __init__(self, *args, **kwargs):
        station_queryset = kwargs.pop("station_queryset", None)
        super().__init__(*args, **kwargs)
        apply_bootstrap(self)

        if station_queryset is not None:
            self.fields["station"].queryset = station_queryset

        if self.instance and self.instance.pk:
            user = self.instance.user
            profile = getattr(user, "profile", None)
            self.fields["first_name"].initial = user.first_name
            self.fields["last_name"].initial = user.last_name
            self.fields["email"].initial = user.email
            self.fields["phone_number"].initial = getattr(profile, "phone_number", "")

    def clean_badge_number(self):
        badge = (self.cleaned_data.get("badge_number") or "").strip()
        qs = ForestOfficer.objects.filter(badge_number__iexact=badge)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError("Badge number already exists.")
        return badge

    def clean_email(self):
        email = (self.cleaned_data.get("email") or "").strip().lower()
        qs = User.objects.filter(email__iexact=email)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.user_id)
        if qs.exists():
            raise ValidationError("Email already registered.")
        return email

    @transaction.atomic
    def save(self, commit=True):
        officer = super().save(commit=False)
        user = officer.user
        user.first_name = (self.cleaned_data.get("first_name") or "").strip()
        user.last_name = (self.cleaned_data.get("last_name") or "").strip()
        user.email = (self.cleaned_data.get("email") or "").strip()

        if commit:
            user.save(update_fields=["first_name", "last_name", "email"])
            officer.save()

            Profile.objects.update_or_create(
                user=user,
                defaults={
                    "role": "officer",
                    "phone_number": (self.cleaned_data.get("phone_number") or "").strip(),
                    "location": officer.station.name if officer.station else "",
                },
            )

        return officer


# ==========================================================
# ANIMAL FORM
# ==========================================================

class AnimalForm(forms.ModelForm):
    class Meta:
        model = Animal
        fields = ["name", "is_dangerous", "severity_level"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "is_dangerous": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "severity_level": forms.Select(attrs={"class": "form-select"}),
        }

    def clean_name(self):
        name = self.cleaned_data.get("name", "").strip()
        if Animal.objects.filter(name__iexact=name).exists():
            raise ValidationError("Animal already exists.")
        return name.title()


# ==========================================================
# FOREST MASTER FORMS
# ==========================================================

class ForestDivisionForm(forms.ModelForm):
    class Meta:
        model = ForestDivision
        fields = ["district", "name"]
        widgets = {
            "district": forms.Select(attrs={"class": "form-select"}),
            "name": forms.TextInput(attrs={"class": "form-control"}),
        }

    def clean(self):
        cleaned_data = super().clean()
        district = cleaned_data.get("district")
        name = (cleaned_data.get("name") or "").strip()
        if not district or not name:
            return cleaned_data

        qs = ForestDivision.objects.filter(district=district, name__iexact=name)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            self.add_error("name", "Division already exists in this district.")
        cleaned_data["name"] = name
        return cleaned_data


class ForestDistrictForm(forms.ModelForm):
    class Meta:
        model = ForestDistrict
        fields = ["name"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control"}),
        }

    def clean_name(self):
        name = (self.cleaned_data.get("name") or "").strip()
        qs = ForestDistrict.objects.filter(name__iexact=name)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError("District already exists.")
        return name


class ForestStationForm(forms.ModelForm):
    class Meta:
        model = ForestStation
        fields = ["division", "name"]
        widgets = {
            "division": forms.Select(attrs={"class": "form-select"}),
            "name": forms.TextInput(attrs={"class": "form-control"}),
        }

    def clean_name(self):
        return (self.cleaned_data.get("name") or "").strip()


# ==========================================================
# COMPLAINT FORM
# ==========================================================

class ComplaintForm(forms.ModelForm):
    priority = forms.ChoiceField(
        choices=Complaint.PRIORITY_CHOICES,
        initial="medium",
        widget=forms.Select(attrs={"class": "form-select"}),
        help_text="Set urgency to improve response speed.",
    )

    class Meta:
        model = Complaint
        fields = ["message", "priority"]
        widgets = {
            "message": forms.Textarea(attrs={
                "rows": 4,
                "class": "form-control",
                "placeholder": "Describe the animal sighting..."
            }),
        }

    def clean_message(self):
        message = self.cleaned_data.get("message", "").strip()
        if len(message) < 15:
            raise ValidationError("Please provide at least 15 characters of detail.")
        return message


# ==========================================================
# CAMERA DEVICE FORM
# ==========================================================

class CameraDeviceForm(forms.ModelForm):
    android_webcam_host = forms.CharField(
        required=False,
        label="Phone Camera Host (Optional)",
        help_text="Optional for phone camera apps (Android/iPhone). Example: 192.168.1.8:8080",
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )
    android_stream_path = forms.ChoiceField(
        required=False,
        label="Phone Stream Path",
        choices=(
            ("/video", "/video (MJPEG Live)"),
            ("/videofeed", "/videofeed"),
            ("/mjpegfeed", "/mjpegfeed"),
            ("/shot.jpg", "/shot.jpg (snapshot fallback)"),
        ),
        initial="/video",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    feed_url = forms.CharField(
        required=False,
        help_text="Direct stream URL for CCTV or phone camera app (optional if phone host is provided).",
    )

    class Meta:
        model = CameraDevice
        fields = [
            "device_id",
            "location_name",
            "station",
            "latitude",
            "longitude",
            "is_active",
            "feed_url",
        ]
        widgets = {
            "device_id": forms.TextInput(attrs={"class": "form-control"}),
            "location_name": forms.TextInput(attrs={"class": "form-control"}),
            "station": forms.Select(attrs={"class": "form-select"}),
            "latitude": forms.NumberInput(attrs={"class": "form-control", "step": "any"}),
            "longitude": forms.NumberInput(attrs={"class": "form-control", "step": "any"}),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "feed_url": forms.TextInput(
                attrs={
                    "class": "form-control",
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        existing_url = (getattr(self.instance, "feed_url", "") or "").strip()
        if not existing_url:
            return
        parts = urlsplit(existing_url)
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            return
        self.fields["android_webcam_host"].initial = f"{parts.scheme}://{parts.netloc}"
        path = (parts.path or "").strip()
        if path in {"/video", "/videofeed", "/mjpegfeed", "/shot.jpg"}:
            self.fields["android_stream_path"].initial = path

    def clean_device_id(self):
        device_id = self.cleaned_data.get("device_id", "").strip()
        qs = CameraDevice.objects.filter(device_id__iexact=device_id)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError("Device ID already exists.")
        return device_id

    def clean_feed_url(self):
        value = (self.cleaned_data.get("feed_url") or "").strip()
        if not value:
            return ""
        if value.isdigit():
            return value

        if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", value):
            # Allow user-friendly input like "192.168.1.8:8080" and normalize it.
            if re.match(r"^[A-Za-z0-9\.\-\[\]:]+(?:/.*)?$", value):
                value = f"http://{value}"
            else:
                raise ValidationError("Enter a valid URL (http/https/rtsp) or numeric camera id.")

        parts = urlsplit(value)
        if parts.scheme in {"http", "https"} and parts.netloc:
            # Keep the entered URL as-is (normalized), without forcing any Android-style endpoint.
            return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))

        if parts.scheme == "rtsp" and parts.netloc:
            return value

        raise ValidationError("Enter a valid URL (http/https/rtsp) or numeric camera id.")

    def clean(self):
        cleaned_data = super().clean()
        android_host = (cleaned_data.get("android_webcam_host") or "").strip()
        stream_path = (cleaned_data.get("android_stream_path") or "/video").strip() or "/video"

        if android_host:
            host_value = android_host
            if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", host_value):
                host_value = f"http://{host_value}"

            parts = urlsplit(host_value)
            if parts.scheme not in {"http", "https"} or not parts.netloc:
                self.add_error("android_webcam_host", "Enter a valid Android host (e.g. 192.168.1.8:8080).")
            else:
                path = parts.path or ""
                if not path or path == "/":
                    path = stream_path if stream_path.startswith("/") else f"/{stream_path}"
                cleaned_data["feed_url"] = urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))

        lat = cleaned_data.get("latitude")
        lon = cleaned_data.get("longitude")

        if (lat is None) != (lon is None):
            raise ValidationError("Provide both latitude and longitude together.")

        if lat is not None and not (-90 <= lat <= 90):
            self.add_error("latitude", "Latitude must be between -90 and 90.")

        if lon is not None and not (-180 <= lon <= 180):
            self.add_error("longitude", "Longitude must be between -180 and 180.")

        return cleaned_data


# ==========================================================
# ALERT ZONE FORM
# ==========================================================

class AlertZoneForm(forms.ModelForm):
    class Meta:
        model = AlertZone
        fields = ["name", "description", "users"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "description": forms.Textarea(attrs={
                "class": "form-control",
                "rows": 3
            }),
            "users": forms.SelectMultiple(attrs={"class": "form-select"}),
        }

    def clean_name(self):
        name = self.cleaned_data.get("name", "").strip()
        qs = AlertZone.objects.filter(name__iexact=name)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError("Alert zone name already exists.")
        return name
