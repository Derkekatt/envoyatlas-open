"""Review destructive map-rule changes before blocking an existing region."""
from django.utils.translation import gettext, gettext_lazy
from copy import deepcopy
import hashlib
import json

from .terrain import region_settings


class BlockedRegionReview(ValueError):
    def __init__(self, review, token):
        self.review, self.token = review, token
        self.can_confirm = all(item["resolvable"] for row in review for item in row["items"])
        super().__init__(gettext('Kontroller berørte data før områdene blokkeres.') if self.can_confirm else
                         gettext('Blokkering krever at tilordnede data flyttes eller fjernes først. Kartet er ikke endret.'))

    def response(self):
        return {"error": str(self), "blocked_review": self.review,
                "blocked_confirmation_token": self.token, "can_confirm": self.can_confirm}


def _mentions(value, region_id):
    if isinstance(value, str):
        return value == region_id or value.startswith(region_id + "/")
    if isinstance(value, dict):
        return any(_mentions(key, region_id) or _mentions(item, region_id) for key, item in value.items())
    if isinstance(value, list):
        return any(_mentions(item, region_id) for item in value)
    return False


def _reference_fields(data, region_id):
    """Unknown references are conflicts, never assumed safe to delete."""
    ignored = {"schema_version", "id", "version", "regions", "connections", "connection_state",
               "geographic_neighbors", "neighbors"}
    fields = [key for key, value in data.items() if key not in ignored and _mentions(value, region_id)]
    standard = {"id", "name", "terrain", "region_kind", "coast_override", "supply_center", "coasts", "coast_names",
                "neighbors", "geographic_neighbors"}
    assigned = {"owner", "nation", "home", "home_nation", "home_center", "supply_center_owner", "unit", "units",
                "start_unit", "starting_units"}
    for region in data.get("regions", []):
        for key, value in region.items():
            if key not in standard and (_mentions(value, region_id) or region["id"] == region_id and key in assigned and value):
                fields.append(f"{region.get('name', region['id'])}.{key}")
    return fields


def prepare_blocked_regions(map_template, candidate, *, confirmation_token=""):
    """Return a reviewed copy; frozen setups/parties are never rewritten.

    The token covers the current map revision and every displayed conflict.
    A changed review cannot be approved by an earlier confirmation.
    """
    from .connections import archive_blocked_connections
    from .models import Party, StartSetup
    old = {region["id"]: region for region in map_template.map_data.get("regions", [])}
    pending = [region for region in candidate.get("regions", []) if region_settings(region)[0] == "blocked" and
               (region_settings(old.get(region["id"], region))[0] != "blocked" or region.get("supply_center") or region.get("coasts"))]
    if not pending:
        return candidate
    setups = list(StartSetup.objects.filter(map_template=map_template).order_by("id").values("name", "owner_id"))
    party_count = sum(str(party.map_snapshot.get("id")) == str(map_template.map_data.get("id"))
                      for party in Party.objects.only("map_snapshot"))
    state = candidate.get("connection_state", {})
    authored = state.get("authored_connections", [edge for edge in candidate.get("connections", [])
                                                if not edge.get("geometry_generated") and not edge.get("manual_override")])
    review = []
    for region in pending:
        region_id = region["id"]
        items = []
        def add(code, message, resolution, resolvable=True):
            items.append(dict(code=code, message=message, resolution=resolution, resolvable=resolvable))
        if region.get("supply_center"):
            add("supply_center", gettext('Regionen er et forsyningssenter.'), gettext('SC-status fjernes etter bekreftelse. Den lagrede markørplasseringen beholdes.'))
        if region.get("coasts") or region_id in state.get("coast_assignments", {}):
            add("coasts", gettext('Regionen har egne flåtekyster eller kysttilordninger.'), gettext('Kyst-ID-er, navn og tilordninger arkiveres og tas ut av den aktive grafen.'))
        edges = [edge for edge in [*authored, *state.get("overrides", [])] if
                 any(_mentions(edge.get(key), region_id) for key in ("from", "to"))]
        if edges:
            add("manual_connections", (gettext('%(value1)s lagrede forbindelser eller manuelle korrigeringer berøres.') % {'value1': len(edges)}),
                gettext('Disse arkiveres etter bekreftelse. De gjenopprettes ikke automatisk hvis regionen åpnes igjen.'))
        for field in _reference_fields(candidate, region_id):
            add("assigned_data", (gettext('Regionen brukes i kartdatafeltet «%(field)s».') % {'field': field}), gettext('Flytt eller fjern tilordningen før blokkering. Ingen tilordnede data slettes automatisk.'), False)
        if setups:
            own_names = [row["name"] for row in setups if row["owner_id"] == map_template.owner_id]
            description = ", ".join(f"«{name}»" for name in own_names[:5])
            add("frozen_setups", (gettext('%(value1)s startoppsett bruker en låst kartkopi') % {'value1': len(setups)}) + ((gettext(', blant annet %(description)s.') % {'description': description}) if description else "."),
                gettext('Oppsettene og deres land, SC og startenheter beholdes uendret på gammel kartversjon. Blokkeringen gjelder nye godkjente versjoner.'))
        if party_count:
            add("frozen_parties", (gettext('%(party_count)s partier eller testpartier bruker en låst kopi av kartet.') % {'party_count': party_count}), gettext('Disse partiene endres ikke.'))
        if items:
            review.append({"region_id": region_id, "name": region.get("name", region_id), "items": items})
    token = hashlib.sha256(json.dumps({"id": str(map_template.pk), "revision": map_template.map_data.get("version"),
                                     "review": review}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    if review and (confirmation_token != token or not all(item["resolvable"] for row in review for item in row["items"])):
        raise BlockedRegionReview(review, token)
    result = deepcopy(candidate)
    for region in pending:
        result = archive_blocked_connections(result, region["id"])
        current = next(item for item in result["regions"] if item["id"] == region["id"])
        archive = result["connection_state"]["blocked_archive"][region["id"]]
        archive["supply_center"] = bool(old[region["id"]].get("supply_center"))
        current["supply_center"] = False
    return result
