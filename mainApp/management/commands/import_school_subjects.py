"""
Give a school its subjects from the standard catalogue (same as the
"Import subjects" button a school admin sees on the Subjects page).

    python manage.py import_school_subjects stmarys --list
    python manage.py import_school_subjects stmarys --core            # compulsory subjects of each level
    python manage.py import_school_subjects stmarys --all
    python manage.py import_school_subjects stmarys --codes 112,456,535,355
    python manage.py import_school_subjects stmarys --level UCE --all --dry-run

The school is found by subdomain, school code (SCH-...), id or exact name.
Only levels the school runs are used: a secondary school never gets PLE subjects.
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q

from mainApp.models.models import School
from mainApp.models.subject_models import SchoolSubject
from mainApp.subject_services import importable_subjects, offer_subjects


def find_school(value):
    value = (value or "").strip()
    q = Q(subdomain__iexact=value) | Q(school_id__iexact=value) | Q(name__iexact=value) | Q(short_name__iexact=value)
    if value.isdigit():
        q |= Q(pk=int(value))
    matches = list(School.objects.filter(q)[:2])
    if not matches:
        raise CommandError(f"No school matches '{value}'.")
    if len(matches) > 1:
        raise CommandError(f"'{value}' matches more than one school; use the subdomain or id.")
    return matches[0]


class Command(BaseCommand):
    help = "Import standard subjects into a school (choose with --all, --core or --codes)."

    def add_arguments(self, parser):
        parser.add_argument("school", help="Subdomain, school code, id or name.")
        parser.add_argument("--level", action="append", default=[], help="Only this level (PLE/UCE/UACE). Repeatable.")
        parser.add_argument("--codes", default="", help="Comma-separated subject codes, e.g. 112,456,535")
        parser.add_argument("--all", action="store_true", help="Every standard subject of the school's levels.")
        parser.add_argument("--core", action="store_true", help="Only compulsory (not optional) subjects.")
        parser.add_argument("--list", action="store_true", help="Show what the school can import and stop.")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **opts):
        school = find_school(opts["school"])
        levels = school.level.all()
        if not levels.exists():
            raise CommandError(f"{school} has no education levels yet. Set them on the school first.")

        qs = importable_subjects(school)
        wanted_levels = {lv.upper() for lv in opts["level"]}
        if wanted_levels:
            bad = wanted_levels - {lv.code.upper() for lv in levels}
            if bad:
                raise CommandError(f"{school} does not run: {', '.join(sorted(bad))}.")
            qs = qs.filter(level__code__in=wanted_levels)

        offered_ids = set(SchoolSubject.objects.filter(school=school).values_list("subject_id", flat=True))

        if opts["list"]:
            self.stdout.write(f"{school} - levels: {', '.join(lv.code for lv in levels)}")
            for s in qs:
                mark = "x" if s.pk in offered_ids else " "
                kind = "optional" if s.is_optional else "core"
                self.stdout.write(f"  [{mark}] {s.level.code:<5} {s.code:<6} {s.name} ({kind}, {s.paper_count} papers)")
            return

        codes = [c.strip().lower() for c in opts["codes"].split(",") if c.strip()]
        if not (codes or opts["all"] or opts["core"]):
            raise CommandError("Choose what to import: --all, --core or --codes ... (or --list to see them).")
        if codes:
            chosen = [s for s in qs if s.code.lower() in codes]
            unknown = set(codes) - {s.code.lower() for s in chosen}
            if unknown:
                raise CommandError("Unknown code(s) for this school's levels: " + ", ".join(sorted(unknown)))
        elif opts["core"]:
            chosen = [s for s in qs if not s.is_optional]
        else:
            chosen = list(qs)

        with transaction.atomic():
            result = offer_subjects(school, chosen)
            if opts["dry_run"]:
                transaction.set_rollback(True)

        verb = "Would import" if opts["dry_run"] else "Imported"
        for s in result.added:
            self.stdout.write(f"  + {s.level.code:<5} {s.code:<6} {s.name}")
        for s, why in result.rejected:
            self.stdout.write(self.style.WARNING(f"  ! {s.code} {s.name}: {why}"))
        self.stdout.write(self.style.SUCCESS(
            f"{verb} {len(result.added)} subject(s) into {school}; {len(result.already)} already there."))
