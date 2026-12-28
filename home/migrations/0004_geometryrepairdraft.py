import uuid

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
	dependencies = [("home", "0003_map_import_drafts_and_geometry")]

	operations = [
		migrations.CreateModel(
			name="GeometryRepairDraft",
			fields=[
				("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
				("base_fingerprint", models.CharField(max_length=64)),
				("preview_data", models.JSONField(default=dict)),
				("created_at", models.DateTimeField(auto_now_add=True)),
				("map_template", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to="home.maptemplate")),
			],
		),
	]
