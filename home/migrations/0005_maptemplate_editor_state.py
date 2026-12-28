from django.db import migrations, models


class Migration(migrations.Migration):
	dependencies = [("home", "0004_geometryrepairdraft")]

	operations = [
		migrations.AddField(
			model_name="maptemplate",
			name="editor_state",
			field=models.JSONField(blank=True, default=dict),
		),
	]
