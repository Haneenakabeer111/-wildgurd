from django.db import models
from django.contrib.auth.models import User
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone


# ======================================================
# BASE ABSTRACT MODEL (Audit + Tracking)
# ======================================================

class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


# ======================================================
# FOREST MANAGEMENT STRUCTURE
# ======================================================
# ===============================
# Forest District
# ===============================
class ForestDistrict(models.Model):
    name = models.CharField(max_length=150, unique=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Forest District"
        verbose_name_plural = "Forest Districts"

    def __str__(self):
        return self.name


# ===============================
# Forest Division
# ===============================
class ForestDivision(models.Model):
    district = models.ForeignKey(
        ForestDistrict,
        on_delete=models.CASCADE,
        related_name="divisions"
    )
    name = models.CharField(max_length=150)

    class Meta:
        unique_together = ("district", "name")
        ordering = ["district__name", "name"]
        verbose_name = "Forest Division"
        verbose_name_plural = "Forest Divisions"

    def __str__(self):
        return f"{self.name} ({self.district.name})"


# ===============================
# Forest Station
# ===============================
class ForestStation(models.Model):
    division = models.ForeignKey(
        ForestDivision,
        on_delete=models.CASCADE,
        related_name="stations"
    )
    name = models.CharField(max_length=150)

    class Meta:
        unique_together = ("division", "name")
        ordering = ["division__district__name", "division__name", "name"]
        verbose_name = "Forest Station"
        verbose_name_plural = "Forest Stations"

    def __str__(self):
        return f"{self.name} ({self.division.district.name} / {self.division.name})"


# ===============================
# Forest Officer
# ===============================
class ForestOfficer(models.Model):
    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="officer_profile"
    )

    station = models.ForeignKey(
        ForestStation,
        on_delete=models.PROTECT,   # prevents deletion if officer assigned
        related_name="officers"
    )

    badge_number = models.CharField(max_length=50, unique=True)

    is_on_duty = models.BooleanField(default=True)

    class Meta:
        ordering = ["user__username"]
        verbose_name = "Forest Officer"
        verbose_name_plural = "Forest Officers"

    def __str__(self):
        return f"{self.user.username} - {self.station.name}"

    @property
    def name(self):
        return self.user.get_full_name() or self.user.username

    @property
    def email(self):
        return self.user.email

    @property
    def phone(self):
        # Only if you have a separate Profile model
        return getattr(self.user, "profile", None) and getattr(self.user.profile, "phone_number", "")


# ======================================================
# USER PROFILE
# ======================================================

class Profile(TimeStampedModel):
    USER_ROLE_CHOICES = (
        ('farmer', 'Farmer'),
        ('resident', 'Local Resident'),
        ('officer', 'Forest Officer'),
        ('office', 'Office Staff'),
        ('admin', 'Admin'),
    )

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="profile"
    )

    role = models.CharField(max_length=20, choices=USER_ROLE_CHOICES, db_index=True)
    phone_number = models.CharField(max_length=15, blank=True, null=True)
    location = models.CharField(max_length=150, blank=True)

    detection_active = models.BooleanField(default=False)

    is_verified = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.user.username} - {self.role}"

    @property
    def is_admin_role(self):
        return self.role == "admin" or self.user.is_superuser

    @property
    def can_access_admin_section(self):
        return self.user.is_superuser or self.role in {"admin", "office"}


@receiver(post_save, sender=User)
def create_or_update_user_profile(sender, instance, created, **kwargs):
    if created:
        Profile.objects.create(user=instance, role='resident')
    else:
        Profile.objects.get_or_create(
            user=instance,
            defaults={"role": "resident"},
        )


# ======================================================
# ANIMAL MODEL
# ======================================================

