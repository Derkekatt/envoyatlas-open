"""Shared access, SQL discovery and bounded previews for maps and setups."""
from django.utils.translation import gettext, gettext_lazy
from copy import deepcopy

from django.core.paginator import Paginator
from django.db.models import (BooleanField, Case, CharField, Count, Exists, F, IntegerField,
                              JSONField, OuterRef, Q, Subquery, Value, When)
from django.db.models.fields.json import KeyTransform
from django.db.models.functions import Cast, Coalesce, NullIf
from django.urls import reverse
from django.utils.dateparse import parse_datetime

from .catalog_facts import JsonArrayLength, Seen, each_row, facts_of, usage  # noqa: F401 (JsonArrayLength: party_catalog)
from .map_access import available_maps, can_edit_map, local_workshop
from .models import MapTemplate, MapVersion, StartSetup
from .catalog_models import CatalogReaction


# The columns that hold whole maps, up to several megabytes each. A list never
# needs them: it shows a name and a stored preview.
MAP_JSON = ("map_data", "geometry_data", "published_data", "editor_state")
SETUP_JSON = ("map_rules", "map_geometry", "published_data", "setup_data")


def _with_source_maps(setups):
    """The owner and the source map of each setup, but not the map itself.

    A setup has its own locked copy of the map. Fetching the source maps whole
    for every setup in a list used 110-220 MB per visit, and two visits at the
    same time were enough to stop the site (27 December 2026).
    """
    return setups.select_related("owner", "map_template").defer(*("map_template__" + name for name in MAP_JSON))


def available_setups(user):
    if not user.is_authenticated:
        return StartSetup.objects.none()
    from .moderation_service import public_content_queryset
    public = public_content_queryset(StartSetup.objects.filter(Q(is_shared=True) | Q(is_builtin=True)), "setup")
    choices = Q(pk__in=public.values("pk"))
    if user.is_authenticated:
        choices |= Q(owner=user)
    return _with_source_maps(StartSetup.objects.filter(choices, archived_at__isnull=True))


def setup_choices(user):
    """Setups for a list to choose from, the official ones first, without their maps.

    A visitor without an account sees the official setups; the names of
    everything else stay behind the login, as in the catalogue. ``_name`` is
    the published name of another creator's setup.
    """
    query = available_setups(user)
    if not user.is_authenticated:
        from .moderation_service import public_content_queryset
        query = _with_source_maps(public_content_queryset(StartSetup.objects.filter(is_builtin=True, archived_at__isnull=True), "setup"))
    return query.defer(*SETUP_JSON).annotate(_name=Seen("setup", query, user).text("name")).order_by("-is_builtin", "_name", "pk")


def with_country_count(user, setups):
    return setups.annotate(_players=Seen("setup", setups, user).number("players"))


def chosen_setup(user, setups, setup_id):
    """One of ``setup_choices`` with its countries, still without the map."""
    if setup_id is None:
        return None
    return setups.annotate(_setup_data=_effective("setup_data", user)).filter(pk=setup_id).first()


def published_setup(setup):
    data = setup.published_data or {"name": setup.name, "description": setup.description,
        "map_name": setup.map_name, "map_rules": setup.map_rules, "map_geometry": setup.map_geometry,
        "setup_data": setup.setup_data, "revision": setup.revision}
    # The drawn map is large and nobody changes it in place: shared, not copied.
    return {key: value if key == "map_geometry" else deepcopy(value) for key, value in data.items()}


def owns_setup(user, setup):
    return bool(user.is_authenticated and setup.owner_id == user.pk and not setup.is_builtin)


def published_setup_view(user, setup):
    """Apply another creator's publication in memory; never save this view.

    Parties and setup choices use a published setup directly instead of making
    private copies. The owner's newer private edits are never exposed.
    """
    if setup is None or owns_setup(user, setup) or getattr(setup, "_catalog_publication", False):
        return setup
    public = published_setup(setup)
    setup.name = public.get("name", setup.name)
    setup.description = public.get("description", "")
    setup.map_name = public.get("map_name", setup.map_name)
    setup.map_rules = public["map_rules"]
    setup.map_geometry = public["map_geometry"]
    setup.setup_data = public["setup_data"]
    setup.revision = public.get("revision", setup.revision)
    setup._catalog_publication = True
    return setup


