"""
Subjects & papers.

* School admin (ADMIN): sees only the subjects its school teaches, for the
  levels the school runs (a secondary school never sees PLE). Imports subjects
  from the standard list in one go, removes ones it doesn't teach, and adds /
  edits / deletes its OWN subjects and their papers (e.g. Lusoga, Chinese).
* Muzadi (SUPER_ADMIN on the platform address): manages the standard list that
  every school imports from. Standard subjects can only be changed here because
  all schools share them.

Rules live in mainApp/subject_services.py (also used by the management commands).
"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Count, ProtectedError, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from mainApp.decorators import role_required
from mainApp.forms.subject_forms import (
    PaperCreateForm, SubjectDraftStep1Form, SubjectEditForm,
)
from mainApp.models.models import EducationLevel, School
from mainApp.models.subject_models import Paper, PaperDraft, SchoolSubject, Subject, SubjectDraft
from mainApp.subject_services import (
    SubjectError, describe_usage, importable_subjects, offer_subjects, offered_subjects,
    paper_code_problems, remove_offering, school_levels, subject_usage,
)
from mainApp.tenancy import is_platform_user, user_school_id

SUBJECT_ADMINS = ["SUPER_ADMIN", "ADMIN"]
STANDARD_LOCKED_MSG = (
    "{name} is a standard subject shared by all schools, so its details and papers "
    "are managed by Muzadi. Contact support if something needs to change."
)


# ---------------------------------------------------------------------------
# Who is asking
# ---------------------------------------------------------------------------
def current_school(request):
    """The school of this request (None = Muzadi platform screens)."""
    school = getattr(request, "school", None)
    if school is not None:
        return school
    if is_platform_user(request.user):
        return None
    sid = user_school_id(request.user)
    return School.objects.filter(pk=sid).first() if sid else None


def _on_platform(request):
    return current_school(request) is None and is_platform_user(request.user)


def get_school_levels(request):
    """Levels this request may see: the school's own levels, or all levels on the platform."""
    school = current_school(request)
    if school is None and not is_platform_user(request.user):
        return EducationLevel.objects.none()
    return school_levels(school)


def _visible_subjects(request):
    """Subjects this request may open."""
    school = current_school(request)
    if school is not None:
        return offered_subjects(school)
    if is_platform_user(request.user):
        return Subject.objects.select_related("level", "school")
    return Subject.objects.none()


def _can_manage(request, subject):
    school = current_school(request)
    if school is None:
        return is_platform_user(request.user)
    return subject.school_id == school.pk


def _manageable_subject_or_redirect(request, subject_id):
    """(subject, None) if the user may change it, else (None, redirect response)."""
    subject = get_object_or_404(_visible_subjects(request), id=subject_id)
    if _can_manage(request, subject):
        return subject, None
    messages.warning(request, STANDARD_LOCKED_MSG.format(name=subject.name))
    return None, redirect("subject_detail", subject.id)


def _no_school_redirect(request):
    messages.error(request, "Your account is not linked to a school.")
    return redirect("subject_list")


# ---------------------------------------------------------------------------
# List
# ---------------------------------------------------------------------------
@login_required
@role_required(SUBJECT_ADMINS)
def subject_list(request):
    q = (request.GET.get("q") or "").strip()
    level_id = (request.GET.get("level") or "").strip()
    kind = (request.GET.get("kind") or "").strip()
    school = current_school(request)
    platform = _on_platform(request)
    levels = get_school_levels(request)

    if platform:
        qs = Subject.objects.standard().select_related("level").annotate(
            school_count=Count("school_offerings", distinct=True))
    else:
        qs = _visible_subjects(request)
    qs = qs.annotate(paper_count=Count("papers", distinct=True)).order_by("level__order", "name")

    base_qs = qs
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(code__icontains=q) | Q(short_name__icontains=q))
    selected_level = None
    if level_id.isdigit() and levels.filter(id=level_id).exists():
        selected_level = int(level_id)
        qs = qs.filter(level_id=selected_level)
    if kind == "standard":
        qs = qs.filter(school__isnull=True)
    elif kind == "own":
        qs = qs.filter(school__isnull=False)

    level_stats = []
    for lv in levels:
        level_stats.append({"level": lv, "count": base_qs.filter(level=lv).count()})

    context = {
        "subjects": qs,
        "levels": levels,
        "level_stats": level_stats,
        "selected_level": selected_level,
        "kind": kind,
        "q": q,
        "school": school,
        "on_platform": platform,
        "total": base_qs.count(),
        "own_count": 0 if platform else base_qs.filter(school__isnull=False).count(),
        "importable_left": 0 if platform else (
            importable_subjects(school).exclude(school_offerings__school=school).count() if school else 0
        ),
        "title": "Subjects",
    }
    return render(request, "dashboard/subjects/subject_list.html", context)


