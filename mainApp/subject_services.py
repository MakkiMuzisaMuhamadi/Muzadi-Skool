"""
Subject catalogue + per-school subjects.

Used by the Subjects screens and the management commands:

    load_catalogue(...)          put the standard UNEB subjects (data/subject_catalogue.json) in the database
    importable_subjects(school)  standard subjects a school can choose from (only its own levels)
    offer_subjects(school, ...)  "Import subjects": the school now teaches these subjects
    remove_offering(school, s)   the school stops teaching a standard subject (blocked while it is in use)
    subject_usage(subject, school)  where a subject is used by one school (marks, allocations, ...)
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from django.db import transaction
from django.db.models import Count

from mainApp.models.models import EducationLevel
from mainApp.models.subject_models import Paper, SchoolSubject, Subject

CATALOGUE_PATH = Path(__file__).resolve().parent / "data" / "subject_catalogue.json"

# Human names for the "in use" message.
_USAGE_LABELS = {
    "MarkEntryExam": "marks",
    "MarkEntryWindow": "mark entry windows",
    "TeacherTeachingAllocation": "teacher allocations",
    "TeacherDraftAllocation": "draft teacher allocations",
    "AttendanceSession": "attendance sessions",
    "Topic": "competency topics",
    "CompetencyDefinition": "competencies",
    "ProjectAssessment": "project assessments",
    "OnlineExam": "online exams",
    "TeachingGroup": "teaching groups",
    "TimetableEntry": "timetable lessons",
    "SubjectLoad": "timetable subject loads",
    "StudentSubjectTermPerformance": "term results",
}


class SubjectError(Exception):
    """A user-facing problem (shown as a message)."""


# ---------------------------------------------------------------------------
# Levels
# ---------------------------------------------------------------------------
def school_levels(school):
    """Education levels a school runs (PLE / UCE / UACE). No school = every level."""
    if school is None:
        return EducationLevel.objects.all().order_by("order", "name")
    return school.level.all().order_by("order", "name")


# ---------------------------------------------------------------------------
# What a school teaches
# ---------------------------------------------------------------------------
def offered_subjects(school):
    """Subjects of the school (imported standard ones + its own), only for the levels it runs."""
    return (
        Subject.objects.offered(school)
        .filter(level__in=school_levels(school))
        .select_related("level")
    )


def importable_subjects(school):
    """Standard subjects for the school's levels (whether already imported or not)."""
    return (
        Subject.objects.standard()
        .filter(level__in=school_levels(school))
        .select_related("level")
        .prefetch_related("papers")
        .annotate(paper_count=Count("papers", distinct=True))
        .order_by("level__order", "level__name", "is_optional", "name")
    )


@dataclass
class OfferResult:
    added: list = field(default_factory=list)
    already: list = field(default_factory=list)
    rejected: list = field(default_factory=list)   # (subject or id, reason)


def offer_subjects(school, subjects, user=None) -> OfferResult:
    """
    The school now teaches these standard subjects. Subjects of another level,
    or another school's own subjects, are rejected (never trusted from the form).
    """
    result = OfferResult()
    allowed_level_ids = set(school_levels(school).values_list("id", flat=True))
    already_ids = set(SchoolSubject.objects.filter(school=school).values_list("subject_id", flat=True))
    to_create = []
    seen = set()
    for subject in subjects:
        if subject.pk in seen:
            continue
        seen.add(subject.pk)
        if subject.school_id is not None and subject.school_id != school.pk:
            result.rejected.append((subject, "belongs to another school"))
            continue
        if subject.level_id not in allowed_level_ids:
            result.rejected.append((subject, f"{subject.level} is not a level of {school}"))
            continue
        if subject.pk in already_ids:
            result.already.append(subject)
            continue
        to_create.append(SchoolSubject(school=school, subject=subject, added_by=user))
        result.added.append(subject)
    if to_create:
        SchoolSubject.objects.bulk_create(to_create, ignore_conflicts=True)
    return result