def public_name(user):
    return (getattr(getattr(user, "public_profile", None), "display_name", "") or
            getattr(user, "username", "") or gettext('Ukjent skaper'))


def copy_attribution(source):
    """Keep known public creator information; never infer missing provenance."""
    if source.attribution:
        return deepcopy(source.attribution)
    return {"creator": public_name(source.owner), "kind": "map" if isinstance(source, MapTemplate) else "setup",
            "source_id": str(source.pk)} if source.owner_id else {}


def _effective(field, user):
    """The owner's own value, or the published one. Opens the publication: for one row, not for a list."""
    public = Coalesce(KeyTransform(field, "published_data"), F(field), output_field=JSONField())
    if user.is_authenticated:
        return Case(When(Q(owner_id=user.pk) & Q(is_builtin=False), then=F(field)), default=public, output_field=JSONField())
    return public


def _newest_finished(map_field):
    return Subquery(MapVersion.objects.filter(map_template_id=OuterRef(map_field)).order_by("-version").values("version")[:1],
                    output_field=IntegerField())


def _accessible(request, kind, *, section_scope=None, archived=False):
    """What this person may see at all, before any search."""
    user = request.user
    if archived:
        model = MapTemplate if kind == "map" else StartSetup
        query = model.objects.filter(owner=user, archived_at__isnull=False) if user.is_authenticated else model.objects.none()
    else:
        query = available_maps(request) if kind == "map" else available_setups(user)
    if isinstance(section_scope, dict):
        return query.filter(**section_scope)
    if isinstance(section_scope, Q):
        return query.filter(section_scope)
    return query if section_scope is None else query.filter(pk__in=section_scope.values("pk"))


def catalog_queryset(request, kind, *, section_scope=None, seen=None):
    """No map is opened here; all discovery and slicing remain SQL.

    The heavy JSON stays in the database: cards use stored previews, and the few
    words a list needs about each map come from ``catalog_facts``. ``seen`` is
    for a caller that already has them.
    """
    if kind not in {"map", "setup"}:
        raise ValueError(gettext('Ukjent katalogtype.'))
    user, filters = request.user, catalog_filters(request, kind)
    archived = filters["status"] == "archived"
    query = _accessible(request, kind, section_scope=section_scope, archived=archived)
    if seen is None or archived:
        seen = Seen(kind, query, user)
    uses = {pk: count for pk, count in usage(kind).items() if pk in seen.rows} if seen.rows else {}
    reactions = CatalogReaction.objects.filter(kind=kind, target_id=OuterRef("pk"))
    likes = reactions.filter(liked=True).order_by().values("target_id").annotate(n=Count("pk")).values("n")
    query = query.defer(*(MAP_JSON if kind == "map" else SETUP_JSON)).select_related("owner__public_profile").alias(
        _description=seen.text("description"),
        _publisher=Coalesce(NullIf(F("owner__public_profile__display_name"), Value("")), F("owner__username"), Value(gettext('Eldre lokalt kart')))).annotate(
        _name=seen.text("name"),
        _usage=each_row(uses, Value(0), IntegerField()),
        _likes=Coalesce(Subquery(likes, output_field=IntegerField()), Value(0)),
        _liked=Exists(reactions.filter(user=user, liked=True)) if user.is_authenticated else Value(False, output_field=BooleanField()),
        _favorite=Exists(reactions.filter(user=user, favorite=True)) if user.is_authenticated else Value(False, output_field=BooleanField()))
    if kind == "map":
        query = query.annotate(_approved=Exists(MapVersion.objects.filter(map_template_id=OuterRef("pk"))),
                               _finished_version=_newest_finished("pk"))
    else:
        # Only for your own map: another creator's unpublished version is private.
        query = query.annotate(_finished_version=(Case(When(map_template__owner_id=user.pk, then=_newest_finished("map_template_id")),
            output_field=IntegerField()) if user.is_authenticated else Value(None, output_field=IntegerField())))
    # What only some searches and sort orders need.
    if filters["sort"].startswith("regions_") or any(filters[key] != "" for key in ("regions", "min_regions", "max_regions")):
        query = query.alias(_regions=seen.number("regions"))
    if filters["sort"].startswith("players_") or filters["players"] != "":
        query = query.alias(_players=seen.number("players"))
    if filters["sort"] in {"published", "updated"}:
        query = query.alias(_published=seen.published_at(Cast(F("created_at"), CharField())))
        query = query.alias(_updated=Case(When(Q(owner_id=user.pk) & Q(is_builtin=False), then=Cast(F("updated_at"), CharField())),
            default=F("_published"), output_field=CharField()) if user.is_authenticated else F("_published"))
    if filters["category"]:
        predicate = next(group[2] for group in catalog_groups(request, kind) if group[0] == filters["category"])
        query = query.filter(predicate)
    if filters["q"]:
        query = query.filter(Q(_name__icontains=filters["q"]) | Q(_description__icontains=filters["q"]) |
                             Q(_publisher__icontains=filters["q"]) | Q(attribution__creator__icontains=filters["q"]))
    if filters["creator"]:
        query = query.filter(Q(_publisher__icontains=filters["creator"]) | Q(attribution__creator__icontains=filters["creator"]))
    status = filters["status"]
    if status == "private":
        query = query.filter(is_shared=False, is_builtin=False)
    elif status in {"published", "shared"}:
        query = query.filter(is_shared=True)
    elif status == "official":
        query = query.filter(is_builtin=True)
    if filters["favorite"]:
        query = query.filter(_favorite=True)
    for field, lookup in (("regions", "exact"), ("min_regions", "gte"), ("max_regions", "lte")):
        if filters[field] != "":
            query = query.filter(**{"_regions__" + lookup: filters[field]})
    if kind == "setup" and filters["players"] != "":
        query = query.filter(_players=filters["players"])
    return query


