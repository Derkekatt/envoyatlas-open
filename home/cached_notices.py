"""Localise trusted geometry notices without recomputing or changing map data.

Only explicit application templates are recognised. This is deliberately not
a recursive translation of JSON: names, descriptions, geometry and every other
player-authored value remain untouched, including interpolation parameters.
"""
from functools import lru_cache
import re

from django.utils.translation import gettext, gettext_noop, override


# The reviewed geometry services' literal UI notices. Keeping source literals
# here makes old-message recognition auditable and supports Django extraction.
GEOMETRY_NOTICES = (
    gettext_noop('Kartets spillbare avgrensning må ligge innenfor originalbildet.'),
    gettext_noop('Originalbildet er større enn 8 MB.'),
    gettext_noop('Originalbildet kunne ikke leses.'),
    gettext_noop('Originalbildet er for stort for geometrireparasjon.'),
    gettext_noop('Velg linjeterskel 1–254, utjevning 0–2 og minste areal over null.'),
    gettext_noop('Dette kartet har ikke importert geometri som kan repareres.'),
    gettext_noop('Kartet mangler regionflater.'),
    gettext_noop('Mer enn 1 500 områder ble funnet. Juster linjeterskelen før ny forhåndsvisning.'),
    gettext_noop('Små lyse områder kan være utelatt av minstearealfilteret eller valgt bort tidligere. Årsaken kan ikke fastslås sikkert for eldre importer; bekreft hva de er.'),
    gettext_noop('En eksisterende region kunne ikke gjenfinnes. Ingen kartdata er endret.'),
    gettext_noop('Bildet har over 1 500 lyse områder. Juster linjeterskelen.'),
    gettext_noop('Bildet har over 1 500 mørke detaljer. Juster linjeterskelen eller velg et enklere originalbilde.'),
    gettext_noop('Kartets spillbare avgrensning er ugyldig.'),
    gettext_noop('Originalbildet og kartet har forskjellige dimensjoner. Geometrien er ikke endret.'),
    gettext_noop('Originalbildet mangler. Lyse utelatelser og gamle grenselinjer kan ikke skilles sikkert.'),
    gettext_noop('Utjevningen endret en øy, et hull eller et naboforhold og ble forkastet. Felles pixelgrenser er beholdt.'),
    gettext_noop('Flater overlapper eller har ugyldige grenser. Utjevning ble hoppet over.'),
    gettext_noop('En ufordelt kandidat har ugyldig ID eller mangler geometri.'),
    gettext_noop('Ukjent geometriverktøy.'),
    gettext_noop('Velg en annen, eksisterende målregion.'),
    gettext_noop('Ukjent område. Lag en ny forhåndsvisning.'),
    gettext_noop('Bildet har for mange små detaljer. Velg et enklere bilde eller juster linjeterskelen.'),
    gettext_noop('Flater overlapper. Denne forhåndsvisningen kan ikke godtas før overlappen er løst.'),
    gettext_noop('Ufordelt lyst område %(value1)s'),
    gettext_noop('Mørkt isolert område %(value1)s'),
    gettext_noop('SC-plasseringen i «%(value1)s» lå utenfor landflaten og er tilbakestilt i forhåndsvisningen.'),
    gettext_noop('Velg et ufordelt område og bekreft land, kyst eller sjø.'),
    gettext_noop('Gi den nye regionen et navn på opptil 100 tegn.'),
    gettext_noop('Velg en ufordelt flate og en eksisterende målregion.'),
    gettext_noop('Bekreft om den ufordelte flaten er land eller sjø. Originalbildet avgjør ikke dette.'),
    gettext_noop('Bekreftet terreng og målregion må begge være land eller begge være sjø. Land og sjø blandes ikke.'),
    gettext_noop('Den ufordelte flaten har ugyldig geometri. Lag en ny forhåndsvisning.'),
    gettext_noop('Den ufordelte flaten ligger utenfor det spillbare kartområdet.'),
    gettext_noop('Den ufordelte flaten overlapper en region eller en annen kandidat. Geometrien må kontrolleres først.'),
    gettext_noop('Ufordelt flate %(candidate_id)s (%(value2)s kartpiksler) tilføyes «%(name)s» (%(target_id)s) som %(classification)s. Navn, region-ID, SC og eksisterende tilordninger beholdes; naboforbindelser beregnes på nytt.'),
    gettext_noop('Velg en eksisterende landregion og sjøen rundt øydelen.'),
    gettext_noop('Bare en bekreftet land- eller kystdel kan fjernes til bekreftet sjø.'),
    gettext_noop('Denne regionen må beholde minst én landdel. Bruk vanlig øysletting for en hel region.'),
    gettext_noop('Valgt sjøregion grenser ikke til øydelen.'),
    gettext_noop('Regionen kan ikke stå igjen uten landgeometri.'),
    gettext_noop('Øydel %(value1)s i «%(value2)s» fjernes til «%(value3)s». Region-ID %(source_id)s, navn, forsyningssenter og tilordninger beholdes på landdelene som er igjen.'),
    gettext_noop('Bekreft terrenget og behold det ufordelte området som region først.'),
    gettext_noop('Land og sjø kan ikke slås sammen. Velg to land- eller kystregioner.'),
    gettext_noop('Regionene har ingen felles landgrense. Bruk «Knytt øy» for separate landdeler.'),
    gettext_noop('Regionene har felles landgrense. Bruk sammenslåing.'),
    gettext_noop('Øya må fjernes til en region som er bekreftet som sjø.'),
    gettext_noop('Øya er brukt i startoppsett eller andre tilordninger. Flytt disse før sletting.'),
    gettext_noop('Andre regioner har tilordninger til øya. Flytt disse før sletting.'),
    gettext_noop('Region-ID %(source_id)s forsvinner. «%(value2)s» inngår i «%(value3)s» (%(target_id)s); referanser er oppdatert.'),
    gettext_noop('Ufordelt område %(value1)s'),
    gettext_noop('%(value1)s – del %(value2)s'),
    gettext_noop('Velg en gyldig øydel fra forhåndsvisningen.'),
    gettext_noop('Velg hvilket forsyningssenter og hvilken markørplassering som beholdes.'),
    gettext_noop('Dette verktøyet fjerner landøyer, ikke sjøregioner eller blokkerte områder.'),
    gettext_noop('Forsyningssenteret i «%(value1)s» slettes sammen med øya.'),
    gettext_noop('To tilordninger kolliderer i %(location)s. Løs startoppsettet før sammenslåing.'),
    gettext_noop('Sammenslåingen gir dobbelt regionvalg i %(location)s. Avklar tilordningen først.'),
    gettext_noop('Velg hvilket navn som beholdes: «%(value1)s» eller «%(value2)s».'),
    gettext_noop('Regionene har ulike kystoverstyringer. Velg hvilken som beholdes.'),
    gettext_noop('Valgt sjøregion grenser ikke til øya. Velg sjøen rundt øya.'),
    gettext_noop('Skriv det nye regionnavnet på opptil 100 tegn.'),
    gettext_noop('Flere enheter eller tilordninger havner i samme region i %(location)s. Flytt dem før sammenslåing.'),
    gettext_noop('Regionene har forskjellige data i «%(key)s». Avklar disse før sammenslåing.'),
    gettext_noop('Øya har tilordnede data i «%(key)s». Flytt disse før sletting.'),
    gettext_noop('Velg minst to forskjellige regioner og én målregion.'),
    gettext_noop('Målregionen må være valgt, og kildene må være andre eksisterende regioner.'),
    gettext_noop('Land og sjø kan ikke slås sammen. Velg bare land- eller kystregioner.'),
    gettext_noop('Ukjent handling for flervalg.'),
    gettext_noop('Velg målregionens navn eller skriv et nytt navn før forhåndsvisning.'),
    gettext_noop('Skriv et nytt regionnavn på opptil 100 tegn.'),
    gettext_noop('Velg hvilket SC som beholdes, eller velg å fjerne SC.'),
    gettext_noop('SC må hentes fra en valgt region.'),
    gettext_noop('Regionene har ulike kystoverstyringer. Velg hvilken overstyring målregionen skal beholde.'),
    gettext_noop('%(value1)s kilderegioner inngår i «%(name)s». Mål-ID %(target_id)s beholdes; valgt navn, SC og kystoverstyring er brukt.'),
    gettext_noop('Utvalget har ikke sammenhengende felles landgrenser. Bruk øytilknytning for separate landdeler.'),
    gettext_noop('Velg én eller flere forskjellige ufordelte flater.'),
    gettext_noop('Velg en gyldig metode for tildeling av ufordelte flater.'),
    gettext_noop('Avklar konfliktene i utkastet før du tilføyer flere flater.'),
    gettext_noop('En valgt ufordelt flate finnes ikke lenger. Oppdater forhåndsvisningen.'),
    gettext_noop('Velg en eksisterende målregion for de ufordelte flatene.'),
    gettext_noop('Tilordnede data må avklares først.'),
    gettext_noop('En valgt ufordelt flate har ugyldig geometri. Lag en ny forhåndsvisning.'),
    gettext_noop('Ingen av de valgte flatene er endret. %(message)s'),
    gettext_noop('«%(name)s» er ikke fullstendig omgitt av én region. Velg målregion selv; ingen av de valgte flatene er endret.'),
    gettext_noop('Manuelle navn- eller enhetsplasseringer i den flyttede delen av «%(name)s» tilbakestilles til automatisk plassering. Plasseringer på delene som beholdes, endres ikke.'),
    gettext_noop('Delen av «%(source)s» får terrenget til «%(target)s». Dette er en uttrykkelig omklassifisering av den valgte delen; resten av begge regionene beholder sine innstillinger.'),
    gettext_noop('Områdedel %(part)s fra «%(source)s» inngår i «%(target)s». Begge region-ID-er, navn, SC og tilordninger beholdes. Bare den valgte flaten flyttes; forbindelsene beregnes på nytt.'),
    gettext_noop('Områdedel %(part)s fra «%(source)s» blir «%(target)s» med ny region-ID %(id)s og samme terrengvalg, uten SC eller starttilordninger. Kilderegionens ID og øvrige data beholdes.'),
    gettext_noop('Kysttilordningene i «%(name)s» er oppdatert fordi den flyttede delen fjernet en kystgrense. Kyst-ID-er, navn, manuelle forbindelser og øvrige kystdeler beholdes.'),
    # «Del i to» (12 December 2026).
    gettext_noop('«%(old)s» er delt i to. «%(keep)s» beholder region-ID %(source_id)s, SC og tilordninger. «%(new)s» får ny region-ID %(id)s og samme terrengvalg, uten SC eller starttilordninger. Forbindelsene beregnes på nytt.'),
    gettext_noop('Velg én land-, kyst- eller sjøregion. Blokkerte områder kan ikke deles med dette verktøyet.'),
    gettext_noop('Tegn delelinjen på kartet med minst to punkter.'),
    gettext_noop('Delelinjen har ugyldige punkter. Tøm linjen og tegn den på nytt.'),
    gettext_noop('Navnene på delene kan ha opptil 100 tegn.'),
    gettext_noop('De to delene må ha forskjellige navn.'),
    gettext_noop('Regionen har ugyldig geometri. Lag en ny forhåndsvisning.'),
    gettext_noop('Linjen deler ikke regionen. Tegn linjen tvers over regionen, fra kant til kant.'),
    gettext_noop('Linjen deler ikke regionen i to deler. Tegn linjen tvers over regionen, fra kant til kant.'),
    gettext_noop('Delingen ga ugyldig geometri. Ingen områder er endret. Prøv en litt annen linje.'),
)