# ---------------------------------------------------------------------------
# Import from the standard list
# ---------------------------------------------------------------------------
@login_required
@role_required(SUBJECT_ADMINS)
def subject_import(request):
    school = current_school(request)
    if school is None:
        messages.info(
            request,
            "Importing is done by each school. From the platform, use: "
            "python manage.py import_school_subjects <school> --list",
        )
        return redirect("subject_list")

    levels = list(school_levels(school))
    if not levels:
        messages.error(request, "Your school has no education levels yet (PLE / UCE / UACE). "
                                "Ask Muzadi support to set them.")
        return redirect("subject_list")

    catalogue = list(importable_subjects(school))
    offered_ids = set(SchoolSubject.objects.filter(school=school).values_list("subject_id", flat=True))

    if request.method == "POST":
        raw_ids = request.POST.getlist("subjects")
        ids = {int(x) for x in raw_ids if str(x).isdigit()}
        chosen = [s for s in catalogue if s.pk in ids]
        if not chosen:
            messages.warning(request, "Tick at least one subject to import.")
            return redirect("subject_import")
        result = offer_subjects(school, chosen, user=request.user)
        if result.added:
            messages.success(
                request,
                f"Imported {len(result.added)} subject{'s' if len(result.added) != 1 else ''}: "
                + ", ".join(s.name for s in result.added[:8])
                + (" ..." if len(result.added) > 8 else ""),
            )
        if result.already and not result.added:
            messages.info(request, "Those subjects were already on your list.")
        return redirect("subject_list")

    groups = []
    for lv in levels:
        items = [s for s in catalogue if s.level_id == lv.id]
        groups.append({
            "level": lv,
            "core": [s for s in items if not s.is_optional],
            "electives": [s for s in items if s.is_optional and not s.is_language],
            "languages": [s for s in items if s.is_optional and s.is_language],
            "total": len(items),
            "added": sum(1 for s in items if s.pk in offered_ids),
        })

    return render(request, "dashboard/subjects/subject_import.html", {
        "school": school,
        "groups": groups,
        "offered_ids": offered_ids,
        "catalogue_empty": not catalogue,
        "title": "Import Subjects",
    })


@login_required
@role_required(SUBJECT_ADMINS)
@require_POST
def subject_remove(request, subject_id):
    """The school stops teaching a standard subject (the subject itself stays for other schools)."""
    school = current_school(request)
    if school is None:
        return _no_school_redirect(request)
    subject = get_object_or_404(offered_subjects(school), id=subject_id)
    try:
        remove_offering(school, subject)
    except SubjectError as exc:
        messages.error(request, str(exc))
        return redirect("subject_detail", subject.id)
    messages.success(request, f"{subject.name} was removed from your school's subjects. "
                              "You can import it again at any time.")
    return redirect("subject_list")


# ---------------------------------------------------------------------------
# Add a subject (3 steps). School admin -> the school's own subject.
# Platform -> a standard subject.
# ---------------------------------------------------------------------------
def _draft_qs(request):
    school = current_school(request)
    qs = SubjectDraft.objects.filter(is_finalized=False)
    return qs.filter(school=school) if school is not None else qs.filter(school__isnull=True)


def _is_ple(level):
    return ((getattr(level, "code", "") or getattr(level, "name", "") or "").strip().upper() == "PLE")


@login_required
@role_required(SUBJECT_ADMINS)
def subject_enroll_step1(request):
    school = current_school(request)
    if school is None and not is_platform_user(request.user):
        return _no_school_redirect(request)

    draft_id = request.session.get("subject_draft_id")
    draft = _draft_qs(request).filter(id=draft_id).first() if draft_id else None
    if request.GET.get("new") == "1":
        draft = None

    if request.method == "POST":
        form = SubjectDraftStep1Form(request.POST, instance=draft, school=school)
        if form.is_valid():
            draft = form.save(commit=False)
            draft.school = school
            draft.created_by = request.user
            draft.step = 1
            draft.save()
            request.session["subject_draft_id"] = draft.id

            if _is_ple(draft.level):
                messages.success(request, "Subject details saved. PLE subjects have no papers - confirm to finish.")
                return redirect("subject_enroll_step3", draft.id)
            messages.success(request, "Subject details saved. Now add its papers.")
            return redirect("subject_enroll_step2", draft.id)
        messages.error(request, "Please fix the errors below.")
    else:
        form = SubjectDraftStep1Form(instance=draft, school=school)

    return render(request, "dashboard/subjects/subject_step1.html", {
        "form": form, "draft": draft, "school": school, "on_platform": school is None,
    })