class Animal(TimeStampedModel):
    SEVERITY_LEVELS = (
        (1, "Low Risk"),
        (2, "Moderate Risk"),
        (3, "High Risk"),
        (4, "Extreme Risk"),
    )

    name = models.CharField(max_length=150, unique=True)
    is_dangerous = models.BooleanField(default=False)
    severity_level = models.IntegerField(choices=SEVERITY_LEVELS, default=1)

    def __str__(self):
        return self.name


# ======================================================
# COMPLAINT SYSTEM (Improved)
# ======================================================

class Complaint(TimeStampedModel):

    PRIORITY_CHOICES = (
        ('low', 'Low'),
        ('medium', 'Medium'),
        ('high', 'High'),
        ('critical', 'Critical'),
    )

    STATUS_CHOICES = (
        ('pending', 'Pending'),
        ('assigned', 'Assigned'),
        ('in_progress', 'In Progress'),
        ('resolved', 'Resolved'),
        ('rejected', 'Rejected'),
    )

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="complaints"
    )

    assigned_officer = models.ForeignKey(
        ForestOfficer,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_complaints"
    )

    message = models.TextField()

    priority = models.CharField(
        max_length=10,
        choices=PRIORITY_CHOICES,
        default='medium',
        db_index=True
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='pending',
        db_index=True
    )

    is_resolved = models.BooleanField(default=False)

    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=["priority", "status"]),
        ]

    def mark_resolved(self):
        self.status = "resolved"
        self.is_resolved = True
        self.resolved_at = timezone.now()
        self.save()

    def __str__(self):
        return f"Complaint #{self.id} - {self.user.username}"


# ======================================================
# ALERT ZONE & CAMERA INFRASTRUCTURE
# ======================================================

class AlertZone(TimeStampedModel):
    name = models.CharField(max_length=150, unique=True)
    description = models.TextField(blank=True)

    users = models.ManyToManyField(
        User,
        related_name="alert_zones",
        blank=True
    )

    def __str__(self):
        return self.name


class CameraDevice(TimeStampedModel):
    device_id = models.CharField(max_length=150, unique=True)
    location_name = models.CharField(max_length=200)

    zone = models.ForeignKey(
        AlertZone,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="cameras"
    )

    station = models.ForeignKey(
        ForestStation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="cameras"
    )

    is_active = models.BooleanField(default=True)

    feed_url = models.URLField(blank=True, null=True)

    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)

    last_seen = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return self.device_id


# ======================================================
# AI DETECTION SYSTEM
# ======================================================

class DetectionEvent(TimeStampedModel):

    camera = models.ForeignKey(
        CameraDevice,
        on_delete=models.CASCADE,
        related_name="detections"
    )

    image = models.ImageField(upload_to='detections/', blank=True, null=True)

    label = models.CharField(max_length=150)
    confidence = models.FloatField()
    
    # Government Grade Fields
    risk_level = models.CharField(max_length=50, default="LOW")
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    distance_to_village = models.FloatField(null=True, blank=True)
    track_id = models.IntegerField(null=True, blank=True)
    detected_at = models.DateTimeField(default=timezone.now)
    
    office = models.ForeignKey(
        'offices.Office',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="detections"
    )

    is_action_taken = models.BooleanField(default=False)
    action_notes = models.TextField(blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=["label", "confidence"]),
        ]

    def __str__(self):
        return f"{self.label} ({self.confidence:.2f})"

    @property
    def animal(self):
        return getattr(self, '_animal_obj', self.label)

    @animal.setter
    def animal(self, value):
        if value is not None:
            self._animal_obj = value

    @property
    def time(self):
        return self.created_at


# ======================================================
# ALERT SYSTEM (Upgraded)
# ======================================================

