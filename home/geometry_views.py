"""Preview and explicit acceptance of map repairs."""
from django.utils.translation import gettext, gettext_lazy
from copy import deepcopy
import hashlib
import json
from functools import wraps

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction, OperationalError
from django.db.models import F
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from django.template.loader import render_to_string

from .geometry_repair import _island_parts, apply_operations, diagnose_and_repair, playable_shape
from .image_import import MAX_IMAGE_BYTES
from .map_symbols import geometry_analysis, json_copy, render_geometry, symbol_context, svg_region_context, unique_border_path
from .models import GeometryRepairDraft, MapTemplate
from .selection_actions import merge_batch, merge_selected, parse_merges
from .terrain import recompute_terrain, region_settings
from .cached_notices import localise_geometry_preview


def wants_json(request):
	return "application/json" in request.headers.get("Accept", "") or request.headers.get("X-Requested-With") == "XMLHttpRequest"


def review_json(request, map_template, draft, *, error=None, status=200):
	data = {"revision": draft.preview_data.get("revision", 0),
		"html": render_to_string("home/geometry_review.html", review_context(map_template, draft), request=request)}
	if error:
		data["error"] = error
	return JsonResponse(data, status=status)


def draft_write_lock(view):
	"""A real write lock serializes draft changes on SQLite and PostgreSQL."""
	@wraps(view)
	def protected(request, map_id, draft_id):
		from .map_jobs import jobs_enabled
		if view.__name__ == "geometry_update" and jobs_enabled():
			return view(request, map_id, draft_id)
		try:
			with transaction.atomic():
				GeometryRepairDraft.objects.filter(id=draft_id, map_template_id=map_id).update(preview_data=F("preview_data"))
				return view(request, map_id, draft_id)
		except OperationalError:
			message = gettext('En annen endring lagres samtidig. Utvalget er beholdt; prøv igjen.')
			if wants_json(request):
				return JsonResponse({"error": message}, status=409)
			messages.error(request, message)
			return redirect("geometry_review", map_id=map_id, draft_id=draft_id)
	return protected


def revision_error(request, draft):
	value = request.POST.get("draft_revision")
	if value is None and not wants_json(request):
		return ""
	try:
		if int(value) == draft.preview_data.get("revision", 0):
			return ""
	except (ValueError, TypeError):
		pass
	return gettext('Geometrikopien er endret i en annen fane. Kontroller den nyere kopien før du fortsetter.')


def fingerprint(map_template):
	data = [map_template.map_data, map_template.geometry_data, map_template.source_image.name]
	return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def current_region_parts(preview, *, analysis=None):
	from .map_jobs import data_fingerprint
	cached = preview.get("view_cache", {})
	if cached.get("signature") == data_fingerprint([preview["map_data"], preview["geometry_data"]]):
		return cached["parts"]
	"""Upgrade the selection view of old drafts without reimporting or saving."""
	if preview.get("region_parts_version") == 1:
		return preview.get("island_parts", [])
	analysis = analysis if analysis is not None else geometry_analysis(preview["geometry_data"])
	return _island_parts(analysis.shapes, {region["id"]: region for region in preview["map_data"].get("regions", [])}, playable_shape(preview["geometry_data"]))


