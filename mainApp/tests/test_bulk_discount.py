"""
Bulk discount: one discount for many students (Fee Management -> Bulk Discount).

Run:  python manage.py test mainApp.tests.test_bulk_discount
"""
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from mainApp.fee_services import (
    apply_bulk_discount,
    bulk_discount_candidates,
    record_payment,
    request_adjustment,
)
from mainApp.models.fees_models import FeeCollectionSetting, StudentFeeAdjustment, StudentFeePayment
from mainApp.models.models import Class, Stream
from mainApp.tests.factories import make_charge, make_school, make_student, make_user

D = Decimal


class BulkDiscountServiceTests(TestCase):
    def setUp(self):
        self.ctx = make_school()
        self.admin = make_user(username="boss", role="ADMIN", school=self.ctx["school"])
        self.a = make_student(self.ctx, first="Amina")
        self.b = make_student(self.ctx, first="Brian")
        self.ca = make_charge(self.ctx, self.a, 300_000, "Tuition")
        self.cb = make_charge(self.ctx, self.b, 300_000, "Tuition")
        self.cat = self.ca.fee_category

    def candidates(self, mode="PERCENT", value=10, **kw):
        return bulk_discount_candidates(school=self.ctx["school"], term=self.ctx["term"],
                                        fee_category=self.cat, class_ref=self.ctx["class"],
                                        mode=mode, value=value, **kw)

    def apply(self, charges, mode="PERCENT", value=10, user=None, reason="Staff children"):
        return apply_bulk_discount(school=self.ctx["school"], charge_ids=[c.pk for c in charges],
                                   mode=mode, value=value, reason=reason, user=user or self.admin)

    def test_percentage_discount(self):
        rows = self.candidates(value=10)
        self.assertEqual([r["discount"] for r in rows], [D("30000"), D("30000")])
        self.assertTrue(all(r["selected"] for r in rows))

        result = self.apply([self.ca, self.cb], value=10)
        self.assertEqual((result["applied"], result["pending"], result["total"]), (2, 0, D("60000")))
        self.ca.refresh_from_db()
        self.assertEqual(self.ca.waiver_amount, D("30000"))
        self.assertEqual(self.ca.balance, D("270000"))
        adj = StudentFeeAdjustment.objects.get(charge=self.ca)
        self.assertEqual((adj.adjustment_type, adj.status, adj.reason), ("DISCOUNT", "APPROVED", "Staff children"))

    def test_percentage_rounds_to_whole_shillings(self):
        odd = make_student(self.ctx, first="Odd")
        make_charge(self.ctx, odd, 333_333, "Tuition")
        row = [r for r in self.candidates(value=15) if r["student"] == odd][0]
        self.assertEqual(row["discount"], D("50000"))     # 49,999.95 -> 50,000

    def test_fixed_amount_is_capped_at_what_is_owed(self):
        pay = StudentFeePayment(school=self.ctx["school"], student=self.a, academic_year=self.ctx["year"],
                                term=self.ctx["term"], amount=D("280000"), payment_method="CASH",
                                payment_date=self.ctx["term"].start_date)
        record_payment(pay, user=self.admin)            # Amina owes only 20,000 now
        rows = {r["student"]: r for r in self.candidates(mode="FIXED", value=50_000)}
        self.assertEqual(rows[self.a]["discount"], D("20000"))
        self.assertIn("Limited", rows[self.a]["note"])
        self.assertEqual(rows[self.b]["discount"], D("50000"))

        self.apply([self.ca, self.cb], mode="FIXED", value=50_000)
        self.ca.refresh_from_db(); self.cb.refresh_from_db()
        self.assertEqual((self.ca.balance, self.ca.status), (D("0"), "PAID"))
        self.assertEqual(self.cb.balance, D("250000"))

    def test_fully_paid_student_cannot_be_ticked(self):
        pay = StudentFeePayment(school=self.ctx["school"], student=self.a, academic_year=self.ctx["year"],
                                term=self.ctx["term"], amount=D("300000"), payment_method="CASH",
                                payment_date=self.ctx["term"].start_date)
        record_payment(pay, user=self.admin)
        row = [r for r in self.candidates() if r["student"] == self.a][0]
        self.assertFalse(row["can_apply"])
        self.assertFalse(row["selected"])

    def test_only_the_chosen_class_and_stream(self):
        other_class = Class.objects.create(school=self.ctx["school"], level=self.ctx["level"], name="P.6-x")
        moved = make_student(self.ctx, first="Other")
        moved.current_class = other_class
        moved.save()
        make_charge(self.ctx, moved, 300_000, "Tuition")
        self.assertEqual({r["student"] for r in self.candidates()}, {self.a, self.b})

        east = Stream.objects.create(class_ref=self.ctx["class"], name="East")
        self.a.stream = east
        self.a.save()
        self.assertEqual({r["student"] for r in self.candidates(stream=east)}, {self.a})

    def test_other_schools_charges_are_ignored(self):
        other = make_school()
        foreign = make_charge(other, make_student(other), 300_000, "Tuition")
        result = self.apply([foreign, self.ca])
        self.assertEqual(result["applied"], 1)
        foreign.refresh_from_db()
        self.assertEqual(foreign.waiver_amount, D("0"))

    def test_student_with_a_discount_already_is_unticked(self):
        request_adjustment(self.ca, "DISCOUNT", D("10000"), "Earlier", self.admin)
        rows = {r["student"]: r for r in self.candidates()}
        self.assertTrue(rows[self.a]["already_discounted"])
        self.assertFalse(rows[self.a]["selected"])
        self.assertTrue(rows[self.a]["can_apply"])
        self.assertTrue(rows[self.b]["selected"])

    def test_bursar_above_limit_waits_for_approval(self):
        setting = FeeCollectionSetting.for_school(self.ctx["school"])
        setting.waiver_approval_threshold = D("20000")
        setting.save()
        bursar = make_user(username="cashier", role="BURSAR", school=self.ctx["school"], email="c@example.com")
        result = self.apply([self.ca, self.cb], value=10, user=bursar)     # 30,000 each > 20,000
        self.assertEqual((result["applied"], result["pending"]), (0, 2))
        self.ca.refresh_from_db()
        self.assertEqual(self.ca.waiver_amount, D("0"))
        self.assertEqual(StudentFeeAdjustment.objects.filter(status="PENDING").count(), 2)

    def test_reason_is_required(self):
        from mainApp.fee_services import FeePaymentError
        with self.assertRaises(FeePaymentError):
            self.apply([self.ca], reason="  ")


