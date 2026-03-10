from django import forms
from django.forms import inlineformset_factory
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import transaction
from django.contrib.auth.password_validation import validate_password

from .models import Office, Officer
from main.models import ForestDistrict, ForestStation


# =========================================================
# 🔹 OFFICE FORM (Enterprise Level)
# =========================================================

class OfficeForm(forms.ModelForm):
    phone_number = forms.CharField(
        validators=[RegexValidator(r'^\+?\d{9,15}$')],
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )

    username = forms.CharField(
        max_length=150,
        required=False,
        help_text="Required when creating a new office.",
        widget=forms.TextInput(attrs={"class": "form-control"})
    )

    password = forms.CharField(
        required=False,
        help_text="Strong password required for new office login.",
        widget=forms.PasswordInput(attrs={"class": "form-control"})
    )
    station = forms.ModelChoiceField(
        queryset=ForestStation.objects.select_related("division", "division__district").order_by(
            "division__district__name", "division__name", "name"
        ),
        required=False,
        empty_label="Select station",
        widget=forms.Select(attrs={"class": "form-select"}),
        help_text="Recommended: assign the primary station for this office.",
    )
    division = forms.ChoiceField(
        choices=[],
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    class Meta:
        model = Office
        fields = [
            "name",
            "office_code",
            "district",
            "phone_number",
            "email",
        ]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "office_code": forms.TextInput(attrs={"class": "form-control"}),
            "district": forms.TextInput(attrs={"class": "form-control"}),
            "coverage_area": forms.TextInput(attrs={"class": "form-control"}),
            "phone_number": forms.TextInput(attrs={"class": "form-control"}),
            "email": forms.EmailInput(attrs={"class": "form-control"}),
        }

    # -----------------------------------------------------
    # Dynamic Field Control
    # -----------------------------------------------------

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        district_qs = ForestDistrict.objects.order_by("name")
        district_choices = [("", "Select district")] + [(d.name, d.name) for d in district_qs]
        self.fields["district"].widget = forms.Select(
            choices=district_choices,
            attrs={"class": "form-select"}
        )

        # Require credentials only during creation
        if not self.instance.pk:
            self.fields["username"].required = True
            self.fields["password"].required = True
        else:
            # Remove credential fields on edit
            self.fields.pop("username", None)
            self.fields.pop("password", None)

        if not self.fields["station"].queryset.exists():
            self.fields["station"].help_text = "No stations configured yet. Enter district manually."

        selected_district = ""
        selected_division = ""
        if self.is_bound:
            selected_district = (self.data.get("district") or "").strip()
            selected_division = (self.data.get("division") or "").strip()
        elif self.instance.pk:
            selected_district = (self.instance.district or "").strip()
            selected_division = (
                ForestStation.objects.filter(name__iexact=(self.instance.location or "").strip())
                .values_list("division__name", flat=True)
                .first()
                or ""
            )

        if selected_district:
            division_qs = ForestStation.objects.filter(
                division__district__name__iexact=selected_district
            ).values_list("division__name", flat=True).distinct().order_by("division__name")
            self.fields["division"].choices = [("", "Select division")] + [
                (name, name) for name in division_qs
            ]
            station_qs = self.fields["station"].queryset.filter(
                division__district__name__iexact=selected_district
            )
            if selected_division:
                station_qs = station_qs.filter(division__name__iexact=selected_division)
                self.fields["station"].empty_label = "Select station"
            else:
                station_qs = station_qs.none()
                self.fields["station"].empty_label = "Select division first"
            self.fields["station"].queryset = station_qs
        else:
            self.fields["division"].choices = [("", "Select district first")]
            self.fields["station"].queryset = self.fields["station"].queryset.none()
            self.fields["station"].empty_label = "Select district first"

        # Best-effort initial mapping for edit mode.
        if self.instance.pk and self.instance.location:
            station = ForestStation.objects.filter(name__iexact=self.instance.location).first()
            if station:
                self.fields["station"].initial = station
                if not selected_district:
                    self.fields["district"].initial = station.division.district.name
                if not selected_division:
                    self.fields["division"].initial = station.division.name

    # -----------------------------------------------------
    # Validations
    # -----------------------------------------------------

    def clean_username(self):
        username = (self.cleaned_data.get("username") or "").strip()

        if username and User.objects.filter(username__iexact=username).exists():
            raise ValidationError("Username already exists.")

        return username

    def clean_email(self):
        email = (self.cleaned_data.get("email") or "").strip().lower()
        if email:
            qs = Office.objects.filter(email__iexact=email)
            if self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)

            if qs.exists():
                raise ValidationError("Office with this email already exists.")
        return email

    def clean_name(self):
        name = (self.cleaned_data.get("name") or "").strip()
        if len(name) < 3:
            raise ValidationError("Office name must be at least 3 characters.")
        return name

    def clean_district(self):
        district = (self.cleaned_data.get("district") or "").strip()
        station = self.cleaned_data.get("station")
        if not station and len(district) < 2:
            raise ValidationError("District is required.")
        return district

    def clean_office_code(self):
        office_code = (self.cleaned_data.get("office_code") or "").strip().upper()
        if not office_code:
            return office_code
        qs = Office.objects.filter(office_code__iexact=office_code)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError("Office code already exists.")
        return office_code

    def clean_password(self):
        password = self.cleaned_data.get("password")

        if password:
            validate_password(password)

        return password

    def clean(self):
        cleaned_data = super().clean()
        district = (cleaned_data.get("district") or "").strip()
        division = (cleaned_data.get("division") or "").strip()
        station = cleaned_data.get("station")
        if district and not division:
            self.add_error("division", "Division is required.")
        if station and district and station.division.district.name.lower() != district.lower():
            self.add_error("station", "Selected station does not belong to selected district.")
        if station and division and station.division.name.lower() != division.lower():
            self.add_error("station", "Selected station does not belong to selected division.")
        return cleaned_data

    # -----------------------------------------------------
    # Save (Atomic Safe)
    # -----------------------------------------------------

    @transaction.atomic
    def save(self, commit=True):
        office = super().save(commit=False)
        selected_station = self.cleaned_data.get("station")

        if selected_station:
            office.location = selected_station.name
            office.district = selected_station.division.district.name

        if not office.pk:
            # Create linked User securely
            user = User.objects.create_user(
                username=self.cleaned_data["username"],
                email=self.cleaned_data.get("email", ""),
                password=self.cleaned_data["password"],
            )

            office.user = user
            office.save()

            # Create Profile with role=office
            from main.models import Profile
            Profile.objects.update_or_create(
                user=user,
                defaults={
                    "role": "office",
                    "phone_number": office.phone_number,
                    "location": office.district,
                },
            )
        else:
            office.save()

        return office


