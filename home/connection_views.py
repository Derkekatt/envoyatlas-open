"""Inspect and edit direct movement on the map template, before any setup."""
import re
from django.utils.translation import gettext, gettext_lazy
from copy import deepcopy
import json

from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_GET

from .compression import compressed_page
from .desktop_versions import remember as remember_version
from .map_symbols import geometry_analysis, render_geometry
from .models import MapTemplate


def graph_is_saved(map_data, graph):
	def edges(connections):
		return {(min(edge["from"], edge["to"]), max(edge["from"], edge["to"]), mode)
			for edge in connections for mode in edge.get("modes", [])}
	try:
		return bool(map_data.get("connection_state", {}).get("schema_version")) and edges(map_data.get("connections", [])) == edges(graph.get("connections", []))
	except (KeyError, TypeError, AttributeError):
		return False


def connection_context(map_template, *, map_data=None, geometry=None, analysis=None):
	from .connections import map_connection_context
	geometry = geometry if geometry is not None else render_geometry(map_template)
	analysis = analysis if analysis is not None else geometry_analysis(geometry)
	graph = map_connection_context(map_data if map_data is not None else map_template.map_data, geometry, analysis=analysis)
	from .godip_export import validate_export_geometry
	try:
		validate_export_geometry(map_data if map_data is not None else map_template.map_data, geometry, analysis=analysis)
	except ValueError as error:
		graph["export_ready"] = False
		graph["export_errors"] = [str(error)]
	else:
		graph["export_errors"] = []
	graph["saved"] = graph_is_saved(map_data if map_data is not None else map_template.map_data, graph)
	if not graph["saved"]:
		graph["export_ready"] = False
		graph["export_errors"].append(gettext('Lagre forbindelsesforslagene med omberegning før eksport. Eksporten må høre til den lagrede kartversjonen.'))
	graph["export_url"] = reverse("godip_export", kwargs={"map_id": map_template.id})
	# Display copy only: shore outlines without trailing zeros ("655,162"
	# instead of "655.000000,162.000000"). Stored rules keep their format.
	for region in graph.get("regions", []):
		for component in region.get("coast_components", []):
			if isinstance(component.get("path"), str):
				component["path"] = compact_path(component["path"])
	return graph


_TRAILING_ZEROS = re.compile(r"(\d)\.(\d*?)0+(?=[^\d]|$)")


def compact_path(path):
	return _TRAILING_ZEROS.sub(lambda match: match.group(1) + ("." + match.group(2) if match.group(2) else ""), path)


