"""Small forms for the party wizard and admission, separate from map editing."""
from django.utils.translation import gettext, gettext_lazy
from datetime import timedelta

from django import forms
from django.utils import timezone

from .models import MapTemplate, StartSetup
from .computer_seats import DEFAULT_LEVEL
from .practice_models import LEVELS, LEVEL_TEXTS
from .party_timing import LEGACY, UNITS, settings_timing_initial


class DescribedRadioSelect(forms.RadioSelect):
    """Radio buttons with a short explanation under each choice.

    The template reads it as ``choice.data.description`` (see
    party_settings_group.html); the form sets the texts per request.
    """
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.descriptions = {}

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex=subindex, attrs=attrs)
        option["description"] = self.descriptions.get(value, "")
        return option


class MapChoiceForm(forms.Form):
    map_template = forms.ModelChoiceField(label=gettext_lazy('Kart'), queryset=MapTemplate.objects.none(), empty_label=None)

    def __init__(self, *args, maps=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["map_template"].queryset = maps if maps is not None else MapTemplate.objects.none()


class SetupChoiceForm(forms.Form):
    setup = forms.ModelChoiceField(label=gettext_lazy('Startoppsett'), queryset=StartSetup.objects.none(), empty_label=gettext_lazy('Velg startoppsett'))

    def __init__(self, *args, setups=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["setup"].queryset = setups if setups is not None else StartSetup.objects.none()


class PartySettingsForm(forms.Form):
    name = forms.CharField(label=gettext_lazy('Partinavn'), max_length=100,
        help_text=gettext_lazy('Vises i «Finn parti», venterommet og spillet.'))
    description = forms.CharField(label=gettext_lazy('Beskrivelse'), required=False, max_length=5000, widget=forms.Textarea(attrs={"rows": 3}),
        help_text=gettext_lazy('Valgfritt. Fortell andre spillere hva slags parti dette er, for eksempel nivå eller tidspunkt.'))
    start_year = forms.IntegerField(label=gettext_lazy('Vist startår'), required=False, min_value=1, max_value=9999, initial=1901,
        help_text=gettext_lazy('Bare årstallet som vises. Spillregler, frister og antall spilte runder er uendret. Låses ved start.'))
    public_spectators = forms.BooleanField(label=gettext_lazy('Tillat offentlige tilskuere uten innlogging'), required=False,
        help_text=gettext_lazy('Et eget valg, uavhengig av påmelding. Bare åpne partier kan vises offentlig. Hemmelige ordre og chat deles aldri.'))
    access = forms.ChoiceField(label=gettext_lazy('Adgang'), choices=[("open", gettext_lazy('Åpent')), ("password", gettext_lazy('Passordbeskyttet'))],
        help_text=gettext_lazy('Åpent: alle innloggede kan melde seg på. Passordbeskyttet: bare de som får partipassordet av deg.'))
    party_password = forms.CharField(label=gettext_lazy('Nytt partipassord'), required=False, max_length=128, strip=False,
                                    widget=forms.PasswordInput(attrs={"autocomplete": "new-password", "data-party-password": "true"}),
                                    help_text=gettext_lazy('Tomt felt beholder et allerede lagret partipassord. Passord gir bare adgang til påmelding.'))
    assignment = forms.ChoiceField(label=gettext_lazy('Fordeling av land'), choices=[("choose", gettext_lazy('Deltakerne velger land')), ("random", gettext_lazy('Tilfeldig ved start'))],
        help_text=gettext_lazy('Deltakerne velger et ledig land ved påmelding, eller landene fordeles tilfeldig når partiet starter.'))
    movement_days = forms.IntegerField(required=False, min_value=1, max_value=365, initial=7, widget=forms.HiddenInput)
    retreat_hours = forms.IntegerField(required=False, min_value=1, max_value=8760, initial=48, widget=forms.HiddenInput)
    build_hours = forms.IntegerField(required=False, min_value=1, max_value=8760, initial=48, widget=forms.HiddenInput)
    movement_duration = forms.IntegerField(label=gettext_lazy('Tid til bevegelsesordrer'), required=False, min_value=1,
        help_text=gettext_lazy('Hvor lenge spillerne har til å gi ordre i hver vår- og høstrunde.'))
    movement_unit = forms.ChoiceField(label=gettext_lazy('Tidsenhet'), required=False, choices=[("minutes", gettext_lazy('minutter')), ("hours", gettext_lazy('timer')), ("days", gettext_lazy('dager'))])
    retreat_duration = forms.IntegerField(label=gettext_lazy('Tid til retrett'), required=False, min_value=1,
        help_text=gettext_lazy('Tid til å trekke fordrevne enheter tilbake. Faser uten valg hoppes over automatisk.'))
    retreat_unit = forms.ChoiceField(label=gettext_lazy('Tidsenhet'), required=False, choices=[("minutes", gettext_lazy('minutter')), ("hours", gettext_lazy('timer')), ("days", gettext_lazy('dager'))])
    build_duration = forms.IntegerField(label=gettext_lazy('Tid til bygging og fjerning'), required=False, min_value=1,
        help_text=gettext_lazy('Tid til å bygge eller fjerne enheter om vinteren. Faser uten valg hoppes over automatisk.'))
    build_unit = forms.ChoiceField(label=gettext_lazy('Tidsenhet'), required=False, choices=[("minutes", gettext_lazy('minutter')), ("hours", gettext_lazy('timer')), ("days", gettext_lazy('dager'))])
    early_finish = forms.BooleanField(label=gettext_lazy('Behandle fasen tidlig når alle berørte spillere er klare'), required=False,
        help_text=gettext_lazy('Av som standard. Når valget er av, gjelder fristen selv om alle melder seg klare. Endring av en ordre opphever landets klarmelding.'))
    inactivity_enabled = forms.BooleanField(label=gettext_lazy('Overgi inaktive spillere automatisk'), required=False,
        help_text=gettext_lazy('Av som standard. En spiller som ikke gir ordre eller trykker «Jeg er klar» i så mange bevegelsesrunder på rad, overgir seg automatisk og er ute av partiet. Enhetene blir stående. Spilleren får en advarsel i spillet før det skjer.'))
    inactivity_rounds = forms.IntegerField(label=gettext_lazy('Antall bevegelsesrunder på rad uten ordre'), required=False, min_value=1, max_value=20, initial=3,
        help_text=gettext_lazy('1–20. Vår og høst teller som hver sin runde. Ordre, startenheter eller «Jeg er klar» i en hvilken som helst fase nullstiller tellingen. Retrett og bygging teller ikke.'))
    # Substitutes (21 December 2026, home/substitutes.py). A request without
    # this field (the Discord bot, older callers) means "off".
    substitutes = forms.ChoiceField(label=gettext_lazy('Innbyttere'), required=False, initial="open", widget=DescribedRadioSelect, choices=[
        ("off", gettext_lazy('Ingen innbyttere')),
        ("open", gettext_lazy('Tillat innbyttere')),
        ("discord", gettext_lazy('Tillat innbyttere og lys ut på Discord'))],
        help_text=gettext_lazy('Gjelder land der spilleren har overgitt seg, er overgitt automatisk eller er tatt ut. Den første som trykker «Ta over landet», får det, med enhetene, ordrene og chattene i partiet. Passord og krav om engasjement gjelder også for innbyttere. Låses når partiet starter.'))
    # The computer in seats nobody took (27 December 2026, home/computer_seats.py).
    # Off by default, and off for a request without the field.
    computer_players = forms.BooleanField(label=gettext_lazy('La datamaskinen spille landene som ingen har tatt'), required=False,
        help_text=gettext_lazy('Av som standard. Når valget er på, kan partiet starte med ledige plasser, men minst to spillere må være påmeldt. Datamaskinen gir ordre i hver runde, men skriver ikke i chatten og inngår ingen avtaler. Alle ser at valget er på før de melder seg på, og hvilke land det gjelder når partiet starter. Kan ikke brukes sammen med tåke i krigen. Låses når partiet starter.'))
    computer_level = forms.ChoiceField(label=gettext_lazy('Hvor god skal datamaskinen være?'), required=False, initial=DEFAULT_LEVEL, choices=LEVELS, widget=DescribedRadioSelect)
    game_master = forms.BooleanField(label=gettext_lazy('Jeg vil være spilleder og ikke spille selv'), required=False,
        help_text=gettext_lazy('Av som standard. Som spilleder (game master) tar du ingen spillerplass. Når partiet er i gang, kan du forlenge fristen, behandle en fase før fristen og ta en spiller ut av partiet. Spillerne ser at partiet har spilleder før de melder seg på. Låses når partiet starter.'))
    # The game master says who wins the battles (27 December 2026, home/battles.py).
    battles = forms.BooleanField(label=gettext_lazy('Jeg avgjør hvem som vinner slagene'), required=False,
        help_text=gettext_lazy('Av som standard. Velg dette hvis slagene skal avgjøres på en annen måte, for eksempel i et annet spill. Når ordrene er låst, venter partiet til du har valgt vinneren av hvert slag. Støtte avgjør da ikke hvem som vinner, men du ser hva de vanlige reglene ville gitt. Spillerne ser valget før de melder seg på. Kan ikke brukes sammen med tåke i krigen. Låses når partiet starter.'))
    commitment_minimum_enabled = forms.BooleanField(label=gettext_lazy('Krev et minste engasjement for å melde seg på'), required=False,
        help_text=gettext_lazy('Av som standard. Alle starter med 100 i engasjement. Det synker med 10 for hver bevegelsesrunde uten ordre og stiger med 2 for hver runde man deltar aktivt, opp til 100. Kravet holder ute spillere som pleier å forsvinne. Administratorer er unntatt.'))
    commitment_minimum = forms.IntegerField(label=gettext_lazy('Minste engasjement (1–100)'), required=False, min_value=1, max_value=100, initial=70,
        help_text=gettext_lazy('Spillere med lavere engasjement kan ikke melde seg på. Kravet gjelder ved påmelding, ikke for dem som allerede er med.'))
    registration_deadline = forms.DateTimeField(label=gettext_lazy('Påmeldingsfrist (Europe/Oslo)'),
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
        input_formats=["%Y-%m-%dT%H:%M", '%Y-%m-%d %H:%M', "%Y-%m-%dT%H:%M:%S%z"],
        help_text=gettext_lazy('Siste tidspunkt for påmelding. Hvis partiet skal starte ved påmeldingsfristen, begynner det da.'))
    # Any combination of start ways (16 December 2026). The hidden marker
    # tells a page with these boxes apart from an older caller (the Discord
    # bot, saved drafts, tests) that still sends the single «start_mode».
    start_triggers = forms.MultipleChoiceField(label=gettext_lazy('Når kan partiet starte?'), required=False, initial=["manual"],
        widget=forms.CheckboxSelectMultiple, choices=[
            ("manual", gettext_lazy('Når arrangøren starter det')),
            ("full", gettext_lazy('Automatisk når alle land har en spiller')),
            ("at", gettext_lazy('Automatisk ved påmeldingsfristen'))],
        help_text=gettext_lazy('Velg én eller flere. Partiet starter ved det som skjer først. Uten «Når arrangøren starter det» kan du ikke starte partiet selv, heller ikke tidligere eller med ledige plasser.'))
    start_triggers_shown = forms.CharField(required=False, initial="1", widget=forms.HiddenInput)
    start_units_mode = forms.ChoiceField(label=gettext_lazy('Hvem velger enhetstypene?'), required=False, choices=[("setup", gettext_lazy('Bruk ferdige enheter fra startoppsettet')), ("players", gettext_lazy('Spillerne velger hær eller flåte'))], initial="setup",
        help_text=gettext_lazy('Startsteder og antall hentes fra det lagrede startoppsettet. Dette valget bestemmer bare om spillerne velger enhetstype.'))
    start_units_hours = forms.IntegerField(required=False, min_value=1, max_value=8760, initial=48, widget=forms.HiddenInput)
    start_units_duration = forms.IntegerField(label=gettext_lazy('Tid til å velge hær eller flåte'), required=False, min_value=1,
        help_text=gettext_lazy('Fristen begynner når partiet starter. Ubesvarte valg blir hærer på de faste startstedene.'))
    start_units_unit = forms.ChoiceField(label=gettext_lazy('Tidsenhet'), required=False, choices=[("minutes", gettext_lazy('minutter')), ("hours", gettext_lazy('timer')), ("days", gettext_lazy('dager'))])
    minimum_players = forms.IntegerField(label=gettext_lazy('Minste deltakerantall ved tidsbestemt start'), required=False, min_value=2, initial=2,
        help_text=gettext_lazy('Gjelder bare tidsbestemt start: så mange må være påmeldt for at partiet skal starte.'))
    unfilled_action = forms.ChoiceField(label=gettext_lazy('Ubesatte land ved tidsbestemt start'), required=False, choices=[("wait", gettext_lazy('Vent til alle plasser er fylt')), ("neutralize", gettext_lazy('Fjern ubesatte land og gjør områdene nøytrale'))], initial="wait",
        help_text=gettext_lazy('Gjelder bare tidsbestemt start: vent på flere spillere, eller start uten de ubesatte landene.'))
    confirm_neutralize = forms.BooleanField(label=gettext_lazy('Jeg bekrefter nøytralisering: ubesatte lands enheter og hjemmesentre fjernes, eierskap blir nøytralt; kart, SC og originalt startoppsett beholdes'), required=False)
    rules_version = forms.CharField(required=False, initial="1", widget=forms.HiddenInput)
    victory_sc_enabled = forms.BooleanField(label=gettext_lazy('Nå et valgt antall SC'), required=False, initial=True,
        help_text=gettext_lazy('Vanlig Diplomacy-seier: et land eier minst så mange forsyningssentre etter høsten.'))
    victory_sc_target = forms.IntegerField(label=gettext_lazy('Antall SC for seier'), required=False, min_value=1,
        help_text=gettext_lazy('Standard er mer enn halvparten av kartets forsyningssentre.'))
    victory_territories_enabled = forms.BooleanField(label=gettext_lazy('Nå et valgt antall land-/kystterritorier'), required=False,
        help_text=gettext_lazy('Seier ved å kontrollere mange land- og kystområder, ikke bare forsyningssentre.'))
    victory_territories_target = forms.IntegerField(label=gettext_lazy('Antall territorier for seier'), required=False, min_value=1,
        help_text=gettext_lazy('Antall land- og kystområder landet må kontrollere. Sjø teller ikke.'))
    victory_full = forms.BooleanField(label=gettext_lazy('Full kontroll: alle land-/kystterritorier og alle SC'), required=False,
        help_text=gettext_lazy('Seier bare når ett land kontrollerer hele kartet.'))
    victory_limit_enabled = forms.BooleanField(label=gettext_lazy('Flest SC etter et antall bevegelsesfaser'), required=False,
        help_text=gettext_lazy('Partiet avsluttes etter et fast antall runder, og landet med flest forsyningssentre vinner.'))
    victory_limit_target = forms.IntegerField(label=gettext_lazy('Antall bevegelsesrunder før vinneren kåres'), required=False, min_value=1, max_value=10000,
        help_text=gettext_lazy('Eksempel: 10 betyr 10 bevegelsesrunder, ikke 10 år. Vår og høst teller som hver sin runde. Deretter vinner landet med flest SC; likt antall gir delt seier. Retrett og bygging telles ikke, men nødvendig retrett fullføres først.'))
    victory_surrender = forms.BooleanField(label=gettext_lazy('Alle andre aktive spillere har uttrykkelig overgitt seg'), required=False, initial=True,
        help_text=gettext_lazy('På som standard. Den siste spilleren som ikke har overgitt seg, vinner, så partiet ikke blir stående når alle andre har gitt opp.'))
    # One choice for where countries may build. The two older checkboxes are
    # still read when a request does not send this field (older pages, the
    # Discord bot), but they are no longer shown.
    build_rule = forms.ChoiceField(label=gettext_lazy('Byggeregler'), required=False, initial="standard", widget=DescribedRadioSelect, choices=[
        ("standard", gettext_lazy('Vanlige regler – bygg bare i egne hjemmesentre')),
        ("coring", gettext_lazy('Coring – gjør eide sentre til ekstra byggesentre')),
        ("imperial", gettext_lazy('Imperial Diplomacy – coring som tar over byggeretten')),
        ("anywhere", gettext_lazy('Bygg hvor som helst – i alle forsyningssentre du eier'))],
        help_text=gettext_lazy('Bestemmer hvor landene kan bygge nye enheter om vinteren. Velg én. Bygging krever alltid flere eide SC enn enheter. Låses når partiet starter.'))
    fog_mode = forms.ChoiceField(label=gettext_lazy('Tåke i krigen'), required=False, initial="", widget=DescribedRadioSelect, choices=[
        ("", gettext_lazy('Av – alle ser hele kartet')),
        ("territory", gettext_lazy('Egne områder – det du kontrollerer og områdene som grenser til det')),
        ("units", gettext_lazy('Bare rundt enhetene – der du har en enhet og områdene som grenser til den'))],
        help_text=gettext_lazy('Skjuler enheter, eierskap og ordre som landet ditt ikke kan se. Dine egne enheter og forsyningssentre ser du alltid, og antall SC per land er synlig for alle. Tilskuere ser ikke stillingen før partiet er ferdig. Når partiet er over, ser alle hele kartet og alle ordre. Låses når partiet starter.'))
    chat_press = forms.ChoiceField(label=gettext_lazy('Hvem kan skrive til hvem?'), required=False, initial="full", widget=DescribedRadioSelect, choices=[
        ("full", gettext_lazy('Full press')), ("private", gettext_lazy('Private press')),
        ("public", gettext_lazy('Public press')), ("none", gettext_lazy('No press (gunboat)'))],
        help_text=gettext_lazy('Velg én. Gjelder partichatten, private samtaler og grupper. Beskjeder fra spillet og spillederen kommer alltid fram. Låses når partiet starter.'))
    anonymous_chat = forms.BooleanField(label=gettext_lazy('Anonym chat – vis bare landet, ikke navnet'), required=False,
        help_text=gettext_lazy('I chatten vises avsenderen bare med landet sitt. Navn, profilbilde og profilmerker skjules der. Deltakerlisten i venterommet viser fortsatt hvem som er med. Brukes ikke uten chat. Låses når partiet starter.'))
    imperial_rules = forms.BooleanField(required=False, widget=forms.HiddenInput)
    coring_enabled = forms.BooleanField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, password_exists=False, participants_exist=False, board=None, setup=None, **kwargs):
        self.password_exists = password_exists
        self.board, self.setup = board, setup
        super().__init__(*args, **kwargs)
        for name, value in settings_timing_initial(self.initial).items():
            self.initial.setdefault(name, value)
        if not self.is_bound and "registration_deadline" not in self.initial:
            self.initial["registration_deadline"] = timezone.localtime(timezone.now() + timedelta(days=7)).replace(second=0, microsecond=0)
        if participants_exist:
            self.fields["assignment"].disabled = True
            self.fields["assignment"].help_text = gettext('Landfordelingen er låst etter første påmelding. Lag et nytt parti for et annet oppsett.')
        if board and setup:
            from .party_rules import default_rules
            defaults = default_rules(board, setup)
            self.fields["victory_sc_target"].initial = defaults["victory"]["sc"]
            self.fields["minimum_players"].max_value = len(setup.get("nations", []))
            names = {r["id"]: r.get("name", r["id"]) for r in board["regions"]}
            self.start_location_rows = [{"name": nation["name"], "count": defaults["start_units"]["nations"][nation["id"]]["count"],
                "places": [names.get(place, place) for place in defaults["start_units"]["nations"][nation["id"]]["allowed"]]}
                for nation in setup.get("nations", [])]
        else:
            self.start_location_rows = []
        grouped = [
            ("general", gettext('Navn og beskrivelse'), ["name", "description"]),
            ("admission", gettext('Adgang og landvalg'), ["access", "party_password", "assignment", "commitment_minimum_enabled", "commitment_minimum"]),
            ("game_master", gettext('Spilleder'), ["game_master", "battles"]),
            ("registration", gettext('Påmelding og partistart'), ["registration_deadline", "start_triggers", "minimum_players", "unfilled_action", "confirm_neutralize"]),
            ("computer", gettext('Datamaskinen i tomme plasser'), ["computer_players", "computer_level"]),
            ("deadlines", gettext('Tid per fase'), ["movement_duration", "movement_unit", "retreat_duration", "retreat_unit", "build_duration", "build_unit", "early_finish"]),
            ("chat", gettext('Chat'), ["chat_press", "anonymous_chat"]),
            ("inactivity", gettext('Inaktive spillere og innbyttere'), ["inactivity_enabled", "inactivity_rounds", "substitutes"]),
            ("units", gettext('Startenheter'), ["start_units_mode", "start_units_duration", "start_units_unit"]),
            ("display", gettext('Visning og tilskuere'), ["start_year", "public_spectators"]),
            ("variants", gettext('Byggeregler og tåke i krigen'), ["build_rule", "fog_mode"]),
            ("victory", gettext('Seiersbetingelser – ett av de valgte kravene er nok'), [name for name in self.fields if name.startswith("victory_")]),
        ]
        self.rule_groups = [{"id": key, "label": label, "advanced": key in {"display", "variants", "victory"},
                             "fields": [self[name] for name in names]} for key, label, names in grouped if names]
        # Lists where one choice is picked, with an explanation under each
        # choice, and the start check boxes (16 December 2026).
        from .party_rules import FOG_LABELS, PRESS_LABELS, ruleset_info
        self.choice_list_fields = {"chat_press", "build_rule", "fog_mode", "start_triggers", "substitutes", "computer_level"}
        from .substitutes import LABELS as SUBSTITUTE_LABELS
        self.fields["substitutes"].widget.descriptions = {key: description for key, (_label, description) in SUBSTITUTE_LABELS.items()}
        self.fields["computer_level"].widget.descriptions = LEVEL_TEXTS
        self.fields["chat_press"].widget.descriptions = {key: description for key, (_label, description) in PRESS_LABELS.items()}
        self.fields["fog_mode"].widget.descriptions = {key: description for key, (_label, description) in FOG_LABELS.items() if key}
        self.fields["build_rule"].widget.descriptions = {key: ruleset_info({"variants": variants})["description"] for key, variants in (
            ("standard", {}), ("coring", {"coring": True}), ("imperial", {"coring": True, "imperial": True}),
            ("anywhere", {"build_anywhere": True}))}
        self.neutralization_impact = []
        if setup:
            for nation in setup.get("nations", []):
                self.neutralization_impact.append({"name": nation["name"],
                    "territories": sum(owner == nation["id"] for owner in setup.get("territories", {}).values()),
                    "sc": sum(owner == nation["id"] for owner in setup.get("supply_centers", {}).values()),
                    "homes": sum(owner == nation["id"] for owner in setup.get("homes", {}).values()),
                    "units": sum(unit["nation"] == nation["id"] for unit in setup.get("units", []))})

    @property
    def advanced_errors(self):
        return bool(self.non_field_errors()) or any(
            field.name in self.errors for group in self.rule_groups if group["advanced"] for field in group["fields"])

    def clean(self):
        data = super().clean()
        data["start_year"] = data.get("start_year") or self.initial.get("start_year") or 1901
        if data.get("public_spectators") and data.get("access") != "open":
            self.add_error("public_spectators", gettext('Et passordbeskyttet parti kan ikke åpnes for offentlige tilskuere.'))
        if data.get("access") == "password" and not data.get("party_password") and not self.password_exists:
            self.add_error("party_password", gettext('Skriv et partipassord før du åpner påmeldingen.'))
        deadline = data.get("registration_deadline")
        if deadline is not None and deadline <= timezone.now():
            self.add_error("registration_deadline", gettext('Påmeldingsfristen må ligge fram i tid. Du kan forlenge en utløpt frist.'))
        data["start_units_mode"] = data.get("start_units_mode") or "setup"
        data["start_units_hours"] = data.get("start_units_hours") or 48
        timers = {}
        for phase, (legacy, multiplier, default) in LEGACY.items():
            duration, unit = phase + "_duration", phase + "_unit"
            if duration in self.data or unit in self.data:
                amount, selected_unit = data.get(duration), data.get(unit)
                if amount is None:
                    self.add_error(duration, gettext('Velg varigheten, minst ett minutt.'))
                if not selected_unit:
                    self.add_error(unit, gettext('Velg minutter, timer eller dager.'))
                if amount is None or selected_unit not in UNITS:
                    continue
                seconds = amount * UNITS[selected_unit]
                if not 60 <= seconds <= 365 * 86400:
                    self.add_error(duration, gettext('Varigheten må være mellom ett minutt og 365 dager.'))
                    continue
                timers[phase] = seconds
                # Keep older integer columns readable without using them to
                # calculate a shorter modern timer's actual deadline.
                data[legacy] = max(1, (seconds + multiplier - 1) // multiplier)
            else:
                data[legacy] = data.get(legacy) or default
                timers[phase] = data[legacy] * multiplier
                data[duration] = data[legacy]
                data[unit] = "days" if phase == "movement" else "hours"
        data["timers"] = timers
        data["minimum_players"] = data.get("minimum_players") or 2
        data["unfilled_action"] = data.get("unfilled_action") or "wait"
        from .party_rules import START_TRIGGERS, start_mode_value, triggers_from
        if self.data.get("start_triggers_shown"):
            triggers = set(data.get("start_triggers") or [])
            if not triggers:
                self.add_error("start_triggers", gettext('Velg minst én måte partiet kan starte på.'))
                triggers = {"manual"}
        else:
            # An older caller sends one choice; the organiser could then
            # always start by hand as well.
            legacy = str(self.data.get("start_mode") or "manual")
            if legacy not in {"manual", "full", "at", "full+at"}:
                self.add_error(None, gettext('Velg når partiet skal starte.'))
                legacy = "manual"
            triggers = triggers_from(legacy)
        data["start_triggers"] = [trigger for trigger in START_TRIGGERS if trigger in triggers]
        data["start_triggers_shown"] = "1"
        data["start_mode"] = start_mode_value(triggers)
        computer = bool(data.get("computer_players"))
        data["computer_level"] = data.get("computer_level") or DEFAULT_LEVEL
        if computer:
            from .computer_seats import fog_problem
            if self.setup and len(self.setup.get("nations", [])) < 3:
                self.add_error("computer_players", gettext('Startoppsettet har bare to land, og minst to spillere må være med. Da blir det ingen plass til datamaskinen. Vil du spille alene, kan du bruke «Øv mot datamaskinen».'))
            elif data.get("fog_mode"):
                self.add_error("computer_players", fog_problem())
            elif not triggers & {"manual", "at"}:
                self.add_error("computer_players", gettext('Datamaskinen tar bare tomme plasser når arrangøren starter partiet eller ved påmeldingsfristen. Velg en av dem under «Når kan partiet starte?», eller slå av datamaskinen.'))
            computer = "computer_players" not in self.errors
        if computer and not data.get("confirm_neutralize"):
            # Free seats go to the computer, so nothing is made neutral, and an
            # unconfirmed choice must not count as confirmed later.
            data["unfilled_action"] = "wait"
        battles = bool(data.get("battles"))
        if battles:
            from .battles import fog_problem as battles_and_fog
            if not data.get("game_master"):
                self.add_error("battles", gettext('Bare en spilleder kan avgjøre slagene. Kryss av for at du vil være spilleder, eller slå av dette valget.'))
            elif data.get("fog_mode"):
                self.add_error("battles", battles_and_fog())
            battles = "battles" not in self.errors
        if "at" in triggers and data["unfilled_action"] == "neutralize" and not data.get("confirm_neutralize"):
            self.add_error("confirm_neutralize", gettext('Bekreft virkningen av nøytraliseringen før innstillingen lagres.'))
        if self.board and self.setup:
            from .party_rules import default_rules, validate_rules
            rules = default_rules(self.board, self.setup)
            rules["start_units"].update(mode=data["start_units_mode"], hours=data["start_units_hours"])
            rules["timers"] = timers
            rules["phase"] = {"early_finish": bool(data.get("early_finish"))}
            if data.get("inactivity_enabled") and not data.get("inactivity_rounds"):
                self.add_error("inactivity_rounds", gettext('Skriv hvor mange bevegelsesrunder på rad uten ordre som skal gi automatisk overgivelse.'))
            rules["inactivity"] = {"surrender_after": data.get("inactivity_rounds") if data.get("inactivity_enabled") else None}
            if data.get("commitment_minimum_enabled") and not data.get("commitment_minimum"):
                self.add_error("commitment_minimum", gettext('Skriv hvor mye engasjement som kreves, 1–100.'))
            rules["commitment"] = {"minimum": data.get("commitment_minimum") if data.get("commitment_minimum_enabled") else None}
            rules["game_master"] = {"enabled": bool(data.get("game_master"))}
            rules["battles"] = {"enabled": battles}
            # The Imperial rule set includes coring; coring alone is the
            # original "extra build centres" variant without takeovers.
            # The shown list always sends a choice; an empty value comes from
            # older saved drafts or callers that only know the checkboxes.
            rule = data.get("build_rule") or (
                "imperial" if data.get("imperial_rules") else "coring" if data.get("coring_enabled") else "standard")
            data["build_rule"] = rule
            data["imperial_rules"] = rule == "imperial"
            data["coring_enabled"] = rule in {"coring", "imperial"}
            rules["variants"] = {"coring": data["coring_enabled"], "imperial": data["imperial_rules"]}
            if rule == "anywhere":
                rules["variants"]["build_anywhere"] = True
            press = data.get("chat_press") or "full"
            data["chat_press"] = press
            # Without chat there is nothing to show anonymously.
            rules["chat"] = {"anonymous": bool(data.get("anonymous_chat")) and press != "none", "press": press}
            rules["start"] = {"organizer": "manual" in triggers}
            rules["fog"] = {"mode": data.get("fog_mode") or None}
            substitutes = data.get("substitutes") or ("open" if "substitutes" in self.data else "off")
            data["substitutes"] = substitutes
            rules["substitutes"] = {"mode": substitutes}
            rules["computer"] = {"enabled": computer, "level": data["computer_level"]}
            rules["auto"] = {"minimum": data["minimum_players"], "unfilled": data["unfilled_action"]}
            if self.data.get("rules_version"):
                rules["victory"] = {"sc": data.get("victory_sc_target") if data.get("victory_sc_enabled") else None,
                    "territories": data.get("victory_territories_target") if data.get("victory_territories_enabled") else None,
                    "full": bool(data.get("victory_full")), "movement_limit": data.get("victory_limit_target") if data.get("victory_limit_enabled") else None,
                    "surrender": bool(data.get("victory_surrender"))}
                for enabled, target in (("victory_sc_enabled", "victory_sc_target"), ("victory_territories_enabled", "victory_territories_target"), ("victory_limit_enabled", "victory_limit_target")):
                    if data.get(enabled) and not data.get(target):
                        self.add_error(target, gettext('Skriv en terskel for det valgte seierskravet.'))
            try:
                data["rules"] = validate_rules(rules, self.board, self.setup)
            except ValueError as error:
                self.add_error(None, str(error))
        return data


class JoinPartyForm(forms.Form):
    # The map on the admission page highlights the country chosen here.
    nation = forms.ChoiceField(label=gettext_lazy('Velg land'), required=False,
        widget=forms.Select(attrs={"data-join-nation-select": "true"}))
    party_password = forms.CharField(label=gettext_lazy('Partipassord'), required=False, max_length=128, strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "off", "data-party-password": "true"}))

    def __init__(self, *args, party, available_nations, password_verified=False, **kwargs):
        super().__init__(*args, **kwargs)
        # No country is preselected: the player picks one deliberately.
        self.fields["nation"].choices = [("", gettext_lazy('Velg et ledig land'))] + [
            (str(nation["id"]), nation["name"]) for nation in available_nations]
        if party.assignment == "random":
            self.fields.pop("nation")
        else:
            self.fields["nation"].required = True
        # A password game asks for the password once: either here, or earlier
        # to unlock the map (the session then holds a proof, never the password).
        if party.access == "open" or password_verified:
            self.fields.pop("party_password")
        else:
            self.fields["party_password"].required = True


class AdaptSetupForm(forms.Form):
    setup = forms.ModelChoiceField(label=gettext_lazy('Nytt startoppsett på samme låste kart'), queryset=StartSetup.objects.none(), empty_label=gettext_lazy('Velg et klart oppsett'))

    def __init__(self, *args, setups, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["setup"].queryset = setups
