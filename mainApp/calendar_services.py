"""
Academic years belong to each school. A new year comes with Term 1, Term 2 and
Term 3 (Term 3 = final term, needed for promotion). The dates follow the usual
Ugandan school calendar and the school edits them afterwards.

    create_year(school, "2027")            year + 3 terms
    create_default_terms(year)             3 terms for a year that has none
    ensure_academic_year(school)           the current calendar year for a new school
"""
from __future__ import annotations

import re
from datetime import date

from django.db import transaction

from mainApp.models.calendar import AcademicYear, Term

# (name, short, (start month, day), (end month, day)) - a starting point only.
DEFAULT_TERMS = [
    ("Term 1", "T1", (2, 2), (5, 1)),
    ("Term 2", "T2", (5, 25), (8, 14)),
    ("Term 3", "T3", (9, 7), (12, 4)),
]


def first_year_number(label, fallback=None):
    """'2027' -> 2027, '2027/2028' -> 2027."""
    m = re.search(r"(19|20)\d{2}", str(label or ""))
    if m:
        return int(m.group(0))
    return fallback or date.today().year


def default_term_dates(year_number):
    return [(name, short, date(year_number, sm, sd), date(year_number, em, ed))
            for name, short, (sm, sd), (em, ed) in DEFAULT_TERMS]


@transaction.atomic
def create_default_terms(year, today=None):
    """Add Term 1-3 to a year that has no terms yet. Returns the terms made."""
    if Term._base_manager.filter(academic_year=year).exists():
        return []
    num = year.start_date.year if year.start_date else first_year_number(year.year)
    today = today or date.today()
    terms = []
    for order, (name, short, start, end) in enumerate(default_term_dates(num), start=1):
        terms.append(Term.objects.create(
            academic_year=year, name=name, short_name=short, order=order,
            start_date=start, end_date=end, is_final_term=(order == len(DEFAULT_TERMS)),
            is_current=False,
        ))
    # Mark the term running today (or the next one) as current for an active year.
    if year.is_active:
        running = next((t for t in terms if t.start_date <= today <= t.end_date), None) \
            or next((t for t in terms if t.start_date > today), None)
        if running is not None:
            running.is_current = True
            running.save()
    changed = []
    if not year.start_date:
        year.start_date = terms[0].start_date
        changed.append("start_date")
    if not year.end_date:
        year.end_date = terms[-1].end_date
        changed.append("end_date")
    if changed:
        AcademicYear._base_manager.filter(pk=year.pk).update(**{f: getattr(year, f) for f in changed})
    return terms


@transaction.atomic
def create_year(school, label, *, start_date=None, end_date=None, is_active=True, with_terms=True, today=None):
    year = AcademicYear.objects.create(
        school=school, year=str(label).strip(), start_date=start_date, end_date=end_date, is_active=is_active,
    )
    if with_terms:
        create_default_terms(year, today=today)
    year.refresh_from_db()
    return year


def ensure_academic_year(school, today=None):
    """
    Give a school the academic year it is in (December counts as the next year,
    because schools are preparing for it). Does nothing if it already has that year.
    """
    today = today or date.today()
    num = today.year + 1 if today.month == 12 else today.year
    existing = AcademicYear._base_manager.filter(school=school, year__startswith=str(num)).first()
    if existing is not None:
        return existing, False
    return create_year(school, str(num), today=today), True
