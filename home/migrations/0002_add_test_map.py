import uuid

from django.db import migrations


TEST_MAP_ID = uuid.UUID("38c5ef91-00fb-4e7f-88ec-ff41b4d92655")


def add_test_map(apps, schema_editor):
    MapTemplate = apps.get_model("home", "MapTemplate")
    MapTemplate.objects.get_or_create(
        id=TEST_MAP_ID,
        defaults={
            "name": "Testkart: Øyriket",
            "map_data": {
                "schema_version": 1,
                "id": str(TEST_MAP_ID),
                "version": 1,
                "regions": [
                    {"id": "northland", "name": "Nordmark", "terrain": "land", "supply_center": True},
                    {"id": "heartland", "name": "Sentrumsrike", "terrain": "land", "supply_center": True},
                    {"id": "southland", "name": "Sørrike", "terrain": "coast", "supply_center": False},
                    {"id": "easternsea", "name": "Østhavet", "terrain": "sea", "supply_center": False},
                ],
                "connections": [
                    {"from": "northland", "to": "heartland", "modes": ["army"]},
                    {"from": "heartland", "to": "southland", "modes": ["army"]},
                    {"from": "southland", "to": "easternsea", "modes": ["fleet"]},
                ],
            },
        },
    )


def remove_test_map(apps, schema_editor):
    MapTemplate = apps.get_model("home", "MapTemplate")
    MapTemplate.objects.filter(id=TEST_MAP_ID).delete()


class Migration(migrations.Migration):
    dependencies = [("home", "0001_initial")]

    operations = [migrations.RunPython(add_test_map, remove_test_map)]