def selection_state(map_template, preview, request=None, previous=None):
	"""Selection is editor metadata; it must never change geometry."""
	ui = map_template.editor_state.get("ui", {})
	selection = deepcopy(previous or {
		"mode": ui.get("step2_selection_mode", "regions"),
		"multi": ui.get("step2_multi_select", False),
		"ids": ui.get("step2_selected_ids", []),
		"part_id": ui.get("step2_selected_part_id", ""),
		"candidate_ids": [],
	})
	if request is not None and "selection_mode" in request.POST:
		selection.update(mode=request.POST.get("selection_mode"), ids=request.POST.getlist("selected_region_ids"),
			part_id=request.POST.get("selected_part_id", ""), candidate_ids=request.POST.getlist("selected_candidate_ids"))
		if "multi_select" in request.POST:
			selection["multi"] = request.POST.get("multi_select") in {"true", "on", "1"}
	ids = {region["id"] for region in preview["map_data"]["regions"]}
	id_map = preview.get("id_map", {})
	def retained_id(region_id):
		seen = set()
		while region_id in id_map and region_id not in seen:
			seen.add(region_id)
			region_id = id_map[region_id]
		return region_id
	selection["ids"] = list(dict.fromkeys(retained_id(item) for item in selection.get("ids", []) if isinstance(item, str)))
	selection["ids"] = [item for item in selection["ids"] if item in ids]
	selection["mode"] = selection.get("mode") if selection.get("mode") in {"parts", "candidates"} else "regions"
	candidate_ids = {candidate["id"] for candidate in preview.get("unassigned", [])}
	selection["candidate_ids"] = list(dict.fromkeys(item for item in selection.get("candidate_ids", []) if isinstance(item, str) and item in candidate_ids))
	if selection["mode"] != "candidates" and not selection["candidate_ids"]:
		selection.pop("candidate_ids", None)
	selection["multi"] = selection.get("multi") is True
	if selection.get("part_id") and selection.get("part_id") not in {part["id"] for part in current_region_parts(preview)}:
		selection["part_id"] = ""
	return selection


@require_POST
def geometry_preview(request, map_id):
	map_template = get_object_or_404(MapTemplate, id=map_id)
	try:
		threshold = int(request.POST.get("line_threshold", "90"))
		default_smoothing = "0" if map_template.geometry_data.get("import_partition_version") else ".75"
		smoothing = float(request.POST.get("smoothing", default_smoothing))
		minimum_area = int(request.POST.get("minimum_area", "100"))
		parameters = {"threshold": threshold, "smoothing": smoothing, "minimum_area": minimum_area}
		from .map_jobs import jobs_enabled, enqueue_job, queued_response, job_post
		if jobs_enabled():
			try:
				job = enqueue_job(request, map_template, "repair", {**parameters, "post": job_post(request.POST)})
			except ValidationError as error:
				messages.error(request, " ".join(error.messages))
				return redirect("map_editor", map_id=map_id)
			return queued_response(request, job)
		for existing in GeometryRepairDraft.objects.filter(map_template=map_template, base_fingerprint=fingerprint(map_template)).order_by("-created_at"):
			if existing.preview_data.get("request_parameters") == parameters:
				with transaction.atomic():
					# Read again after locking, so reopening cannot overwrite edits
					# that were applied to this same draft in another tab.
					GeometryRepairDraft.objects.filter(id=existing.id).update(preview_data=F("preview_data"))
					existing.refresh_from_db()
					existing.preview_data["selection"] = selection_state(map_template, existing.preview_data["current"], request, existing.preview_data.get("selection"))
					existing.save(update_fields=["preview_data"])
				# A ready copy from the last accepted edit is not saved work.
				if not existing.preview_data.get("prepared"):
					messages.info(request, gettext('Det lagrede geometriutkastet brukes. Kartet er ikke beregnet på nytt.'))
				return redirect("geometry_review", map_id=map_id, draft_id=existing.id)
		image_bytes = None
		if map_template.source_image:
			with map_template.source_image.open("rb") as source:
				image_bytes = source.read(MAX_IMAGE_BYTES + 1)
		preview = diagnose_and_repair(map_template.map_data, render_geometry(map_template), image_bytes, threshold, smoothing, minimum_area, compute_terrain=True)
	except (ValueError, OSError) as error:
		messages.error(request, (gettext('Geometrien kunne ikke undersøkes: %(error)s') % {'error': error}))
		return redirect("map_editor", map_id=map_id)
	draft = GeometryRepairDraft.objects.create(
		map_template=map_template, base_fingerprint=fingerprint(map_template),
		preview_data={"initial": preview, "current": json_copy(preview), "operations": [], "request_parameters": parameters,
			"selection": selection_state(map_template, preview, request)},
	)
	return redirect("geometry_review", map_id=map_id, draft_id=draft.id)


