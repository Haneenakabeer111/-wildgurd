from geopy.distance import geodesic
from django.contrib.auth.models import User

from .models import Animal, Alert, Village


def _normalize_label(value):
    return (value or "").strip().lower()


def _label_matches_species(label, species_name):
    """
    Flexible matcher to handle model outputs like 'african_elephant' vs 'elephant'.
    """
    lhs = _normalize_label(label).replace("_", " ")
    rhs = _normalize_label(species_name).replace("_", " ")
    return bool(lhs and rhs and (lhs == rhs or lhs in rhs or rhs in lhs))


def is_dangerous_detection_label(label):
    """
    True when a detected label maps to any dangerous animal in master data.
    """
    dangerous_names = Animal.objects.filter(is_dangerous=True).values_list("name", flat=True)
    return any(_label_matches_species(label, dangerous_name) for dangerous_name in dangerous_names)


def _station_scoped_recipients(camera):
    recipients = set()
    station = getattr(camera, "station", None)
    if not station:
        return recipients

    # Officers directly assigned to this station.
    officer_users = User.objects.filter(
        officer_profile__station=station
    )
    recipients.update(officer_users)

    # Office user(s) responsible for the station division/district.
    from offices.models import Office
    office_users = User.objects.filter(
        office_profile__is_active=True,
    ).filter(
        office_profile__district__iexact=station.division.name
    )
    recipients.update(office_users)

    # Farmers/residents mapped by profile location text to the station.
    community_users = User.objects.filter(
        profile__role__in=["farmer", "resident"],
        profile__location__icontains=station.name,
    )
    recipients.update(community_users)

    return recipients


def trigger_alerts_for_event(event, camera, exclude_user=None):
    """
    Checks if the detected animal is dangerous and creates Alert objects
    for officers, farmers, and residents in the camera's zone or station location.
    """
    # Get all dangerous animal names and check if any are in the detected label
    if not is_dangerous_detection_label(event.label):
        return 0

    recipients = _station_scoped_recipients(camera)

    # Secondary path: zone-based recipients when station mapping is unavailable.
    if not recipients and camera.zone:
        recipients.update(
            camera.zone.users.filter(
                profile__role__in=['officer', 'office', 'farmer', 'resident']
            )
        )

    # Last fallback path for detections without station/zone mapping.
    if not recipients:
        recipients.update(
            User.objects.filter(
                profile__role__in=["officer", "office", "admin"]
            ).distinct()
        )
        recipients.update(User.objects.filter(is_superuser=True))

    if exclude_user and exclude_user in recipients:
        recipients.remove(exclude_user)

    created_count = 0
    for user in recipients:
        _, created = Alert.objects.get_or_create(
            detection_event=event,
            user=user,
            defaults={'method': 'app', 'status': 'pending'}
        )
        if created:
            created_count += 1

    return created_count


def calculate_nearest_village_distance(lat, lon):
    """
    Returns distance in KM from a detection point to the nearest village.
    Returns None when no villages are configured.
    """
    if lat is None or lon is None:
        return None

    detection_location = (lat, lon)
    village_points = Village.objects.values_list("latitude", "longitude")

    min_distance_km = None
    for village_lat, village_lon in village_points:
        distance_km = geodesic((village_lat, village_lon), detection_location).km
        if min_distance_km is None or distance_km < min_distance_km:
            min_distance_km = distance_km

    return min_distance_km


def calculate_risk_level(animal_name, event_time):
    """
    Calculates baseline risk from species danger profile and time-of-day.
    """
    base_risk = "LOW"
    dangerous_animals = Animal.objects.filter(
        is_dangerous=True
    ).values_list("name", flat=True)

    if any(name.lower() in animal_name.lower() for name in dangerous_animals):
        base_risk = "HIGH"

    # Night hours (6 PM - 6 AM) increase threat level near habitations.
    if event_time.hour >= 18 or event_time.hour <= 6:
        if base_risk == "HIGH":
            return "CRITICAL"
        return "MEDIUM"

    return base_risk


def apply_village_proximity_risk_escalation(risk_level, lat, lon, threshold_km=5):
    """
    Escalates risk level based on nearest-village proximity.
    Returns: (updated_risk_level, distance_to_village_km)
    """
    distance_to_village = calculate_nearest_village_distance(lat, lon)

    if distance_to_village is None:
        return risk_level, None

    if distance_to_village <= threshold_km:
        if risk_level == "HIGH":
            risk_level = "CRITICAL"
        elif risk_level == "LOW":
            risk_level = "MEDIUM"

    return risk_level, distance_to_village


def find_nearest_office(lat, lon):
    """
    Returns nearest Office by latitude/longitude or None when unavailable.
    Kept resilient for deployments where Office coordinates are not modeled.
    """
    if lat is None or lon is None:
        return None

    from offices.models import Office

    office_field_names = {field.name for field in Office._meta.get_fields()}
    if "latitude" not in office_field_names or "longitude" not in office_field_names:
        return None

    office_points = Office.objects.exclude(
        latitude__isnull=True,
        longitude__isnull=True
    )

    detection_location = (lat, lon)
    min_distance_km = None
    nearest_office = None

    for office in office_points:
        distance_km = geodesic(
            (office.latitude, office.longitude),
            detection_location
        ).km
        if min_distance_km is None or distance_km < min_distance_km:
            min_distance_km = distance_km
            nearest_office = office

    return nearest_office
