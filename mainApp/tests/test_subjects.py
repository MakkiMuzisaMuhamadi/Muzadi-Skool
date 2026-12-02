"""
Per-school subjects: import from the standard list, own subjects, level filtering,
permissions, the management commands and the upgrade migration.
"""
from datetime import date
from io import StringIO

from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from mainApp import tenancy
from mainApp.models.calendar import AcademicYear
from mainApp.models.models import Class, EducationLevel, Profile, School
from mainApp.models.subject_models import Paper, SchoolSubject, Subject, SubjectDraft
from mainApp.subject_services import (
    SubjectError, code_problem, load_catalogue, offer_subjects, read_catalogue,
    remove_offering, subject_usage,
)
from mainApp.tests.factories import make_user

PASSWORD = "Str0ng-Pass!"


def level(code, order):
    names = {"PLE": "Primary Leaving Examination", "UCE": "Uganda Certificate of Education",
             "UACE": "Uganda Advanced Certificate of Education"}
    lv, _ = EducationLevel.objects.get_or_create(
        code=code, defaults={"name": names[code], "required_subjects": 4, "order": order})
    return lv


def school(name, *levels, sub=None):
    s = School.objects.create(name=name, short_name=name[:6], subdomain=sub)
    s.level.add(*levels)
    return s


def std(code, name, lv, papers=0, optional=False, **kw):
    s = Subject.objects.create(code=code, short_name=code[:10], name=name, level=lv, is_optional=optional, **kw)
    for i in range(1, papers + 1):
        Paper.objects.create(subject=s, paper_code=f"{code}/{i}", paper_name=f"Paper {i}", max_marks=100, order=i)
    return s


class SubjectFixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.ple, cls.uce, cls.uace = level("PLE", 1), level("UCE", 2), level("UACE", 3)
        # Standard catalogue
        cls.p_eng = std("ENG", "English", cls.ple, include_in_aggregate=True)
        cls.p_lug = std("LUG", "Luganda", cls.ple, optional=True, is_language=True)
        cls.u_eng = std("112", "English Language", cls.uce, papers=1)
        cls.u_mth = std("456", "Mathematics", cls.uce, papers=1)
        cls.u_phy = std("535", "Physics", cls.uce, papers=3)
        cls.u_chn = std("396", "Chinese", cls.uce, papers=1, optional=True, is_language=True)
        cls.a_gp = std("S101", "General Paper", cls.uace, papers=1)
        # A secondary school (UCE + UACE) and a primary school
        cls.sec = school("Kampala High", cls.uce, cls.uace)
        cls.pri = school("Jinja Primary", cls.ple)
        cls.sec_admin = make_user("sec_admin", "ADMIN", cls.sec, email="a@sec.ug")
        cls.pri_admin = make_user("pri_admin", "ADMIN", cls.pri, email="a@pri.ug")
        cls.teacher = make_user("sec_teacher", "TEACHER", cls.sec, email="t@sec.ug")
        cls.platform = make_user("muzadi", "SUPER_ADMIN", None, email="m@muzadi.ug")

    def login(self, user):
        self.client.force_login(user)


