from django.db import migrations, models


def set_existing_modes(apps, schema_editor):
    Batch = apps.get_model("mainApp", "StudentBulkUploadBatch")
    Batch.objects.filter(current_class__isnull=False).update(placement_mode="ONE_CLASS")


class Migration(migrations.Migration):

    dependencies = [
        ("mainApp", "0104_copy_academic_years_to_schools"),
    ]

    operations = [
        migrations.AddField(
            model_name="studentbulkuploadbatch",
            name="placement_mode",
            field=models.CharField(
                choices=[
                    ("ONE_CLASS", "All learners go into one class"),
                    ("FROM_FILE", "Learners are in different classes (class is in the file)"),
                ],
                default="FROM_FILE",
                max_length=10,
            ),
        ),
        migrations.RunPython(set_existing_modes, migrations.RunPython.noop),
    ]
