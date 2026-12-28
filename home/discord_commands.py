"""The bot's slash commands, registered with Discord (8 December 2026).

The command names are the same for everyone (/game new), so players with
Norwegian and English Discord on one server talk about the same commands.
The descriptions and choices are shown in the reader's language: English by
default, Norwegian ("no") for Norwegian Discord, from the translation catalogue.

``ensure_commands`` registers the list when it has changed. The game worker
calls it when it starts, so a new version of the site updates the commands.
"""
from hashlib import sha256
import json

from django.conf import settings
from django.utils import translation
from django.utils.translation import gettext, gettext_noop

from . import discord_api as api

SUB_COMMAND, STRING, INTEGER, USER = 1, 3, 4, 6


def _text(source):
    with translation.override("en-gb"):
        english = gettext(source)
    with translation.override("nb"):
        norwegian = gettext(source)
    return english[:100], norwegian[:100]


def _item(name, description, **extra):
    english, norwegian = _text(description)
    item = {"name": name, "description": english, "description_localizations": {"no": norwegian}}
    item.update(extra)
    return item


def _choice(name, value):
    english, norwegian = _text(name)
    return {"name": english, "name_localizations": {"no": norwegian}, "value": value}


def definitions():
    sub = lambda name, description, *options: _item(name, description, type=SUB_COMMAND, options=list(options))
    times = [_choice(gettext_noop("15 minutter (raskt parti)"), 15), _choice(gettext_noop("1 time"), 60),
             _choice(gettext_noop("12 timer"), 720), _choice(gettext_noop("1 døgn"), 1440),
             _choice(gettext_noop("2 døgn"), 2880), _choice(gettext_noop("3 døgn"), 4320)]
    return [
        _item("envoyatlas", gettext_noop("EnvoyAtlas: Diplomacy på Discord"), type=1, contexts=[0], integration_types=[0], options=[
            sub("setup", gettext_noop("Sett opp EnvoyAtlas på serveren (administratorer)"),
                _item("language", gettext_noop("Språk for meldingene i felles kanaler"), type=STRING, required=False,
                      choices=[{"name": "Norsk (bokmål)", "value": "nb"}, {"name": "English (UK)", "value": "en-gb"}])),
            sub("account", gettext_noop("Kontoen din, varsler og innlogging på nettsiden")),
            sub("help", gettext_noop("Slik spiller du på Discord")),
        ]),
        _item("game", gettext_noop("Diplomacy-partier på denne serveren"), type=1, contexts=[0], integration_types=[0], options=[
            sub("new", gettext_noop("Lag et nytt parti med påmelding i lobbyen"),
                _item("name", gettext_noop("Navnet på partiet"), type=STRING, required=True, max_length=100),
                _item("setup", gettext_noop("Kart og startoppsett"), type=STRING, required=True, autocomplete=True),
                _item("time", gettext_noop("Tid per bevegelsesfase"), type=INTEGER, required=False, choices=times),
                _item("countries", gettext_noop("Hvordan landene fordeles"), type=STRING, required=False, choices=[
                    _choice(gettext_noop("Spillerne velger land"), "choose"), _choice(gettext_noop("Tilfeldig ved start"), "random")])),
            sub("start", gettext_noop("Start partiet ditt nå")),
            sub("orders", gettext_noop("Vis ordrepanelet ditt")),
            sub("map", gettext_noop("Vis kartet")),
            sub("status", gettext_noop("Fase, frist og forsyningssentre")),
            sub("talk", gettext_noop("Lag en privat tekst- og talekanal med andre spillere")),
            sub("invite", gettext_noop("Inviter et medlem til partiet ditt"),
                _item("member", gettext_noop("Hvem du vil invitere"), type=USER, required=True)),
        ]),
    ]


def register():
    return api.call("PUT", f"/applications/{settings.DISCORD_APPLICATION_ID}/commands", definitions())


def ensure_commands():
    """Register the commands if this version of them is not registered yet."""
    from .notification_models import NotificationMarker
    if not api.enabled():
        return False
    digest = sha256(json.dumps(definitions(), sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
    key = f"discord-commands:{settings.DISCORD_APPLICATION_ID}:{digest}"
    if NotificationMarker.objects.filter(key=key).exists():
        return False
    register()
    NotificationMarker.objects.get_or_create(key=key)
    return True