def subject_usage(subject, school) -> dict:
    """{'marks': 120, 'teacher allocations': 3, ...} for one school (only non-zero entries)."""
    usage = {}
    for rel in subject._meta.related_objects:
        if not (rel.one_to_many or rel.one_to_one):
            continue
        model = rel.related_model
        label = _USAGE_LABELS.get(model.__name__)
        if not label:
            continue
        names = {f.name for f in model._meta.get_fields()}
        if "school" in names:
            path = "school"
        elif "class_ref" in names:
            path = "class_ref__school"
        elif "student" in names:
            path = "student__school"
        elif "marksheet" in names:
            path = "marksheet__school"
        else:
            continue
        manager = model._base_manager
        try:
            n = manager.filter(**{rel.field.name: subject, path: school}).count()
        except Exception:  # pragma: no cover - a model without that path
            continue
        if n:
            usage[label] = usage.get(label, 0) + n
    return usage


def describe_usage(usage: dict) -> str:
    return ", ".join(f"{n} {label}" for label, n in usage.items())


def remove_offering(school, subject):
    """Stop teaching a standard subject. Refused while the school still uses it."""
    if subject.school_id is not None:
        raise SubjectError("This is your school's own subject. Delete it instead.")
    usage = subject_usage(subject, school)
    if usage:
        raise SubjectError(
            f"{subject.name} is still in use at your school ({describe_usage(usage)}). "
            "Remove those first, or keep the subject."
        )
    deleted, _ = SchoolSubject.objects.filter(school=school, subject=subject).delete()
    return deleted


# ---------------------------------------------------------------------------
# Codes
# ---------------------------------------------------------------------------
def code_problem(code, school=None, exclude_pk=None):
    """
    Returns an error message if this subject code can't be used, else None.
    A school's own code may not repeat its own codes or any standard code
    (both would show in the same lists). A standard code may not repeat
    another standard code.
    """
    code = (code or "").strip()
    if not code:
        return "Enter a subject code."
    qs = Subject._base_manager.filter(code__iexact=code)
    if exclude_pk:
        qs = qs.exclude(pk=exclude_pk)
    std = qs.filter(school__isnull=True).first()
    if std is not None:
        return f"Code {code} is already used by the standard subject {std.name} ({std.level})."
    if school is not None and qs.filter(school=school).exists():
        return f"Your school already has a subject with code {code}."
    return None


# Standard (UNEB) subjects must use the real UNEB codes. PLE has no public codes,
# so short codes (ENG, MTC, SCI, SST) are fine there.
UNEB_CODE_RULES = {
    "UCE": (re.compile(r"\d{3}"), "a 3-digit UNEB code, e.g. 112 for English Language or 456 for Mathematics"),
    "UACE": (re.compile(r"[PS]\d{3}"), "a UNEB code like P425 (principal) or S101 (subsidiary)"),
}


def _level_code(level):
    return (getattr(level, "code", level) or "").upper()


def uneb_code_problem(code, level):
    """Message if a STANDARD subject's code is not a real UNEB code for its level, else None."""
    rule = UNEB_CODE_RULES.get(_level_code(level))
    if rule and not rule[0].fullmatch((code or "").strip()):
        return f"Standard {_level_code(level)} subjects use {rule[1]}. '{code}' is not a UNEB code."
    return None


def uneb_paper_code_problem(paper_code, subject_code, level):
    """Message if a standard UCE/UACE paper code is not <subject code>/<number> (e.g. 112/1), else None."""
    if _level_code(level) not in UNEB_CODE_RULES:
        return None
    pattern = re.compile(re.escape((subject_code or "").strip()) + r"/\d{1,2}")
    if not pattern.fullmatch((paper_code or "").strip()):
        return f"Paper codes of {subject_code} must look like {subject_code}/1, {subject_code}/2 ... ('{paper_code}' doesn't)."
    return None


def paper_code_problems(codes):
    seen, problems = set(), []
    for c in codes:
        key = (c or "").strip().lower()
        if key in seen:
            problems.append(f"Paper code {c} is used twice.")
        seen.add(key)
    return problems


# ---------------------------------------------------------------------------
# Standard catalogue (management command: load_subject_catalogue)
# ---------------------------------------------------------------------------
def read_catalogue(path=None):
    path = Path(path) if path else CATALOGUE_PATH
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    return data["subjects"] if isinstance(data, dict) else data


