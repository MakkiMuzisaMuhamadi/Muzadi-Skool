"""
School settings page: school admins can now edit their school's details.

* School.website - new; report cards already had a "show website" switch.
* School.contact_phone - longer (50) so two numbers fit, e.g. "0772 123456 / 0701 234567".
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("mainApp", "0101_school_term_status"),
    ]

    operations = [
        migrations.AddField(
            model_name="school",
            name="website",
            field=models.CharField(
                blank=True, default="", max_length=200,
                help_text="Shown on report cards, e.g. www.stmarys.ac.ug",
            ),
        ),
        migrations.AlterField(
            model_name="school",
            name="contact_phone",
            field=models.CharField(blank=True, max_length=50, null=True),
        ),
    ]
