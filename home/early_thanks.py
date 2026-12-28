"""Thanks to the first users (14 December 2026).

- Playtesters: every account that existed when this was deployed got the
  tag «Betatester» and the beta tester frame (data migration 0030).
- Pioneers: every account made before 1 January 2027, Norwegian time, gets
  the frame «Pionerramme 2026». Existing accounts got it in the same
  migration; a new account gets it when it is made (signal in apps.py).

The items are owned, not put on: each user chooses what to show on the
account page, like other cosmetics. An administrator can take them back on
the cosmetics page. The setting PIONEER_FRAME_UNTIL can move the last date;
None turns the pioneer frame for new accounts off.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import IntegrityError, transaction

PLAYTESTER_ITEMS = ("tag-beta", "frame-beta")
PLAYTESTER_SOURCE = "playtest"
PIONEER_ITEM = "frame-pioneer-2026"
PIONEER_SOURCE = "pioneer"
PIONEER_UNTIL = datetime(2027, 1, 1, tzinfo=ZoneInfo("Europe/Oslo"))


def pioneer_until():
    """The first moment an account no longer gets the pioneer frame, or None when it is off."""
    return getattr(settings, "PIONEER_FRAME_UNTIL", PIONEER_UNTIL)


def is_pioneer(user):
    until = pioneer_until()
    joined = getattr(user, "date_joined", None)
    return bool(until is not None and joined is not None and joined < until and user.is_active)


def give_pioneer_frame(user):
    """Give a new account the pioneer frame when it was made in time. True when it was given now."""
    from .cosmetics_models import UserCosmetic
    if not is_pioneer(user):
        return False
    try:
        with transaction.atomic():
            _, created = UserCosmetic.objects.get_or_create(user=user, key=PIONEER_ITEM,
                                                            defaults={"source": PIONEER_SOURCE})
    except IntegrityError:
        return False
    return created


def account_created(sender, instance, created, raw=False, **kwargs):
    """post_save for the user model: only new accounts, never fixtures."""
    if created and not raw:
        give_pioneer_frame(instance)