SORT_OPTIONS = [("usage", gettext_lazy('Mest brukt')), ("likes", gettext_lazy('Flest likerklikk')), ("regions_desc", gettext_lazy('Flest regioner')),
    ("regions_asc", gettext_lazy('Færrest regioner')), ("players_desc", gettext_lazy('Flest spillbare land')), ("players_asc", gettext_lazy('Færrest spillbare land')),
    ("published", gettext_lazy('Nyligst publisert')), ("updated", gettext_lazy('Sist oppdatert')), ("name", gettext_lazy('Alfabetisk'))]


def catalog_filters(request, kind):
    query = request.GET
    filters = {key: query.get(key, "").strip()[:100] for key in ("q", "creator", "status")}
    for key in ("players", "regions", "min_regions", "max_regions"):
        value = query.get(key, "").strip()
        filters[key] = int(value) if value.isdecimal() and len(value) <= 6 else ""
    if filters["min_regions"] != "" and filters["max_regions"] != "" and filters["min_regions"] > filters["max_regions"]:
        filters["min_regions"], filters["max_regions"] = filters["max_regions"], filters["min_regions"]
    filters["favorite"] = query.get("favorite", query.get("favorites", "")) in {"yes", "1", "true"}
    category = query.get("category", "")
    filters["category"] = category if category in {"official", "mine", "favorites", "published"} else ""
    allowed = {key for key, _ in SORT_OPTIONS if kind == "setup" or not key.startswith("players_")}
    filters["sort"] = query.get("sort", "usage")
    if filters["sort"] not in allowed:
        filters["sort"] = "usage"
    return filters


def region_range_context(seen, filters):
    """Slider limits come only from accessible content, before its search filter."""
    ceiling = max(2, *seen.numbers("regions").values(), filters["min_regions"] or 0, filters["max_regions"] or 0)
    return {"catalog_region_limit": ceiling, "catalog_region_from": filters["min_regions"] or 1,
            "catalog_region_to": filters["max_regions"] or ceiling,
            "catalog_region_active": filters["min_regions"] != "" or filters["max_regions"] != ""}


def catalog_groups(request, kind):
    own = Q(owner=request.user) if request.user.is_authenticated else Q(pk__in=[])
    if kind == "map" and local_workshop(request):
        own |= Q(owner__isnull=True)
    return [("official", gettext('Offisielle kart') if kind == "map" else gettext('Offisielle startoppsett'), Q(is_builtin=True)),
            ("mine", gettext('Mine'), own & Q(is_builtin=False)),
            ("favorites", gettext('Mine favoritter'), Q(_favorite=True)),
            ("published", gettext('Publiserte av andre'), Q(is_shared=True, is_builtin=False) & ~own)]


