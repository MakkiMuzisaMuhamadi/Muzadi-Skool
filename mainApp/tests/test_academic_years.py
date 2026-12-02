"""
Academic years per school: auto Term 1-3, own current year/term, school isolation,
screens for school admins, and the upgrade that copies shared years to each school.
"""
import importlib
from datetime import date
from decimal import Decimal

from django.apps import apps
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from mainApp import tenancy
from mainApp.calendar_services import create_default_terms, create_year, ensure_academic_year
from mainApp.models.calendar import AcademicYear, Holiday, SchoolTermStatus, Term
from mainApp.models.fees_models import StudentFeeCharge
from mainApp.models.models import School
from mainApp.tests.factories import make_charge, make_school, make_student, make_user


def plain_school(name):
    return make_school(name)["school"]


class YearModelTests(TestCase):
    def test_create_year_adds_three_terms(self):
        s = plain_school("Alpha")
        year = create_year(s, "2027", today=date(2027, 6, 1))
        terms = list(year.terms.order_by("order"))
        self.assertEqual([t.name for t in terms], ["Term 1", "Term 2", "Term 3"])
        self.assertEqual([t.is_final_term for t in terms], [False, False, True])
        self.assertEqual(terms[0].start_date, date(2027, 2, 2))
        self.assertEqual((year.start_date, year.end_date), (terms[0].start_date, terms[2].end_date))
        # 1 June 2027 is in Term 2 -> current; school settings follow
        s.refresh_from_db()
        self.assertEqual(s.academic_year, year)
        self.assertEqual(s.current_term.name, "Term 2")
        self.assertEqual(create_default_terms(year), [])   # never twice

    def test_label_with_two_years(self):
        s = plain_school("Beta")
        year = create_year(s, "2027/2028")
        self.assertEqual(year.terms.first().start_date.year, 2027)

    def test_same_year_in_two_schools_but_not_twice_in_one(self):
        a, b = plain_school("A1"), plain_school("B1")
        create_year(a, "2027")
        create_year(b, "2027")
        with self.assertRaises(IntegrityError), transaction.atomic():
            AcademicYear.objects.create(school=a, year="2027")

    def test_current_year_and_term_are_per_school(self):
        a, b = plain_school("A2"), plain_school("B2")
        ya = create_year(a, "2027", today=date(2027, 3, 1))
        yb = create_year(b, "2027", today=date(2027, 3, 1))
        t3b = yb.terms.get(order=3)
        t3b.is_current = True
        t3b.save()
        self.assertTrue(ya.terms.get(order=1).is_current)          # other school untouched
        self.assertFalse(yb.terms.get(order=1).is_current)
        b.refresh_from_db()
        self.assertEqual(b.current_term, t3b)
        y28 = create_year(a, "2028", is_active=True, with_terms=False)
        ya.refresh_from_db(); yb.refresh_from_db(); a.refresh_from_db()
        self.assertFalse(ya.is_active)
        self.assertTrue(yb.is_active)
        self.assertEqual(a.academic_year, y28)
        self.assertIsNone(a.current_term)                        # 2027 term doesn't belong to 2028

    def test_other_school_years_invisible_in_requests(self):
        a, b = plain_school("A3"), plain_school("B3")
        ya, yb = create_year(a, "2027"), create_year(b, "2027")
        token = tenancy.activate(a.pk, guard=True)
        try:
            self.assertEqual(list(AcademicYear.objects.filter(year="2027")), [ya])
            self.assertFalse(Term.objects.filter(academic_year=yb).exists())
            list(AcademicYear.objects.all())       # must not trip the cross-school guard
        finally:
            tenancy.deactivate(token)

    def test_ensure_academic_year(self):
        s = plain_school("Gamma")
        year, made = ensure_academic_year(s, today=date(2026, 12, 2))
        self.assertTrue(made)
        self.assertEqual(year.year, "2027")                       # December -> next year
        self.assertEqual(year.terms.count(), 3)
        _, again = ensure_academic_year(s, today=date(2027, 1, 5))
        self.assertFalse(again)

    def test_new_school_wizard_gets_a_year(self):
        from mainApp import platform_services
        from mainApp.tests.test_standard_classes import level
        school, _, _ = platform_services.create_school(
            name="Year School", short_name="YS", subdomain="yearschool", levels=[level("UCE", 2)],
            admin_username="ys_admin")
        self.assertEqual(AcademicYear.objects.filter(school=school).count(), 1)
        self.assertIsNotNone(school.academic_year_id or School.objects.get(pk=school.pk).academic_year_id)

    def test_fee_term_lookup_uses_the_school(self):
        from mainApp.fee_services import resolve_term_for_date
        a, b = plain_school("A4"), plain_school("B4")
        ya = create_year(a, "2027")
        create_year(b, "2027")
        term = resolve_term_for_date(a, date(2027, 3, 1))
        self.assertEqual(term.academic_year, ya)


