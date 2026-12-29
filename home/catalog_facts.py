"""What a list must know about a map or setup, without opening the map.

The name other people see, the number of regions and the time of publication are
inside JSON values of up to several megabytes. The database unpacks the whole
value again for every expression that touches it, for every row, in every query.
A page of lists asks about every map several times, so it became slower with each
new map. It also became slower with each started game: how often a map is used was
found by opening the map of every game, once per map in the list. 60 setups and
100 started games took over six seconds (29 December 2026).

The answers are a few words. Each process keeps them together with the time the
map or setup was last changed: whatever changes a map or setup also changes
``updated_at``, and then its answers are read again.
"""
import threading
from collections import Counter
from datetime import timedelta
from uuid import UUID

from django.db.models import Case, CharField, F, Func, IntegerField, JSONField, Value, When
from django.db.models.fields.json import KeyTextTransform, KeyTransform
from django.db.models.functions import Coalesce
from django.utils import timezone

from .models import MapTemplate, Party, StartSetup

MANY = 20_000        # Start again from empty rather than grow for ever.
AT_A_TIME = 500      # Rows per question to the database.
# A clock can count in steps, so two changes right after each other may get the
# same time. What was changed this recently is used, but not kept.
SETTLED = timedelta(seconds=2)
_LOCK = threading.Lock()
_KNOWN = {"map": {}, "setup": {}}      # map or setup -> (last changed, its facts)
_ORIGINS = {"map": {}, "setup": {}}    # game -> the map or setup it was made from


class JsonArrayLength(Func):
    function = "JSON_ARRAY_LENGTH"
    output_field = IntegerField()

    def as_postgresql(self, compiler, connection, **extra_context):
        # PostgreSQL refuses the whole list for one value that is not an array.
        value, params = compiler.compile(self.source_expressions[0])
        return f"CASE WHEN JSONB_TYPEOF({value}) = 'array' THEN JSONB_ARRAY_LENGTH({value}) END", (*params, *params)


def _keep(store, fresh):
    with _LOCK:
        if len(store) + len(fresh) > MANY:
            store.clear()
        store.update(fresh)


def _length(key, value):
    return Coalesce(JsonArrayLength(KeyTransform(key, value)), Value(0))


def _published(field):
    return Coalesce(KeyTransform(field, "published_data"), F(field), output_field=JSONField())


def _read(kind, wanted):
    """{pk: (last changed, facts)} straight from the database.

    ``own`` is what the owner sees (the draft), ``public`` what everybody else
    sees. A published name or description is None when it is the same as the
    ordinary column, which is nearly always.
    """
    board = "map_data" if kind == "map" else "map_rules"
    rows = (MapTemplate if kind == "map" else StartSetup).objects.order_by().alias(_board=_published(board)).annotate(
        _name=KeyTextTransform("name", "published_data"), _description=KeyTextTransform("description", "published_data"),
        _published_at=KeyTextTransform("published_at", "published_data"),
        _public_regions=_length("regions", "_board"), _own_regions=_length("regions", board))
    names = ["pk", "updated_at", "name", "description", "_name", "_description", "_published_at", "_public_regions", "_own_regions", "_version"]
    if kind == "map":
        rows = rows.annotate(_version=KeyTextTransform("version", KeyTransform("map_data", "published_data")))
    else:
        rows = rows.alias(_seats=_published("setup_data")).annotate(_version=KeyTextTransform("revision", "published_data"),
            _public_players=_length("nations", "_seats"), _own_players=_length("nations", "setup_data"))
        names += ["_public_players", "_own_players"]
    found = {}
    for start in range(0, len(wanted), AT_A_TIME):
        for row in rows.filter(pk__in=wanted[start:start + AT_A_TIME]).values(*names):
            found[row["pk"]] = (row["updated_at"], {
                "name": row["_name"] if row["_name"] != row["name"] else None,
                "description": row["_description"] if row["_description"] != row["description"] else None,
                "published_at": row["_published_at"], "public_version": row["_version"],
                "own": {"regions": row["_own_regions"], "players": row.get("_own_players", 0)},
                "public": {"regions": row["_public_regions"], "players": row.get("_public_players", 0)}})
    return found


