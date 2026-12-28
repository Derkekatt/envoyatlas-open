"""Thanks to the first users (14 December 2026), see home/early_thanks.py.

Every active account that exists when this runs gets the tag «Betatester»,
the beta tester frame and the frame «Pionerramme 2026». Items a user already
has are kept as they are. Nothing is put on: each user chooses on the
account page. Deleted accounts are inactive and get nothing.

Reversing removes only the rows this migration made (by source and key).
"""
from datetime import datetime
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import migrations

PLAYTESTER_ITEMS = ("tag-beta", "frame-beta")
PIONEER_ITEM = "frame-pioneer-2026"
PIONEER_UNTIL = datetime(2027, 1, 1, tzinfo=ZoneInfo("Europe/Oslo"))


def give(apps, schema_editor):
    User = apps.get_model(*settings.AUTH_USER_MODEL.split("."))
    UserCosmetic = apps.get_model("home", "UserCosmetic")
    rows = []
    for user_id, joined in User.objects.filter(is_active=True).values_list("pk", "date_joined").iterator():
        rows.extend(UserCosmetic(user_id=user_id, key=key, source="playtest") for key in PLAYTESTER_ITEMS)
        if joined is not None and joined < PIONEER_UNTIL:
            rows.append(UserCosmetic(user_id=user_id, key=PIONEER_ITEM, source="pioneer"))
    UserCosmetic.objects.bulk_create(rows, batch_size=500, ignore_conflicts=True)


def take_back(apps, schema_editor):
    UserCosmetic = apps.get_model("home", "UserCosmetic")
    Profile = apps.get_model("home", "Profile")
    made = UserCosmetic.objects.filter(source__in=("playtest", "pioneer"), key__in=(*PLAYTESTER_ITEMS, PIONEER_ITEM))
    for key in (*PLAYTESTER_ITEMS, PIONEER_ITEM):
        owners = made.filter(key=key).values("user_id")
        for kind in ("frame", "tag"):
            Profile.objects.filter(user_id__in=owners, **{kind: key}).update(**{kind: ""})
    made.delete()


class Migration(migrations.Migration):

    dependencies = [
        ("home", "0029_support_url"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [migrations.RunPython(give, take_back, elidable=False)]
