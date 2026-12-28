"""Apply an explicitly confirmed multiple-region merge to a preview copy.

``merge_amphibious`` (21 December 2026) merges land and sea into one land
region that keeps its water drawn as water, like Denmark or Constantinople on
the classic board. See home/water_areas.py.

``merge_batch`` (27 December 2026) does many separate merges in one
calculation: the user collects groups of regions in a list, and the whole list
is applied, or nothing.
"""
import json

from django.utils.translation import gettext, gettext_lazy
from copy import deepcopy

from .geometry_repair import apply_operations
from .map_symbols import geometry_analysis, geometry_properties, json_copy
from shapely import STRtree

from .terrain import SHARED_BORDER_EPSILON, region_settings



def _selected_neighbors(shapes, selected):
	"""Which selected regions share a border, by the rule of the whole-map graph.

	Only the selection decides the merge order; measuring every border on a
	big map took a noticeable part of each merge.
	"""
	neighbors = {region_id: set() for region_id in selected}
	present = [region_id for region_id in selected if region_id in shapes and not shapes[region_id].is_empty]
	if not present:
		return neighbors
	tree = STRtree([shapes[region_id] for region_id in present])
	for index, region_id in enumerate(present):
		for other_index in tree.query(shapes[region_id]):
			if int(other_index) <= index:
				continue
			other_id = present[int(other_index)]
			if shapes[region_id].boundary.intersection(shapes[other_id].boundary).length > SHARED_BORDER_EPSILON:
				neighbors[region_id].add(other_id)
				neighbors[other_id].add(region_id)
	return neighbors