class YearScreenTests(TestCase):
    def setUp(self):
        self.a = make_school("Screen A")
        self.b = make_school("Screen B")
        self.admin = make_user("yr_admin", "ADMIN", self.a["school"], email="y@a.ug")
        self.client.force_login(self.admin)

    def test_admin_creates_year_with_terms(self):
        r = self.client.post(reverse("academic_year_add"), {
            "year": "2027", "is_active": "on", "create_terms": "on"})
        year = AcademicYear.objects.get(school=self.a["school"], year="2027")
        self.assertRedirects(r, f"{reverse('academic_calendar')}?year={year.pk}", fetch_redirect_response=False)
        self.assertEqual(year.terms.count(), 3)
        page = self.client.get(reverse("academic_calendar") + f"?year={year.pk}")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Term 3")

    def test_duplicate_year_rejected_and_other_school_unaffected(self):
        create_year(self.b["school"], "2027")
        self.client.post(reverse("academic_year_add"), {"year": "2027", "create_terms": "on"})
        r = self.client.post(reverse("academic_year_add"), {"year": "2027", "create_terms": "on"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("already has", str(r.context["form"].errors))
        self.assertEqual(AcademicYear.objects.filter(year="2027").count(), 2)

    def test_edit_term_dates_and_set_current(self):
        year = create_year(self.a["school"], "2027")
        t2 = year.terms.get(order=2)
        r = self.client.post(reverse("term_edit", args=[t2.pk]), {
            "academic_year": year.pk, "name": "Term 2", "short_name": "T2", "order": 2,
            "start_date": "2027-05-31", "end_date": "2027-08-20", "notice": ""})
        self.assertEqual(r.status_code, 302)
        t2.refresh_from_db()
        self.assertEqual(t2.start_date, date(2027, 5, 31))
        self.client.post(reverse("set_current_term"), {"term_id": t2.pk})
        self.a["school"].refresh_from_db()
        self.assertEqual(self.a["school"].current_term, t2)

    def test_cannot_touch_other_schools_years(self):
        other = create_year(self.b["school"], "2027")
        ot = other.terms.first()
        self.assertEqual(self.client.get(reverse("academic_year_edit", args=[other.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("term_edit", args=[ot.pk])).status_code, 404)
        other_t3 = other.terms.get(order=3)
        before = School.objects.get(pk=self.b["school"].pk).current_term_id
        self.client.post(reverse("set_current_term"), {"term_id": other_t3.pk})
        other_t3.refresh_from_db()
        self.assertFalse(other_t3.is_current)
        self.assertEqual(School.objects.get(pk=self.b["school"].pk).current_term_id, before)
        r = self.client.post(reverse("set_active_academic_year"), {"year_id": other.pk})
        self.assertFalse(r.json()["success"])
        self.client.post(reverse("academic_year_delete", args=[other.pk]))
        self.assertTrue(AcademicYear.objects.filter(pk=other.pk).exists())
        lst = self.client.get(reverse("academic_year_list"))
        self.assertNotIn(other, list(lst.context["academic_years"]))

    def test_year_with_fees_cannot_be_deleted(self):
        year = create_year(self.a["school"], "2027")
        ctx = dict(self.a, year=year, term=year.terms.first())
        make_charge(ctx, make_student(ctx), 1000)
        r = self.client.post(reverse("academic_year_delete", args=[year.pk]))
        self.assertEqual(r.status_code, 302)
        self.assertTrue(AcademicYear.objects.filter(pk=year.pk).exists())
        empty = create_year(self.a["school"], "2029", is_active=False)
        self.client.post(reverse("academic_year_delete", args=[empty.pk]))
        self.assertFalse(AcademicYear.objects.filter(pk=empty.pk).exists())


def migration_apps():
    """The models exactly as `migrate` sees them (no custom managers), like a real upgrade."""
    from django.db import connection
    from django.db.migrations.loader import MigrationLoader
    loader = MigrationLoader(connection)
    return loader.project_state(("mainApp", "0104_copy_academic_years_to_schools")).apps


class UpgradeCopyTests(TestCase):
    """The data migration: each school gets its own copy of the shared year and its rows move."""

    def test_copy_shared_year_to_each_school(self):
        a, b = make_school("Copy A"), make_school("Copy B")      # both use the shared 2026 + Term 1
        shared, term = a["year"], a["term"]
        self.assertIsNone(shared.school_id)
        Term.objects.filter(pk=term.pk).update(is_current=True)
        AcademicYear.objects.filter(pk=shared.pk).update(is_active=True)
        charge_a = make_charge(a, make_student(a), 5000)
        charge_b = make_charge(b, make_student(b), 7000)
        SchoolTermStatus.objects.create(school=a["school"], term=term, is_marks_entry_open=False)
        School.objects.filter(pk=a["school"].pk).update(academic_year=shared, current_term=term)
        national = Holiday.objects.create(name="Heroes Day", date=date(2026, 6, 9), academic_year=shared)
        from mainApp.models.teacher_models import Teacher, TeacherTeachingAllocation
        from mainApp.models.subject_models import Subject
        subj = Subject.objects.create(code="ENG", short_name="ENG", name="English", level=a["level"])
        teacher = Teacher.objects.create(user=make_user("alloc_t", "TEACHER", a["school"], email="t@x.ug"))
        alloc = TeacherTeachingAllocation._base_manager.create(
            teacher=teacher, academic_year=shared, class_ref=a["class"], subject=subj)

        mig = importlib.import_module("mainApp.migrations.0104_copy_academic_years_to_schools")
        mig.copy_shared_years_to_schools(migration_apps(), None)

        self.assertFalse(AcademicYear.objects.filter(pk=shared.pk).exists())   # nothing left on it
        ya = AcademicYear.objects.get(school=a["school"], year="2026")
        yb = AcademicYear.objects.get(school=b["school"], year="2026")
        charge_a.refresh_from_db(); charge_b.refresh_from_db()
        self.assertEqual((charge_a.academic_year, charge_a.term.academic_year), (ya, ya))
        self.assertEqual((charge_b.academic_year, charge_b.term.academic_year), (yb, yb))
        self.assertEqual(charge_a.amount, Decimal("5000"))
        self.assertEqual(SchoolTermStatus.objects.get(school=a["school"]).term.academic_year, ya)
        sa = School.objects.get(pk=a["school"].pk)
        self.assertEqual((sa.academic_year, sa.current_term.academic_year), (ya, ya))
        self.assertTrue(ya.terms.get(name="Term 1").is_current)
        self.assertEqual(Holiday.objects.filter(name="Heroes Day").count(), 2)
        self.assertFalse(Holiday.objects.filter(pk=national.pk).exists())
        self.assertEqual(StudentFeeCharge.objects.filter(academic_year__school__isnull=True).count(), 0)
        alloc.refresh_from_db()
        self.assertEqual(alloc.academic_year, ya)

    def test_unused_inactive_shared_year_is_removed(self):
        a = make_school("Copy C")
        AcademicYear.objects.filter(pk=a["year"].pk).update(is_active=False)
        old = AcademicYear.objects.create(year="2019", is_active=False)
        Term.objects.create(academic_year=old, name="Term 1", order=1,
                            start_date=date(2019, 2, 1), end_date=date(2019, 5, 1))
        mig = importlib.import_module("mainApp.migrations.0104_copy_academic_years_to_schools")
        mig.copy_shared_years_to_schools(migration_apps(), None)
        self.assertFalse(AcademicYear.objects.filter(year="2019").exists())
        # 2026 was not used and not active either -> also removed, nobody got a copy
        self.assertFalse(AcademicYear.objects.filter(year="2026").exists())


class OwnYearsPagesTests(TestCase):
    """With every school on its own years/terms/subjects, no page may show another school's."""

    def setUp(self):
        import logging
        from mainApp.tests.test_school_isolation import _Capture
        from mainApp.models.subject_models import Subject
        self.a, self.b = make_school("Own A"), make_school("Own B")
        for ctx in (self.a, self.b):
            year = create_year(ctx["school"], "2027")
            ctx["year"], ctx["term"] = year, year.terms.first()
        Subject.objects.create(school=self.b["school"], code="BONLY", short_name="BO", name="B only",
                               level=self.b["level"])
        self.admin = make_user("own_admin_a", "ADMIN", self.a["school"], email="oa@a.ug")
        self.capture = _Capture()
        logging.getLogger("mainApp.tenancy").addHandler(self.capture)

    def tearDown(self):
        import logging
        logging.getLogger("mainApp.tenancy").removeHandler(self.capture)

    def test_student_import_column_page(self):
        import io
        from django.core.files.uploadedfile import SimpleUploadedFile
        from openpyxl import Workbook
        wb = Workbook()
        wb.active.append(["First name", "Last name", "Gender", "Class"])
        wb.active.append(["Amina", "Nakato", "F", "P.7"])
        buf = io.BytesIO(); wb.save(buf)
        self.client.force_login(self.admin)
        r = self.client.post(reverse("student_bulk_upload"), {
            "file": SimpleUploadedFile("kids.xlsx", buf.getvalue()), "level": self.a["level"].pk,
            "name_order": "FIRST_LAST"})
        self.assertEqual(r.status_code, 302, getattr(r, "context", {}) and r.context["form"].errors)
        page = self.client.get(r["Location"])
        self.assertEqual(page.status_code, 200)
        years = list(page.context["form"].fields["balance_academic_year"].queryset)
        self.assertIn(self.a["year"], years)
        self.assertNotIn(self.b["year"], years)

    def test_model_form_dropdowns_are_scoped(self):
        from mainApp.forms.fees_forms import FeeStructureForm
        from mainApp.forms.timetable_forms import TimetableForm
        token = tenancy.activate(self.a["school"].pk, True)
        try:
            for form_cls in (FeeStructureForm, TimetableForm):
                try:
                    form = form_cls()
                except TypeError:
                    form = form_cls(school=self.a["school"])
                for name, field in form.fields.items():
                    qs = getattr(field, "queryset", None)
                    if qs is not None and qs.model in (AcademicYear, Term):
                        list(qs)   # would raise CrossSchoolAccess before the fix
                        self.assertNotIn(self.b["year"].pk,
                                         [getattr(o, "academic_year_id", o.pk) for o in qs], f"{form_cls.__name__}.{name}")
        finally:
            tenancy.deactivate(token)

    def test_crawl_every_page_as_school_admin(self):
        from mainApp.tests.test_school_isolation import SKIP_NAME_RE, _routes
        from django.test import override_settings
        leaks = {}
        self.client.force_login(self.admin)
        with override_settings(TENANT_GUARD_MODE="log"):
            for route, pattern in _routes():
                name = pattern.name or ""
                if "<" in route or SKIP_NAME_RE.search(name) or route.startswith("admin/"):
                    continue
                before = len(self.capture.records)
                try:
                    self.client.get("/" + route)
                except Exception:
                    pass
                if len(self.capture.records) > before:
                    leaks[name or route] = self.capture.records[before]
        self.assertEqual(leaks, {}, "\n".join(f"{k}: {v}" for k, v in sorted(leaks.items())))