def _ordered(query, sort):
    fields = {"usage": "-_usage", "likes": "-_likes", "regions_desc": "-_regions", "regions_asc": "_regions",
        "players_desc": "-_players", "players_asc": "_players", "published": "-_published", "updated": "-_updated", "name": "_name"}
    return query.order_by(fields[sort], "_name", "pk")


def _url(request, **changes):
    values = request.GET.copy()
    for key, value in changes.items():
        if value is None:
            values.pop(key, None)
        else:
            values[key] = str(value)
    encoded = values.urlencode()
    return request.path + ("?" + encoded if encoded else "")


def _card_scope(request, item):
    own = request.user.is_authenticated and item.owner_id == request.user.pk and not item.is_builtin
    return own, ("own" if own else "public")


def _card_stamp(item, own):
    """Content version of what this viewer sees; any change recomputes the card."""
    from .map_thumbnails import THUMBNAIL_VERSION
    if own:
        version = item.updated_at.isoformat()
    else:
        version = getattr(item, "_published_at", None)
        if version is None and "published_data" not in item.get_deferred_fields():
            version = (item.published_data or {}).get("published_at")
        version = version or item.updated_at.isoformat()
    return f"v{THUMBNAIL_VERSION}:{version}"


def _compute_card(kind, item, own, *, preview=True):
    """Heavy JSON is read only here, once per content version and scope."""
    public = (item.published_data or {}) if not own else {}
    if kind == "map":
        data = public.get("map_data", item.map_data)
        geometry = public.get("geometry_data", item.geometry_data)
        if not geometry:
            # The old demonstration map is drawn from its SVG template.
            from .map_symbols import render_geometry
            try:
                geometry = render_geometry(item)
            except Exception:
                geometry = {}
        setup_data = None
        card = {"region_count": len(data.get("regions", [])), "version": data.get("version", 1),
                "completed": public.get("completed") if public else None}
    else:
        data = public.get("map_rules", item.map_rules)
        geometry = public.get("map_geometry", item.map_geometry)
        setup_data = public.get("setup_data", item.setup_data)
        from .setup_service import publication_issues
        card = {"region_count": len(data.get("regions", [])), "version": public.get("revision", item.revision),
                "map_name": public.get("map_name", item.map_name), "map_version": data.get("version", 1),
                "player_count": len(setup_data.get("nations", [])),
                "ready": not publication_issues(setup_data, data)}
    card["preview"] = None
    if preview and geometry and geometry.get("arcs"):
        from .map_thumbnails import bounded_thumbnail
        try:
            card["preview"] = bounded_thumbnail(data, geometry, setup_data)
        except Exception:  # A broken old map must never break the catalogue.
            card["preview"] = None
    return card


def catalog_card_data(kind, item, own, *, cached=None):
    """Card numbers and simplified preview, stored per item and scope.

    ``cached`` is an optional {(id, scope): (stamp, data)} lookup prepared for a
    whole page, so a catalogue page does one preview query instead of one per card.
    """
    from django.db import DatabaseError, transaction
    from .catalog_models import CatalogPreview
    scope = "own" if own else "public"
    stamp = _card_stamp(item, own)
    key = (str(item.pk), scope)
    if cached is not None and key in cached:
        row = cached[key]
    else:
        try:
            row = CatalogPreview.objects.filter(kind=kind, target_id=item.pk, scope=scope).values_list("stamp", "data").first()
        except DatabaseError:
            row = None
    if row and row[0] == stamp:
        return row[1]
    data = _compute_card(kind, item, own)
    try:
        with transaction.atomic():
            CatalogPreview.objects.update_or_create(kind=kind, target_id=item.pk, scope=scope,
                                                    defaults={"stamp": stamp, "data": data})
    except DatabaseError:
        pass  # Stored by a parallel request, or the database is busy: show it anyway.
    if cached is not None:
        cached[key] = (stamp, data)
    return data


def prefetch_card_data(request, kind, items):
    from django.db import DatabaseError
    from .catalog_models import CatalogPreview
    wanted = {str(item.pk): _card_scope(request, item)[1] for item in items}
    if not wanted:
        return {}
    try:
        rows = CatalogPreview.objects.filter(kind=kind, target_id__in=list(wanted)).values_list("target_id", "scope", "stamp", "data")
        return {(str(target), scope): (stamp, data) for target, scope, stamp, data in rows if wanted.get(str(target)) == scope}
    except DatabaseError:
        return {}


