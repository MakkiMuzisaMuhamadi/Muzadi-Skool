"""
Put the standard UNEB subjects (and their papers) in the database.

    python manage.py load_subject_catalogue --dry-run          # see what would be added
    python manage.py load_subject_catalogue                    # add them
    python manage.py load_subject_catalogue --level UCE --level UACE
    python manage.py load_subject_catalogue --add-missing-papers
    python manage.py load_subject_catalogue --overwrite --dry-run   # see every change first
    python manage.py load_subject_catalogue --overwrite
    python manage.py load_subject_catalogue --file my_subjects.json

The list lives in mainApp/data/subject_catalogue.json. Subjects that already
exist (same code, or same name at the same level) are left alone unless you add
--overwrite: then they take the catalogue's code, names, flags and paper
codes/names. Nothing is deleted, max marks are kept and ids don't change, so
marks, allocations and report cards stay linked. Safe to run again. Schools then pick their subjects at
Subjects > Import subjects (or with: manage.py import_school_subjects).
"""
from django.core.management.base import BaseCommand, CommandError

from mainApp.subject_services import load_catalogue, read_catalogue


class Command(BaseCommand):
    help = "Load the standard subject catalogue (UNEB subjects + papers)."

    def add_arguments(self, parser):
        parser.add_argument("--file", default=None, help="Another JSON file with the same layout.")
        parser.add_argument("--level", action="append", default=[], help="Only this level (PLE, UCE, UACE). Repeatable.")
        parser.add_argument("--dry-run", action="store_true", help="Show what would happen, change nothing.")
        parser.add_argument("--add-missing-papers", action="store_true",
                            help="Also add catalogue papers that an existing subject does not have yet.")
        parser.add_argument("--overwrite", action="store_true",
                            help="Update existing subjects (code, names, flags, paper codes/names) to match the catalogue.")

    def handle(self, *args, **opts):
        try:
            rows = read_catalogue(opts["file"])
        except (OSError, ValueError, KeyError) as exc:
            raise CommandError(f"Could not read the catalogue: {exc}")

        result = load_catalogue(
            rows, levels=opts["level"] or None, dry_run=opts["dry_run"],
            add_missing_papers=opts["add_missing_papers"], overwrite=opts["overwrite"],
        )
        verb = "Would add" if opts["dry_run"] else "Added"
        upd = "would update" if opts["dry_run"] else "updated"
        for row in result.created:
            self.stdout.write(f"  + {row['level']:<5} {row['code']:<6} {row['name']} ({len(row.get('papers') or [])} papers)")
        for row, changes in result.updated:
            self.stdout.write(f"  ~ {row['level']:<5} {row['code']:<6} {row['name']}")
            for c in changes:
                self.stdout.write(f"        {c}")
        for row, reason in result.skipped:
            self.stdout.write(f"  = {row.get('level', ''):<5} {row.get('code', ''):<6} {row.get('name', '')}: {reason}")
        if result.unmatched:
            self.stdout.write(self.style.WARNING(
                f"{len(result.unmatched)} standard subject(s) are not on the standard list "
                "(old or dummy codes). Rename each to the standard name and run --overwrite again, "
                "or delete it if no school uses it:"))
            for s in result.unmatched:
                self.stdout.write(f"  ? {s.level.code:<5} {s.code:<10} {s.name}")
        if result.missing_levels:
            self.stdout.write(self.style.WARNING(
                "Missing education levels: " + ", ".join(sorted(result.missing_levels))
                + ". Create them first (Django admin > Education levels)."))
        self.stdout.write(self.style.SUCCESS(
            f"{verb} {len(result.created)} subject(s) and {result.papers_added} paper(s); "
            f"{upd} {len(result.updated)}; {len(result.skipped)} skipped."))