def _plan_merge(regions, analysis, operation):
	"""Check one merge against the copy as it is now. Nothing is changed here."""
	target_id = operation.get("target_id", "")
	sources = operation.get("source_ids", [])
	if not isinstance(sources, list) or not sources or len(sources) > 499 or any(not isinstance(source, str) for source in sources) or len(sources) != len(set(sources)):
		raise ValueError(gettext('Velg minst to forskjellige regioner og én målregion.'))
	if target_id not in regions or target_id in sources or any(source not in regions for source in sources):
		raise ValueError(gettext('Målregionen må være valgt, og kildene må være andre eksisterende regioner.'))
	selected = [target_id, *sources]
	kinds = {region_id: region_settings(regions[region_id])[0] for region_id in selected}
	target_kind = kinds[target_id]
	if "blocked" in kinds.values() and set(kinds.values()) != {"blocked"}:
		raise ValueError(gettext('Blokkerte områder kan bare slås sammen med andre blokkerte områder. Endre terrenget i steg 3 først hvis området skal åpnes.'))
	action = operation.get("action")
	if action not in {"merge_many", "attach_many", "merge_amphibious"}:
		raise ValueError(gettext('Ukjent handling for flervalg.'))
	if action == "attach_many" and len(set(kinds.values())) > 1:
		raise ValueError(gettext('Separate deler kan bare knyttes sammen når alle har samme terreng.'))
	amphibious = action == "merge_amphibious"
	water_ids = [region_id for region_id in sources if kinds[region_id] == "sea"] if amphibious else []
	if amphibious and (target_kind != "land" or not water_ids or not set(kinds.values()) <= {"land", "sea"}):
		raise ValueError(gettext('Velg minst én landregion og én sjøregion, og en landregion som målregion. Sjøen blir vann i landregionen.'))
	neighbors = _selected_neighbors(analysis.shapes, selected)
	ordered, reached = [], {target_id}
	remaining = set(sources)
	while remaining:
		connected = next((region_id for region_id in sources if region_id in remaining and neighbors.get(region_id, set()) & reached), None)
		if connected is None:
			if action in {"merge_many", "merge_amphibious"}:
				raise ValueError(gettext('De valgte regionene henger ikke sammen gjennom felles grenser. Bruk «Knytt sammen separate deler» for regioner som ikke grenser til hverandre.'))
			connected = next(region_id for region_id in sources if region_id in remaining)
		ordered.append(connected)
		reached.add(connected)
		remaining.remove(connected)
	name_resolution = operation.get("name_resolution")
	if name_resolution not in {"target", "custom"}:
		raise ValueError(gettext('Velg målregionens navn eller skriv et nytt navn før forhåndsvisning.'))
	name = regions[target_id]["name"] if name_resolution == "target" else operation.get("resolved_name", "").strip()
	if name_resolution == "custom" and (not name or len(name) > 100):
		raise ValueError(gettext('Skriv et nytt regionnavn på opptil 100 tegn.'))
	sc_resolution = operation.get("sc_resolution", "")
	if target_kind != "land":
		# Only land can hold a supply centre.
		sc_resolution = "none"
	if any(regions[region_id].get("supply_center") for region_id in selected) and not sc_resolution:
		raise ValueError(gettext('Velg hvilket SC som beholdes, eller velg å fjerne SC.'))
	sc_owner = target_id if sc_resolution in {"", "target"} else sc_resolution.removeprefix("region:")
	if sc_resolution != "none" and sc_owner not in selected:
		raise ValueError(gettext('SC må hentes fra en valgt region.'))
	keep_sc = sc_resolution != "none" and bool(regions[sc_owner].get("supply_center"))
	position = deepcopy(analysis.properties[sc_owner].get("sc_position")) if keep_sc else None
	land = [region_id for region_id in selected if kinds[region_id] == "land"]
	choices = {region_settings(regions[region_id])[1] for region_id in land} if target_kind == "land" else set()
	coast_resolution = operation.get("coast_resolution", "") if target_kind == "land" else ""
	valid_coast_resolutions = {"target", "auto", *["region:" + region_id for region_id in land]}
	if (coast_resolution and coast_resolution not in valid_coast_resolutions) or (len(choices) > 1 and coast_resolution not in valid_coast_resolutions):
		raise ValueError(gettext('Regionene har ulike kystoverstyringer. Velg hvilken overstyring målregionen skal beholde.'))
	coast_owner = target_id if coast_resolution in {"", "target"} else coast_resolution.removeprefix("region:")
	final_override = ("auto" if coast_resolution == "auto" else region_settings(regions[coast_owner])[1]) if target_kind == "land" else "auto"
	operations = []
	combined = analysis.shapes[target_id]
	for source_id in ordered:
		shared = combined.boundary.intersection(analysis.shapes[source_id].boundary).length
		operations.append({"action": "merge" if shared > 1e-7 else "attach", "source_id": source_id, "target_id": target_id,
			"name_resolution": "target", "sc_resolution": "target", "coast_resolution": "target"})
		combined = combined.union(analysis.shapes[source_id])
	return {"target_id": target_id, "ordered": ordered, "selected": selected, "operations": operations, "name": name,
		"keep_sc": keep_sc, "position": position, "target_kind": target_kind, "override": final_override,
		"water": [analysis.shapes[region_id] for region_id in water_ids], "mixed": len(set(kinds.values())) > 1,
		"lost_sc": target_kind != "land" and any(regions[region_id].get("supply_center") for region_id in selected)}


def _apply_merges(preview, plans):
	"""All planned merges in one calculation. The plans never share a region."""
	result = json_copy(preview)
	regions = {region["id"]: region for region in preview["map_data"]["regions"]}
	# The merged region keeps the target's terrain choice.
	choices = {region_id: plan for plan in plans for region_id in plan["selected"]}
	for region in result["map_data"]["regions"]:
		if plan := choices.get(region["id"]):
			region.update(region_kind=plan["target_kind"], coast_override=plan["override"])
	before_removed = len(result.get("removed_region_data", []))
	updated = apply_operations(result, [operation for plan in plans for operation in plan["operations"]], stop_on_conflict=True)
	if updated.get("conflicts"):
		# A multi-merge is atomic even if the last source has conflicting data.
		original = json_copy(preview)
		original["conflicts"] = updated["conflicts"]
		return original
	result = updated
	result["removed_region_data"][before_removed:] = [deepcopy(regions[source_id]) for plan in plans for source_id in plan["ordered"]]
	merged = {region["id"]: region for region in result["map_data"]["regions"]}
	for plan in plans:
		target_id, name = plan["target_id"], plan["name"]
		merged[target_id].update(name=name, supply_center=plan["keep_sc"], region_kind=plan["target_kind"], coast_override=plan["override"])
		properties = geometry_properties(result["geometry_data"], target_id)
		properties.pop("sc_position", None)
		if plan["position"]:
			properties["sc_position"] = plan["position"]
		result["warnings"].append((gettext('%(value1)s kilderegioner inngår i «%(name)s». Mål-ID %(target_id)s beholdes; valgt navn, SC og kystoverstyring er brukt.') % {'value1': len(plan["ordered"]), 'name': name, 'target_id': target_id}))
		if plan["water"]:
			result["warnings"].append(gettext('«%(name)s» er nå én amfibisk region: hærer og flåter kan bruke den, og vannet vises fortsatt som vann. Hav som bare møttes gjennom dette vannet, er ikke lenger naboer.') % {"name": name})
		elif plan["mixed"]:
			result["warnings"].append(gettext('Regionene hadde ulikt terreng. «%(name)s» får målregionens terreng; du kan endre det i steg 3.') % {"name": name})
		if plan["lost_sc"]:
			result["warnings"].append(gettext('Forsyningssenteret fjernes, fordi «%(target)s» ikke er land.') % {"target": name})
	water = [shape for plan in plans for shape in plan["water"]]
	if water:
		from shapely.ops import unary_union
		from .water_areas import clean, map_water, settle
		# The sea keeps its look: it is drawn as water inside the land region.
		layer = clean(unary_union([map_water(result["geometry_data"]), *water]))
		settle(result["geometry_data"], result["map_data"]["regions"], geometry_analysis(result["geometry_data"]).shapes, layer)
	return result


