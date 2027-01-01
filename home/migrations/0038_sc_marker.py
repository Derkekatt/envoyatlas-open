from django.db import migrations, models


class Migration(migrations.Migration):
    """The supply centre marker a player has chosen (home/cosmetics.py). Only a new, empty column."""

    dependencies = [
        ('home', '0037_solo_practice'),
    ]

    operations = [
        migrations.AddField(
            model_name='profile',
            name='sc',
            field=models.CharField(blank=True, db_default='', default='', max_length=64),
        ),
    ]