class BulkDiscountPageTests(TestCase):
    def setUp(self):
        self.ctx = make_school()
        self.admin = make_user(username="boss", role="ADMIN", school=self.ctx["school"])
        self.a = make_student(self.ctx, first="Amina")
        self.b = make_student(self.ctx, first="Brian")
        self.ca = make_charge(self.ctx, self.a, 300_000, "Tuition")
        self.cb = make_charge(self.ctx, self.b, 300_000, "Tuition")
        self.client.force_login(self.admin)
        self.url = reverse("fee_bulk_discount")
        self.params = {
            "academic_year": self.ctx["year"].pk, "term": self.ctx["term"].pk,
            "class_ref": self.ctx["class"].pk, "stream": "", "fee_category": self.ca.fee_category_id,
            "discount_type": "PERCENT", "value": "10", "reason": "Staff children",
        }

    def test_empty_page_opens(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Show students")
        self.assertNotContains(resp, "Apply discount")

    def test_preview_lists_students_without_saving(self):
        resp = self.client.get(self.url, self.params)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Apply discount")
        self.assertContains(resp, "30,000")
        self.assertEqual(resp.context["totals"]["selected"], 2)
        self.assertFalse(StudentFeeAdjustment.objects.exists())

    def test_apply_only_ticked_students(self):
        other = make_school()
        foreign = make_charge(other, make_student(other), 300_000, "Tuition")
        data = dict(self.params, charge_ids=[self.ca.pk, foreign.pk])     # Brian unticked
        resp = self.client.post(self.url, data)
        self.assertEqual(resp.status_code, 302)
        self.assertIn("term=", resp["Location"])
        self.ca.refresh_from_db(); self.cb.refresh_from_db(); foreign.refresh_from_db()
        self.assertEqual(self.ca.waiver_amount, D("30000"))
        self.assertEqual(self.cb.waiver_amount, D("0"))
        self.assertEqual(foreign.waiver_amount, D("0"))

        page = self.client.get(resp["Location"])
        self.assertContains(page, "Discount given to 1 student")
        self.assertContains(page, "has discount")

    def test_nothing_ticked(self):
        resp = self.client.post(self.url, self.params, follow=True)
        self.assertContains(resp, "Tick at least one student")
        self.assertFalse(StudentFeeAdjustment.objects.exists())

    def test_percentage_over_100_rejected(self):
        resp = self.client.get(self.url, dict(self.params, value="150"))
        self.assertContains(resp, "cannot be more than 100")
        self.assertIsNone(resp.context["rows"])

    def test_teacher_cannot_open(self):
        teacher = make_user(username="teach", role="TEACHER", school=self.ctx["school"], email="t@example.com")
        self.client.force_login(teacher)
        self.assertEqual(self.client.get(self.url).status_code, 403)
