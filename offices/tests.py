from django.contrib.auth.models import User
from django.test import TestCase

from offices.forms import OfficeForm
from main.models import ForestDistrict, ForestDivision, ForestStation


class OfficeFormTests(TestCase):
    def setUp(self):
        district = ForestDistrict.objects.create(name="Office District")
        division = ForestDivision.objects.create(
            district=district,
            name="Office Division",
        )
        self.station = ForestStation.objects.create(
            division=division,
            name="Office Station",
        )

    def test_create_office_form_creates_linked_user_and_profile(self):
        form = OfficeForm(
            data={
                "name": "Forest Range Office",
                "office_code": "FOR-001",
                "district": self.station.division.district.name,
                "division": self.station.division.name,
                "station": self.station.pk,
                "phone_number": "+911234567890",
                "email": "forest-office@example.com",
                "username": "office_login_user",
                "password": "StrongPass123!",
            }
        )

        self.assertTrue(form.is_valid(), form.errors)
        office = form.save()
        office.user.refresh_from_db()

        self.assertIsNotNone(office.user)
        self.assertTrue(User.objects.filter(username="office_login_user").exists())
        self.assertEqual(office.location, self.station.name)
        self.assertEqual(office.user.profile.role, "office")
