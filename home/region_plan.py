"""Apply a written list of strait fixes to a map, as the region editor would.

Made 21 December 2026 for the official maps on the server, where two seas
met through a narrow strait (the Baltic Sea and Skagerrak in Traditional
Europe, through Denmark). Each step does what the map author would do in
step 2: «Del regionen i to» across the strait, then «Slå sammen land og sjø
til én amfibisk region» with the strait piece and the land region.

The map then gets a new finished version (MapVersion). A published or
official map gets the new version as its publication, and the named start
setups are moved to it with home/setup_rebase.py. Parties keep the map they
locked when they were created; nothing here touches a party.

Run through ``manage.py apply_region_plan``. Without ``--apply`` everything
is rolled back and only the result is shown.
"""
import json
from copy import deepcopy

from django.db import transaction
from django.utils import timezone

from .geometry_repair import apply_operations, diagnose_and_repair
from .map_completion import complete_map
from .map_snapshots import snapshot_map
from .map_symbols import json_copy, render_geometry
from .models import MapTemplate, StartSetup
from .selection_actions import merge_selected
from .setup_rebase import carry_setup
from .terrain import recompute_terrain


class PlanError(ValueError):
    pass


# Plans checked on a copy of the map before use (21 December 2026). Lines are
# in map pixels. Traditional Europe: the Kattegat, the Great Belt and the top
# of the Øresund become water in Denmark, so the Baltic Sea no longer meets
# Skagerrak; the Bosporus, the Sea of Marmara and the Dardanelles become water
# in Constantinople, so the Aegean Sea no longer meets the Black Sea. On the
# copy, those two fleet connections were the only change.
#
# The plan names regions by ID, because the names differ between copies: the
# site's map had its spelling fixed on 9 December («Constantinople»), while
# older copies still say «Constantinopel». The IDs and outlines are the same.
# Applied on the site on 21 December 2026 (version 93 → 95); do not run it again
# on that map.
KNOWN_PLANS = {
    "traditional-europe-straits": [
        # Baltic Sea → Denmark
        {"sea": "region-3fb336a3cbf4460c971a5af59d6e0e77", "land": "region-d359193c51d547fc8315695dbce2457d",
         "line": [[412, 244], [432, 244]]},
        # Aegean Sea → Constantinople
        {"sea": "region-500c35594aa343d491ec85f4d57711c8", "land": "region-311db0e5f9ef4e72ad2c9db41766136d",
         "line": [[594.6, 517.6], [597.6, 520.8]]},
    ],
}


def read_plan(text):
    """A list of steps: ``{"sea", "land", "line", "piece"}``; names or IDs."""
    if text in KNOWN_PLANS:
        return deepcopy(KNOWN_PLANS[text])
    steps = json.loads(text)
    if not isinstance(steps, list) or not steps:
        raise PlanError("Planen må være en ikke-tom JSON-liste.")
    for step in steps:
        if (not isinstance(step, dict) or not isinstance(step.get("sea"), str) or not isinstance(step.get("land"), str)
                or not isinstance(step.get("line"), list) or step.get("piece", "new") not in {"new", "kept"}):
            raise PlanError("Hvert steg trenger «sea», «land», «line» (punkter) og eventuelt «piece»: «new» eller «kept».")
    return steps


def _find(regions, value):
    matches = [region for region in regions if region["id"] == value] or [region for region in regions if region.get("name") == value]
    if len(matches) != 1:
        raise PlanError(f"Fant ikke én region med ID eller navn {value!r}.")
    return matches[0]


def apply_steps(map_data, geometry_data, steps):
    """Return the region-editor preview after all steps (nothing is saved)."""
    preview = diagnose_and_repair(map_data, geometry_data, smoothing=0, compute_terrain=True)
    for step in steps:
        sea = _find(preview["map_data"]["regions"], step["sea"])
        name = sea.get("name") or sea["id"]
        preview = apply_operations(preview, [{"action": "split_region", "source_id": sea["id"],
                                              "split_line": json.dumps(step["line"]),
                                              "split_name_1": name, "split_name_2": f"{name} (strait)"}])
        if preview.get("conflicts"):
            raise PlanError(f"Delingen av {name!r} ga konflikter: {preview['conflicts']}")
        split = preview["split_regions"][-1]
        water = split["target_id"] if step.get("piece", "new") == "new" else split["source_id"]
        land = _find(preview["map_data"]["regions"], step["land"])
        preview = merge_selected(preview, {"action": "merge_amphibious", "target_id": land["id"], "source_ids": [water],
                                           "name_resolution": "target", "sc_resolution": "target"})
        if preview.get("conflicts"):
            raise PlanError(f"Sammenslåingen med {step['land']!r} ga konflikter: {preview['conflicts']}")
    return preview


