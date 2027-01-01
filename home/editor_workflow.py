"""Saved navigation and ordinary edits for the existing map workshop."""
from django.utils.translation import gettext, gettext_lazy
from copy import deepcopy
import json
import math

from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_POST

from .map_symbols import geometry_analysis, geometry_properties, render_geometry, valid_position
from .models import MapTemplate
from .terrain import COAST_OVERRIDES, REGION_KINDS, recompute_terrain, region_settings, stale_sea_coasts
from .map_layout import VISUAL_FIELDS, apply_visual_change
from .blocked_regions import BlockedRegionReview, prepare_blocked_regions
from .desktop_versions import remember as remember_version


def import_ready(map_template):
	# Preserve access to older test maps and already accepted imported maps.
	return map_template.editor_state.get("import_accepted", bool(map_template.map_data.get("regions")))


def wizard_state(map_template):
	state = deepcopy(map_template.editor_state)
	state.setdefault("step", 2 if import_ready(map_template) else 1)
	state.setdefault("selected_region_id", "")
	state.setdefault("ui", {})
	return state


@require_POST
def wizard_save(request, map_id):
	try:
		payload = json.loads(request.body)
		if not isinstance(payload, dict):
			raise ValueError(gettext('Utkastet må inneholde et objekt.'))
		step = payload.get("step")
		if type(step) is not int or not 1 <= step <= 6:
			raise ValueError(gettext('Velg et steg fra 1 til 6.'))
		changes = payload.get("changes", [])
		# Large maps may rename many regions from the name table at once.
		if not isinstance(changes, list) or len(changes) > 5000:
			raise ValueError(gettext('Ugyldig liste med regionendringer.'))
		with transaction.atomic():
			map_template = get_object_or_404(MapTemplate.objects.select_for_update(), id=map_id)
			version = map_template.map_data.get("version", 1)
			if payload.get("revision") != version:
				return JsonResponse({"error": gettext('Kartet er endret i en annen fane eller et utkast. Arbeidet ditt er beholdt i denne siden; last inn den nyere versjonen før du overskriver noe.')}, status=409)
			if (step > 1 or changes) and not import_ready(map_template):
				raise ValueError(gettext('Godkjenn bildeimporten i steg 1 før du går videre.'))
			# On the PC: the map as it was, before the first change it gets
			# (only when it has no saved versions yet; home/desktop_versions.py).
			remember_version(map_template, "first")
			map_data = deepcopy(map_template.map_data)
			regions = {region["id"]: region for region in map_data.get("regions", [])}
			geometry = None
			analysis = None
			terrain_changed = False
			visual_changed = False
			coast_names_changed = any(isinstance(change, dict) and "coast_names" in change for change in changes)
			geometry_edited = False
			position_changes = []
			open_sea_changed = False
			for change in changes:
				if not isinstance(change, dict) or change.get("id") not in regions:
					raise ValueError(gettext('Endringen viser til en ukjent region.'))
				region = regions[change["id"]]
				kind, override = region_settings(region)
				if "name" in change:
					if not isinstance(change["name"], str) or len(change["name"].strip()) > 100:
						raise ValueError(gettext('Regionnavn kan ha opptil 100 tegn.'))
					# An unfinished name is allowed in a draft, never a final map.
					region["name"] = change["name"].strip()
				if "terrain" in change:
					if change["terrain"] not in {"land", "sea", "coast", "blocked"}:
						raise ValueError(gettext('Velg land, sjø, kyst eller blokkert område.'))
					region["terrain"] = change["terrain"]
					kind = change["terrain"] if change["terrain"] in {"sea", "blocked"} else "land"
					override = "coast" if change["terrain"] == "coast" else "inland" if change["terrain"] == "land" else override
					terrain_changed = True
				if "region_kind" in change:
					if change["region_kind"] not in REGION_KINDS:
						raise ValueError(gettext('Velg land, sjø eller blokkert område.'))
					kind = change["region_kind"]
					terrain_changed = True
				if "coast_override" in change:
					if change["coast_override"] not in COAST_OVERRIDES:
						raise ValueError(gettext('Velg Automatisk, Tving kyst eller Tving innland.'))
					override = change["coast_override"]
					terrain_changed = True
				if any(key in change for key in ("terrain", "region_kind", "coast_override")):
					region.update(region_kind=kind, coast_override=override)
				if "supply_center" in change:
					if type(change["supply_center"]) is not bool:
						raise ValueError(gettext('SC-valget må være av eller på.'))
					region["supply_center"] = change["supply_center"]
				if kind == "sea":
					region["supply_center"] = False
				if "open_sea" in change:
					from .open_sea import validate_open_sea
					config = validate_open_sea(change["open_sea"], "sea" if kind == "sea" else region.get("terrain"))
					if config:
						region["open_sea"] = config
					else:
						region.pop("open_sea", None)
					open_sea_changed = True
				if "open_land" in change:
					from .open_sea import LAND, validate_open_area
					config = validate_open_area(change["open_land"], LAND, kind)
					if config:
						region["open_land"] = config
					else:
						region.pop("open_land", None)
					open_sea_changed = True
				if kind == "land" and region.get("open_land"):
					# Each circle is its own space; the area itself cannot hold an SC.
					region["supply_center"] = False
				if "sc_position" in change or VISUAL_FIELDS & change.keys():
					position_changes.append(change)
					geometry_edited = True
					visual_changed = visual_changed or bool(VISUAL_FIELDS & change.keys())
			map_data = prepare_blocked_regions(map_template, map_data, confirmation_token=payload.get("blocked_confirmation_token", ""))
			state = wizard_state(map_template)
			# Maps saved before 14 December 2026 may keep fleet coasts on a
			# region that later became sea. The terrain pass removes them, so
			# the next ordinary save repairs such a map.
			terrain_changed = terrain_changed or bool(stale_sea_coasts(map_data))
			initialize_terrain = step == 3 and any("region_kind" not in region or "coast_override" not in region for region in map_data.get("regions", []))
			from .map_validation import coast_preparation_signature, prepare_coasts
			prepare_shores = terrain_changed or initialize_terrain or (step >= 3 and
				state.get("coast_preparation") != coast_preparation_signature(map_data, map_template.geometry_data))
			coast_proposals, coast_changes = [], []
			if prepare_shores or position_changes or coast_names_changed or open_sea_changed:
				geometry = render_geometry(map_template)
				analysis = geometry_analysis(geometry)
			if terrain_changed or initialize_terrain:
				map_data = recompute_terrain(map_data, geometry, analysis=analysis)
			for region in map_data.get("regions", []):
				# An ocean that becomes land or blocked loses its circles, and an
				# open land area that becomes sea or blocked loses its own.
				if region.get("open_sea") and region.get("terrain") != "sea":
					region.pop("open_sea", None)
					open_sea_changed = True
				if region.get("open_land") and region.get("terrain") not in {"land", "coast"}:
					region.pop("open_land", None)
					open_sea_changed = True
			if prepare_shores:
				from .connections import recompute_connections
				prepared = prepare_coasts(map_data, geometry, analysis=analysis)
				map_data, coast_proposals, coast_changes = prepared["map_data"], prepared["coast_proposals"], prepared["changes"]
				map_data = recompute_connections(map_data, geometry, analysis=analysis)
			# Prepare the final terrain/coast choices first. A mixed request may
			# place a new coast marker and reclassify the surrounding sea at once.
			regions = {region["id"]: region for region in map_data.get("regions", [])}
			for change in changes:
				if "coast_names" not in change:
					continue
				region = regions[change["id"]]
				if region.get("terrain") != "coast" or not region.get("coasts"):
					raise ValueError(gettext('Separate flåtekyster kan bare defineres for en kystregion.'))
				from .coast_names import validate_coast_names
				region["coast_names"] = validate_coast_names(region["coasts"], change["coast_names"])
			display = {}
			sea = None
			if visual_changed:
				from .coast_names import coast_display_context, snapshot_coast_metadata
				from shapely.ops import unary_union
				visual_geometry = snapshot_coast_metadata(map_data, geometry, analysis=analysis)
				display = coast_display_context(map_data, visual_geometry)
				sea = unary_union([analysis.shapes[item["id"]] for item in map_data["regions"]
					if item.get("terrain") == "sea" and item["id"] in analysis.shapes])
			for change in position_changes:
				region = regions[change["id"]]
				kind, _ = region_settings(region)
				properties = geometry_properties(geometry, region["id"])
				shape = analysis.shapes[region["id"]]
				if "sc_position" in change:
					position = change["sc_position"]
					if position is None:
						properties.pop("sc_position", None)
					else:
						if kind in {"sea", "blocked"} or not valid_position(shape, position):
							raise ValueError(gettext('SC må ligge inne i regionens land, utenfor sjø og hull.'))
						properties["sc_position"] = {"x": float(position["x"]), "y": float(position["y"])}
				if VISUAL_FIELDS & change.keys():
					from .map_layout import coast_land
					fleet_shape = coast_land(shape, shape.boundary.intersection(sea.boundary)) if not sea.is_empty else shape
					apply_visual_change(properties, change, shape, region, display.get(region["id"], {}), fleet_shape=fleet_shape,
						map_size=(geometry.get("width"), geometry.get("height")))
			if prepare_shores:
				state["coast_preparation"] = coast_preparation_signature(map_data,
					geometry if geometry_edited else map_template.geometry_data)
			selected = payload.get("selected_region_id", "")
			if not isinstance(selected, str) or (selected and selected not in regions):
				raise ValueError(gettext('Ukjent valgt region.'))
			state.update(step=step, selected_region_id=selected)
			ui = payload.get("ui", {})
			if not isinstance(ui, dict):
				raise ValueError(gettext('Ugyldige visningsvalg.'))
			for key in ("original_visible", "show_labels", "show_borders", "step2_multi_select"):
				if key in ui:
					if type(ui[key]) is not bool:
						raise ValueError(gettext('Ugyldig visningsvalg.'))
					state["ui"][key] = ui[key]
			for key, minimum, maximum in (("original_opacity", 0, 100), ("import_threshold", 1, 254), ("import_minimum_area", 1, 16_000_000), ("import_border_limit", 1, 128), ("geometry_threshold", 1, 254), ("geometry_minimum_area", 1, 16_000_000)):
				if key in ui:
					if type(ui[key]) is not int or not minimum <= ui[key] <= maximum:
						raise ValueError(gettext('Et visningsvalg er utenfor gyldig område.'))
					state["ui"][key] = ui[key]
			for key in ("geometry_smoothing", "import_detail_tolerance"):
				if key in ui:
					value = ui[key]
					if type(value) not in {int, float} or not math.isfinite(value) or not 0 <= value <= 2:
						raise ValueError(gettext('Grenseforenkling må være mellom 0 og 2 kartpiksler.'))
					state["ui"][key] = value
			if "import_playable_boundary" in ui:
				boundary = ui["import_playable_boundary"]
				if boundary is not None and (not isinstance(boundary, dict) or set(boundary) != {"x", "y", "width", "height"} or
					any(type(value) is not int for value in boundary.values()) or min(boundary["x"], boundary["y"]) < 0 or
					min(boundary["width"], boundary["height"]) < 1 or max(boundary.values()) > 8_000):
					raise ValueError(gettext('Angi et gyldig kartutsnitt med x, y, bredde og høyde i originale kartpiksler.'))
				state["ui"]["import_playable_boundary"] = deepcopy(boundary)
			if "step2_selection_mode" in ui:
				if ui["step2_selection_mode"] not in {"regions", "parts"}:
					raise ValueError(gettext('Velg hele regioner eller én øydel.'))
				state["ui"]["step2_selection_mode"] = ui["step2_selection_mode"]
			if "step2_selected_ids" in ui:
				ids = ui["step2_selected_ids"]
				if not isinstance(ids, list) or len(ids) > 500 or any(not isinstance(item, str) or item not in regions for item in ids):
					raise ValueError(gettext('Utvalget inneholder en ukjent region.'))
				state["ui"]["step2_selected_ids"] = list(dict.fromkeys(ids))
			if "step2_selected_part_id" in ui:
				part_id = ui["step2_selected_part_id"]
				if not isinstance(part_id, str) or len(part_id) > 200:
					raise ValueError(gettext('Ugyldig valgt øydel.'))
				state["ui"]["step2_selected_part_id"] = part_id
			fields = ["editor_state"]
			if map_data != map_template.map_data or (geometry_edited and geometry != map_template.geometry_data):
				map_data["version"] = version + 1
				map_template.map_data = map_data
				fields.extend(["map_data", "updated_at"])
				if geometry_edited:
					map_template.geometry_data = geometry
					fields.append("geometry_data")
			map_template.editor_state = state
			map_template.save(update_fields=fields)
			response = {"revision": map_template.map_data.get("version", 1), "step": step, "saved": True,
				"regions": [dict(id=region["id"], terrain=region["terrain"], supply_center=bool(region.get("supply_center")), region_kind=region_settings(region)[0], coast_override=region_settings(region)[1], coasts=region.get("coasts", []), coast_names=region.get("coast_names", {}), open_sea=region.get("open_sea"), open_land=region.get("open_land")) for region in map_template.map_data.get("regions", [])]}
			if prepare_shores or coast_names_changed:
				from .connection_views import connection_context
				response["graph"] = connection_context(map_template, geometry=geometry, analysis=analysis)
				response["coast_proposals"] = coast_proposals
				if coast_changes:
					response["repaired_coasts"] = coast_changes
			if visual_changed or prepare_shores or coast_names_changed or open_sea_changed:
				if geometry is None:
					geometry = render_geometry(map_template)
					analysis = geometry_analysis(geometry)
				from .map_layout_payload import visual_layout_payload
				response.update(visual_layout_payload(map_template.map_data, geometry, analysis=analysis))
			reply = JsonResponse(response)
		if "map_data" in fields:
			# On the PC: a version at most every five minutes while saving.
			remember_version(map_template, "auto")
		return reply
	except BlockedRegionReview as error:
		return JsonResponse(error.response(), status=409)
	except (ValueError, TypeError, KeyError) as error:
		return JsonResponse({"error": str(error)}, status=400)