def geometry_review(request, map_id, draft_id):
	map_template = get_object_or_404(MapTemplate, id=map_id)
	draft = get_object_or_404(GeometryRepairDraft, id=draft_id, map_template=map_template)
	return render(request, "home/geometry_review.html", review_context(map_template, draft))


def prepare_geometry_update(map_template, draft, post):
	"""Pure proposal computation shared by development views and the worker."""
	from types import SimpleNamespace
	# Only the current copy, the list of operations and the selection change
	# here. The initial copy is kept as it is: copying both whole previews
	# took seconds on big maps.
	data = dict(draft.preview_data)
	data["operations"] = list(data.get("operations", []))
	action = post.get("action", "")
	if action == "reset":
		data["current"] = json_copy(data["initial"])
		data["operations"] = []
	else:
		operation = {key: post.get(key, "") for key in (
			"action", "candidate_id", "source_id", "target_id", "terrain", "name",
			"name_resolution", "resolved_name", "sc_resolution", "coast_resolution", "part_index")}
		if action in {"merge_many", "attach_many", "merge_amphibious"}:
			operation["source_ids"] = post.getlist("source_ids")
		if action == "split_region":
			operation.update({key: post.get(key, "") for key in ("split_line", "split_name_1", "split_name_2")})
		current = json_copy(data["current"])
		current["conflicts"] = []
		if action == "assign_batch":
			# The list: unassigned faces, separate merges, or both. The faces get
			# their region first, so a merge takes them along.
			merges = parse_merges(post.get("merges") or "[]")
			updated = current
			if not merges or post.get("assignments", "") not in {"", "[]"}:
				from .unassigned_batch import assign_batch, parse_assignments
				assignments = parse_assignments(post.get("assignments", ""))
				operation["candidate_ids"] = [item["candidate_id"] for item in assignments]
				updated = assign_batch(current, assignments)
				operation["assignments"] = deepcopy(updated.get("assigned_areas", [])[len(current.get("assigned_areas", [])):])
			if merges:
				names = {region["id"]: region.get("name", region["id"]) for region in updated["map_data"]["regions"]}
				updated = merge_batch(updated, merges)
				after = {region["id"]: region.get("name", region["id"]) for region in updated["map_data"]["regions"]}
				operation["merges"] = [{**item, "target_name": after.get(item["target_id"], ""), "source_names": [names[source] for source in item["source_ids"]]} for item in merges]
		elif action in {"assign_many", "assign_surrounded"}:
			from .unassigned_actions import assign_candidates
			operation["candidate_ids"] = post.getlist("candidate_ids")
			updated = assign_candidates(current, operation["candidate_ids"],
				target_id=operation["target_id"] or None, surrounding=action == "assign_surrounded")
			operation["assignments"] = deepcopy(updated.get("assigned_areas", [])[len(current.get("assigned_areas", [])):])
		else:
			updated = merge_selected(current, operation) if action in {"merge_many", "attach_many", "merge_amphibious"} else apply_operations(current, [operation])
			if action == "detach_part" and updated.get("detached_parts"):
				operation["new_region_id"] = updated["detached_parts"][-1]["target_id"]
			if action == "split_region" and updated.get("split_regions"):
				split = updated["split_regions"][-1]
				operation.update(new_region_id=split["target_id"], source_name=split["source_name"], split_names=split["names"])
		if updated.get("conflicts"):
			from .geometry_repair import GeometryRepairError
			raise GeometryRepairError(" ".join(item.get("message", str(item)) if isinstance(item, dict) else str(item) for item in updated["conflicts"]))
		if any("region_kind" not in region or "coast_override" not in region for region in updated["map_data"]["regions"]):
			updated["map_data"] = recompute_terrain(updated["map_data"], updated["geometry_data"])
		data["current"] = updated
		data["operations"].append(operation)
	data["selection"] = selection_state(map_template, data["current"], SimpleNamespace(POST=post), data.get("selection"))
	if action != "reset":
		data["selection"]["part_id"] = ""
		data.pop("prepared", None)
	data["revision"] = data.get("revision", 0) + 1
	return data


