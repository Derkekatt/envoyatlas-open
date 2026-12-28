"""What the people and maps in the guide's pictures are called, per language (9 December 2026).

Kept apart from the capture scripts so the tests can check it without a browser.
"""


# What the people in the pictures write and call things, per language.
TEXT = {
    "nb": {"running": "Europa en fredagskveld", "waiting": "Nybegynnerparti med 24 timer",
           "chat": ("Hei alle! Skal vi holde fred i nord denne våren?", "Avtale. Jeg flytter ikke mot Warsaw."),
           "template": "Europa", "empty": "Mitt nye kart"},
    "en": {"running": "Europe on a Friday night", "waiting": "Beginners' game, 24 hours",
           "chat": ("Hi everyone! Shall we keep the peace in the north this spring?", "Deal. I won't move towards Warsaw."),
           "template": "Europe", "empty": "My new map"},
}

# The workshop map's region and coast names in English.
ENGLISH_REGIONS = {
    "Adriaterhavet": "Adriatic Sea", "Albania": "Albania", "Armenia": "Armenia", "Aserbajdsjan": "Azerbaijan",
    "Atlanteren": "Atlantic Ocean", "Belarus": "Belarus", "Belgia": "Belgium", "Bosnia-Hercegovina": "Bosnia and Herzegovina",
    "Bulgaria": "Bulgaria", "Danmark": "Denmark", "Den engelsk kanal": "English Channel", "Estland": "Estonia",
    "Finland": "Finland", "Georgia": "Georgia", "Hellas": "Greece", "Ingenmannsland": "No Man's Land", "Irak": "Iraq",
    "Iran": "Iran", "Irland": "Ireland", "Island": "Iceland", "Istanbul": "Istanbul", "Jordan": "Jordan",
    "Kaliningrad": "Kaliningrad", "Kaspiske hav": "Caspian Sea", "Kosovo": "Kosovo", "Kreta": "Crete", "Kroatia": "Croatia",
    "Kypros": "Cyprus", "Latvia": "Latvia", "Libanon": "Lebanon", "Litauen": "Lithuania", "Mid-Tyrkia": "Central Turkey",
    "Middelhavet": "Mediterranean Sea", "Moldova": "Moldova", "Montenegro": "Montenegro", "Nachitjevan": "Nakhchivan",
    "Nederland": "Netherlands", "Nord atlanteren": "North Atlantic", "Nord-England": "North England",
    "Nord-Irland": "Northern Ireland", "Nord-Makedonia": "North Macedonia", "Nord-Sverige": "North Sweden",
    "Nord-norge": "North Norway", "Nord-russland": "North Russia", "Nord-spania": "North Spain",
    "Nord-tyskland": "North Germany", "Nordsjøen": "North Sea", "Norge": "Norway", "Norskehavet": "Norwegian Sea",
    "Paris": "Paris", "Portugal": "Portugal", "Romania": "Romania", "Russland": "Russia", "Sardegna": "Sardinia",
    "Serbia": "Serbia", "Sicilia": "Sicily", "Skagerrak": "Skagerrak", "Skottland": "Scotland", "Slovakia": "Slovakia",
    "Slovenia": "Slovenia", "Svartehavet": "Black Sea", "Sveits": "Switzerland", "Sverige": "Sweden", "Syria": "Syria",
    "Sør-England": "South England", "Sør-hellas": "South Greece", "Sør-italia": "South Italy", "Sør-italie": "Southern Italy",
    "Sør-polen": "South Poland", "Sør-spania": "South Spain", "Sør-tyskland": "South Germany", "Tsjekkia": "Czechia",
    "Tyrrenhavet": "Tyrrhenian Sea", "Ukraina": "Ukraine", "Ungarn": "Hungary", "Vest-Frankrike": "West France",
    "Vest-Kasakhstan": "West Kazakhstan", "Vest-Tyrkia": "West Turkey", "Vest-polen": "West Poland",
    "Vest-russland": "West Russia", "Vest-tyskland": "West Germany", "Øst-Frankrike": "East France",
    "Øst-Tyrkia": "East Turkey", "Øst-middelhavet": "Eastern Mediterranean", "Øst-pilen": "East Poland",
    "Øst-russland": "East Russia", "Øst-spania": "East Spain", "Øst-tyskland": "East Germany", "Østerrike": "Austria",
    "Østersjøen": "Baltic Sea",
}
ENGLISH_COASTS = {"NO": "NE", "SØ": "SE", "VE": "W", "ØS": "E", "Kysten": "Coast", "Kyst 1": "Coast 1", "Kyst 2": "Coast 2"}


def english_map(map_data):
    """A copy of the workshop map with English region and coast names."""
    import copy
    data = copy.deepcopy(map_data)

    def walk(item):
        if isinstance(item, dict):
            for key, value in item.items():
                if key == "coast_names" and isinstance(value, dict):
                    item[key] = {coast: ENGLISH_COASTS[name] for coast, name in value.items()}
                else:
                    walk(value)
        elif isinstance(item, list):
            for value in item:
                walk(value)
    walk(data)
    for region in data["regions"]:
        region["name"] = ENGLISH_REGIONS[region["name"]]
    return data
