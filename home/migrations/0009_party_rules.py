from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("home", "0008_approved_map_versions")]
    operations = [
        migrations.AddField("party", "rules", models.JSONField(default=dict)),
        migrations.AddField("party", "result", models.JSONField(default=dict)),
        migrations.AddField("party", "territories", models.JSONField(default=dict)),
        migrations.AddField("party", "movement_count", models.PositiveIntegerField(default=0)),
        migrations.AddField("party", "start_selections", models.JSONField(default=dict)),
        migrations.AddField("party", "phase_meta", models.JSONField(default=dict)),
        migrations.AddField("party", "is_test", models.BooleanField(default=False)),
        migrations.AddField("partyparticipant", "surrendered_at", models.DateTimeField(null=True, blank=True)),
    ]