def merge_selected(preview, operation):
	regions = {region["id"]: region for region in preview["map_data"]["regions"]}
	return _apply_merges(preview, [_plan_merge(regions, geometry_analysis(preview["geometry_data"]), operation)])


# ---- Many merges from the list (27 December 2026) ---------------------------
MERGE_ACTIONS = ("merge_many", "attach_many", "merge_amphibious")
MERGE_TEXTS = ("name_resolution", "resolved_name", "sc_resolution", "coast_resolution")
MAX_MERGES = 250


def parse_merges(value):
	"""Validate the JSON list of merges sent by the list form."""
	try:
		items = json.loads(value) if isinstance(value, str) else value
	except ValueError as error:
		raise ValueError(gettext('Listen kunne ikke leses. Last siden på nytt.')) from error
	def text(item, key, longest=200):
		return isinstance(item.get(key, ""), str) and len(item.get(key, "")) <= longest
	if (not isinstance(items, list) or len(items) > MAX_MERGES
			or any(not isinstance(item, dict) or item.get("action") not in MERGE_ACTIONS or not text(item, "target_id") or not item.get("target_id")
				or not isinstance(item.get("source_ids"), list) or not 1 <= len(item["source_ids"]) <= 499
				or any(not isinstance(source, str) or not 0 < len(source) <= 200 for source in item["source_ids"])
				or not all(text(item, key, 300) for key in MERGE_TEXTS) for item in items)):
		raise ValueError(gettext('Listen over sammenslåinger er ugyldig. Tøm listen og legg inn valgene på nytt.'))
	seen = set()
	for item in items:
		members = [item["target_id"], *item["source_ids"]]
		if len(set(members)) != len(members) or seen & set(members):
			raise ValueError(gettext('En region kan bare stå i én sammenslåing i listen.'))
		seen.update(members)
	return [{"action": item["action"], "target_id": item["target_id"], "source_ids": list(item["source_ids"]),
		**{key: item.get(key, "") for key in MERGE_TEXTS}} for item in items]


def merge_batch(preview, merges):
	"""Apply a whole list of separate merges in one calculation, or none of them."""
	regions = {region["id"]: region for region in preview["map_data"]["regions"]}
	analysis = geometry_analysis(preview["geometry_data"])
	plans = []
	for item in merges:
		if any(region_id not in regions for region_id in (item["target_id"], *item["source_ids"])):
			raise ValueError(gettext('En region i listen finnes ikke lenger. Fjern sammenslåingen fra listen og prøv igjen.'))
		try:
			plans.append(_plan_merge(regions, analysis, item))
		except ValueError as error:
			raise ValueError(gettext('Ingenting i listen er endret. Sammenslåingen til «%(name)s» stoppet: %(message)s')
				% {"name": regions[item["target_id"]].get("name", item["target_id"]), "message": error}) from error
	return _apply_merges(preview, plans)
