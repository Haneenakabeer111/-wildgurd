from django.db import models
from django.contrib.auth.models import User
from django.core.validators import RegexValidator
from django.utils.text import slugify
import uuid


# =========================================================
# 🔹 OFFICE MODEL (Government-Grade)
# =========================================================

class Office(models.Model):

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="office_profile",
        null=True,
        blank=True
    )

    name = models.CharField(max_length=200, db_index=True)

    location = models.CharField(
        max_length=200,
        null=True,
        blank=True
    )

    district = models.CharField(
        max_length=150,
        null=True,
        blank=True,
        db_index=True
    )

    coverage_area = models.CharField(
        max_length=255,
        null=True,
        blank=True
    )

    phone_validator = RegexValidator(
        regex=r'^\+?1?\d{9,15}$',
        message="Enter a valid phone number (9-15 digits)."
    )

    phone_number = models.CharField(
        max_length=15,
        validators=[phone_validator]
    )

    email = models.EmailField(unique=True)

    office_code = models.CharField(
        max_length=20,
        unique=True,
        blank=True
    )

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Office"
        verbose_name_plural = "Offices"
        indexes = [
            models.Index(fields=["district"]),
            models.Index(fields=["office_code"]),
        ]

    # -----------------------------------------------------
    # Auto Generate Office Code
    # -----------------------------------------------------

    def save(self, *args, **kwargs):
        if not self.office_code:
            unique_id = uuid.uuid4().hex[:6].upper()
            base_code = slugify(self.name)[:6].upper()
            self.office_code = f"{base_code}-{unique_id}"
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} ({self.office_code})"


# =========================================================
# 🔹 OFFICER MODEL (Professional Secure Version)
# =========================================================

class Officer(models.Model):

    office = models.ForeignKey(
        Office,
        on_delete=models.CASCADE,
        related_name="officers"
    )

    name = models.CharField(max_length=200, db_index=True)

    designation = models.CharField(max_length=200)

    badge_number = models.CharField(max_length=50, unique=True, null=True, blank=True)

    phone_validator = RegexValidator(
        regex=r'^\+?1?\d{9,15}$',
        message="Enter a valid phone number (9-15 digits)."
    )

    phone_number = models.CharField(
        max_length=15,
        validators=[phone_validator]
    )

    email = models.EmailField(unique=True)

    created_at = models.DateTimeField(auto_now_add=True)

    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Officer"
        verbose_name_plural = "Officers"
        indexes = [
            models.Index(fields=["name"]),
            models.Index(fields=["office"]),
        ]

    def __str__(self):
        return f"{self.name} - {self.designation}"