class Alert(TimeStampedModel):

    ALERT_METHOD_CHOICES = (
        ('sms', 'SMS'),
        ('app', 'App Notification'),
        ('email', 'Email'),
    )

    STATUS_CHOICES = (
        ('pending', 'Pending'),
        ('sent', 'Sent'),
        ('failed', 'Failed'),
        ('acknowledged', 'Acknowledged'),
    )

    detection_event = models.ForeignKey(
        DetectionEvent,
        on_delete=models.CASCADE,
        related_name="alerts"
    )

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="alerts"
    )

    method = models.CharField(max_length=10, choices=ALERT_METHOD_CHOICES)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='pending',
        db_index=True
    )

    sent_at = models.DateTimeField(null=True, blank=True)
    acknowledged_at = models.DateTimeField(null=True, blank=True)

    def acknowledge(self):
        self.status = "acknowledged"
        self.acknowledged_at = timezone.now()
        self.save()

    def __str__(self):
        return f"Alert to {self.user.username} - {self.detection_event.label}"


# ======================================================
# AUTO ALERT SIGNAL (SMART VERSION)
# ======================================================

@receiver(post_save, sender=DetectionEvent)
def create_alerts_after_detection(sender, instance, created, **kwargs):
    """
    Safety-net alert path.
    Primary alerting should happen via main.utils.trigger_alerts_for_event.
    This hook only runs when no alerts exist yet, and only for dangerous species.
    """
    if not created or not instance.camera.zone:
        return

    if Alert.objects.filter(detection_event=instance).exists():
        return

    dangerous_names = Animal.objects.filter(is_dangerous=True).values_list("name", flat=True)
    label = (instance.label or "").strip().lower()
    is_dangerous = any(
        (name or "").strip().lower() in label or label in (name or "").strip().lower()
        for name in dangerous_names
    )
    if not is_dangerous:
        return

    users = instance.camera.zone.users.filter(profile__is_verified=True)

    for user in users:
        Alert.objects.get_or_create(
            detection_event=instance,
            user=user,
            defaults={"method": "app", "status": "pending"},
        )


# ======================================================
# 1. REAL-TIME ANIMAL TRACKING
# ======================================================

class AnimalTrack(models.Model):
    """
    Stores movement path of a specific tracked animal (ID from DeepSORT).
    """
    detection_event = models.ForeignKey(DetectionEvent, on_delete=models.CASCADE, related_name="tracks")
    track_id = models.IntegerField(help_text="Unique ID assigned by DeepSORT")
    
    latitude = models.FloatField()
    longitude = models.FloatField()
    
    speed = models.FloatField(default=0.0, help_text="Speed in km/h")
    direction = models.CharField(max_length=20, blank=True, help_text="N, NE, E, etc.")
    
    timestamp = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['timestamp']

    def __str__(self):
        return f"Track {self.track_id} - {self.detection_event.label}"


# ======================================================
# 4. MOBILE GPS INTEGRATION (Live Location)
# ======================================================

class LiveLocation(models.Model):
    """
    Stores the last known location of Officers and Farmers.
    """
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="live_location")
    latitude = models.FloatField()
    longitude = models.FloatField()
    last_updated = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user.username} Location"


# ======================================================
# 5. VILLAGE MASTER DATA
# ======================================================

class Village(TimeStampedModel):
    name = models.CharField(max_length=150, unique=True)
    latitude = models.FloatField()
    longitude = models.FloatField()

    class Meta:
        ordering = ["name"]
        indexes = [
            models.Index(fields=["latitude", "longitude"]),
        ]

    def __str__(self):
        return self.name


# ======================================================
# 5. GOVERNMENT INTEGRATION (Auto-Reports)
# ======================================================

class GovernmentReport(TimeStampedModel):
    detection_event = models.ForeignKey(DetectionEvent, on_delete=models.CASCADE, related_name="gov_reports")
    report_id = models.CharField(max_length=50, unique=True)
    
    # Criteria that triggered the report
    trigger_reason = models.CharField(max_length=255)
    
    is_sent = models.BooleanField(default=False)
    sent_at = models.DateTimeField(null=True, blank=True)
    
    details = models.JSONField(default=dict)  # Stores the JSON payload sent to Gov API

    def __str__(self):
        return f"Gov Report {self.report_id}"
