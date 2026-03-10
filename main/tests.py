from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from main.forms import CameraDeviceForm
from main.models import (
    ForestDistrict,
    ForestDivision,
    ForestStation,
    LiveLocation,
    Profile,
)
from offices.models import Office


@override_settings(ALLOWED_HOSTS=["testserver", "localhost", "127.0.0.1"])
class OfficeDeleteRouteTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin = User.objects.create_superuser(
            username="admin_delete_test",
            email="admin-delete@example.com",
            password="StrongPass123!",
        )
        self.office = Office.objects.create(
            name="Delete Route Office",
            office_code="DEL-001",
            district="Nilgiri",
            phone_number="+911234567890",
            email="office-delete@example.com",
        )

    def test_delete_office_confirmation_page_loads(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("delete_office", kwargs={"pk": self.office.pk}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.office.name)


class ProfileSignalTests(TestCase):
    def test_missing_profile_is_recreated_on_user_save(self):
        user = User.objects.create_user(
            username="signal_user",
            email="signal@example.com",
            password="StrongPass123!",
        )
        Profile.objects.filter(user=user).delete()

        user.first_name = "Recovered"
        user.save()

        self.assertTrue(Profile.objects.filter(user=user).exists())


class CameraDeviceFormTests(TestCase):
    def setUp(self):
        self.district = ForestDistrict.objects.create(name="Camera District")
        self.division = ForestDivision.objects.create(
            district=self.district,
            name="Camera Division",
        )
        self.station = ForestStation.objects.create(
            division=self.division,
            name="Camera Station",
        )

    def test_form_accepts_latitude_and_longitude(self):
        form = CameraDeviceForm(
            data={
                "device_id": "CAM-100",
                "location_name": "River Crossing",
                "station": self.station.pk,
                "latitude": "10.1234",
                "longitude": "76.5678",
                "is_active": "on",
                "feed_url": "http://127.0.0.1:8080/video",
            }
        )

        self.assertTrue(form.is_valid(), form.errors)
        camera = form.save()
        self.assertEqual(float(camera.latitude), 10.1234)
        self.assertEqual(float(camera.longitude), 76.5678)


@override_settings(ALLOWED_HOSTS=["testserver", "localhost", "127.0.0.1"])
class LiveLocationViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="location_user",
            email="location@example.com",
            password="StrongPass123!",
        )

    def test_update_live_location_requires_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.post(
            reverse("update_live_location"),
            {"lat": "10.1", "lng": "76.2"},
        )
        self.assertEqual(response.status_code, 403)

    def test_update_live_location_persists_coordinates(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("update_live_location"),
            {"lat": "10.1", "lng": "76.2"},
        )
        self.assertEqual(response.status_code, 200)
        location = LiveLocation.objects.get(user=self.user)
        self.assertEqual(float(location.latitude), 10.1)
        self.assertEqual(float(location.longitude), 76.2)


class DetectionModelLoadingTests(TestCase):
    def test_models_are_loaded_lazily(self):
        import ai_module.detection as detection

        detection.yolo_model = None
        detection.classifier_model = None

        fake_yolo = MagicMock()
        fake_classifier = MagicMock()

        with patch("ai_module.detection.YOLO", return_value=fake_yolo) as yolo_ctor:
            self.assertIs(detection._get_yolo_model(), fake_yolo)
            self.assertIs(detection._get_yolo_model(), fake_yolo)
            self.assertEqual(yolo_ctor.call_count, 1)

        detection.yolo_model = None

        with patch(
            "ai_module.detection.tf.keras.applications.MobileNetV2",
            return_value=fake_classifier,
        ) as classifier_ctor:
            self.assertIs(detection._get_classifier_model(), fake_classifier)
            self.assertIs(detection._get_classifier_model(), fake_classifier)
            self.assertEqual(classifier_ctor.call_count, 1)

        detection.classifier_model = None