# ---------------------------------------------------------------------------
# Model / queryset rules
# ---------------------------------------------------------------------------
class SubjectModelTests(SubjectFixture):
    def test_codes_unique_per_school_not_across_schools(self):
        Subject.objects.create(school=self.sec, code="LUS", short_name="LUS", name="Lusoga", level=self.uce)
        Subject.objects.create(school=self.pri, code="LUS", short_name="LUS", name="Lusoga", level=self.ple)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Subject.objects.create(school=self.sec, code="LUS", short_name="L", name="Lusoga 2", level=self.uce)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Subject.objects.create(code="112", short_name="X", name="Dup standard", level=self.uce)

    def test_paper_codes_unique_per_subject_only(self):
        a = Subject.objects.create(school=self.sec, code="LUS", short_name="LUS", name="Lusoga", level=self.uce)
        b = Subject.objects.create(school=self.pri, code="LUS", short_name="LUS", name="Lusoga", level=self.ple)
        Paper.objects.create(subject=a, paper_code="LUS/1", paper_name="P1", max_marks=100, order=1)
        Paper.objects.create(subject=b, paper_code="LUS/1", paper_name="P1", max_marks=100, order=1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Paper.objects.create(subject=a, paper_code="LUS/1", paper_name="again", max_marks=100, order=2)

    def test_default_manager_hides_other_schools_own_subjects(self):
        mine = Subject.objects.create(school=self.sec, code="LUS", short_name="LUS", name="Lusoga", level=self.uce)
        theirs = Subject.objects.create(school=self.pri, code="RNK", short_name="RNK", name="Runyankore", level=self.ple)
        token = tenancy.activate(self.sec.pk, guard=True)
        try:
            ids = set(Subject.objects.values_list("id", flat=True))
            self.assertIn(mine.id, ids)
            self.assertIn(self.u_eng.id, ids)
            self.assertNotIn(theirs.id, ids)
            # Iterating everything must not trip the cross-school guard
            list(Subject.objects.all())
            list(Paper.objects.all())
        finally:
            tenancy.deactivate(token)
        # Outside a request (Celery, scripts) everything is visible
        self.assertIn(theirs.id, set(Subject.objects.values_list("id", flat=True)))

    def test_offered(self):
        offer_subjects(self.sec, [self.u_eng, self.u_mth])
        self.assertEqual(set(Subject.objects.offered(self.sec)), {self.u_eng, self.u_mth})
        token = tenancy.activate(self.sec.pk, guard=True)
        try:
            self.assertEqual(set(Subject.objects.offered()), {self.u_eng, self.u_mth})
        finally:
            tenancy.deactivate(token)
        self.assertEqual(Subject.objects.offered().count(), Subject.objects.count())  # no school = no filter

    def test_code_problem(self):
        self.assertIn("standard subject", code_problem("112", school=self.sec))
        self.assertIsNone(code_problem("LUS", school=self.sec))
        Subject.objects.create(school=self.sec, code="LUS", short_name="LUS", name="Lusoga", level=self.uce)
        self.assertIn("already has", code_problem("lus", school=self.sec))
        self.assertIsNone(code_problem("LUS", school=self.pri))


# ---------------------------------------------------------------------------
# Import service
# ---------------------------------------------------------------------------
class OfferServiceTests(SubjectFixture):
    def test_offer_rejects_other_levels_and_other_schools_subjects(self):
        other_own = Subject.objects.create(school=self.pri, code="RNK", short_name="RNK", name="Runyankore", level=self.ple)
        res = offer_subjects(self.sec, [self.u_eng, self.p_eng, other_own, self.u_eng])
        self.assertEqual(res.added, [self.u_eng])
        self.assertEqual(len(res.rejected), 2)
        self.assertFalse(SchoolSubject.objects.filter(school=self.sec, subject=self.p_eng).exists())
        again = offer_subjects(self.sec, [self.u_eng])
        self.assertEqual(again.added, [])
        self.assertEqual(again.already, [self.u_eng])

    def test_remove_blocked_while_in_use(self):
        from mainApp.models.teacher_models import Teacher, TeacherTeachingAllocation
        offer_subjects(self.sec, [self.u_phy])
        klass = Class.objects.create(school=self.sec, level=self.uce, name="S.1")
        teacher = Teacher.objects.create(user=self.teacher)
        year, _ = AcademicYear.objects.get_or_create(
            year="2026", defaults={"start_date": date(2026, 2, 1), "end_date": date(2026, 12, 1)})
        TeacherTeachingAllocation.objects.create(teacher=teacher, academic_year=year, class_ref=klass, subject=self.u_phy)
        self.assertEqual(subject_usage(self.u_phy, self.sec), {"teacher allocations": 1})
        self.assertEqual(subject_usage(self.u_phy, self.pri), {})
        with self.assertRaises(SubjectError):
            remove_offering(self.sec, self.u_phy)
        TeacherTeachingAllocation.objects.all().delete()
        remove_offering(self.sec, self.u_phy)
        self.assertFalse(SchoolSubject.objects.filter(school=self.sec, subject=self.u_phy).exists())
        self.assertTrue(Subject.objects.filter(pk=self.u_phy.pk).exists())  # standard subject stays


# ---------------------------------------------------------------------------
# Screens: school admin
# ---------------------------------------------------------------------------
class SchoolAdminScreenTests(SubjectFixture):
    def setUp(self):
        self.login(self.sec_admin)

    def test_admin_can_open_add_subject_no_more_403(self):
        for name in ("subject_list", "subject_import", "subject_enroll_step1"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)

    def test_teacher_is_forbidden(self):
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.get(reverse("subject_list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("subject_import")).status_code, 403)

    def test_secondary_school_never_sees_ple(self):
        offer_subjects(self.sec, [self.u_eng])
        SchoolSubject.objects.create(school=self.sec, subject=self.p_eng)  # bad old data
        r = self.client.get(reverse("subject_list"))
        self.assertContains(r, "English Language")
        self.assertNotContains(r, ">English<")
        self.assertEqual([lv.code for lv in r.context["levels"]], ["UCE", "UACE"])
        self.assertEqual(self.client.get(reverse("subject_detail", args=[self.p_eng.id])).status_code, 404)
        imp = self.client.get(reverse("subject_import"))
        self.assertNotContains(imp, "Luganda")
        self.assertContains(imp, "Chinese")

    def test_list_shows_only_offered(self):
        offer_subjects(self.sec, [self.u_eng])
        r = self.client.get(reverse("subject_list"))
        self.assertEqual(list(r.context["subjects"]), [self.u_eng])
        self.assertEqual(r.context["importable_left"], 4)

    def test_empty_state_points_to_import(self):
        r = self.client.get(reverse("subject_list"))
        self.assertContains(r, "Your school has no subjects yet")
        self.assertContains(r, reverse("subject_import"))

    def test_import_selected(self):
        r = self.client.post(reverse("subject_import"), {"subjects": [self.u_eng.id, self.u_chn.id, self.a_gp.id]})
        self.assertRedirects(r, reverse("subject_list"))
        self.assertEqual(
            set(SchoolSubject.objects.filter(school=self.sec).values_list("subject__code", flat=True)),
            {"112", "396", "S101"})
        # Imported subjects come with their papers
        page = self.client.get(reverse("subject_detail", args=[self.u_eng.id]))
        self.assertContains(page, "112/1")

    def test_import_ignores_forged_ids(self):
        other_own = Subject.objects.create(school=self.pri, code="RNK", short_name="RNK", name="Runyankore", level=self.ple)
        self.client.post(reverse("subject_import"), {"subjects": [self.p_eng.id, other_own.id, "abc"]})
        self.assertFalse(SchoolSubject.objects.filter(school=self.sec).exists())

    def test_import_page_marks_already_added(self):
        offer_subjects(self.sec, [self.u_eng])
        r = self.client.get(reverse("subject_import"))
        self.assertContains(r, "Added")
        self.assertNotContains(r, f'name="subjects" value="{self.u_eng.id}"')
        self.assertContains(r, f'name="subjects" value="{self.u_mth.id}"')

    def test_remove_offering_from_list(self):
        offer_subjects(self.sec, [self.u_eng])
        r = self.client.post(reverse("subject_remove", args=[self.u_eng.id]))
        self.assertRedirects(r, reverse("subject_list"))
        self.assertFalse(SchoolSubject.objects.filter(school=self.sec).exists())
        self.assertEqual(self.client.get(reverse("subject_remove", args=[self.u_eng.id])).status_code, 405)

    def test_add_own_subject_with_papers(self):
        r = self.client.post(reverse("subject_enroll_step1"), {
            "code": "lus", "short_name": "LUS", "name": "Lusoga", "level": self.uce.id, "is_optional": "on",
            "is_language": "on",
        })
        draft = SubjectDraft.objects.get(code="LUS")
        self.assertEqual(draft.school, self.sec)
        self.assertRedirects(r, reverse("subject_enroll_step2", args=[draft.id]))
        r = self.client.post(reverse("subject_enroll_step2", args=[draft.id]), {
            "paper_code[]": ["LUS/1", "LUS/2"], "paper_name[]": ["Paper 1", "Paper 2"],
            "max_marks[]": ["100", "80"], "order[]": ["1", "2"], "compulsory[]": ["0", "1"],
        })
        self.assertRedirects(r, reverse("subject_enroll_step3", args=[draft.id]))
        r = self.client.post(reverse("subject_enroll_step3", args=[draft.id]))
        subject = Subject.objects.get(code="LUS")
        self.assertRedirects(r, reverse("subject_detail", args=[subject.id]))
        self.assertEqual(subject.school, self.sec)
        self.assertTrue(subject.is_language and subject.is_optional)
        self.assertEqual(list(subject.papers.values_list("paper_code", "max_marks")), [("LUS/1", 100), ("LUS/2", 80)])
        self.assertTrue(SchoolSubject.objects.filter(school=self.sec, subject=subject).exists())
        # Shows in the list as the school's own; editable
        lst = self.client.get(reverse("subject_list"))
        self.assertContains(lst, "OUR OWN")
        self.assertEqual(self.client.get(reverse("subject_edit", args=[subject.id])).status_code, 200)

    def test_own_subject_invisible_to_other_school(self):
        own = Subject.objects.create(school=self.sec, code="LUS", short_name="LUS", name="Lusoga", level=self.uce)
        SchoolSubject.objects.create(school=self.sec, subject=own)
        self.client.force_login(self.pri_admin)
        self.assertEqual(self.client.get(reverse("subject_detail", args=[own.id])).status_code, 404)
        self.assertEqual(self.client.get(reverse("subject_edit", args=[own.id])).status_code, 404)
        self.assertNotContains(self.client.get(reverse("subject_list")), "Lusoga")

    def test_step1_rejects_standard_code_and_foreign_level(self):
        r = self.client.post(reverse("subject_enroll_step1"), {
            "code": "112", "short_name": "ENG", "name": "My English", "level": self.uce.id})
        self.assertEqual(r.status_code, 200)
        self.assertIn("standard subject", str(r.context["form"].errors["code"]))
        r = self.client.post(reverse("subject_enroll_step1"), {
            "code": "XYZ", "short_name": "XYZ", "name": "Primary thing", "level": self.ple.id})
        self.assertIn("level", r.context["form"].errors)
        self.assertFalse(SubjectDraft.objects.exists())

    def test_step2_rejects_duplicate_paper_codes(self):
        draft = SubjectDraft.objects.create(school=self.sec, code="LUS", short_name="LUS", name="Lusoga", level=self.uce)
        r = self.client.post(reverse("subject_enroll_step2", args=[draft.id]), {
            "paper_code[]": ["LUS/1", "lus/1"], "paper_name[]": ["A", "B"],
            "max_marks[]": ["100", "100"], "order[]": ["1", "2"]})
        self.assertRedirects(r, reverse("subject_enroll_step2", args=[draft.id]))
        self.assertFalse(draft.paper_drafts.exists())

    def test_cannot_use_another_schools_draft(self):
        draft = SubjectDraft.objects.create(school=self.pri, code="RNK", short_name="RNK", name="R", level=self.ple)
        self.assertEqual(self.client.get(reverse("subject_enroll_step3", args=[draft.id])).status_code, 404)

    def test_ple_own_subject_skips_papers(self):
        self.client.force_login(self.pri_admin)
        r = self.client.post(reverse("subject_enroll_step1"), {
            "code": "LUS", "short_name": "LUS", "name": "Lusoga", "level": self.ple.id})
        draft = SubjectDraft.objects.get(code="LUS")
        self.assertRedirects(r, reverse("subject_enroll_step3", args=[draft.id]))
        self.client.post(reverse("subject_enroll_step3", args=[draft.id]))
        s = Subject.objects.get(code="LUS", school=self.pri)
        self.assertFalse(s.include_in_aggregate)
        self.assertFalse(s.papers.exists())

    def test_standard_subject_is_read_only_for_schools(self):
        offer_subjects(self.sec, [self.u_phy])
        for name, args in (("subject_edit", [self.u_phy.id]), ("subject_delete", [self.u_phy.id]),
                           ("paper_create", [self.u_phy.id]),
                           ("paper_edit", [self.u_phy.papers.first().id]),
                           ("paper_delete", [self.u_phy.papers.first().id])):
            r = self.client.post(reverse(name, args=args), {"code": "HACK", "name": "x", "paper_code": "x"})
            self.assertRedirects(r, reverse("subject_detail", args=[self.u_phy.id]), msg_prefix=name)
        self.u_phy.refresh_from_db()
        self.assertEqual(self.u_phy.code, "535")
        self.assertEqual(self.u_phy.papers.count(), 3)
        detail = self.client.get(reverse("subject_detail", args=[self.u_phy.id]))
        self.assertContains(detail, "standard subject")
        self.assertNotContains(detail, reverse("subject_edit", args=[self.u_phy.id]))

    def test_own_subject_papers_and_delete(self):
        own = Subject.objects.create(school=self.sec, code="LUS", short_name="LUS", name="Lusoga", level=self.uce)
        SchoolSubject.objects.create(school=self.sec, subject=own)
        r = self.client.post(reverse("paper_create", args=[own.id]), {
            "paper_code": "LUS/1", "paper_name": "Paper 1", "max_marks": 100, "order": 1, "compulsory": "on"})
        self.assertRedirects(r, reverse("subject_detail", args=[own.id]))
        r = self.client.post(reverse("paper_create", args=[own.id]), {
            "paper_code": "lus/1", "paper_name": "Again", "max_marks": 100, "order": 2})
        self.assertEqual(r.status_code, 200)
        self.assertIn("paper_code", r.context["form"].errors)
        r = self.client.post(reverse("subject_edit", args=[own.id]), {
            "code": "LUS", "short_name": "LUS", "name": "Lusoga Language", "level": self.uce.id})
        self.assertRedirects(r, reverse("subject_detail", args=[own.id]))
        own.refresh_from_db()
        self.assertEqual(own.name, "Lusoga Language")
        r = self.client.post(reverse("subject_delete", args=[own.id]))
        self.assertRedirects(r, reverse("subject_list"))
        self.assertFalse(Subject._base_manager.filter(pk=own.pk).exists())

    def test_ajax_subjects_for_class_lists_only_offered(self):
        offer_subjects(self.sec, [self.u_eng])
        Subject.objects.create(school=self.pri, code="Z1", short_name="Z1", name="Other school UCE", level=self.uce)
        klass = Class.objects.create(school=self.sec, level=self.uce, name="S.2")
        with self.settings(TENANT_GUARD_MODE="raise"):
            r = self.client.get(reverse("ajax_subjects_for_class"), {"class_id": klass.id})
        self.assertEqual(r.status_code, 200)
        self.assertEqual([x["id"] for x in r.json()["results"]], [self.u_eng.id])


# ---------------------------------------------------------------------------
# Screens: Muzadi platform
# ---------------------------------------------------------------------------
class PlatformScreenTests(SubjectFixture):
    def setUp(self):
        self.login(self.platform)

    def test_platform_manages_standard_list(self):
        r = self.client.get(reverse("subject_list"))
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.context["on_platform"])
        self.assertIn(self.p_eng, list(r.context["subjects"]))
        r = self.client.post(reverse("subject_edit", args=[self.u_phy.id]), {
            "code": "535", "short_name": "PHY", "name": "Physics (NLSC)", "level": self.uce.id})
        self.assertRedirects(r, reverse("subject_detail", args=[self.u_phy.id]))
        self.u_phy.refresh_from_db()
        self.assertEqual(self.u_phy.name, "Physics (NLSC)")

    def test_platform_wizard_creates_standard_subject(self):
        self.client.post(reverse("subject_enroll_step1"), {
            "code": "MDD", "short_name": "MDD", "name": "Music Dance Drama", "level": self.ple.id})
        draft = SubjectDraft.objects.get(code="MDD")
        self.assertIsNone(draft.school)
        self.client.post(reverse("subject_enroll_step3", args=[draft.id]))
        s = Subject.objects.get(code="MDD")
        self.assertIsNone(s.school)
        self.assertFalse(SchoolSubject.objects.filter(subject=s).exists())

    def test_import_page_redirects_on_platform(self):
        self.assertRedirects(self.client.get(reverse("subject_import")), reverse("subject_list"))


# ---------------------------------------------------------------------------
# Management commands + catalogue file
# ---------------------------------------------------------------------------
class CommandTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.ple, cls.uce, cls.uace = level("PLE", 1), level("UCE", 2), level("UACE", 3)
        cls.sec = school("Mbarara High", cls.uce, cls.uace, sub="mbararahigh")

    def run_cmd(self, *args):
        out = StringIO()
        call_command(*args, stdout=out)
        return out.getvalue()

    def test_catalogue_file_is_valid(self):
        rows = read_catalogue()
        codes = [r["code"] for r in rows]
        self.assertEqual(len(codes), len(set(codes)))
        self.assertEqual({r["level"] for r in rows}, {"PLE", "UCE", "UACE"})
        for r in rows:
            self.assertLessEqual(len(r["code"]), 10)
            self.assertLessEqual(len(r["short_name"]), 10)
            pcs = [p["paper_code"] for p in r["papers"]]
            self.assertEqual(len(pcs), len(set(pcs)), r["code"])
            if r["level"] == "PLE":
                self.assertEqual(pcs, [])

    def test_load_catalogue_dry_run_then_real_then_idempotent(self):
        out = self.run_cmd("load_subject_catalogue", "--dry-run")
        self.assertIn("Would add", out)
        self.assertEqual(Subject.objects.count(), 0)
        self.run_cmd("load_subject_catalogue")
        n = Subject.objects.count()
        self.assertGreater(n, 80)
        self.assertTrue(Subject.objects.filter(code="355", name="Lusoga", school__isnull=True).exists())
        self.assertEqual(Subject.objects.get(code="535").papers.count(), 3)
        self.assertTrue(Subject.objects.get(code="ENG").include_in_aggregate)
        self.assertFalse(Subject.objects.get(code="LUG").include_in_aggregate)
        out = self.run_cmd("load_subject_catalogue")
        self.assertIn("Added 0 subject(s)", out)
        self.assertEqual(Subject.objects.count(), n)

    def test_load_catalogue_skips_existing_by_name_and_adds_missing_papers(self):
        mine = Subject.objects.create(code="PHY", short_name="PHY", name="Physics", level=self.uce)
        res = load_catalogue([r for r in read_catalogue() if r["code"] == "535"], add_missing_papers=True)
        self.assertEqual(res.created, [])
        self.assertEqual(mine.papers.count(), 3)

    def test_overwrite_updates_existing_subject_and_papers(self):
        from mainApp.models.teacher_models import TeacherTeachingAllocation  # noqa: F401 (FK target loaded)
        old = Subject.objects.create(code="UCE-PHY", short_name="Phy", name="physics", level=self.uce, is_optional=True)
        p1 = Paper.objects.create(subject=old, paper_code="UCE-PHY/1", paper_name="Theory", max_marks=80, order=1)
        extra = Paper.objects.create(subject=old, paper_code="UCE-PHY/9", paper_name="Old extra", max_marks=50, order=9)
        sci = Subject.objects.create(code="SCI", short_name="SCI", name="SCIENCE", level=self.ple)
        rows = [r for r in read_catalogue() if r["code"] in ("535", "SCI")]

        dry = load_catalogue(rows, overwrite=True, dry_run=True)
        self.assertEqual(len(dry.updated), 2)
        old.refresh_from_db()
        self.assertEqual(old.code, "UCE-PHY")          # dry run changes nothing
        self.assertEqual(old.papers.count(), 2)

        res = load_catalogue(rows, overwrite=True)
        self.assertEqual(res.created, [])
        old.refresh_from_db(); p1.refresh_from_db(); sci.refresh_from_db()
        self.assertEqual((old.code, old.name, old.short_name, old.is_optional), ("535", "Physics", "PHY", False))
        self.assertEqual((p1.paper_code, p1.paper_name, p1.max_marks), ("535/1", "Paper 1 (Theory)", 80))
        self.assertEqual(set(old.papers.values_list("paper_code", flat=True)), {"535/1", "535/2", "535/3", "UCE-PHY/9"})
        self.assertTrue(Paper.objects.filter(pk=extra.pk).exists())   # never deleted
        self.assertEqual((sci.name, sci.include_in_aggregate), ("Integrated Science", True))

        again = load_catalogue(rows, overwrite=True)
        self.assertEqual(again.updated, [])
        self.assertIn("up to date", again.skipped[0][1])

    def test_overwrite_refuses_code_clash(self):
        Subject.objects.create(code="112", short_name="X", name="Something else", level=self.uce)
        mine = Subject.objects.create(code="UCE-ENG", short_name="ENG", name="English Language", level=self.uce)
        res = load_catalogue([r for r in read_catalogue() if r["code"] == "112"], overwrite=True)
        # matched by code 112 first -> that subject is updated, "UCE-ENG" untouched
        mine.refresh_from_db()
        self.assertEqual(mine.code, "UCE-ENG")
        self.assertEqual(Subject.objects.get(code="112").name, "English Language")
        self.assertEqual(len(res.updated), 1)

    def test_load_catalogue_level_filter(self):
        self.run_cmd("load_subject_catalogue", "--level", "uce")
        self.assertEqual(set(Subject.objects.values_list("level__code", flat=True)), {"UCE"})

    def test_import_school_subjects(self):
        self.run_cmd("load_subject_catalogue")
        out = self.run_cmd("import_school_subjects", "mbararahigh", "--list")
        self.assertIn("Lusoga", out)
        self.assertNotIn(" PLE ", out)
        self.run_cmd("import_school_subjects", "mbararahigh", "--codes", "112,355,396", "--dry-run")
        self.assertFalse(SchoolSubject.objects.exists())
        self.run_cmd("import_school_subjects", str(self.sec.pk), "--codes", "112,355,396")
        self.assertEqual(set(SchoolSubject.objects.values_list("subject__code", flat=True)), {"112", "355", "396"})
        self.run_cmd("import_school_subjects", "Mbarara High", "--core", "--level", "UCE")
        core = set(Subject.objects.filter(level=self.uce, is_optional=False).values_list("code", flat=True))
        self.assertTrue(core <= set(SchoolSubject.objects.values_list("subject__code", flat=True)))

    def test_import_school_subjects_errors(self):
        self.run_cmd("load_subject_catalogue")
        with self.assertRaises(CommandError):
            call_command("import_school_subjects", "nosuch", "--all")
        with self.assertRaises(CommandError):
            call_command("import_school_subjects", "mbararahigh")
        with self.assertRaises(CommandError):  # PLE code: not a level of this school
            call_command("import_school_subjects", "mbararahigh", "--codes", "ENG")
        with self.assertRaises(CommandError):
            call_command("import_school_subjects", "mbararahigh", "--level", "PLE", "--all")


# ---------------------------------------------------------------------------
# Upgrade migration + setup checklist
# ---------------------------------------------------------------------------
class UpgradeTests(SubjectFixture):
    def test_existing_schools_keep_their_level_subjects(self):
        import importlib
        from django.apps import apps
        mig = importlib.import_module("mainApp.migrations.0102_subjects_per_school")
        mig.offer_existing_subjects(apps, None)
        sec_codes = set(SchoolSubject.objects.filter(school=self.sec).values_list("subject__code", flat=True))
        self.assertEqual(sec_codes, {"112", "456", "535", "396", "S101"})
        pri_codes = set(SchoolSubject.objects.filter(school=self.pri).values_list("subject__code", flat=True))
        self.assertEqual(pri_codes, {"ENG", "LUG"})
        mig.offer_existing_subjects(apps, None)  # safe to run twice
        self.assertEqual(SchoolSubject.objects.filter(school=self.sec).count(), 5)

    def test_setup_checklist_uses_school_subjects(self):
        from mainApp.setup_guide import _subjects
        self.assertFalse(_subjects(self.sec))
        offer_subjects(self.sec, [self.u_eng])
        self.assertTrue(_subjects(self.sec))


class UnebCodeTests(SubjectFixture):
    def test_rules(self):
        from mainApp.subject_services import uneb_code_problem, uneb_paper_code_problem
        self.assertIsNone(uneb_code_problem("112", self.uce))
        self.assertIsNotNone(uneb_code_problem("UCE-ENG", self.uce))
        self.assertIsNone(uneb_code_problem("P425", self.uace))
        self.assertIsNone(uneb_code_problem("S101", self.uace))
        self.assertIsNotNone(uneb_code_problem("UACE-GP", self.uace))
        self.assertIsNone(uneb_code_problem("ENG", self.ple))            # PLE: short codes are fine
        self.assertIsNone(uneb_paper_code_problem("112/1", "112", self.uce))
        self.assertIsNotNone(uneb_paper_code_problem("P1", "112", self.uce))
        self.assertIsNotNone(uneb_paper_code_problem("UCE-ENG/1", "112", self.uce))

    def test_platform_cannot_add_dummy_codes(self):
        self.login(self.platform)
        r = self.client.post(reverse("subject_enroll_step1"), {
            "code": "UCE-HIS", "short_name": "HIS", "name": "History X", "level": self.uce.id})
        self.assertEqual(r.status_code, 200)
        self.assertIn("UNEB", str(r.context["form"].errors["code"]))
        r = self.client.post(reverse("paper_create", args=[self.u_eng.id]), {
            "paper_code": "P2", "paper_name": "Paper 2", "max_marks": 100, "order": 2})
        self.assertIn("112/", str(r.context["form"].errors["paper_code"]))
        r = self.client.post(reverse("paper_create", args=[self.u_eng.id]), {
            "paper_code": "112/2", "paper_name": "Paper 2", "max_marks": 100, "order": 2})
        self.assertRedirects(r, reverse("subject_detail", args=[self.u_eng.id]))
        r = self.client.post(reverse("subject_edit", args=[self.u_mth.id]), {
            "code": "UCE-MTC", "short_name": "MTC", "name": "Mathematics", "level": self.uce.id})
        self.assertEqual(r.status_code, 200)
        self.u_mth.refresh_from_db()
        self.assertEqual(self.u_mth.code, "456")

    def test_schools_own_subjects_keep_free_codes(self):
        self.login(self.sec_admin)
        r = self.client.post(reverse("subject_enroll_step1"), {
            "code": "LUS", "short_name": "LUS", "name": "Lusoga", "level": self.uce.id})
        self.assertEqual(r.status_code, 302)

    def test_overwrite_replaces_dummy_codes_and_reports_leftovers(self):
        Subject.objects.all().delete()
        eng = Subject.objects.create(code="UCE-ENG", short_name="ENG", name="English Language", level=self.uce)
        Paper.objects.create(subject=eng, paper_code="UCE-ENG/1", paper_name="Paper 1", max_marks=100, order=1)
        hist = Subject.objects.create(code="UCE-HIS", short_name="HIS", name="History", level=self.uce)
        res = load_catalogue([r for r in read_catalogue() if r["level"] == "UCE"], overwrite=True)
        eng.refresh_from_db()
        self.assertEqual(eng.code, "112")
        self.assertEqual(list(eng.papers.values_list("paper_code", flat=True)), ["112/1"])
        self.assertEqual([s.pk for s in res.unmatched], [hist.pk])
        out = StringIO()
        call_command("load_subject_catalogue", "--overwrite", "--level", "UCE", "--dry-run", stdout=out)
        self.assertIn("UCE-HIS", out.getvalue())
        self.assertIn("not on the standard list", out.getvalue())

    def test_catalogue_itself_follows_the_rules(self):
        from mainApp.subject_services import uneb_code_problem, uneb_paper_code_problem
        for row in read_catalogue():
            self.assertIsNone(uneb_code_problem(row["code"], row["level"]), row["code"])
            for p in row["papers"]:
                self.assertIsNone(uneb_paper_code_problem(p["paper_code"], row["code"], row["level"]), p["paper_code"])
