"""School settings form: the details a school admin can change about their own school.

Web address (subdomain / custom domain), levels and active status stay with
Muzadi Technologies on the platform screens.
"""
from django import forms
from django.core.validators import FileExtensionValidator

from mainApp.models.models import School

MAX_LOGO_BYTES = 2 * 1024 * 1024  # 2 MB
LOGO_EXTENSIONS = ["png", "jpg", "jpeg"]  # what the report card PDF engine prints reliably


class SchoolSettingsForm(forms.ModelForm):
    class Meta:
        model = School
        fields = ["name", "short_name", "moto", "logo",
                  "contact_phone", "contact_email", "website", "address"]
        labels = {
            "name": "School name",
            "short_name": "Short name",
            "moto": "Motto",
            "logo": "School logo / badge",
            "contact_phone": "Phone number(s)",
            "contact_email": "Email address",
            "website": "Website",
            "address": "Address",
        }
        help_texts = {
            "name": "Exactly as it should be spelled on report cards, receipts and letters.",
            "short_name": "Used where space is short, e.g. SMS messages. Example: St. Mary's SS",
            "moto": "e.g. Education for Service",
            "logo": "PNG or JPG, up to 2 MB. A square picture with a white or clear background prints best.",
            "contact_phone": "One or two numbers, e.g. 0772 123456 / 0701 234567",
            "website": "e.g. www.stmarys.ac.ug (leave blank if none)",
            "address": "e.g. P.O. Box 123, Kampala",
        }
        widgets = {
            "address": forms.Textarea(attrs={"rows": 2}),
            "logo": forms.ClearableFileInput(attrs={"accept": ".png,.jpg,.jpeg"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["logo"].validators.append(FileExtensionValidator(LOGO_EXTENSIONS))
        for name, field in self.fields.items():
            if name == "logo":
                field.widget.attrs.setdefault("class", "form-control-file")
            else:
                field.widget.attrs.setdefault("class", "form-control")

    def _unique(self, field, label):
        value = " ".join((self.cleaned_data.get(field) or "").split())  # tidy extra spaces
        if not value:
            raise forms.ValidationError(f"Please enter the {label}.")
        clash = School._base_manager.filter(**{f"{field}__iexact": value}).exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError(f"Another school already uses this {label}.")
        return value

    def clean_name(self):
        return self._unique("name", "school name")

    def clean_short_name(self):
        return self._unique("short_name", "short name")

    def clean_moto(self):
        return (self.cleaned_data.get("moto") or "").strip()

    def clean_contact_phone(self):
        return (self.cleaned_data.get("contact_phone") or "").strip()

    def clean_website(self):
        value = (self.cleaned_data.get("website") or "").strip()
        if value and (" " in value or "." not in value):
            raise forms.ValidationError("Enter a web address like www.stmarys.ac.ug")
        return value

    def clean_logo(self):
        logo = self.cleaned_data.get("logo")
        # Only check a newly uploaded file (an existing logo has no content_type).
        if logo and hasattr(logo, "content_type") and logo.size > MAX_LOGO_BYTES:
            raise forms.ValidationError("The logo is too big. Please use a picture under 2 MB.")
        return logo