@dataclass
class CatalogueResult:
    created: list = field(default_factory=list)
    skipped: list = field(default_factory=list)      # (row, reason)
    updated: list = field(default_factory=list)      # (row, [change, ...])
    unmatched: list = field(default_factory=list)    # standard subjects not on the list (old/dummy codes)
    papers_added: int = 0
    missing_levels: set = field(default_factory=set)


# Subject fields the catalogue may overwrite (catalogue key -> model field).
_OVERWRITE_FIELDS = [
    ("code", "code"), ("short_name", "short_name"), ("name", "name"),
    ("is_major", "is_major"), ("is_optional", "is_optional"), ("is_language", "is_language"),
    ("is_religion", "is_Religion"), ("include_in_aggregate", "include_in_aggregate"),
]


def load_catalogue(rows, levels=None, dry_run=False, add_missing_papers=False, overwrite=False) -> CatalogueResult:
    """
    Create the standard subjects listed in ``rows``. An existing subject is found
    by its code, or by the same name at the same level.

    * default: existing subjects are left alone (``add_missing_papers`` adds
      catalogue papers they don't have yet).
    * ``overwrite``: existing subjects take the catalogue's code, short name,
      name and flags, and their papers take the catalogue's paper codes and names
      (matched by paper code, else by order). Papers missing are added. Nothing is
      ever deleted and max marks are kept, so marks already entered stay valid.
      Subjects keep their id, so marks, allocations and reports stay linked.
    """
    result = CatalogueResult()
    matched_ids = set()
    wanted = {lv.upper() for lv in levels} if levels else None
    level_by_code = {lv.code.upper(): lv for lv in EducationLevel.objects.all()}

    with transaction.atomic():
        for row in rows:
            lcode = (row.get("level") or "").upper()
            if wanted and lcode not in wanted:
                continue
            level = level_by_code.get(lcode)
            if level is None:
                result.missing_levels.add(lcode)
                result.skipped.append((row, f"level {lcode} does not exist"))
                continue

            existing = (
                Subject._base_manager.filter(school__isnull=True, code__iexact=row["code"]).first()
                or Subject._base_manager.filter(school__isnull=True, level=level, name__iexact=row["name"]).first()
            )
            if existing is not None and existing.pk in matched_ids:
                result.skipped.append((row, f"{existing.name} ({existing.code}) already matched another row"))
                continue
            if existing is not None:
                matched_ids.add(existing.pk)
                if overwrite:
                    changes, problem = _overwrite_subject(existing, row, lcode)
                    if problem:
                        result.skipped.append((row, problem))
                        continue
                    paper_changes, added = _sync_papers(existing, row.get("papers") or [])
                    result.papers_added += added
                    changes += paper_changes
                    real = [c for c in changes if not c.endswith(("(not in the standard list)", "(code in use)"))]
                    if real:
                        result.updated.append((row, changes))
                    else:
                        result.skipped.append((row, "already up to date" + (f" ({'; '.join(changes)})" if changes else "")))
                    continue
                result.skipped.append((row, f"already there as {existing.name} ({existing.code})"))
                if add_missing_papers:
                    result.papers_added += _add_papers(existing, row.get("papers") or [], dry_run)
                continue

            if not dry_run:
                subject = Subject.objects.create(
                    school=None,
                    code=row["code"],
                    short_name=row.get("short_name") or row["code"],
                    name=row["name"],
                    level=level,
                    is_major=bool(row.get("is_major", False)),
                    is_optional=bool(row.get("is_optional", False)),
                    is_language=bool(row.get("is_language", False)),
                    is_Religion=bool(row.get("is_religion", False)),
                    include_in_aggregate=bool(row.get("include_in_aggregate", lcode != "PLE")),
                )
                result.papers_added += _add_papers(subject, row.get("papers") or [], dry_run)
            else:
                result.papers_added += len(row.get("papers") or [])
            result.created.append(row)

        # Standard subjects the catalogue does not know (e.g. old dummy codes like UCE-HIS).
        codes = {r["code"].lower() for r in rows}
        check_levels = wanted or {(r.get("level") or "").upper() for r in rows}
        result.unmatched = list(
            Subject._base_manager.filter(school__isnull=True, level__code__in=check_levels)
            .exclude(pk__in=[s.pk for s in Subject._base_manager.filter(school__isnull=True)
                             if s.code.lower() in codes])
            .select_related("level").order_by("level__order", "name")
        )

        if dry_run:
            transaction.set_rollback(True)
    return result


