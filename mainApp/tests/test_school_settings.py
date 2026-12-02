"""School Settings page: a school admin edits their own school's name, logo and contacts."""
import io
import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from mainApp.models.auditModels import AuditLog
from mainApp.models.models import School
from mainApp.tests.factories import make_school, make_user

TMP_MEDIA = tempfile.mkdtemp()


def _png(name="logo.png"):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (20, 20), "blue").save(buf, format="PNG")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")


def _data(school, **over):
    data = {
        "name": school.name, "short_name": school.short_name, "moto": "",
        "contact_phone": "", "contact_email": "", "website": "", "address": "",
    }
    data.update(over)
    return data


@override_settings(MEDIA_ROOT=TMP_MEDIA)
class SchoolSettingsTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TMP_MEDIA, ignore_errors=True)

    def setUp(self):
        self.school = make_school("Kitende Primary")["school"]
        self.admin = make_user("ss_admin", "ADMIN", self.school, email="ss@example.com")
        self.url = reverse("school_settings")

    def test_admin_sees_page_and_menu_link(self):
        self.client.force_login(self.admin)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "School Settings")
        self.assertContains(resp, f'href="{self.url}"')  # link in the My Account dropdown

    def test_teacher_cannot_open_and_has_no_link(self):
        teacher = make_user("ss_teacher", "TEACHER", self.school, email="t@example.com")
        self.client.force_login(teacher)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertNotContains(self.client.get(reverse("user_profile")), f'href="{self.url}"')

    def test_admin_updates_name_contacts_and_logo(self):
        self.client.force_login(self.admin)
        resp = self.client.post(self.url, _data(
            self.school, name="  Kitende  C.U. Primary School ", moto="Excel in all",
            contact_phone="0772 123456 / 0701 234567", contact_email="info@kitende.ac.ug",
            website="www.kitende.ac.ug", address="P.O. Box 1, Entebbe", logo=_png(),
        ))
        self.assertRedirects(resp, self.url)
        s = School.objects.get(pk=self.school.pk)
        self.assertEqual(s.name, "Kitende C.U. Primary School")  # extra spaces tidied
        self.assertEqual(s.contact_phone, "0772 123456 / 0701 234567")
        self.assertEqual(s.website, "www.kitende.ac.ug")
        self.assertTrue(s.logo.name.startswith("schoolLogos/"))
        self.assertTrue(AuditLog.objects.filter(model_name="School", object_id=str(s.pk)).exists())

    def test_name_must_be_unique(self):
        make_school("Other School")
        self.client.force_login(self.admin)
        resp = self.client.post(self.url, _data(self.school, name="other school"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Another school already uses this school name")
        self.assertEqual(School.objects.get(pk=self.school.pk).name, "Kitende Primary")

    def test_rejects_non_image_logo(self):
        self.client.force_login(self.admin)
        bad = SimpleUploadedFile("logo.pdf", b"%PDF-1.4", content_type="application/pdf")
        resp = self.client.post(self.url, _data(self.school, logo=bad))
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(School.objects.get(pk=self.school.pk).logo)

    def test_only_own_school_changes(self):
        other = make_school("Neighbour School")["school"]
        self.client.force_login(self.admin)
        # Even if someone adds another school's id, the page edits the user's own school.
        self.client.post(self.url + f"?school={other.pk}", _data(self.school, moto="Ours"))
        self.assertEqual(School.objects.get(pk=self.school.pk).moto, "Ours")
        self.assertFalse(School.objects.get(pk=other.pk).moto)
