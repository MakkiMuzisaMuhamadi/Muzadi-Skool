"""School settings: a school admin edits their own school's name, logo and contacts.

These details appear on report cards, fee receipts, the login page and the
top of every page. Only the user's own school can be edited here.
"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.shortcuts import redirect, render

from mainApp.audit import log_action
from mainApp.decorators import role_required
from mainApp.forms.school_settings_forms import SchoolSettingsForm
from mainApp.models.report_template_models import ReportCardTemplate
from mainApp.views.teacher_alloc_utils import get_current_school

SCHOOL_SETTINGS_ROLES = ["SUPER_ADMIN", "ADMIN"]


def _snapshot(school):
    return {f: str(getattr(school, f) or "") for f in SchoolSettingsForm.Meta.fields}


@login_required
@role_required(SCHOOL_SETTINGS_ROLES)
def school_settings(request):
    school = get_current_school(request)  # always the user's own school

    if request.method == "POST":
        before = _snapshot(school)
        form = SchoolSettingsForm(request.POST, request.FILES, instance=school)
        if form.is_valid():
            school = form.save()
            after = _snapshot(school)
            changed = {k: v for k, v in after.items() if before.get(k) != v}
            if changed:
                log_action("UPDATE", school, user=request.user,
                           old_values={k: before[k] for k in changed}, new_values=changed)
                cache.delete("default_school_info")  # school_utils caches the school header
                messages.success(request, "School details saved. New report cards will use them.")
            else:
                messages.info(request, "Nothing was changed.")
            return redirect("school_settings")
        messages.error(request, "Please correct the errors below.")
    else:
        form = SchoolSettingsForm(instance=school)

    # A form with errors has already copied the bad values onto `school`;
    # the preview shows what is really saved.
    saved = type(school)._base_manager.get(pk=school.pk)
    templates = ReportCardTemplate.objects.filter(school=school, is_active=True).order_by("level")
    return render(request, "dashboard/school_settings.html", {
        "title": "School Settings",
        "form": form,
        "school_obj": saved,
        "active_templates": templates,
    })
