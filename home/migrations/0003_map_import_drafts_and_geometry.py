import uuid

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("home", "0002_add_test_map")]

    operations = [
        migrations.AddField(
            model_name="maptemplate",
            name="geometry_data",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="maptemplate",
            name="source_image",
            field=models.FileField(blank=True, upload_to="map_sources/"),
        ),
        migrations.CreateModel(
            name="MapImportDraft",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("source_image", models.FileField(upload_to="map_import_drafts/")),
                ("preview_data", models.JSONField(default=dict)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("map_template", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to="home.maptemplate")),
            ],
        ),
    ]