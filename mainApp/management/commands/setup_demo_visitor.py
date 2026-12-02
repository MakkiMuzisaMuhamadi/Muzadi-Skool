"""
Create (or repair) the shared READ-ONLY visitor account of the demo school.

    python manage.py setup_demo_visitor
    python manage.py setup_demo_visitor --subdomain demo --username demo_visitor

The account has no usable password (nobody can sign in with it on the form);
the demo school's address signs visitors in with it automatically.
See mainApp/demo_mode.py.
"""
from django.conf import settings
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError

from mainApp.models.models import Profile, School


class Command(BaseCommand):
    help = "Create the read-only demo visitor account for the demo school."

    def add_arguments(self, parser):
        parser.add_argument("--subdomain", default=getattr(settings, "DEMO_SCHOOL_SUBDOMAIN", "") or "demo")
        parser.add_argument("--username", default=getattr(settings, "DEMO_VISITOR_USERNAME", "demo_visitor"))
        parser.add_argument("--first-name", default="Demo")
        parser.add_argument("--last-name", default="Visitor")

    def handle(self, *args, subdomain, username, first_name, last_name, **opts):
        school = School.objects.filter(subdomain__iexact=subdomain).first()
        if school is None:
            raise CommandError(f"No school has the subdomain '{subdomain}'. "
                               "Create the demo school first (or give it that subdomain).")

        user = User.objects.filter(username=username).first()
        created = user is None
        if created:
            user = User(username=username)
        user.first_name, user.last_name = first_name, last_name
        user.email = ""
        user.is_active = True
        user.is_staff = user.is_superuser = False
        user.set_unusable_password()
        user.save()

        profile, _ = Profile.all_objects.get_or_create(user=user)
        profile.school = school
        profile.role = "ADMIN"            # sees every menu; demo_mode.py makes it read-only
        profile.must_change_password = False
        profile.email_verified = True
        profile.save()
        profile.allowed_levels.set(school.level.all())

        self.stdout.write(self.style.SUCCESS(
            f"{'Created' if created else 'Updated'} read-only demo visitor '{username}' for {school.name}.\n"
            f"Make sure .env has DEMO_SCHOOL_SUBDOMAIN={school.subdomain} and restart the app."))