@require_POST
@draft_write_lock
def geometry_update(request, map_id, draft_id):
	map_template = get_object_or_404(MapTemplate, id=map_id)
	draft = get_object_or_404(GeometryRepairDraft, id=draft_id, map_template=map_template)
	def failure(message, status=400):
		messages.error(request, message)
		from .map_jobs import jobs_enabled
		if jobs_enabled():
			return JsonResponse({"error": message}, status=status) if wants_json(request) else redirect("geometry_review", map_id=map_id, draft_id=draft_id)
		if wants_json(request):
			return review_json(request, map_template, draft, error=message, status=status)
		if status == 409:
			return render(request, "home/geometry_review.html", review_context(map_template, draft), status=status)
		return redirect("geometry_review", map_id=map_id, draft_id=draft_id)
	if fingerprint(map_template) != draft.base_fingerprint:
		return failure(gettext('Kartet er endret etter at forhåndsvisningen ble laget. Kopien kan ikke overskrive nyere kartdata.'), 409)
	if message := revision_error(request, draft):
		return failure(message, 409)
	action = request.POST.get("action", "")
	if action in {"assign", "assign_many", "assign_surrounded", "assign_batch", "merge", "attach", "merge_many", "attach_many", "merge_amphibious", "remove", "remove_part", "transfer_part", "detach_part", "split_region"} and request.POST.get("confirm_metadata") != "on":
		return failure(gettext('Kontroller kildeområder og målregion før du oppdaterer kartkopien.'))
	if action in {"remove", "remove_part"} and request.POST.get("confirm_island") != "on":
		return failure(gettext('Bekreft at det valgte området er en øy som skal erstattes med sjø.'))
	from .map_jobs import jobs_enabled, enqueue_job, queued_response, job_post
	if jobs_enabled():
		try:
			job = enqueue_job(request, map_template, "repair_update", {"post": job_post(request.POST)}, source_draft=draft)
		except ValidationError as error:
			return failure(" ".join(error.messages), 409)
		return queued_response(request, job)
	try:
		draft.preview_data = prepare_geometry_update(map_template, draft, request.POST)
	except (ValueError, TypeError) as error:
		return failure(str(error))
	if action != "reset":
		messages.success(request, gettext('Kartkopien er oppdatert. Fortsett med flere endringer; lagret kart endres først når du godtar hele utkastet.'))
	draft.save(update_fields=["preview_data"])
	if wants_json(request):
		return review_json(request, map_template, draft)
	return redirect("geometry_review", map_id=map_id, draft_id=draft_id)


