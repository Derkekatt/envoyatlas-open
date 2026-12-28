"""Practice games: one person against the computer (26 December 2026).

The game itself is an ordinary ``Party`` with ``is_test=True``, so every list,
statistic, notice, chat and score already leaves it out. The owner is its only
participant, and the other countries are test seats played by the computer.

In a solo game (27 December 2026) there is no computer: the owner gives the
orders for every country, for example to try a map or to make a video.
"""
from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy

LEVELS = [("easy", gettext_lazy("Lett")), ("normal", gettext_lazy("Middels")), ("hard", gettext_lazy("Vanskelig"))]
LEVEL_TEXTS = {"easy": gettext_lazy("Følger enkle planer uten å tenke fremover. Fint når du lærer reglene."),
               "normal": gettext_lazy("Prøver flere planer mot hverandre før hver runde."),
               "hard": gettext_lazy("Prøver mange flere planer og velger nesten alltid den beste.")}


# The fourth choice on the practice page. Not a level: ordinary games use LEVELS too.
SOLO = "self"


class PracticeGame(models.Model):
    party = models.OneToOneField("Party", on_delete=models.CASCADE, related_name="practice")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="practice_games")
    # The country's own name, for lists that should not read the whole map.
    nation_name = models.CharField(max_length=200)
    level = models.CharField(max_length=12, choices=LEVELS, default="normal")
    # The owner controls every country and ``level`` means nothing.
    solo = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    played_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-played_at", "-id"]
