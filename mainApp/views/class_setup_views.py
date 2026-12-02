"""'Add standard classes' button on the Classes page (P.1-P.7, S.1-S.4, S.5-S.6)."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect
from django.views.decorators.http import require_POST

from mainApp.class_services import ensure_standard_classes
from mainApp.decorators import role_required


@login_required
@role_required(["SUPER_ADMIN", "ADMIN"])
@require_POST
def class_add_standard(request):
    school = getattr(request.user.profile, "school", None)
    if school is None:
        messages.error(request, "You are not assigned to any school.")
        return redirect("dashboard")
    result = ensure_standard_classes(school)
    if result.created:
        messages.success(
            request,
            f"Added {len(result.created)} class{'es' if len(result.created) != 1 else ''}: "
            + ", ".join(c.name for c in result.created)
            + ". Promotion is already set (e.g. P.1 moves to P.2). Add streams next.",
        )
    else:
        messages.info(request, "Your school already has all the standard classes.")
    return redirect("class_list")