@require_POST
@draft_write_lock
def geometry_accept(request, map_id, draft_id):
	with transaction.atomic():
		map_template = get_object_or_404(MapTemplate.objects.select_for_update(), id=map_id)
		draft = get_object_or_404(GeometryRepairDraft.objects.select_for_update(), id=draft_id, map_template=map_template)
		preview = draft.preview_data["current"]
		if message := revision_error(request, draft):
			messages.error(request, message)
			if wants_json(request):
				return review_json(request, map_template, draft, error=message, status=409)
			return render(request, "home/geometry_review.html", review_context(map_template, draft), status=409)
		if fingerprint(map_template) != draft.base_fingerprint:
			messages.error(request, gettext('Kartet er endret. Denne forhåndsvisningen kan ikke overskrive nyere redigeringer.'))
			if wants_json(request):
				return review_json(request, map_template, draft, error=gettext('Kartet er endret. Kopien kan ikke overskrive nyere redigeringer.'), status=409)
			return render(request, "home/geometry_review.html", review_context(map_template, draft), status=409)
		if request.POST.get("confirm_changes") != "on" or preview.get("conflicts"):
			messages.error(request, gettext('Kontroller forhåndsvisningen, løs konfliktene og bekreft før du lagrer.'))
			if wants_json(request):
				return review_json(request, map_template, draft, error=gettext('Kontroller og bekreft hele utkastet før lagring.'), status=400)
			return render(request, "home/geometry_review.html", review_context(map_template, draft), status=400)
		# On the PC: the map as it was before this region edit (home/desktop_versions.py).
		from .desktop_versions import remember
		remember(map_template, "before_edit")
		if any("region_kind" not in region or "coast_override" not in region for region in preview["map_data"]["regions"]):
			map_template.map_data = recompute_terrain(preview["map_data"], preview["geometry_data"])
		else:
			map_template.map_data = json_copy(preview["map_data"])
		map_template.map_data["version"] = map_template.map_data.get("version", 1) + 1
		map_template.geometry_data = json_copy(preview["geometry_data"])
		state = deepcopy(map_template.editor_state)
		selection = selection_state(map_template, preview, previous=draft.preview_data.get("selection"))
		ui = state.setdefault("ui", {})
		# The finished edit is done: start step 2 with an empty selection, so the
		# next regions the user clicks are the only ones selected. The resulting
		# region stays selected in the inspector (selected_region_id below).
		ui.update(step2_selection_mode=selection["mode"] if selection["mode"] != "candidates" else "regions", step2_multi_select=selection["multi"],
			step2_selected_ids=[], step2_selected_part_id="")
		selected = state.get("selected_region_id", "")
		while selected in preview.get("id_map", {}):
			selected = preview["id_map"][selected]
		state["selected_region_id"] = selected if selected in {region["id"] for region in map_template.map_data["regions"]} else ""
		map_template.editor_state = state
		map_template.save(update_fields=["map_data", "geometry_data", "editor_state", "updated_at"])
		draft.delete()
		prepare_next_draft(map_template, draft.preview_data.get("request_parameters"), preview)
	messages.success(request, gettext('Geometrireparasjonen er godkjent. Originalbildet er beholdt uendret.'))
	if wants_json(request):
		from django.urls import reverse
		return JsonResponse({"redirect_url": reverse("map_editor", kwargs={"map_id": map_id})})
	return redirect("map_editor", map_id=map_id)


# What one region edit did. The next edit starts without it.
SESSION_KEYS = frozenset({"removed_parts", "assigned_areas", "transferred_parts", "split_regions", "detached_parts", "view_cache"})


def prepare_next_draft(map_template, parameters, preview):
	"""Keep the accepted copy ready as the next region edit (16 December 2026).

	The accepted copy is the map as it is now, already analysed. The next
	«Åpne regionredigering» with the same settings then opens at once, instead
	of analysing the whole map again (20 seconds on a map with 380 regions).
	Only when a new analysis would find nothing more: no source image to read
	again, no smoothing, and no area left without a region. A ready copy is not
	an unfinished edit; it becomes one when a change is made in it.
	"""
	GeometryRepairDraft.objects.filter(map_template=map_template, preview_data__prepared=True).delete()
	if (not isinstance(parameters, dict) or float(parameters.get("smoothing") or 0)
			or (map_template.source_image and not map_template.geometry_data.get("import_partition_version"))
			or (preview.get("diagnostics") or {}).get("gap_area_after") != 0 or preview.get("conflicts")):
		return None
	ready = {key: value for key, value in preview.items() if key not in SESSION_KEYS | {"map_data", "geometry_data"}}
	ready.update(map_data=map_template.map_data, geometry_data=map_template.geometry_data,
		conflicts=[], warnings=[], removed_ids=[], id_map={}, removed_region_data=[],
		diagnostics={**(preview.get("diagnostics") or {}), "region_count_before": len(map_template.map_data.get("regions", []))})
	# Nothing here changes the data after this line, and the database stores
	# the two copies separately, so no copy in memory is needed (a second
	# saved on big maps).
	return GeometryRepairDraft.objects.create(map_template=map_template, base_fingerprint=fingerprint(map_template),
		preview_data={"initial": ready, "current": ready, "operations": [], "request_parameters": dict(parameters),
			"selection": selection_state(map_template, ready), "prepared": True})