def decorate_catalog_item(request, kind, item, *, preview=True, cached=None):
    own, _ = _card_scope(request, item)
    public = {}
    if "published_data" in item.get_deferred_fields():
        # From a list: the whole publication must stay in the database.
        facts = facts_of(kind, [(item.pk, item.updated_at)]).get(item.pk, {})
        item._published_at, item._public_version = facts.get("published_at"), facts.get("public_version")
        if not own:
            public = {key: facts[key] for key in ("name", "description", "published_at") if facts.get(key) is not None}
    elif not own:
        public = item.published_data
    item.catalog_name = public.get("name", item.name)
    item.catalog_description = public.get("description", item.description)
    item.catalog_owner = public_name(item.owner) if item.owner_id else gettext('Eldre lokalt kart')
    item.catalog_creator = item.attribution.get("creator", "") if isinstance(item.attribution, dict) else ""
    item.catalog_own = own
    item.catalog_status = gettext('Arkivert') if item.archived_at else gettext('Offisiell') if item.is_builtin else gettext('Publisert') if item.is_shared else gettext('Privat')
    item.catalog_usage, item.catalog_likes = getattr(item, "_usage", 0), getattr(item, "_likes", 0)
    item.catalog_liked, item.catalog_favorite = getattr(item, "_liked", False), getattr(item, "_favorite", False)
    item.catalog_detail_url = reverse("catalog_detail", kwargs={"kind": kind, "target_id": item.pk})
    item.catalog_reaction_url = reverse("catalog_reaction", kwargs={"kind": kind, "target_id": item.pk})
    item.catalog_official_url = reverse("catalog_official", kwargs={"kind": kind, "target_id": item.pk})
    item.catalog_may_official = bool(request.user.is_authenticated and request.user.is_active and
        request.user.is_superuser and item.archived_at is None and
        (item.owner_id == request.user.pk or item.is_shared or item.is_builtin))
    item.catalog_published_at = parse_datetime(public.get("published_at") or "") if not own else None
    item.catalog_updated_at = item.updated_at if own else item.catalog_published_at
    card = catalog_card_data(kind, item, own, cached=cached)
    item.catalog_preview = card.get("preview") if preview else None
    item.region_count = card.get("region_count", getattr(item, "_regions", 0))
    if kind == "map":
        item.catalog_version = card.get("version", 1)
        completed = card.get("completed")
        item.catalog_ready = completed if completed is not None else getattr(item, "_approved", False)
        item.can_edit_catalog = can_edit_map(request, item)
    else:
        item.catalog_map_name = card.get("map_name", item.map_name)
        item.catalog_version = card.get("version", item.revision)
        item.catalog_map_version = card.get("map_version", 1)
        item.player_count = card.get("player_count", getattr(item, "_players", 0))
        item.catalog_ready = card.get("ready", False)
        item.can_edit_catalog = own and item.archived_at is None
    _attach_versions(kind, item, own)
    return item


