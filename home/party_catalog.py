"""Bounded discovery of real parties, respecting admission and spectator privacy."""
from django.utils.translation import gettext, gettext_lazy
from collections import OrderedDict
import threading
from django.core.paginator import Paginator
from django.db.models import Count, Exists, F, IntegerField, OuterRef, Q, Subquery, Value
from django.db.models.fields.json import KeyTransform
from django.db.models.functions import Cast, Coalesce, NullIf
from django.urls import reverse

from .catalog import JsonArrayLength, _url, catalog_filters
from .models import Party, PartyDraft, PartyParticipant
from .party_timing import duration_labels, phase_duration
from .profiles import party_is_anonymous, public_profile


SORTS = [("participants", gettext_lazy('Flest deltakere')), ("players_desc", gettext_lazy('Flest spillbare land')),
         ("players_asc", gettext_lazy('Færrest spillbare land')), ("regions_desc", gettext_lazy('Flest regioner')),
         ("regions_asc", gettext_lazy('Færrest regioner')), ("phase_asc", gettext_lazy('Kortest tid per fase')),
         ("phase_desc", gettext_lazy('Lengst tid per fase')), ("deadline", gettext_lazy('Påmeldingsfrist først')),
         ("updated", gettext_lazy('Sist oppdatert')), ("name", gettext_lazy('Alfabetisk'))]


def _true(path):
    return Q(**{path: True})


def _not_true(path):
    # A missing key (older parties) counts as off, like a stored false.
    return Q(**{path: False}) | Q(**{path + "__isnull": True})


def _computer_unused(unused):
    # A started party that had a player in every country (home/computer_seats.py).
    # The countries are only stored at the start.
    if unused:
        return Q(rules__computer__nations__isnull=False, rules__computer__nations__0__isnull=True)
    return Q(rules__computer__nations__isnull=True) | Q(rules__computer__nations__0__isnull=False)


# Filters on the party's settings (16 December 2026). Older parties without
# a stored choice count as the standard value: full press, ordinary build
# rules, no fog, the organiser may start and no game master.
SETTING_FILTERS = [
    ("chat", gettext_lazy('Chat'), [
        ("full", gettext_lazy('Full press'), Q(rules__chat__press="full") | Q(rules__chat__press__isnull=True)),
        ("private", gettext_lazy('Private press'), Q(rules__chat__press="private")),
        ("public", gettext_lazy('Public press'), Q(rules__chat__press="public")),
        ("none", gettext_lazy('No press (gunboat)'), Q(rules__chat__press="none"))]),
    ("build", gettext_lazy('Byggeregler'), [
        ("standard", gettext_lazy('Vanlig Diplomacy'), _not_true("rules__variants__coring") & _not_true("rules__variants__build_anywhere")),
        ("coring", gettext_lazy('Vanlig Diplomacy med coring'), _true("rules__variants__coring") & _not_true("rules__variants__imperial")),
        ("imperial", gettext_lazy('Imperial Diplomacy'), _true("rules__variants__imperial")),
        ("anywhere", gettext_lazy('Bygg hvor som helst'), _true("rules__variants__build_anywhere"))]),
    ("fog", gettext_lazy('Tåke i krigen'), [
        ("off", gettext_lazy('Av'), Q(rules__fog__mode__isnull=True) | Q(rules__fog__mode=None)),
        ("territory", gettext_lazy('Egne områder og naboene deres'), Q(rules__fog__mode="territory")),
        ("units", gettext_lazy('Bare rundt enhetene dine'), Q(rules__fog__mode="units"))]),
    ("computer", gettext_lazy('Datamaskinen'), [
        ("no", gettext_lazy('Bare mennesker'), _not_true("rules__computer__enabled") | _computer_unused(True)),
        ("yes", gettext_lazy('Datamaskinen kan være med'), _true("rules__computer__enabled") & _computer_unused(False))]),
    ("start", gettext_lazy('Start'), [
        ("manual", gettext_lazy('Arrangøren kan starte'), Q(start_mode="manual") | _true("rules__start__organizer") | Q(rules__start__organizer__isnull=True)),
        ("full", gettext_lazy('Automatisk når alle land har en spiller'), Q(start_mode__contains="full")),
        ("at", gettext_lazy('Automatisk ved påmeldingsfristen'), Q(start_mode__contains="at"))]),
    ("gm", gettext_lazy('Spilleder'), [
        ("yes", gettext_lazy('Med spilleder'), _true("rules__game_master__enabled")),
        ("no", gettext_lazy('Uten spilleder'), _not_true("rules__game_master__enabled"))]),
]
ACTIVE_STATUSES = ("waiting", "running")
ANONYMOUS_KEYS = ("anonymous", "anonymous_players", "hide_identities", "hide_player_identities")