# =========================================================
# 🔹 OFFICER FORM (Professional Level)
# =========================================================

class OfficerForm(forms.ModelForm):
    class Meta:
        model = Officer
        fields = [
            "name",
            "designation",
            "phone_number",
            "email",
            "badge_number",
        ]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "designation": forms.TextInput(attrs={"class": "form-control"}),
            "phone_number": forms.TextInput(attrs={"class": "form-control"}),
            "email": forms.EmailInput(attrs={"class": "form-control"}),
        }

    # Advanced Validation
    def clean_email(self):
        email = (self.cleaned_data.get("email") or "").strip().lower()
        if email:
            qs = Officer.objects.filter(email__iexact=email)
            if self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)

            if qs.exists():
                raise ValidationError("Officer with this email already exists.")
        return email

    def clean_badge_number(self):
        badge_number = (self.cleaned_data.get("badge_number") or "").strip().upper()
        if badge_number:
            qs = Officer.objects.filter(badge_number__iexact=badge_number)
            if self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise ValidationError("Officer with this badge number already exists.")
        return badge_number

    def clean_phone_number(self):
        phone = (self.cleaned_data.get("phone_number") or "").strip()
        if not phone:
            raise ValidationError("Phone number is required.")
        return phone


# =========================================================
# 🔹 INLINE FORMSET (Optimized)
# =========================================================

OfficerFormSet = inlineformset_factory(
    Office,
    Officer,
    form=OfficerForm,
    extra=1,
    can_delete=True,
)