@require_http_methods(["GET", "POST"])
@compressed_page
def map_connections(request, map_id):
	if request.method == "GET":
		map_template = get_object_or_404(MapTemplate, id=map_id)
		return JsonResponse({"revision": map_template.map_data.get("version", 1), "graph": connection_context(map_template)})
	try:
		payload = json.loads(request.body)
		if not isinstance(payload, dict):
			raise ValueError(gettext('Forbindelsesvalget må være et objekt.'))
		with transaction.atomic():
			map_template = get_object_or_404(MapTemplate.objects.select_for_update(), id=map_id)
			version = map_template.map_data.get("version", 1)
			if type(payload.get("revision")) is not int or payload["revision"] != version:
				return JsonResponse({"error": gettext('Kartet er endret. Last inn nyere data før du lagrer forbindelser; redigeringene i denne siden er beholdt.')}, status=409)
			from .connections import recompute_connections, set_connection_override, set_region_coasts
			geometry = render_geometry(map_template)
			original_geometry = geometry
			analysis = geometry_analysis(geometry)
			data = deepcopy(map_template.map_data)
			action = payload.get("action")
			merge = None
			if action in {"preview_coast_merge", "merge_coasts"}:
				from .coast_merge import plan_coast_merge, verify_merge_token
				from .map_layout_payload import visual_layout_payload
				merge = plan_coast_merge(data, geometry, payload.get("region_id"), payload.get("coasts"), payload.get("target_coast"), analysis=analysis, canal=payload.get("canal", False))
				trial_data, trial_geometry = merge["map_data"], merge["geometry_data"]
				trial_analysis = geometry_analysis(trial_geometry)
				if action == "preview_coast_merge":
					return JsonResponse({"revision": version, "coast_merge": merge["summary"], "trial": {
						"regions": deepcopy(trial_data.get("regions", [])),
						"graph": connection_context(map_template, map_data=trial_data, geometry=trial_geometry, analysis=trial_analysis),
						**visual_layout_payload(trial_data, trial_geometry, analysis=trial_analysis)}})
				if payload.get("confirmed") is not True or not verify_merge_token(payload.get("token"), merge["fingerprint"]):
					return JsonResponse({"error": gettext('Forhåndsvis kystsammenslåingen og bekreft det samme forslaget før du lagrer.')}, status=409)
				if not merge["summary"]["can_apply"]:
					return JsonResponse({"error": gettext('Kystene har datakonflikter. Rett problemene i forhåndsvisningen før sammenslåing.'), "coast_merge": merge["summary"]}, status=400)
				data, geometry, analysis = trial_data, trial_geometry, trial_analysis
			if action == "canal_route":
				# Read-only: a suggested route for the editor. The author
				# still saves it as an ordinary draft change.
				from .canal_routes import automatic_route_between, canal_points
				region_id = payload.get("region_id")
				shape = analysis.shapes.get(region_id) if isinstance(region_id, str) else None
				if shape is None or shape.is_empty:
					raise ValueError(gettext('Velg regionen med kanalen først.'))
				ends = canal_points({"points": payload.get("points")})
				route = automatic_route_between(shape, ends[0], ends[-1], map_size=(geometry.get("width"), geometry.get("height")))
				return JsonResponse({"revision": version, "canal_route": {"points": [list(point) for point in route]}})
			repaired_coasts, coasts_changed = [], False
			if action == "recompute":
				# «Beregn kyster og forbindelser på nytt» prepares the coasts as
				# step 4 does: it re-attaches coasts whose shore part changed ID,
				# and gives a map from before 29 December 2026 its shores along
				# the water inside amphibious regions.
				from .map_validation import prepare_coasts
				prepared = prepare_coasts(data, geometry, analysis=analysis)
				repaired_coasts, coasts_changed = prepared["changes"], prepared["map_data"].get("regions") != data.get("regions")
				data = recompute_connections(prepared["map_data"], geometry, analysis=analysis)
			elif action == "define_coasts":
				data = set_region_coasts(data, geometry, payload.get("region_id"), payload.get("coasts"), payload.get("assignments"), names=payload.get("coast_names"), allow_disconnected=payload.get("allow_disconnected", False), analysis=analysis)
			elif action == "override":
				data = set_connection_override(data, geometry, payload.get("from"), payload.get("to"), payload.get("mode"), payload.get("operation"), analysis=analysis)
			elif action not in {"preview_coast_merge", "merge_coasts"}:
				raise ValueError(gettext('Velg omberegning, kystoppsett eller korrigering av én forbindelse.'))
			changed = data != map_template.map_data or geometry != original_geometry
			if changed:
				# On the PC: a version before a coast merge, which changes the
				# geometry, or else the map before its first change (home/desktop_versions.py).
				remember_version(map_template, "before_edit" if action == "merge_coasts" else "first")
				data["version"] = version + 1
				map_template.map_data = data
				if action == "merge_coasts":
					map_template.geometry_data = geometry
					map_template.save(update_fields=["map_data", "geometry_data", "updated_at"])
				else:
					map_template.save(update_fields=["map_data", "updated_at"])
			response = {"revision": map_template.map_data.get("version", 1),
				"graph": connection_context(map_template, geometry=geometry, analysis=analysis),
				"regions": deepcopy(map_template.map_data.get("regions", []))}
			if action in {"define_coasts", "merge_coasts"} or repaired_coasts or coasts_changed:
				from .map_layout_payload import visual_layout_payload
				response.update(visual_layout_payload(map_template.map_data, geometry, analysis=analysis))
			if repaired_coasts:
				response["repaired_coasts"] = repaired_coasts
			if action == "merge_coasts":
				from .map_layout import VISUAL_FIELDS
				properties = analysis.properties.get(payload["region_id"], {})
				for region in response["regions"]:
					if region["id"] == payload["region_id"]:
						region["visual"] = {key: deepcopy(properties[key]) for key in VISUAL_FIELDS if key in properties}
				response["coast_merge"] = dict(merge["summary"], applied=True)
			reply = JsonResponse(response)
		if changed:
			# On the PC: a version at most every five minutes while saving.
			remember_version(map_template, "auto")
		return reply
	except (ValueError, TypeError, KeyError) as error:
		return JsonResponse({"error": str(error)}, status=400)


@require_GET
def godip_export(request, map_id):
	map_template = get_object_or_404(MapTemplate, id=map_id)
	from .godip_export import export_map
	try:
		geometry = render_geometry(map_template)
		analysis = geometry_analysis(geometry)
		graph = connection_context(map_template, geometry=geometry, analysis=analysis)
		if not graph["saved"]:
			raise ValueError(gettext('Lagre forbindelsesforslagene med omberegning før eksport av denne kartversjonen.'))
		data = export_map(map_template.map_data, geometry, analysis=analysis)
	except ValueError as error:
		return JsonResponse({"error": gettext('Kartet kan ikke eksporteres ennå: ') + str(error),
			"graph": connection_context(map_template)}, status=409)
	response = JsonResponse(data, json_dumps_params={"ensure_ascii": False, "indent": 2})
	response["Content-Disposition"] = ('attachment; filename="map-%(id)s-v%(value2)s.json"' % {'id': map_template.id, 'value2': map_template.map_data.get('version', 1)})
	return response