def _add_papers(subject, papers, dry_run):
    added = 0
    existing_codes = {c.lower() for c in Paper._base_manager.filter(subject=subject).values_list("paper_code", flat=True)}
    used_orders = set(Paper._base_manager.filter(subject=subject).values_list("order", flat=True))
    for i, p in enumerate(papers, start=1):
        if p["paper_code"].lower() in existing_codes:
            continue
        order = int(p.get("order") or i)
        while order in used_orders:
            order += 1
        used_orders.add(order)
        if not dry_run:
            Paper.objects.create(
                subject=subject,
                paper_code=p["paper_code"],
                paper_name=p.get("paper_name") or p["paper_code"],
                max_marks=int(p.get("max_marks") or 100),
                order=order,
                compulsory=bool(p.get("compulsory", True)),
            )
        added += 1
    return added


def _overwrite_subject(subject, row, lcode):
    """Copy the catalogue row onto an existing subject. Returns ([changes], problem)."""
    new_code = row["code"]
    if new_code.lower() != (subject.code or "").lower():
        clash = Subject._base_manager.filter(school__isnull=True, code__iexact=new_code).exclude(pk=subject.pk).first()
        if clash is not None:
            return [], f"code {new_code} is already used by {clash.name} ({clash.level})"
    wanted = {
        "code": new_code,
        "short_name": row.get("short_name") or new_code,
        "name": row["name"],
        "is_major": bool(row.get("is_major", False)),
        "is_optional": bool(row.get("is_optional", False)),
        "is_language": bool(row.get("is_language", False)),
        "is_religion": bool(row.get("is_religion", False)),
        "include_in_aggregate": bool(row.get("include_in_aggregate", lcode != "PLE")),
    }
    changes, fields = [], []
    for key, attr in _OVERWRITE_FIELDS:
        old, new = getattr(subject, attr), wanted[key]
        if old != new:
            changes.append(f"{attr}: {old!r} -> {new!r}")
            setattr(subject, attr, new)
            fields.append(attr)
    if fields:
        subject.save(update_fields=fields)
    return changes, None


def _sync_papers(subject, papers):
    """Give the subject the catalogue's paper codes/names. Returns ([changes], papers_added)."""
    changes, added = [], 0
    existing = list(Paper._base_manager.filter(subject=subject).order_by("order", "id"))
    used = set()
    for i, p in enumerate(papers, start=1):
        order = int(p.get("order") or i)
        code, name = p["paper_code"], p.get("paper_name") or p["paper_code"]
        match = next((x for x in existing if x.pk not in used and x.paper_code.lower() == code.lower()), None) \
            or next((x for x in existing if x.pk not in used and x.order == order), None)
        if match is None:
            taken_orders = {x.order for x in existing}
            while order in taken_orders:
                order += 1
            new = Paper.objects.create(subject=subject, paper_code=code, paper_name=name,
                                       max_marks=int(p.get("max_marks") or 100), order=order,
                                       compulsory=bool(p.get("compulsory", True)))
            existing.append(new)
            used.add(new.pk)
            changes.append(f"paper added: {code} {name}")
            added += 1
            continue
        used.add(match.pk)
        fields = []
        if match.paper_code != code:
            clash = any(x.pk != match.pk and x.paper_code.lower() == code.lower() for x in existing)
            if clash:
                changes.append(f"paper {match.paper_code}: not renamed to {code} (code in use)")
            else:
                changes.append(f"paper {match.paper_code} -> {code}")
                match.paper_code = code
                fields.append("paper_code")
        if match.paper_name != name:
            changes.append(f"paper {code} name: {match.paper_name!r} -> {name!r}")
            match.paper_name = name
            fields.append("paper_name")
        if fields:
            match.save(update_fields=fields)
    for x in existing:
        if x.pk not in used:
            changes.append(f"paper {x.paper_code} kept (not in the standard list)")
    return changes, added