def facts_of(kind, rows):
    """{pk: facts} for rows of (pk, last changed). Only what is new or changed is read."""
    store = _KNOWN[kind]
    with _LOCK:
        found = {pk: store[pk][1] for pk, changed in rows if pk in store and store[pk][0] == changed}
    missing = [pk for pk, _ in rows if pk not in found]
    if missing:
        fresh = _read(kind, missing)
        settled = timezone.now() - SETTLED
        _keep(store, {pk: row for pk, row in fresh.items() if row[0] < settled})
        found.update((pk, facts) for pk, (_, facts) in fresh.items())
    return found


class Seen:
    """What one person sees of the maps or setups in ``query``.

    Your own work is shown as it is now, everything else as it was published.
    The values go into the list's SQL, so the database still does the
    searching, sorting and paging.
    """
    def __init__(self, kind, query, user):
        rows = list(query.order_by().values_list("pk", "updated_at", "owner_id", "is_builtin"))
        facts = facts_of(kind, [row[:2] for row in rows])
        self.rows = {}
        for pk, _, owner, builtin in rows:
            if pk in facts:   # Else deleted in this very moment.
                own = bool(user.is_authenticated and owner == user.pk and not builtin)
                self.rows[pk] = own, facts[pk]

    def numbers(self, what):
        return {pk: facts["own" if own else "public"][what] for pk, (own, facts) in self.rows.items()}

    def number(self, what):
        return each_row(self.numbers(what), Value(0), IntegerField())

    def text(self, field):
        """The name or description: the ordinary column, except where others see an older one."""
        return each_row({pk: facts[field] for pk, (own, facts) in self.rows.items() if not own and facts[field] is not None},
                        F(field), CharField())

    def published_at(self, otherwise):
        return each_row({pk: facts["published_at"] for pk, (_, facts) in self.rows.items() if facts["published_at"] is not None},
                        otherwise, CharField())


def each_row(values, default, output_field):
    """SQL for a value per row that this process already knows: {pk: value}."""
    groups = {}
    for pk, value in values.items():
        groups.setdefault(value, []).append(pk)
    if not groups:
        return default
    return Case(*(When(pk__in=group, then=Value(value)) for value, group in groups.items()), default=default, output_field=output_field)


def _identity(text):
    try:
        return UUID(text)   # Written with or without dashes.
    except (TypeError, ValueError, AttributeError):
        return text


def _origins(kind, games):
    """What each of these games was made from. A game is looked up once.

    A game's map never changes, but its setup can until the game starts: ask
    about setups only for started games.
    """
    store, games = _ORIGINS[kind], list(games.order_by().values_list("pk", flat=True))
    with _LOCK:
        found = {pk: store[pk] for pk in games if pk in store}
    missing = [pk for pk in games if pk not in found]
    if missing:
        rows = Party.objects.order_by().annotate(_origin=KeyTextTransform("id", "map_snapshot" if kind == "map" else "setup_rules"))
        fresh = {}
        for start in range(0, len(missing), AT_A_TIME):
            fresh.update((pk, _identity(origin)) for pk, origin in
                         rows.filter(pk__in=missing[start:start + AT_A_TIME]).values_list("pk", "_origin"))
        _keep(store, fresh)
        found.update(fresh)
    return found.values()


def usage(kind):
    """{pk: how many games were started from it}. Test games and waiting games do not count."""
    return Counter(_origins(kind, Party.objects.filter(is_test=False, started_at__isnull=False)))


def games_on_map(map_id):
    """How many games of any sort have a locked copy of this map."""
    return Counter(_origins("map", Party.objects.all()))[_identity(map_id)]