@login_required
@role_required(SUBJECT_ADMINS)
def subject_enroll_step2(request, draft_id):
    draft = get_object_or_404(_draft_qs(request), id=draft_id)
    existing = draft.paper_drafts.all().order_by("order")

    if _is_ple(draft.level):
        messages.info(request, "PLE subjects do not use papers. Continue on the confirmation step.")
        return redirect("subject_enroll_step3", draft.id)

    if request.method == "POST":
        paper_code = request.POST.getlist("paper_code[]")
        paper_name = request.POST.getlist("paper_name[]")
        max_marks = request.POST.getlist("max_marks[]")
        order = request.POST.getlist("order[]")
        compulsory = request.POST.getlist("compulsory[]")

        rows = []
        for i in range(len(paper_code)):
            code = (paper_code[i] or "").strip()
            name = (paper_name[i] if i < len(paper_name) else "").strip()
            if not code or not name:
                continue
            try:
                mm = int(max_marks[i])
            except (ValueError, IndexError):
                mm = 100
            try:
                ordv = int(order[i])
            except (ValueError, IndexError):
                ordv = len(rows) + 1
            rows.append(dict(paper_code=code, paper_name=name, max_marks=mm if mm > 0 else 100,
                             order=ordv, compulsory=str(i) in compulsory))

        if not rows:
            messages.error(request, "Add at least one paper before continuing.")
            return redirect("subject_enroll_step2", draft.id)

        problems = paper_code_problems([r["paper_code"] for r in rows])
        if draft.school_id is None:
            from mainApp.subject_services import uneb_paper_code_problem
            problems += [p for p in (uneb_paper_code_problem(r["paper_code"], draft.code, draft.level) for r in rows) if p]
        orders = [r["order"] for r in rows]
        if len(set(orders)) != len(orders):
            problems.append("Two papers have the same order number.")
        if problems:
            for p in problems:
                messages.error(request, p)
            return redirect("subject_enroll_step2", draft.id)

        with transaction.atomic():
            draft.paper_drafts.all().delete()
            PaperDraft.objects.bulk_create([PaperDraft(draft=draft, **r) for r in rows])
            draft.step = 2
            draft.save(update_fields=["step"])
        messages.success(request, "Papers saved. Confirm to finish.")
        return redirect("subject_enroll_step3", draft.id)

    return render(request, "dashboard/subjects/subject_step2.html", {"draft": draft, "papers": existing})


@login_required
@role_required(SUBJECT_ADMINS)
def subject_enroll_step3(request, draft_id):
    from mainApp.subject_services import code_problem

    draft = get_object_or_404(_draft_qs(request), id=draft_id)
    papers = draft.paper_drafts.all()
    is_ple = _is_ple(draft.level)
    school = current_school(request)

    if request.method == "POST":
        if not is_ple and not papers.exists():
            messages.error(request, "Add at least one paper before finishing.")
            return redirect("subject_enroll_step2", draft.id)
        problem = code_problem(draft.code, school=school)
        if problem:
            messages.error(request, problem + " Go back to step 1 and change the code.")
            return redirect("subject_enroll_step1")

        with transaction.atomic():
            subject = Subject.objects.create(
                school=school,
                code=draft.code,
                short_name=draft.short_name,
                name=draft.name,
                level=draft.level,
                is_major=draft.is_major,
                is_optional=draft.is_optional,
                is_language=draft.is_language,
                is_Religion=draft.is_Religion,
                include_in_aggregate=draft.include_in_aggregate,
            )
            if not is_ple:
                Paper.objects.bulk_create([
                    Paper(subject=subject, paper_code=p.paper_code, paper_name=p.paper_name,
                          max_marks=p.max_marks, order=p.order, compulsory=p.compulsory)
                    for p in papers
                ])
            if school is not None:
                SchoolSubject.objects.get_or_create(school=school, subject=subject,
                                                    defaults={"added_by": request.user})
            draft.is_finalized = True
            draft.step = 3
            draft.save(update_fields=["is_finalized", "step"])
            if request.session.get("subject_draft_id") == draft.id:
                del request.session["subject_draft_id"]

        where = "your school" if school is not None else "the standard list"
        messages.success(request, f"{subject.name} added to {where}.")
        return redirect("subject_detail", subject.id)

    return render(request, "dashboard/subjects/subject_step3.html", {
        "draft": draft, "papers": papers, "is_ple": is_ple,
    })


