"""Academic year form: each school keeps its own years (Term 1-3 are added automatically)."""
from django import forms

from mainApp.models.calendar import AcademicYear
from mainApp.models.models import School

DATE = forms.DateInput(attrs={"type": "date", "class": "form-control"})


class AcademicYearForm(forms.ModelForm):
    create_terms = forms.BooleanField(
        required=False, initial=True, label="Add Term 1, Term 2 and Term 3 automatically",
        help_text="With the usual dates (Feb-May, May-Aug, Sep-Dec). You can change the dates afterwards.",
    )

    class Meta:
        model = AcademicYear
        fields = ["school", "year", "start_date", "end_date", "is_active"]
        widgets = {
            "year": forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. 2027 or 2027/2028"}),
            "start_date": DATE,
            "end_date": DATE,
            "school": forms.Select(attrs={"class": "form-control"}),
        }
        labels = {"is_active": "Make this the current academic year"}

    def __init__(self, *args, school=None, **kwargs):
        """school=None means the platform (Muzadi) is filling the form and must choose the school."""
        super().__init__(*args, **kwargs)
        self._school = school
        self.fields["start_date"].required = False
        self.fields["end_date"].required = False
        if school is not None:
            del self.fields["school"]
        else:
            self.fields["school"].required = True
            self.fields["school"].queryset = School.objects.all().order_by("name")
        if self.instance.pk:
            del self.fields["create_terms"]
            if "school" in self.fields:
                self.fields["school"].disabled = True

    def clean_year(self):
        return (self.cleaned_data.get("year") or "").strip()

    def clean(self):
        data = super().clean()
        school = self._school or data.get("school") or self.instance.school
        year = data.get("year")
        if year and school is not None:
            clash = AcademicYear._base_manager.filter(school=school, year__iexact=year)
            if self.instance.pk:
                clash = clash.exclude(pk=self.instance.pk)
            if clash.exists():
                self.add_error("year", f"{school} already has the academic year {year}.")
        start, end = data.get("start_date"), data.get("end_date")
        if start and end and start > end:
            self.add_error("end_date", "The year cannot end before it starts.")
        return data

    def save(self, commit=True):
        obj = super().save(commit=False)
        if self._school is not None:
            obj.school = self._school
        if commit:
            obj.save()
        return obj