_PLACEHOLDER = re.compile(r"%\((?P<name>\w+)\)(?P<format>[#0 +\-]*\d*(?:\.\d+)?[srdifge])")


def _pattern(message):
    parts, fields, cursor, seen = [], {}, 0, set()
    for match in _PLACEHOLDER.finditer(message):
        parts.append(re.escape(message[cursor:match.start()].replace("%%", "%")))
        name, fmt = match.group("name", "format")
        fields[name] = fmt[-1]
        if name in seen:
            parts.append("(?P=" + name + ")")
        else:
            parts.append("(?P<" + name + ">[\\s\\S]*?)")
            seen.add(name)
        cursor = match.end()
    parts.append(re.escape(message[cursor:].replace("%%", "%")))
    return re.compile("".join(parts)), fields


@lru_cache(maxsize=16)
def _known_notices(sources):
    entries = []
    for source in sources:
        with override("en-gb"):
            english = gettext(source)
        for pattern in dict.fromkeys((source, english)):
            matcher, fields = _pattern(pattern)
            entries.append((source, matcher, fields))
    return tuple(entries)


def render_known_notice(text, sources):
    """Render only notices belonging to an explicit trusted source registry."""
    if not isinstance(text, str):
        return text
    for source, matcher, fields in _known_notices(tuple(sources)):
        match = matcher.fullmatch(text)
        if not match:
            continue
        parameters = match.groupdict()
        # Classification is a fixed terrain enum, not a supplied region name.
        if (source in GEOMETRY_NOTICES and parameters.get("classification")
                in {"land", "sea", "coast", "blocked"}):
            parameters["classification"] = gettext(parameters["classification"])
        try:
            for name, fmt in fields.items():
                if fmt in "di":
                    parameters[name] = int(parameters[name])
                elif fmt in "fge":
                    parameters[name] = float(parameters[name])
            target = gettext(source)
            return target % parameters if fields else target
        except (ValueError, TypeError, KeyError):
            # Keep incompatible old messages rather than guessing their content.
            return text
    return text


def render_cached_notice(text):
    """Recognise a saved NB/EN geometry notice; leave unknown text unchanged."""
    return render_known_notice(text, GEOMETRY_NOTICES)


def localise_geometry_preview(preview):
    """Copy only trusted notice containers; share the untouched map payload."""
    result = dict(preview)
    result["warnings"] = [render_cached_notice(item) for item in preview.get("warnings", [])]
    result["conflicts"] = [
        dict(item, message=render_cached_notice(item["message"]))
        if isinstance(item, dict) and "message" in item else item
        for item in preview.get("conflicts", [])
    ]
    return result