# ---------------------------------------------------------------------------
# Detail / edit / delete
# ---------------------------------------------------------------------------
@login_required
@role_required(SUBJECT_ADMINS)
def subject_detail(request, subject_id):
    subject = get_object_or_404(_visible_subjects(request), id=subject_id)
    papers = subject.papers.all().order_by("order")
    school = current_school(request)
    usage = subject_usage(subject, school) if school is not None else {}
    return render(request, "dashboard/subjects/subject_detail.html", {
        "subject": subject,
        "papers": papers,
        "can_manage": _can_manage(request, subject),
        "school": school,
        "usage": usage,
        "usage_text": describe_usage(usage),
        "school_count": SchoolSubject.objects.filter(subject=subject).count() if school is None else None,
    })


@login_required
@role_required(SUBJECT_ADMINS)
def subject_edit(request, subject_id):
    subject, denied = _manageable_subject_or_redirect(request, subject_id)
    if denied:
        return denied
    school = current_school(request)
    form_school = subject.school if school is None else school

    if request.method == "POST":
        form = SubjectEditForm(request.POST, instance=subject, school=form_school)
        if form.is_valid():
            form.save()
            messages.success(request, "Subject updated.")
            return redirect("subject_detail", subject.id)
        messages.error(request, "Please fix the errors below.")
    else:
        form = SubjectEditForm(instance=subject, school=form_school)

    return render(request, "dashboard/subjects/subject_edit.html", {"subject": subject, "form": form})


@login_required
@role_required(SUBJECT_ADMINS)
def subject_delete(request, subject_id):
    subject, denied = _manageable_subject_or_redirect(request, subject_id)
    if denied:
        return denied
    school = current_school(request)
    usage = subject_usage(subject, school) if school is not None else {}

    if request.method == "POST":
        if usage:
            messages.error(request, f"{subject.name} is still in use ({describe_usage(usage)}). Remove those first.")
            return redirect("subject_detail", subject.id)
        name = subject.name
        try:
            subject.delete(deleted_by=request.user)
        except ProtectedError:
            messages.error(request, f"{name} is still used by marks, attendance or exams and can't be deleted.")
            return redirect("subject_detail", subject.id)
        messages.success(request, f"{name} moved to the recycle bin.")
        return redirect("subject_list")

    return render(request, "dashboard/subjects/subject_delete.html", {
        "subject": subject, "usage_text": describe_usage(usage),
    })


# ---------------------------------------------------------------------------
# Papers (school admins: own subjects only)
# ---------------------------------------------------------------------------
@login_required
@role_required(SUBJECT_ADMINS)
def paper_create(request, subject_id):
    subject, denied = _manageable_subject_or_redirect(request, subject_id)
    if denied:
        return denied

    if request.method == "POST":
        form = PaperCreateForm(request.POST, subject=subject)
        if form.is_valid():
            paper = form.save(commit=False)
            paper.subject = subject
            paper.save()
            messages.success(request, "Paper added.")
            return redirect("subject_detail", subject.id)
        messages.error(request, "Please fix the errors below.")
    else:
        used = list(Paper._base_manager.filter(subject=subject).values_list("order", flat=True))
        next_order = (max(used) + 1) if used else 1
        form = PaperCreateForm(subject=subject, initial={"order": next_order, "max_marks": 100, "compulsory": True})

    return render(request, "dashboard/subjects/paper_create.html", {"subject": subject, "form": form})


def _manageable_paper_or_redirect(request, paper_id):
    paper = get_object_or_404(Paper.objects.select_related("subject"), id=paper_id)
    subject, denied = _manageable_subject_or_redirect(request, paper.subject_id)
    return (None, denied) if denied else (paper, None)


@login_required
@role_required(SUBJECT_ADMINS)
def paper_edit(request, paper_id):
    paper, denied = _manageable_paper_or_redirect(request, paper_id)
    if denied:
        return denied

    if request.method == "POST":
        form = PaperCreateForm(request.POST, instance=paper, subject=paper.subject)
        if form.is_valid():
            form.save()
            messages.success(request, "Paper updated.")
            return redirect("subject_detail", paper.subject_id)
        messages.error(request, "Please fix the errors below.")
    else:
        form = PaperCreateForm(instance=paper, subject=paper.subject)

    return render(request, "dashboard/subjects/paper_edit.html", {"paper": paper, "form": form})


@login_required
@role_required(SUBJECT_ADMINS)
def paper_delete(request, paper_id):
    paper, denied = _manageable_paper_or_redirect(request, paper_id)
    if denied:
        return denied

    if request.method == "POST":
        subject_id = paper.subject_id
        try:
            paper.delete(deleted_by=request.user)
        except ProtectedError:
            messages.error(request, "This paper already has marks or mark-entry windows and can't be deleted.")
            return redirect("subject_detail", subject_id)
        messages.success(request, "Paper moved to the recycle bin.")
        return redirect("subject_detail", subject_id)

    return render(request, "dashboard/subjects/paper_delete.html", {"paper": paper})

# Teacher allocation views moved to mainApp/views/allocation_views.py
