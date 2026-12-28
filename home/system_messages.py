"""Translate application notices on reading, without touching player messages.

Only the known system-message channel and PartyEvent use this function. Saved
names, explanations supplied by moderators and ordinary chat stay verbatim.
The recognisers also support the existing Norwegian database records; there is
no data migration and no per-language rewrite of immutable game history.
"""
import json
from django.utils.translation import gettext, gettext_noop, override

from .cached_notices import render_known_notice


STATIC_NOTICES = (
    gettext_noop("Overtok administratorrollen automatisk."),
    gettext_noop("Forlot partiet og gruppen."),
    gettext_noop("Opprettet gruppen. Inviterte deltakere må godta før de blir med."),
    gettext_noop("Ble med i gruppen."),
    gettext_noop("Forlot gruppen."),
    gettext_noop("Endret gruppenavnet."),
    gettext_noop("Automatisk start"),
    gettext_noop("Manuell start"),
    gettext_noop("Startenhetsfasen er behandlet med innsendte valg eller deterministisk standard."),
    gettext_noop("Ingen lovlige valg eller påkrevde handlinger i fasen."),
    gettext_noop("Bare land som har overgitt seg, hadde valg i fasen. Standardvalgene ble brukt."),
    gettext_noop("Spillederen behandlet fasen før fristen."),
    # The game master decides the battles (home/battles.py).
    gettext_noop("Spillederen låste ordrene før fristen."),
    gettext_noop("Spillederen fullførte ikke runden i tide. De vanlige reglene avgjorde slagene som gjensto."),
    gettext_noop("Arrangøren har bestemt at spillederen avgjør slagene i dette partiet. Støtte avgjør da ikke hvem som vinner."),
    gettext_noop("Arrangøren har bestemt at de vanlige reglene avgjør slagene i dette partiet."),
    gettext_noop("Ingen spillere hadde valg i fasen. Datamaskinen valgte for landene sine."),
    gettext_noop("Arrangøren har slått på datamaskinen. Den spiller landene som ikke har en spiller når partiet starter."),
    gettext_noop("Arrangøren har slått av datamaskinen. Bare mennesker spiller i dette partiet."),
)
PARAMETER_NOTICES = (
    gettext_noop("Opprettet gruppen med %(names)s."),
    gettext_noop("La til %(names)s i gruppen."),
    gettext_noop("Fjernet %(name)s fra gruppen."),
    gettext_noop("Ga administratorrollen til %(name)s."),
    gettext_noop("Ubesatte land gjort nøytrale: %(names)s"),
    gettext_noop("Administrator avbrøt partiet. Begrunnelse: %(reason)s"),
    gettext_noop("Administrator tvang %(nation)s til å overgi seg. Begrunnelse: %(reason)s"),
    # An administrator's one-off change of a running game's phase times
    # (posted on 23 November 2026 at the organiser's request).
    gettext_noop("Administrator endret tiden per fase til %(hours)s timer. Ny frist: %(deadline)s (Europe/Oslo)."),
    gettext_noop("Spillederen forlenget fristen. Ny frist: %(deadline)s (Europe/Oslo)."),
    gettext_noop("Spillederen tok %(nation)s ut av partiet. Begrunnelse: %(reason)s"),
    gettext_noop("Ordrene er låst. Nå avgjør spillederen slagene i denne runden: %(places)s."),
    gettext_noop("%(nation)s overga seg automatisk etter én bevegelsesrunde uten ordre."),
    gettext_noop("%(nation)s overga seg automatisk etter %(rounds)s bevegelsesrunder på rad uten ordre."),
    # The computer in empty seats (home/computer_seats.py).
    gettext_noop("Datamaskinen spiller %(names)s i dette partiet. Den gir ordre i hver runde, men skriver ikke i chatten og inngår ingen avtaler."),
    # A substitute took over (home/substitutes.py). Never a name: the party
    # may be anonymous.
    gettext_noop("%(nation)s har fått en ny spiller."),
    gettext_noop("Administrator behandlet fasen med vanlig regelmotor og vanlige standardordre. Begrunnelse: %(reason)s"),
    gettext_noop("Administrator kontrollerte de valgte seiersreglene: seiersbetingelsen er oppfylt, partiet er avsluttet. Begrunnelse: %(reason)s"),
    gettext_noop("Administrator kontrollerte de valgte seiersreglene: retretten må fullføres først. Begrunnelse: %(reason)s"),
    gettext_noop("Administrator kontrollerte de valgte seiersreglene: ingen seiersbetingelse er oppfylt. Begrunnelse: %(reason)s"),
)


def render_system_message(text):
    """Render a known notice, preserving every supplied parameter exactly."""
    translated = render_known_notice(text, STATIC_NOTICES + PARAMETER_NOTICES)
    if translated != text:
        return translated
    # Older phase logs stored the engine's JSON. Display a localised human
    # phase label while preserving that original record unchanged.
    phase_prefixes = ((gettext_noop("GoDip behandlet "), gettext_noop("GoDip behandlet %(phase)s")),
                     (gettext_noop("Automatisk tom fase: "), gettext_noop("Automatisk tom fase: %(phase)s")))
    prefixes = []
    for source, label in phase_prefixes:
        with override("en-gb"):
            english = gettext(source)
        prefixes.extend((prefix, label) for prefix in dict.fromkeys((source, english)))
    for prefix, label in prefixes:
        if text.startswith(prefix):
            try:
                phase = json.loads(text[len(prefix):])
            except (ValueError, TypeError):
                continue
            if isinstance(phase, dict):
                from .play_screen import phase_label
                return gettext(label) % {"phase": phase_label(phase)}
    return text
