from django import forms
from mainApp.models.models import Class, Stream, EducationLevel
from mainApp.models.subject_models import Subject, Paper
from mainApp.models.subject_models import SubjectDraft, PaperDraft
from mainApp.models.teacher_models import TeacherTeachingAllocation

BOOTSTRAP_INPUT = "form-control"
BOOTSTRAP_SELECT = "form-control"
CHECK = {"class": "form-check-input"}


class _SubjectCodeMixin:
    """
    Pass school=<School> for a school's own subject, school=None for a standard one.
    Limits the level list to the school's levels and checks the code.
    """

    def _setup_school(self, school, exclude_pk=None):
        self._school = school
        self._exclude_pk = exclude_pk
        if "level" in self.fields:
            levels = school.level.all() if school is not None else EducationLevel.objects.all()
            self.fields["level"].queryset = levels.order_by("order", "name")
            self.fields["level"].empty_label = "Select level"

    def clean_code(self):
        from mainApp.subject_services import code_problem
        code = (self.cleaned_data.get("code") or "").strip().upper()
        problem = code_problem(code, school=self._school, exclude_pk=self._exclude_pk)
        if problem:
            raise forms.ValidationError(problem)
        return code

    def clean_short_name(self):
        return (self.cleaned_data.get("short_name") or "").strip()

    def clean(self):
        data = super().clean()
        if self._school is None and data.get("code") and data.get("level"):
            from mainApp.subject_services import uneb_code_problem
            problem = uneb_code_problem(data["code"], data["level"])
            if problem:
                self.add_error("code", problem)
        return data

    def clean_name(self):
        return (self.cleaned_data.get("name") or "").strip()


class SubjectDraftStep1Form(_SubjectCodeMixin, forms.ModelForm):
    class Meta:
        model = SubjectDraft
        fields = [
            "code", "short_name", "name", "level",
            "is_major", "is_optional", "is_language", "is_Religion", "include_in_aggregate",
        ]
        widgets = {
            "code": forms.TextInput(attrs={"class": BOOTSTRAP_INPUT, "placeholder": "e.g. LUS", "maxlength": 10}),
            "short_name": forms.TextInput(attrs={"class": BOOTSTRAP_INPUT, "placeholder": "e.g. LUS", "maxlength": 10}),
            "name": forms.TextInput(attrs={"class": BOOTSTRAP_INPUT, "placeholder": "e.g. Lusoga"}),
            "level": forms.Select(attrs={"class": BOOTSTRAP_SELECT}),
            "is_major": forms.CheckboxInput(attrs=CHECK),
            "is_optional": forms.CheckboxInput(attrs=CHECK),
            "is_language": forms.CheckboxInput(attrs=CHECK),
            "is_Religion": forms.CheckboxInput(attrs=CHECK),
            "include_in_aggregate": forms.CheckboxInput(attrs=CHECK),
        }

    def __init__(self, *args, school=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._setup_school(school)
        if not self.instance.pk and not self.is_bound:
            # A school's extra PLE subject (language, RE, ICT...) must not change aggregates by accident.
            self.initial.setdefault("include_in_aggregate", school is None)

class PaperDraftRowForm(forms.ModelForm):
    class Meta:
        model = PaperDraft
        fields = ["paper_code", "paper_name", "max_marks", "order", "compulsory"]
        widgets = {
            "paper_code": forms.TextInput(attrs={"class": BOOTSTRAP_INPUT}),
            "paper_name": forms.TextInput(attrs={"class": BOOTSTRAP_INPUT}),
            "max_marks": forms.NumberInput(attrs={"class": BOOTSTRAP_INPUT}),
            "order": forms.NumberInput(attrs={"class": BOOTSTRAP_INPUT}),
            "compulsory": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

class PaperEditForm(forms.ModelForm):
    class Meta:
        model = Paper
        fields = ["paper_code", "paper_name", "max_marks", "order", "compulsory"]
        widgets = {
            "paper_code": forms.TextInput(attrs={"class": BOOTSTRAP_INPUT}),
            "paper_name": forms.TextInput(attrs={"class": BOOTSTRAP_INPUT}),
            "max_marks": forms.NumberInput(attrs={"class": BOOTSTRAP_INPUT}),
            "order": forms.NumberInput(attrs={"class": BOOTSTRAP_INPUT}),
            "compulsory": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }
class SubjectEditForm(_SubjectCodeMixin, forms.ModelForm):
    class Meta:
        model = Subject
        fields = [
            "code", "short_name", "name", "level",
            "is_major", "is_optional", "is_language", "is_Religion",
            "include_in_aggregate",
        ]
        widgets = {
            "code": forms.TextInput(attrs={"class": BOOTSTRAP_INPUT}),
            "short_name": forms.TextInput(attrs={"class": BOOTSTRAP_INPUT}),
            "name": forms.TextInput(attrs={"class": BOOTSTRAP_INPUT}),
            "level": forms.Select(attrs={"class": BOOTSTRAP_SELECT}),
            "include_in_aggregate": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "is_major": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "is_optional": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "is_language": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "is_Religion": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def __init__(self, *args, school=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._setup_school(school, exclude_pk=self.instance.pk)


class PaperCreateForm(forms.ModelForm):
    class Meta:
        model = Paper
        fields = ["paper_code", "paper_name", "max_marks", "order", "compulsory"]
        widgets = {
            "paper_code": forms.TextInput(attrs={"class": BOOTSTRAP_INPUT}),
            "paper_name": forms.TextInput(attrs={"class": BOOTSTRAP_INPUT}),
            "max_marks": forms.NumberInput(attrs={"class": BOOTSTRAP_INPUT}),
            "order": forms.NumberInput(attrs={"class": BOOTSTRAP_INPUT}),
            "compulsory": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def __init__(self, *args, subject=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._subject = subject or getattr(self.instance, "subject", None)

    def clean_paper_code(self):
        code = (self.cleaned_data.get("paper_code") or "").strip()
        if self._subject is not None:
            clash = Paper._base_manager.filter(subject=self._subject, paper_code__iexact=code)
            if self.instance.pk:
                clash = clash.exclude(pk=self.instance.pk)
            if clash.exists():
                raise forms.ValidationError(f"{self._subject.name} already has a paper with code {code}.")
            if self._subject.school_id is None:
                from mainApp.subject_services import uneb_paper_code_problem
                problem = uneb_paper_code_problem(code, self._subject.code, self._subject.level)
                if problem:
                    raise forms.ValidationError(problem)
        return code

    def clean_max_marks(self):
        value = self.cleaned_data.get("max_marks")
        if value is not None and value <= 0:
            raise forms.ValidationError("Max marks must be more than 0.")
        return value

    def clean_order(self):
        order = self.cleaned_data.get("order")
        if self._subject is not None and order is not None:
            clash = Paper._base_manager.filter(subject=self._subject, order=order)
            if self.instance.pk:
                clash = clash.exclude(pk=self.instance.pk)
            if clash.exists():
                raise forms.ValidationError(f"Another paper of {self._subject.name} already uses order {order}.")
        return order
