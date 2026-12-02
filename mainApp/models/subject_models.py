"""
Subjects and papers.

Two kinds of subject live in the same table:

* Standard subjects (``school`` is empty) - the national catalogue (UNEB codes)
  kept by Muzadi. Every school picks the ones it teaches with
  "Import subjects"; that creates a ``SchoolSubject`` row (the school *offers*
  the subject). Only the platform (SUPER_ADMIN) can change a standard
  subject or its papers, because all schools share it.
* School subjects (``school`` is set) - added by one school for itself
  (e.g. a local language or a school-specific course). Only that school sees
  them and its admin may edit them and their papers.

A school's subject list = every subject it offers (``SchoolSubject``).

``Subject.objects`` is automatically limited while a school user's request is
running: other schools' own subjects are never loaded, so the cross-school
guard (mainApp.tenancy) is never tripped by an unfiltered query.
"""
from django.db import models
from django.db.models import Q

from mainApp.models.models import AuditMixin, EducationLevel
from mainApp.models.recycleBin import RecycleBinManager, RecycleBinMixin, RecycleBinQuerySet


def _current_school_id():
    from mainApp.tenancy import current_school_id
    return current_school_id()


def _school_id(school):
    if school is None:
        return None
    return getattr(school, "pk", school)


class SubjectQuerySet(RecycleBinQuerySet):
    def standard(self):
        """The national catalogue (not owned by any school)."""
        return self.filter(school__isnull=True)

    def visible_to(self, school):
        """Standard subjects + the school's own subjects."""
        sid = _school_id(school)
        if not sid:
            return self.standard()
        return self.filter(Q(school__isnull=True) | Q(school_id=sid))

    def offered(self, school=None):
        """
        Subjects the school teaches (imported or added by the school).
        Without a school (platform screens, scripts, Celery) nothing is filtered.
        """
        sid = _school_id(school) if school is not None else _current_school_id()
        if not sid:
            return self
        return self.filter(school_offerings__school_id=sid)


class SubjectManager(RecycleBinManager.from_queryset(SubjectQuerySet)):
    def get_queryset(self):
        qs = super().get_queryset()
        sid = _current_school_id()
        if sid:
            qs = qs.filter(Q(school__isnull=True) | Q(school_id=sid))
        return qs


class PaperQuerySet(RecycleBinQuerySet):
    pass


class PaperManager(RecycleBinManager.from_queryset(PaperQuerySet)):
    def get_queryset(self):
        qs = super().get_queryset()
        sid = _current_school_id()
        if sid:
            qs = qs.filter(Q(subject__school__isnull=True) | Q(subject__school_id=sid))
        return qs


class Subject(AuditMixin, RecycleBinMixin, models.Model):
    school = models.ForeignKey(
        "mainApp.School",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="own_subjects",
        help_text="Empty = standard subject shared by all schools. Set = added by this school only.",
    )
    code = models.CharField(max_length=10)
    short_name = models.CharField(max_length=10)
    name = models.CharField(max_length=100)
    level = models.ForeignKey(EducationLevel, on_delete=models.CASCADE, related_name="subjects")
    is_major = models.BooleanField(default=False)
    is_optional = models.BooleanField(default=False)
    is_language = models.BooleanField(default=False)
    is_Religion = models.BooleanField(default=False)
    include_in_aggregate = models.BooleanField(
        default=True,
        help_text=(
            "PLE: tick only the examinable subjects (English, Mathematics, Science, SST). "
            "Untick subjects like RE, Computer or Local Language so they show on the "
            "report but do not add to aggregates/division."
        ),
    )
    objects = SubjectManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["code"], condition=Q(school__isnull=True), name="uniq_standard_subject_code",
            ),
            models.UniqueConstraint(
                fields=["school", "code"], condition=Q(school__isnull=False), name="uniq_school_subject_code",
            ),
        ]

    def __str__(self):
        major_tag = "Major" if self.is_major else "Optional"
        return f"{self.name} ({self.code}) - {major_tag}"

    @property
    def is_standard(self):
        return self.school_id is None


class SchoolSubject(models.Model):
    """A school teaches this subject (it shows on the school's subject list and pickers)."""

    school = models.ForeignKey("mainApp.School", on_delete=models.CASCADE, related_name="subject_offerings")
    subject = models.ForeignKey(Subject, on_delete=models.CASCADE, related_name="school_offerings")
    added_by = models.ForeignKey(
        "auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["school", "subject"], name="uniq_school_subject_offering"),
        ]
        ordering = ["subject__name"]

    def __str__(self):
        return f"{self.school} offers {self.subject.name}"


class Paper(AuditMixin, RecycleBinMixin, models.Model):
    subject = models.ForeignKey(Subject, on_delete=models.CASCADE, related_name="papers")
    paper_code = models.CharField(max_length=20)
    paper_name = models.CharField(max_length=100)
    max_marks = models.IntegerField()
    order = models.PositiveIntegerField(default=1)
    compulsory = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)
    objects = PaperManager()

    class Meta:
        ordering = ["subject", "order"]
        unique_together = ["subject", "order"]
        constraints = [
            models.UniqueConstraint(fields=["subject", "paper_code"], name="uniq_paper_code_per_subject"),
        ]

    def __str__(self):
        return f"{self.paper_name} ({self.paper_code})"


class SubjectDraft(AuditMixin, models.Model):
    school = models.ForeignKey(
        "mainApp.School", on_delete=models.CASCADE, null=True, blank=True, related_name="subject_drafts",
        help_text="Empty = a standard subject being added by the platform.",
    )
    code = models.CharField(max_length=10)
    short_name = models.CharField(max_length=10)
    name = models.CharField(max_length=100)
    level = models.ForeignKey("EducationLevel", on_delete=models.CASCADE, related_name="subject_drafts")
    is_major = models.BooleanField(default=False)
    is_optional = models.BooleanField(default=False)
    is_language = models.BooleanField(default=False)
    is_Religion = models.BooleanField(default=False)
    include_in_aggregate = models.BooleanField(default=True)

    step = models.PositiveSmallIntegerField(default=1)
    is_finalized = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.name} ({self.code})"


class PaperDraft(models.Model):
    draft = models.ForeignKey(SubjectDraft, on_delete=models.CASCADE, related_name="paper_drafts")
    paper_code = models.CharField(max_length=20)
    paper_name = models.CharField(max_length=100)
    max_marks = models.IntegerField()
    order = models.PositiveIntegerField(default=1)
    compulsory = models.BooleanField(default=True)

    class Meta:
        ordering = ["order"]

    def __str__(self):
        return f"{self.paper_name} ({self.paper_code})"
