"""Standard classes: P.1-P.7, S.1-S.4, S.5-S.6 created per school level, linked for promotion."""
from io import StringIO

from django.core.management import CommandError, call_command
from django.test import TestCase
from django.urls import reverse

from mainApp.class_services import class_key, ensure_standard_classes, missing_standard_classes
from mainApp.models.models import Class, EducationLevel, School
from mainApp.tests.factories import make_user


def level(code, order):
    lv, _ = EducationLevel.objects.get_or_create(code=code, defaults={"name": code, "required_subjects": 4, "order": order})
    return lv


class StandardClassTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.ple, cls.uce, cls.uace = level("PLE", 1), level("UCE", 2), level("UACE", 3)

    def school(self, name, *levels, sub=None):
        s = School.objects.create(name=name, short_name=name[:8], subdomain=sub)
        s.level.add(*levels)
        return s

    def names(self, school, lv):
        return list(Class.objects.filter(school=school, level=lv).order_by("name").values_list("name", flat=True))

    def test_class_key(self):
        for text, key in [("P.1", ("P", 1)), ("p1", ("P", 1)), ("Primary One", ("P", 1)), ("Primary 7", ("P", 7)),
                          ("S.4", ("S", 4)), ("Senior Four", ("S", 4)), ("s 6", ("S", 6)), ("S-5", ("S", 5))]:
            self.assertEqual(class_key(text), key, text)
        for text in ("Baby Class", "S.4 Repeaters", "Top", ""):
            self.assertIsNone(class_key(text), text)

    def test_secondary_school_gets_s1_to_s6_with_promotion(self):
        s = self.school("Kampala High", self.uce, self.uace)
        res = ensure_standard_classes(s)
        self.assertEqual(len(res.created), 6)
        self.assertEqual(self.names(s, self.uce), ["S.1", "S.2", "S.3", "S.4"])
        self.assertEqual(self.names(s, self.uace), ["S.5", "S.6"])
        self.assertFalse(Class.objects.filter(school=s, level=self.ple).exists())   # no primary classes
        get = lambda n: Class.objects.get(school=s, name=n)  # noqa: E731
        self.assertEqual(get("S.1").next_class, get("S.2"))
        self.assertEqual(get("S.3").next_class, get("S.4"))
        self.assertEqual((get("S.4").progression_mode, get("S.4").next_class), ("CYCLE_EXIT", None))
        self.assertEqual(get("S.5").next_class, get("S.6"))
        self.assertEqual(get("S.6").progression_mode, "TERMINAL")
        self.assertEqual(get("S.2").short_name, "S2")

    def test_primary_school_gets_p1_to_p7(self):
        s = self.school("Jinja Primary", self.ple)
        ensure_standard_classes(s)
        self.assertEqual(self.names(s, self.ple), [f"P.{n}" for n in range(1, 8)])
        self.assertEqual(Class.objects.get(school=s, name="P.7").progression_mode, "TERMINAL")
        self.assertEqual(Class.objects.get(school=s, name="P.6").next_class.name, "P.7")

    def test_safe_to_run_again_and_keeps_school_classes(self):
        s = self.school("Mbale SS", self.uce)
        mine = Class.objects.create(school=s, level=self.uce, name="Senior One", short_name="S1")
        extra = Class.objects.create(school=s, level=self.uce, name="S.4 Repeaters")
        s3 = Class.objects.create(school=s, level=self.uce, name="S.3", progression_mode="TERMINAL")
        res = ensure_standard_classes(s)
        self.assertEqual([c.name for c in res.created], ["S.2", "S.4"])   # "Senior One" counts as S.1
        mine.refresh_from_db(); s3.refresh_from_db()
        self.assertEqual(mine.name, "Senior One")
        self.assertEqual(mine.next_class.name, "S.2")
        self.assertEqual(s3.progression_mode, "TERMINAL")                # school's choice kept
        self.assertIsNone(s3.next_class)
        self.assertTrue(Class.objects.filter(pk=extra.pk).exists())
        again = ensure_standard_classes(s)
        self.assertEqual(again.created, [])
        self.assertEqual(Class.objects.filter(school=s).count(), 5)
        self.assertEqual(missing_standard_classes(s), [])

    def test_only_requested_levels(self):
        s = self.school("Both", self.uce, self.uace)
        ensure_standard_classes(s, levels=["UACE"])
        self.assertEqual(self.names(s, self.uce), [])
        self.assertEqual([n for _, n in missing_standard_classes(s)], ["S.1", "S.2", "S.3", "S.4"])

    def test_new_school_wizard_creates_classes(self):
        from mainApp import platform_services
        school, _, _ = platform_services.create_school(
            name="Wakiso High", short_name="WHS", subdomain="wakisohigh", levels=[self.uce, self.uace],
            admin_username="wakiso_admin")
        self.assertEqual(Class.objects.filter(school=school).count(), 6)
        self.assertEqual(len(school.standard_classes_created), 6)
        school2, _, _ = platform_services.create_school(
            name="No Classes", short_name="NC", subdomain="noclasses", levels=[self.ple],
            admin_username="nc_admin", standard_classes=False)
        self.assertFalse(Class.objects.filter(school=school2).exists())

    def test_class_page_button(self):
        s = self.school("Button School", self.ple)
        Class.objects.create(school=s, level=self.ple, name="P.1")
        admin = make_user("btn_admin", "ADMIN", s, email="b@s.ug")
        teacher = make_user("btn_teacher", "TEACHER", s, email="t@s.ug")
        self.client.force_login(admin)
        page = self.client.get(reverse("class_list"))
        self.assertContains(page, "6 standard classes missing")
        self.assertContains(page, reverse("class_add_standard"))
        r = self.client.post(reverse("class_add_standard"))
        self.assertRedirects(r, reverse("class_list"), fetch_redirect_response=False)
        self.assertEqual(Class.objects.filter(school=s).count(), 7)
        self.assertNotContains(self.client.get(reverse("class_list")), "standard classes missing")
        self.assertEqual(self.client.get(reverse("class_add_standard")).status_code, 405)
        self.client.force_login(teacher)
        self.assertEqual(self.client.post(reverse("class_add_standard")).status_code, 403)

    def test_command(self):
        s = self.school("Cmd School", self.uce, sub="cmdschool")
        out = StringIO()
        call_command("create_standard_classes", "cmdschool", "--dry-run", stdout=out)
        self.assertIn("Would create 4", out.getvalue())
        self.assertFalse(Class.objects.filter(school=s).exists())
        call_command("create_standard_classes", "--all", stdout=StringIO())
        self.assertEqual(Class.objects.filter(school=s).count(), 4)
        with self.assertRaises(CommandError):
            call_command("create_standard_classes")