@require_POST
def geometry_cancel(request, map_id, draft_id):
	draft = get_object_or_404(GeometryRepairDraft, id=draft_id, map_template_id=map_id)
	# A ready copy has no changes to throw away. Keeping it lets the next
	# «Åpne regionredigering» open at once.
	if not draft.preview_data.get("prepared"):
		draft.delete()
	messages.info(request, gettext('Forhåndsvisningen er slettet. Det lagrede kartet er ikke endret.'))
	return redirect("map_editor", map_id=map_id)


def review_context(map_template, draft):
	draft_is_stale = fingerprint(map_template) != draft.base_fingerprint
	preview = localise_geometry_preview(draft.preview_data["current"])
	map_data = deepcopy(preview["map_data"])
	for region in map_data.get("regions", []):
		kind, override = region_settings(region)
		region.update(region_kind=kind, coast_override=override)
	geometry = preview["geometry_data"]
	from .map_jobs import data_fingerprint
	cached = preview.get("view_cache", {})
	if cached.get("signature") != data_fingerprint([map_data, geometry]):
		cached = {}
	analysis = None if cached else geometry_analysis(geometry)
	if cached:
		svg_regions = deepcopy(cached["svg_regions"])
	else:
		symbols = symbol_context(geometry, map_data.get("regions", []), analysis=analysis)
		svg_regions = svg_region_context(geometry, map_data.get("regions", []), analysis=analysis, open_sea_slots=False)
		for region in svg_regions:
			region.update(symbols.get(region["id"], {}))
	unassigned = []
	from .unassigned_batch import AUTOMATIC_RULES, MANUAL_KINDS, candidate_targets
	targets = cached.get("targets") if cached else None
	if targets is None:
		targets = candidate_targets(preview, analysis=analysis if analysis is not None else geometry_analysis(geometry))
	rules = {"enclosed": gettext('Omsluttet av én region'), "group": gettext('Omsluttet av én region sammen med ufordelte naboflater'),
		"edge": gettext('Ligger mellom én region og kartkanten')}
	target_names = {region["id"]: region["name"] for region in map_data.get("regions", [])}
	for candidate in preview.get("unassigned", []):
		item = deepcopy(candidate)
		reasons = {"omitted_area": gettext('Lite lyst område som tidligere kan ha blitt filtrert bort'), "excluded_area": gettext('Område valgt bort under import – tilhører fortsatt det spillbare kartområdet'), "unassigned_hole": gettext('Ufordelt lyst område eller hull – bekreft hva det er'), "dark_island": gettext('Mørk isolert form – bekreft øy, sjø eller annen detalj'), "ambiguous_boundary": gettext('Tvetydig mørk flate – kontroller originalbildet før tildeling')}
		item.update(area=item.get("area_pixels", 0), reason=reasons.get(item.get("kind"), gettext('Ufordelt område')))
		target = targets.get(item["id"], {})
		# "Kombiner med omkringliggende territorium" keeps its strict meaning:
		# only a face wholly surrounded by one region. The list may also use the
		# other certain rules (a surrounded cluster, or the map edge).
		enclosed = target.get("target_id", "") if target.get("rule") == "enclosed" else ""
		item.update(enclosing_target_id=enclosed, enclosing_target_name=target_names.get(enclosed, ""),
			certain_target_id=target.get("target_id", ""), certain_target_name=target_names.get(target.get("target_id"), ""),
			target_rule=target.get("rule", ""), target_rule_text=rules.get(target.get("rule"), ""),
			suggested_target_id=target.get("suggested_id", ""), suggested_target_name=target_names.get(target.get("suggested_id"), ""),
			automatic=target.get("rule") in AUTOMATIC_RULES and bool(target.get("target_id")) and item.get("kind") not in MANUAL_KINDS)
		unassigned.append(item)
	suggestions = preview.get("suggestions", [])
	if any("kind" not in item for item in suggestions):
		# Drafts made before 15 November 2026 listed land neighbours only.
		from .geometry_repair import _merge_suggestions
		shapes = (analysis if analysis is not None else geometry_analysis(geometry)).shapes
		suggestions = _merge_suggestions(shapes, {region["id"]: region for region in map_data.get("regions", [])})
	diagnostic_labels = {
		"source_available": gettext('Originalbilde tilgjengelig'),
		"threshold": gettext('Mørkhetsgrense'),
		"minimum_area": gettext('Valgt grense for små områder'),
		"black_line_pixels": gettext('Piksler fra mørke grenselinjer'),
		"border_pixels_assigned": gettext('Grensepiksler fordelt i denne undersøkelsen'),
		"recovered_components": gettext('Gjenfunne lyse områder'),
		"dark_candidate_pixels": gettext('Piksler i mørke kandidater'),
		"dark_island_count": gettext('Mørke øykandidater'),
		"gap_area_before": gettext('Ufordelt areal før undersøkelsen'),
		"gap_area_after": gettext('Areal uten region eller synlig kandidat etter undersøkelsen'),
		"overlapping_area_after": gettext('Overlappende areal etter undersøkelsen'),
		"smoothing": gettext('Grenseforenkling i kartpiksler'),
		"unassigned_count": gettext('Ufordelte områder'),
		"unassigned_area": gettext('Ufordelt areal'),
		"region_count_before": gettext('Regioner før reparasjon'),
		"region_count_after": gettext('Regioner i forhåndsvisningen'),
		"coverage_valid": gettext('Sammenhengende og overlappfrie grenser'),
	}
	diagnostics = [
		{"label": diagnostic_labels.get(key, key), "count": (gettext('Ja') if value else gettext('Nei')) if isinstance(value, bool) else value, "detail": ""}
		for key, value in preview.get("diagnostics", {}).items()
	]
	return {
		"map_template": map_template, "draft": draft, "preview": preview,
		"draft_is_stale": draft_is_stale,
		"draft_revision": draft.preview_data.get("revision", 0),
		"geometry_selection": selection_state(map_template, preview, previous=draft.preview_data.get("selection")),
		"preview_map_data": map_data, "svg_regions": svg_regions,
		"geometry_width": geometry["width"], "geometry_height": geometry["height"],
		"border_path": cached["border_path"] if cached else unique_border_path(geometry, analysis=analysis), "unassigned_regions": unassigned,
		"automatic_count": sum(1 for item in unassigned if item["automatic"]),
		"diagnostics": diagnostics, "operations": draft.preview_data.get("operations", []),
		"removed_ids": preview.get("removed_ids", []), "available_targets": map_data.get("regions", []),
		"base_version": draft.preview_data["initial"]["map_data"].get("version", 1),
		"merge_suggestions": suggestions, "neighbor_suggestions": suggestions,
		"island_parts": [dict(part, source_name=target_names.get(part["source_id"], part["source_id"])) for part in (cached["parts"] if cached else current_region_parts(preview, analysis=analysis))],
		"removed_parts": preview.get("removed_parts", []),
		"assigned_areas": preview.get("assigned_areas", []),
		"warnings": preview.get("warnings", []), "conflicts": preview.get("conflicts", []),
		"source_image_url": map_template.source_image.url if map_template.source_image and not draft_is_stale else "",
	}