def _whole(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _attach_versions(kind, item, own):
    """What the owner should know: others may still see an older version.

    Your own card shows your own work, so its picture can be newer than what is
    published. ``catalog_unpublished_version`` is the newer version that is ready
    to publish, ``catalog_draft_newer`` says a map was changed after its newest
    finished version, and ``catalog_newer_map_version`` is a finished version of
    your own map that the setup does not use yet.
    """
    item.catalog_public_version = item.catalog_unpublished_version = item.catalog_newer_map_version = None
    item.catalog_finished_version, item.catalog_draft_newer = None, False
    if not own or item.archived_at is not None:
        return
    finished = _whole(getattr(item, "_finished_version", None))
    public = _whole(getattr(item, "_public_version", None)) if item.is_shared else None
    if kind == "map":
        ready = item.catalog_finished_version = finished
        item.catalog_draft_newer = bool(finished and (_whole(item.catalog_version) or 0) > finished)
    else:
        ready = item.revision
        if finished and finished > (_whole(item.catalog_map_version) or 0):
            item.catalog_newer_map_version = finished
    item.catalog_public_version = public
    if public and ready and ready > public:
        item.catalog_unpublished_version = ready


def attach_missing(item):
    """The list of what one of your own setups still lacks, for its detail page.

    Catalogue lists keep the heavy JSON in the database and only link here, so
    the setup and its map are loaded for one unfinished setup at a time."""
    from .setup_service import missing_overflow, publication_issues
    issues = publication_issues(item.setup_data, item.map_rules)
    item.catalog_missing = issues
    item.catalog_missing_more = missing_overflow(issues)
    item.catalog_ready = not issues
    return item


def catalog_context(request, kind, *, selector=None, section_scope=None):
    filters = catalog_filters(request, kind)
    seen = Seen(kind, _accessible(request, kind, section_scope=section_scope), request.user)
    query = catalog_queryset(request, kind, section_scope=section_scope, seen=seen)
    groups = catalog_groups(request, kind)
    sections = []
    selected_items = []
    legacy_tab = {"builtin": "official"}.get(request.GET.get("tab"), request.GET.get("tab"))
    for key, title, predicate in groups:
        if filters["category"] and key != filters["category"]:
            continue
        scoped = _ordered(query.filter(predicate), filters["sort"])
        count = scoped.count()
        page_key = "page_" + key
        page = None
        if page_key in request.GET:
            page = Paginator(scoped, 12).get_page(request.GET.get(page_key))
            rows = list(page.object_list)
        else:
            rows = list(scoped[:6])
        cards = prefetch_card_data(request, kind, rows)
        for item in rows:
            decorate_catalog_item(request, kind, item, cached=cards)
        more = _url(request, **{page_key: 1}) + "#catalog-" + key if count > 6 and page is None else ""
        sections.append({"key": key, "title": title, "description": {"official": gettext('Bare innhold uttrykkelig merket som offisielt av administrator.'),
            "favorites": gettext('Din private samling. Bruk stjernen på et kort for å legge til eller fjerne det.')}.get(key, ""),
            "items": rows, "count": count, "total_count": count, "more_url": more, "page": page,
            "previous_url": _url(request, **{page_key: page.previous_page_number()}) + "#catalog-" + key if page and page.has_previous() else "",
            "next_url": _url(request, **{page_key: page.next_page_number()}) + "#catalog-" + key if page and page.has_next() else ""})
        if not legacy_tab or key == legacy_tab:
            selected_items.extend(rows)
    popular = list(query.filter(_usage__gt=0).order_by("-_usage", "_name", "pk")[:6])
    cards = prefetch_card_data(request, kind, popular)
    for item in popular:
        decorate_catalog_item(request, kind, item, cached=cards)
    labels = {"q": gettext('Søk'), "creator": gettext('Utgiver'), "status": gettext('Status'), "players": gettext('Spillbare land'), "regions": gettext('Regioner'),
        "min_regions": gettext('Minst regioner'), "max_regions": gettext('Høyst regioner'), "favorite": gettext('Mine favoritter'), "category": gettext('Kategori')}
    # The address holds codes; show the words of the search form.
    words = {"favorite": {True: gettext('Ja')}, "category": {key: title for key, title, _ in groups},
             "status": {"official": gettext('Offisielle'), "published": gettext('Publiserte'), "shared": gettext('Publiserte'),
                        "private": gettext('Private'), "archived": gettext('Mine arkiverte')}}
    active = [{"label": labels[key], "value": words.get(key, {}).get(value, value)}
              for key, value in filters.items() if key in labels and value != "" and value is not False]
    clear = request.GET.copy()
    for key in [*filters, "favorites", "page_official", "page_mine", "page_favorites", "page_published", "tab"]:
        clear.pop(key, None)
    clear_url = request.path + ("?" + clear.urlencode() if clear else "")
    context = {"catalog_sections": sections, "catalog_popular": popular, "catalog_total": query.count(),
        "catalog_active_filters": active, "catalog_clear_url": clear_url, "catalog_selector": selector,
        "catalog_items": selected_items, "catalog_kind": kind, "catalog_tab": request.GET.get("tab", "mine"),
        "catalog_archived": filters["status"] == "archived", "catalog_sort_options": [{"value": key, "label": label} for key, label in SORT_OPTIONS if kind == "setup" or not key.startswith("players_")]}
    context.update({"catalog_" + key: value for key, value in filters.items()})
    context["catalog_query"] = filters["q"]
    context.update(region_range_context(seen, filters))
    return context
