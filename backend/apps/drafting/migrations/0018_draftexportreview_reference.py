from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("drafting", "0017_draftexportreview")]

    # Old exports have no embedded reference; leave those rows unassigned.
    operations = [
        migrations.AddField(
            model_name="draftexportreview",
            name="reference",
            field=models.UUIDField(editable=False, null=True, unique=True),
        ),
    ]