def _decorate(request, party, *, spectator_only=False):
    own = request.user.is_authenticated and (party.owner_id == request.user.pk or party._member)
    watch = party.public_spectators and party.access == "open"
    party.catalog_name = party.name
    party.catalog_owner = public_profile(party.owner, party=party)["display_name"]
    if party_is_anonymous(party):
        party.catalog_owner = gettext('Skjult arrangør')
    party.catalog_own = own
    party.player_count, party.filled_count = len(party.setup_snapshot.get("nations", [])), party._participants
    party.free_count = max(0, party.player_count - party.filled_count)
    party.catalog_duration = max(1, int(phase_duration(party, "Movement").total_seconds()) // 60)
    party.catalog_duration_label = duration_labels(party)["movement"]
    # A running game with a country waiting for a substitute (home/substitutes.py).
    from .substitutes import open_nations
    names = {row["id"]: row.get("name", row["id"]) for row in party.setup_snapshot.get("nations", [])}
    party.catalog_open_nations = [names.get(nation, nation) for nation in open_nations(party)] if party.status == "running" else []
    seeking = bool(party.catalog_open_nations) and not own and not spectator_only
    party.catalog_seeking = seeking
    party.catalog_detail_url = reverse("spectator_detail" if spectator_only or (watch and not own and party.status != "waiting" and not seeking) else "party_lobby", kwargs={"party_id": party.pk})
    # An open game that still takes players shows its locked start map to
    # everyone who may join it (the admission page shows the same map).
    # Password games show it only after the password, on the admission page.
    party.catalog_can_view_map = own or watch or (party.status == "waiting" and party.access == "open") or (seeking and party.access == "open")
    # Rules are public lobby information; show them before anyone joins.
    from .party_rules import party_rules, ruleset_info, victory_short
    rules = party_rules(party)
    party.catalog_ruleset = ruleset_info(rules)["label"]
    party.catalog_start_units = gettext('spillerne velger enhetstype') if rules["start_units"]["mode"] == "players" else gettext('enheter fra startoppsettet')
    party.catalog_assignment = gettext('land fordeles tilfeldig') if party.assignment == "random" else gettext('du velger land')
    party.catalog_victory = victory_short(rules)
    from .computer_seats import computer_info
    party.catalog_computer = computer_info(party)
    party.catalog_game_master = bool(rules.get("game_master", {}).get("enabled"))
    from .battles import battles_info
    party.catalog_battles = battles_info(rules)
    party.catalog_commitment = rules.get("commitment", {}).get("minimum")
    from .party_rules import fog_info, press_info
    party.catalog_press = press_info(rules)["label"]
    party.catalog_fog = fog_info(rules)["label"] if rules.get("fog", {}).get("mode") else ""
    # Participant identities are never part of a card.
    party.catalog_preview = None
    if party.catalog_can_view_map:
        try:
            data = dict(party.setup_snapshot)
            from .fog import fog_active
            if party.status != "waiting" and not fog_active(party):
                data.update(territories=party.territories, supply_centers=party.position_data.get("supply_centers", {}),
                            units=[dict(unit, region=place) for place, unit in party.position_data.get("units", {}).items()])
            # Simplified, cached shapes: large maps also get a card preview.
            party.catalog_preview = party_thumbnail(party, data, game_view=party.status != "waiting")
        except Exception:  # A preview must never break the game list.
            party.catalog_preview = None
    return party


def party_catalog_context(request, *, spectator_only=False, mine_only=False):
    own = Q(owner=request.user) | Q(_member=True) if request.user.is_authenticated else Q(pk__in=[])
    public = Q(public_spectators=True, access="open") & ~Q(status="cancelled")
    # Discord games take players from their own server only, so they are not
    # offered to everyone here (spectators may still follow public ones).
    open_seats = Q(status="waiting", access="open") & ~Q(discord_game__server_only=True)
    # A running open game that waits for a substitute is offered like free seats.
    from .substitutes import seeking_q
    seeking = seeking_q() & Q(access="open")
    accessible = public if spectator_only or not request.user.is_authenticated else own | public | open_seats | seeking
    seats = PartyParticipant.objects.filter(party=OuterRef("pk"))
    counted = {"_member": Exists(seats.filter(user=request.user)) if request.user.is_authenticated else Value(False),
               "_participants": Coalesce(Subquery(seats.order_by().values("party").annotate(count=Count("pk")).values("count")), Value(0))}
    # Every game on the site goes through this query, a few times for each
    # page. So it only finds out which games to show, and never opens a map or
    # a setup unless somebody sorts or filters by what is in it. ``cards``
    # below then reads the few games on the page.
    query = Party.objects.annotate(**counted).filter(accessible, is_test=False).annotate(
        _publisher=Coalesce(NullIf(F("owner__public_profile__display_name"), Value("")), F("owner__username")),
        _minutes=Coalesce(Cast(F("rules__timers__movement"), IntegerField()) / Value(60), F("movement_days") * Value(1440)))
    if mine_only:
        query = query.filter(own)
    filters = catalog_filters(request, "setup")
    filters["category"] = filters["category"] if filters["category"] in {"mine", "published"} else ""
    if filters["status"] not in {"", "all", "waiting", "running", "finished", "cancelled"}:
        filters["status"] = ""
    if mine_only:
        filters["category"] = "mine"
    order = {"participants": "-_participants", "players_desc": "-_players", "players_asc": "_players",
             "regions_desc": "-_regions", "regions_asc": "_regions", "phase_asc": "_minutes", "phase_desc": "-_minutes",
             "deadline": "registration_deadline", "updated": "-updated_at", "name": "name"}
    sort = request.GET.get("sort", "updated" if mine_only else "participants")
    if sort not in order:
        sort = "participants"
    free = request.GET.get("free") == "yes"
    if "_players" in order[sort] or filters["players"] != "" or free:
        query = query.annotate(_players=Coalesce(JsonArrayLength(KeyTransform("nations", "setup_snapshot")), Value(0)))
    if "_regions" in order[sort] or any(filters[key] != "" for key in ("regions", "min_regions", "max_regions")):
        query = query.annotate(_regions=Coalesce(JsonArrayLength(KeyTransform("regions", "map_snapshot")), Value(0)))
    anonymous = Q()
    for key in ANONYMOUS_KEYS:
        anonymous |= Q(**{"rules__" + key: True}) | Q(**{"rules__privacy__" + key: True})
    hidden = Party.objects.filter(anonymous).values("pk")
    if filters["q"]:
        query = query.filter(Q(name__icontains=filters["q"]) | Q(description__icontains=filters["q"]) |
                             (Q(_publisher__icontains=filters["q"]) & ~Q(pk__in=hidden)))
    if filters["creator"]:
        query = query.exclude(pk__in=hidden).filter(_publisher__icontains=filters["creator"])
    status = filters["status"]
    if status in {"waiting", "running", "finished", "cancelled"}:
        query = query.filter(status=status)
    elif status != "all" and not mine_only:
        query = query.filter(status__in=["waiting", "running"])
    for key, expression in (("players", "_players"), ("regions", "_regions"), ("min_regions", "_regions__gte"), ("max_regions", "_regions__lte")):
        if filters[key] != "":
            query = query.filter(**{expression: filters[key]})
    spectators = request.GET.get("spectators", "")
    minimum = request.GET.get("min_participants", "")
    max_minutes = request.GET.get("max_minutes", "")
    if free:
        query = query.filter(Q(status="waiting", _participants__lt=F("_players")) | seeking)
    if spectators in {"yes", "no"}:
        query = query.filter(public_spectators=spectators == "yes")
    if minimum.isdecimal() and len(minimum) <= 6:
        query = query.filter(_participants__gte=int(minimum))
    if max_minutes.isdecimal() and len(max_minutes) <= 6:
        query = query.filter(_minutes__lte=int(max_minutes))
    setting_filters, setting_active = [], []
    for key, label, options in SETTING_FILTERS:
        selected = request.GET.get(key, "")
        chosen = next((option for option in options if option[0] == selected), None)
        if chosen:
            query = query.filter(chosen[2])
            setting_active.append({"label": str(label), "value": str(chosen[1])})
        setting_filters.append({"name": key, "label": str(label), "selected": selected if chosen else "",
                                "options": [{"value": value, "label": str(text)} for value, text, _condition in options]})
    groups = [("mine", gettext('Mine partier'), own, ""),
              ("published", gettext('Publiserte partier'), ~own, "")]
    if mine_only:
        # «Mine partier» keeps games still to be played apart from the ones
        # that are over, each with its own page of results.
        groups = [("active", gettext('Pågående partier'), Q(status__in=ACTIVE_STATUSES),
                   gettext('Partier som venter på start eller er i gang.')),
                  ("previous", gettext('Tidligere partier'), ~Q(status__in=ACTIVE_STATUSES),
                   gettext('Avsluttede og avlyste partier.'))]
    if filters["category"]:
        query = query.filter(own if filters["category"] == "mine" else ~own)
    sections = []
    for key, title, condition, description in groups:
        if filters["category"] and not mine_only and key != filters["category"]:
            continue
        rows = query.filter(condition).order_by(order[sort], "name", "pk").values_list("pk", flat=True)
        paginator = Paginator(rows, 12)
        count = paginator.count
        page_key = "page_" + key
        page = paginator.get_page(request.GET.get(page_key, 1)) if mine_only or page_key in request.GET else None
        items = list(page.object_list if page else rows[:6]) if count else []
        sections.append({"key": key, "title": title, "description": description, "items": items, "count": count, "page": page,
            "more_url": _url(request, **{page_key: 1}) + "#catalog-" + key if count > 6 and page is None else "",
            "previous_url": _url(request, **{page_key: page.previous_page_number()}) + "#catalog-" + key if page and page.has_previous() else "",
            "next_url": _url(request, **{page_key: page.next_page_number()}) + "#catalog-" + key if page and page.has_next() else ""})
    popular = [] if mine_only else list(query.filter(status__in=ACTIVE_STATUSES).order_by("-_participants", "name", "pk").values_list("pk", flat=True)[:6])
    # The drawn map (up to several megabytes a game) is only read the first
    # time a card is made, see party_thumbnail.
    games = Party.objects.defer("geometry_snapshot").select_related("owner__public_profile").annotate(**counted).in_bulk(
        {pk for chosen in (popular, *(section["items"] for section in sections)) for pk in chosen})
    cards = {pk: _decorate(request, party, spectator_only=spectator_only) for pk, party in games.items()}
    for section in sections:
        section["items"] = [cards[pk] for pk in section["items"] if pk in cards]
    popular = [cards[pk] for pk in popular if pk in cards]
    names = {"q": gettext('Søk'), "creator": gettext('Arrangør'), "category": gettext('Kategori'), "status": gettext('Status'), "players": gettext('Spillbare land'), "regions": gettext('Regioner'), "min_regions": gettext('Minst regioner'), "max_regions": gettext('Høyst regioner')}
    display_values = {"status": {"all": gettext('Alle statuser'), "waiting": gettext('Venter på spillere'),
        "running": gettext('Pågående'), "finished": gettext('Avsluttet'), "cancelled": gettext('Avlyst')},
        "category": {"mine": gettext('Mine partier'), "published": gettext('Publiserte partier')}}
    active = [{"label": names[key], "value": display_values.get(key, {}).get(value, value)} for key, value in filters.items()
              if key in names and value != "" and not (mine_only and key == "category")]
    spectator_label = {"yes": gettext('Offentlige tilskuere'), "no": gettext('Ingen offentlig tilskuertilgang')}.get(spectators, "")
    active.extend({"label": label, "value": value} for label, value in [(gettext('Ledige plasser'), gettext('Ja') if free else ""), (gettext('Tilskuertilgang'), spectator_label), (gettext('Minst deltakere'), minimum), (gettext('Frist høyst minutter'), max_minutes)] if value)
    active.extend(setting_active)
    clear = request.GET.copy()
    for key in [*filters, "free", "spectators", "min_participants", "max_minutes", *(name for name, _label, _options in SETTING_FILTERS),
                "page_official", "page_mine", "page_published", "page_active", "page_previous"]:
        clear.pop(key, None)
    context = {"catalog_kind": "party", "catalog_sections": sections, "catalog_popular": popular,
        "catalog_total": sum(section["count"] for section in sections), "catalog_active_filters": active,
        "catalog_clear_url": request.path + ("?" + clear.urlencode() if clear else ""),
        "catalog_sort_options": [{"value": key, "label": label} for key, label in SORTS],
        "catalog_sort": sort, "catalog_free": free, "catalog_spectators": spectators,
        "catalog_min_participants": minimum, "catalog_max_minutes": max_minutes,
        "catalog_query": filters["q"], "parties": [party for section in sections for party in section["items"]], "spectator_only": spectator_only,
        "catalog_mine_only": mine_only, "own_only": mine_only,
        "catalog_setting_filters": setting_filters, "catalog_settings_active": bool(setting_active)}
    context.update({"catalog_" + key: value for key, value in filters.items() if key != "sort"})
    return context


def party_draft_context(request):
    drafts = PartyDraft.objects.filter(owner=request.user).exclude(settings_data__has_key="_opened_party_id").order_by("-updated_at", "pk")
    draft_page = Paginator(drafts, 12).get_page(request.GET.get("page_drafts", 1))
    draft_rows = list(draft_page.object_list)
    for draft in draft_rows:
        draft.display_step = max(1, min(3, draft.step - 1))
    return {"drafts": draft_rows,
        "drafts_previous": _url(request, page_drafts=draft_page.previous_page_number()) if draft_page.has_previous() else "",
        "drafts_next": _url(request, page_drafts=draft_page.next_page_number()) if draft_page.has_next() else ""}


# Game cards: the simplified shapes of a party's map, kept per process.
_PARTY_BASES = OrderedDict()
_PARTY_LOCK = threading.Lock()


def party_thumbnail(party, data, *, game_view=False):
    """A started game's card: stored simplified shapes, current colours.

    The shapes are part of the party map's stored layout (stored_layout.py,
    15 December 2026), so no web process computes them. In a web request a
    huge map that the map worker has not drawn yet raises LayoutPending; the
    card is then shown without a map until it is ready.
    """
    from .party_views import region_colours
    from .stored_layout import static_layout
    key = str(party.pk)
    with _PARTY_LOCK:
        base = _PARTY_BASES.get(key)
        if base is not None:
            _PARTY_BASES.move_to_end(key)
    if base is None:
        # A party's map and geometry snapshots never change after creation.
        base = static_layout(party.map_snapshot, party.geometry_snapshot)["card"]
        with _PARTY_LOCK:
            _PARTY_BASES[key] = base
            while len(_PARTY_BASES) > 64:
                _PARTY_BASES.popitem(last=False)
    if base is None:
        return None
    colours = region_colours(party.map_snapshot.get("regions", []), data, game_view=game_view)
    rows = []
    for row in base["regions"]:
        entry = colours.get(row["id"], {})
        rows.append(dict(row, fill=entry.get("fill", row["fill"]), sc_fill=entry.get("sc_color", "#fff")))
    return dict(base, regions=rows)