def edge_diff(old_rules, new_rules):
    """Connections that disappeared or appeared, with region names."""
    names = {region["id"]: region.get("name") or region["id"] for rules in (old_rules, new_rules) for region in rules.get("regions", [])}

    def label(location):
        base, _, coast = location.partition("/")
        return names.get(base, base) + (f"/{coast}" if coast else "")

    def edges(rules):
        return {(*sorted((label(edge["from"]), label(edge["to"]))), ",".join(sorted(edge["modes"]))) for edge in rules.get("connections", [])}
    before, after = edges(old_rules), edges(new_rules)
    return sorted(before - after), sorted(after - before)


def _publish_map(board, approved):
    public = board.published_data
    board.published_data = {"name": approved.name, "description": public.get("description", board.description),
                            "map_data": deepcopy(approved.map_data), "geometry_data": deepcopy(approved.geometry_data),
                            "completed": True, "published_at": timezone.now().isoformat(), "map_rules": deepcopy(approved.map_rules)}
    board.save(update_fields=["published_data", "updated_at"])


def _move_setup(setup, board, version, *, allow_drops):
    snapshot = snapshot_map(board, version=version)
    carried, report = carry_setup(setup.setup_data, setup.map_rules, snapshot["map_rules"])
    dropped = [item for item in report if not item.get("changed")]
    if dropped and not allow_drops:
        raise PlanError(f"Startoppsettet {setup.name!r} ville mistet: {dropped}. Bruk --allow-drops om det er greit.")
    setup.map_name, setup.map_rules, setup.map_geometry = snapshot["map_name"], snapshot["map_rules"], snapshot["map_geometry"]
    setup.setup_data, setup.revision = carried, setup.revision + 1
    fields = ["map_name", "map_rules", "map_geometry", "setup_data", "revision", "updated_at"]
    if setup.published_data and (setup.is_shared or setup.is_builtin):
        public = setup.published_data
        setup.published_data = {"name": public.get("name", setup.name), "description": public.get("description", setup.description),
                                "map_name": setup.map_name, "map_rules": deepcopy(setup.map_rules),
                                "map_geometry": deepcopy(setup.map_geometry), "setup_data": deepcopy(carried),
                                "revision": setup.revision, "published_at": timezone.now().isoformat()}
        fields.append("published_data")
    setup.save(update_fields=fields)
    return report


def run_plan(map_id, steps, setup_ids=(), *, apply=False, allow_drops=False):
    """Fix the map, publish the new version and move the setups; roll back unless ``apply``."""
    with transaction.atomic():
        board = MapTemplate.objects.select_for_update().get(pk=map_id, archived_at__isnull=True)
        latest = board.approved_versions.first()
        if latest is None or latest.version != board.map_data.get("version"):
            raise PlanError("Kartet har et uferdig utkast eller ingen ferdig versjon. Fullfør eller forkast utkastet først.")
        published = board.published_data if (board.is_shared or board.is_builtin) else {}
        if published and published.get("map_data", {}).get("version") != latest.version:
            raise PlanError("Den publiserte versjonen er ikke den siste ferdige versjonen. Kontroller kartet først.")
        setups = list(StartSetup.objects.select_for_update().filter(pk__in=list(setup_ids)))
        if len(setups) != len(set(setup_ids)):
            raise PlanError("Fant ikke alle startoppsettene.")
        for setup in setups:
            if setup.map_template_id != board.pk or setup.archived_at is not None:
                raise PlanError(f"Startoppsettet {setup.name!r} hører ikke til dette kartet, eller er arkivert.")
        preview = apply_steps(board.map_data, render_geometry(board), steps)
        if any("region_kind" not in region or "coast_override" not in region for region in preview["map_data"]["regions"]):
            data = recompute_terrain(preview["map_data"], preview["geometry_data"])
        else:
            data = json_copy(preview["map_data"])
        data["version"] = board.map_data.get("version", 1) + 1
        board.map_data, board.geometry_data = data, json_copy(preview["geometry_data"])
        board.save(update_fields=["map_data", "geometry_data", "updated_at"])
        board, _prepared, _geometry, _analysis = complete_map(board.pk, data["version"])
        approved = board.approved_versions.first()
        removed, added = edge_diff(latest.map_rules, approved.map_rules)
        if published:
            _publish_map(board, approved)
        reports = {str(setup.pk): {"name": setup.name, "changes": _move_setup(setup, board, approved.version, allow_drops=allow_drops)}
                   for setup in setups}
        summary = {"map": board.name, "from_version": latest.version, "to_version": approved.version,
                   "published": bool(published), "removed": removed, "added": added, "setups": reports,
                   "warnings": preview.get("warnings", []), "applied": apply}
        if not apply:
            transaction.set_rollback(True)
        return summary
