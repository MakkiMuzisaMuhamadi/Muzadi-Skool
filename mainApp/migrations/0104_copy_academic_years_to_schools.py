"""
Data step of the per-school academic years (schema is in 0103).

Kept in its own migration: PostgreSQL cannot create the new indexes in the
same transaction as these row updates ("pending trigger events").
"""
from django.db import migrations


# ---------------------------------------------------------------------------
# Data: give every school its own copy of the shared years it uses, and move the
# school's fees, marks, reports, attendance, ... onto its copy.
# ---------------------------------------------------------------------------
_SCHOOL_PATHS = ("school", "student__school", "class_ref__school", "marksheet__school")


def _school_path(model):
    names = {f.name for f in model._meta.get_fields() if getattr(f, "concrete", False)}
    for path in _SCHOOL_PATHS:
        if path.split("__")[0] in names:
            return path
    return None


def _references(model_cls):
    """[(related model, fk field name, school path)] for every FK pointing at model_cls (School excluded)."""
    out = []
    for rel in model_cls._meta.related_objects:
        if rel.many_to_many or not (rel.one_to_many or rel.one_to_one):
            continue
        related = rel.related_model
        if related._meta.model_name == "school":
            continue
        out.append((related, rel.field.name, _school_path(related)))
    return out


def _copy_row(obj, **changes):
    obj.pk = None
    obj.id = None
    for k, v in changes.items():
        setattr(obj, k, v)
    obj.save()
    return obj


def copy_shared_years_to_schools(apps, schema_editor):
    AcademicYear = apps.get_model("mainApp", "AcademicYear")
    Term = apps.get_model("mainApp", "Term")
    School = apps.get_model("mainApp", "School")
    Timetable = apps.get_model("mainApp", "Timetable")
    TimetableTerms = Timetable.terms.through

    year_refs = _references(AcademicYear)
    term_refs = [r for r in _references(Term)]
    national = {"holiday", "schoolevent", "academiccalendar"}   # school empty = for every school

    for year in list(AcademicYear._base_manager.filter(school__isnull=True).order_by("start_date", "id")):
        terms = list(Term._base_manager.filter(academic_year=year).order_by("order", "id"))
        term_ids = [t.id for t in terms]

        # Which schools use this year?
        users = set()
        for model, field, path in year_refs:
            if path:
                users |= set(model._base_manager.filter(**{field: year}).exclude(**{f"{path}__isnull": True})
                             .values_list(f"{path}_id" if "__" not in path else f"{path}", flat=True).distinct())
        for model, field, path in term_refs:
            if path:
                users |= set(model._base_manager.filter(**{f"{field}__in": term_ids}).exclude(**{f"{path}__isnull": True})
                             .values_list(f"{path}_id" if "__" not in path else f"{path}", flat=True).distinct())
        users |= set(TimetableTerms._base_manager.filter(term_id__in=term_ids)
                     .values_list("timetable__school_id", flat=True))
        users |= set(School._base_manager.filter(academic_year=year).values_list("id", flat=True))
        users |= set(School._base_manager.filter(current_term_id__in=term_ids).values_list("id", flat=True))
        if year.is_active:
            users |= set(School._base_manager.values_list("id", flat=True))
        users.discard(None)

        for sid in sorted(users):
            school = School._base_manager.get(pk=sid)
            new_year = AcademicYear._base_manager.create(
                school_id=sid, year=year.year, start_date=year.start_date, end_date=year.end_date,
                is_active=year.is_active, created_by_id=year.created_by_id,
            )
            term_map = {}
            for t in terms:
                term_map[t.id] = Term._base_manager.create(
                    academic_year=new_year, name=t.name, short_name=t.short_name, order=t.order,
                    start_date=t.start_date, end_date=t.end_date, is_current=t.is_current,
                    is_final_term=t.is_final_term, is_marks_entry_open=t.is_marks_entry_open,
                    is_reporting_finalized=t.is_reporting_finalized, is_promotion_allowed=t.is_promotion_allowed,
                    notice=t.notice, created_by_id=t.created_by_id,
                ).id

            # Move this school's rows.
            for model, field, path in year_refs:
                if model._meta.model_name in national and path == "school":
                    model._base_manager.filter(**{field: year, "school_id": sid}).update(**{field: new_year})
                    continue
                if path:
                    model._base_manager.filter(**{field: year, path if "__" in path else f"{path}_id": sid}) \
                        .update(**{field: new_year})
            for model, field, path in term_refs:
                if not path:
                    continue
                for old_id, new_id in term_map.items():
                    model._base_manager.filter(**{f"{field}_id": old_id, path if "__" in path else f"{path}_id": sid}) \
                        .update(**{f"{field}_id": new_id})
            for old_id, new_id in term_map.items():
                TimetableTerms._base_manager.filter(term_id=old_id, timetable__school_id=sid).update(term_id=new_id)

            # National holidays / events of this year: every school gets its own copy.
            for model, field, path in year_refs:
                if model._meta.model_name in national and path == "school":
                    for obj in list(model._base_manager.filter(**{field: year, "school__isnull": True})):
                        _copy_row(obj, school_id=sid, **{f"{field}_id": new_year.id})

            # The school's own "current" settings.
            changes = {}
            if school.academic_year_id == year.id or (school.academic_year_id is None and year.is_active):
                changes["academic_year_id"] = new_year.id
            if school.current_term_id in term_map:
                changes["current_term_id"] = term_map[school.current_term_id]
            elif "academic_year_id" in changes and school.current_term_id is None:
                cur = next((t for t in terms if t.is_current), None)
                if cur is not None:
                    changes["current_term_id"] = term_map[cur.id]
            if changes:
                School._base_manager.filter(pk=sid).update(**changes)

        # Remove the shared year once nothing points at it any more (its national
        # holidays/events were copied to each school above). A year still holding
        # data that has no school is kept, so nothing is ever lost.
        if not _still_used(year, terms, year_refs, term_refs, TimetableTerms, national):
            for model, field, path in year_refs:
                if model._meta.model_name in national:
                    model._base_manager.filter(**{field: year, "school__isnull": True}).delete()
            Term._base_manager.filter(academic_year=year).delete()
            year.delete()


def _still_used(year, terms, year_refs, term_refs, TimetableTerms, national):
    term_ids = [t.id for t in terms]
    for model, field, path in year_refs:
        if model._meta.model_name == "term":
            continue
        qs = model._base_manager.filter(**{field: year})
        if model._meta.model_name in national:
            qs = qs.exclude(school__isnull=True)
        if qs.exists():
            return True
    for model, field, path in term_refs:
        if model._base_manager.filter(**{f"{field}_id__in": term_ids}).exists():
            return True
    return TimetableTerms._base_manager.filter(term_id__in=term_ids).exists()


class Migration(migrations.Migration):

    dependencies = [
        ("mainApp", "0103_academic_years_per_school"),
    ]

    operations = [
        migrations.RunPython(copy_shared_years_to_schools, migrations.RunPython.noop),
    ]
