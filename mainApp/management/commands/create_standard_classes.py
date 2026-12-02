"""
Create the standard classes for a school (or every school):

    python manage.py create_standard_classes stmarys --dry-run
    python manage.py create_standard_classes stmarys
    python manage.py create_standard_classes --all
    python manage.py create_standard_classes stmarys --level UCE

PLE: P.1-P.7, UCE: S.1-S.4, UACE: S.5-S.6, each linked to the next class for
promotion (P.7 / S.6 leave school, S.4 waits for readmission to S.5). Only the
school's own levels are used; classes it already has are never changed.
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from mainApp.class_services import ensure_standard_classes
from mainApp.management.commands.import_school_subjects import find_school
from mainApp.models.models import School


class Command(BaseCommand):
    help = "Create the standard classes (P.1-P.7, S.1-S.4, S.5-S.6) a school is missing."

    def add_arguments(self, parser):
        parser.add_argument("school", nargs="?", help="Subdomain, school code, id or name.")
        parser.add_argument("--all", action="store_true", help="Every school.")
        parser.add_argument("--level", action="append", default=[], help="Only this level. Repeatable.")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **opts):
        if opts["all"]:
            schools = list(School.objects.all().order_by("name"))
        elif opts["school"]:
            schools = [find_school(opts["school"])]
        else:
            raise CommandError("Name a school, or use --all.")

        total = 0
        with transaction.atomic():
            for school in schools:
                result = ensure_standard_classes(school, levels=opts["level"] or None)
                total += len(result.created)
                names = ", ".join(c.name for c in result.created) or "nothing new"
                self.stdout.write(f"{school}: {names}")
            if opts["dry_run"]:
                transaction.set_rollback(True)
        verb = "Would create" if opts["dry_run"] else "Created"
        self.stdout.write(self.style.SUCCESS(f"{verb} {total} class(es) in {len(schools)} school(s)."))
