from django.utils.translation import gettext, gettext_lazy
from copy import deepcopy
import uuid
from pathlib import PurePosixPath

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.files.base import ContentFile
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpResponseBadRequest, JsonResponse
from django.utils import timezone
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST, require_http_methods
from django.views.decorators.cache import never_cache
from django.conf import settings

from .access import limits_new_content
from .compression import compressed_page
from .desktop_versions import enabled as desktop_versions_enabled
from .image_import import MAX_IMAGE_BYTES, ImageImportError, analyze_image, build_topology
from .models import MapImportDraft, MapTemplate
from .map_source_storage import lock_source_map, remove_unused_source_after_commit
from .editor_workflow import import_ready, wizard_state
from .heavy_maps import heavy_map
from .terrain import recompute_terrain, region_settings
from .blocked_regions import BlockedRegionReview, prepare_blocked_regions
from .import_partition import DEFAULT_DETAIL_TOLERANCE, DEFAULT_BORDER_LIMIT
from .map_symbols import (
	geometry_analysis, geometry_properties, render_geometry, symbol_context, svg_region_context,
	topology_shapes, unassigned_context, unique_border_path, valid_position,
)


def import_parameters(request):
	"""Preview settings are expressed in original image pixels."""
	threshold = int(request.POST.get("line_threshold", "90"))
	minimum_area = int(request.POST.get("minimum_area", "100"))
	detail = float(request.POST.get("detail_tolerance", str(DEFAULT_DETAIL_TOLERANCE)))
	border_limit = int(request.POST.get("border_limit", str(DEFAULT_BORDER_LIMIT)))
	values = [request.POST.get("boundary_" + key, "").strip() for key in ("x", "y", "width", "height")]
	boundary = None
	if any(values):
		if not all(values):
			raise ValueError(gettext('Fyll ut alle fire verdier for kartområdet, eller la alle stå tomme for hele bildet.'))
		boundary = dict(zip(("x", "y", "width", "height"), [int(value) for value in values]))
	return threshold, minimum_area, {"detail_tolerance": detail, "border_limit": border_limit, "playable_boundary": boundary}


@never_cache
@require_http_methods(["GET", "HEAD"])
def home(request):
	return render(request, "home/landing.html")


@never_cache
@login_required
@compressed_page
def workshop(request):
	from .catalog import catalog_context
	context = catalog_context(request, "map")
	context["map_templates"] = context["catalog_items"]
	from .map_package_views import may_upload_map_packages
	context["may_upload_map_packages"] = may_upload_map_packages(request.user)
	return render(request, "home/index.html", context)


@login_required
@require_http_methods(["GET", "POST"])
@limits_new_content("workshop")
def create_map(request):
	if request.method == "GET":
		return redirect("workshop")
	name = request.POST.get("name", "").strip()
	if len(name) > 100:
		messages.error(request, gettext('Skriv inn et navn på opptil 100 tegn.'))
		return redirect("home")
	# «+ Nytt kart» sends no name: the map gets a free working name, and the
	# editor opens «Endre navn» so it can be named now or later.
	unnamed = not name
	if unnamed:
		name = new_map_name(request.user)

	map_id = uuid.uuid4()
	map_template = MapTemplate.objects.create(
		id=map_id,
		owner=request.user,
		name=name,
		map_data=test_map_data(str(map_id)),
		editor_state={"step": 1, "import_accepted": False},
	)
	from urllib.parse import urlparse
	return_to = request.POST.get("return_to", "")
	if request.user.is_authenticated and return_to:
		from .models import PartyDraft
		from django.urls import resolve, Resolver404
		try:
			match = resolve(urlparse(return_to).path)
			if match.url_name == "party_wizard" and PartyDraft.objects.filter(id=match.kwargs.get("draft_id"), owner=request.user).exists():
				map_template.editor_state["party_draft"] = str(match.kwargs["draft_id"])
				map_template.save(update_fields=["editor_state"])
		except (Resolver404, ValueError):
			pass
	editor_url = reverse("map_editor", kwargs={"map_id": map_template.id})
	return redirect(editor_url + "?new=1" if unnamed else editor_url)


def new_map_name(user):
	"""«Nytt kart», or «Nytt kart 2», 3 … when the user already has one with that name."""
	base = gettext('Nytt kart')
	taken = set(MapTemplate.objects.filter(owner=user, name__startswith=base).values_list("name", flat=True))
	number = 1
	while (base if number == 1 else f"{base} {number}") in taken:
		number += 1
	return base if number == 1 else f"{base} {number}"


@require_http_methods(["POST"])
def map_rename(request, map_id):
	"""Change only the map's name (editor_access in urls.py: the owner only)."""
	name = " ".join(request.POST.get("name", "").split())
	wants_json = "application/json" in request.headers.get("Accept", "")
	if not name or len(name) > 100:
		error = gettext('Skriv inn et navn på opptil 100 tegn.')
		if wants_json:
			return JsonResponse({"error": error}, status=400)
		messages.error(request, error)
	else:
		MapTemplate.objects.filter(id=map_id).update(name=name, updated_at=timezone.now())
		if wants_json:
			return JsonResponse({"name": name, "message": gettext('Navnet er lagret.')})
		messages.success(request, gettext('Navnet er lagret.'))
	return redirect("map_editor", map_id=map_id)


@compressed_page
def map_editor(request, map_id):
	map_template = get_object_or_404(MapTemplate, id=map_id)
	regions = map_template.map_data.get("regions", [])

	if request.method == "POST":
		region_id = request.POST.get("region_id", "")
		region = next((item for item in regions if item.get("id") == region_id), None)
		if region is None:
			return HttpResponseBadRequest(gettext('Ukjent region-ID.'))

		name = request.POST.get("name", "").strip()
		terrain = request.POST.get("terrain", "")
		if not name or len(name) > 100:
			messages.error(request, gettext('Regionnavnet må være mellom 1 og 100 tegn.'))
		elif terrain not in {"land", "sea", "coast", "blocked"}:
			messages.error(request, gettext('Velg land, sjø, kyst eller blokkert område.'))
		else:
			candidate = deepcopy(map_template.map_data)
			candidate_region = next(item for item in candidate["regions"] if item["id"] == region_id)
			candidate_region.update(name=name, terrain=terrain, region_kind=terrain if terrain in {"sea", "blocked"} else "land")
			try:
				candidate = prepare_blocked_regions(map_template, candidate, confirmation_token=request.POST.get("blocked_confirmation_token", ""))
			except BlockedRegionReview as error:
				messages.error(request, str(error) + " " + " ".join(row["name"] + ": " + item["message"] + " " + item["resolution"] for row in error.review for item in row["items"]))
				return redirect(reverse("map_editor", kwargs={"map_id": map_template.pk}) + "?region=" + region_id)
			map_template.map_data = candidate
			region = next(item for item in candidate["regions"] if item["id"] == region_id)
			geometry_data = render_geometry(map_template)
			properties = geometry_properties(geometry_data, region_id)
			position_x = request.POST.get("sc_position_x", "").strip()
			position_y = request.POST.get("sc_position_y", "").strip()
			geometry_changed = False
			if request.POST.get("reset_sc_position") == "on":
				properties.pop("sc_position", None)
				geometry_changed = True
			elif position_x or position_y:
				try:
					position = {"x": float(position_x), "y": float(position_y)}
				except ValueError:
					return HttpResponseBadRequest(gettext('Ugyldig SC-plassering.'))
				if terrain in {"sea", "blocked"} or not valid_position(topology_shapes(geometry_data)[region_id], position):
					return HttpResponseBadRequest(gettext('SC-merket må ligge inne i regionens landgeometri, utenfor hull og sjø.'))
				properties["sc_position"] = position
				geometry_changed = True
			previous_override = region_settings(region)[1]
			region["name"] = name
			region["terrain"] = terrain
			region["region_kind"] = terrain if terrain in {"sea", "blocked"} else "land"
			region["coast_override"] = "coast" if terrain == "coast" else "inland" if terrain == "land" else previous_override
			region["supply_center"] = (
				terrain in {"land", "coast"} and request.POST.get("supply_center") == "on"
			)
			map_template.map_data = recompute_terrain(map_template.map_data, geometry_data)
			if map_template.map_data.get("connection_state", {}).get("schema_version") or terrain == "blocked":
				from .connections import recompute_connections
				map_template.map_data = recompute_connections(map_template.map_data, geometry_data)
			map_template.map_data["version"] = map_template.map_data.get("version", 1) + 1
			update_fields = ["map_data", "updated_at"]
			if geometry_changed:
				map_template.geometry_data = geometry_data
				update_fields.append("geometry_data")
			map_template.save(update_fields=update_fields)
			messages.success(request, (gettext('Regionen «%(name)s» er lagret.') % {'name': name}))

		editor_url = reverse("map_editor", kwargs={"map_id": map_template.id})
		return redirect(f"{editor_url}?region={region_id}")

	selected_region_id = request.GET.get("region", wizard_state(map_template).get("selected_region_id", ""))
	if not any(item.get("id") == selected_region_id for item in regions):
		selected_region_id = ""

	context = editor_context(map_template, selected_region_id)
	from .models import PartyDraft
	draft_id = request.GET.get("party_draft", map_template.editor_state.get("party_draft"))
	if draft_id and request.user.is_authenticated:
		try:
			context["party_return_draft"] = PartyDraft.objects.filter(id=uuid.UUID(str(draft_id)), owner=request.user).first()
		except (ValueError, TypeError):
			pass
	return render(request, "home/map_editor.html", context)


@require_POST
def image_import_preview(request, map_id):
	map_template = get_object_or_404(MapTemplate, id=map_id)
	from .map_jobs import jobs_enabled
	def invalid_import():
		return redirect("map_editor", map_id=map_id) if jobs_enabled() else render(request, "home/map_editor.html", editor_context(map_template), status=400)
	uploaded_image = request.FILES.get("image")
	if uploaded_image is None:
		messages.error(request, gettext('Velg et PNG- eller JPG-bilde først.'))
		return invalid_import()
	if uploaded_image.size > 8 * 1024 * 1024:
		messages.error(request, gettext('Bildet er for stort. Maksimal filstørrelse er 8 MB.'))
		return invalid_import()

	try:
		threshold, minimum_area, options = import_parameters(request)
		image_bytes = uploaded_image.read(8 * 1024 * 1024 + 1)
		from .map_jobs import jobs_enabled, enqueue_job, queued_response
		if jobs_enabled():
			try:
				job = enqueue_job(request, map_template, "import", {"threshold": threshold, "minimum_area": minimum_area, **options},
					image_bytes=image_bytes, filename=uploaded_image.name)
			except ValidationError as error:
				messages.error(request, " ".join(error.messages))
				return redirect("map_editor", map_id=map_id)
			return queued_response(request, job)
		preview_data = analyze_image(image_bytes, uploaded_image.name, threshold, minimum_area, **options)
		from .geometry_views import fingerprint
		preview_data["base_fingerprint"] = fingerprint(map_template)
	except (ImageImportError, ValueError) as error:
		messages.error(request, str(error))
		return invalid_import()

	draft = MapImportDraft(map_template=map_template, preview_data=preview_data)
	filename = PurePosixPath(uploaded_image.name.replace("\\", "/")).name
	draft.source_image.save(filename, ContentFile(image_bytes), save=False)
	draft.save()
	return redirect("image_import_review", map_id=map_template.id, draft_id=draft.id)


def image_import_review(request, map_id, draft_id):
	map_template = get_object_or_404(MapTemplate, id=map_id)
	draft = get_object_or_404(MapImportDraft, id=draft_id, map_template=map_template)
	return render(request, "home/image_import_review.html", import_review_context(map_template, draft))


@require_POST
def cancel_image_import(request, map_id, draft_id):
	map_template = get_object_or_404(MapTemplate, id=map_id)
	draft = get_object_or_404(MapImportDraft, id=draft_id, map_template=map_template)
	with transaction.atomic():
		lock_source_map(map_id)
		draft = get_object_or_404(MapImportDraft.objects.select_for_update(), id=draft_id, map_template=map_template)
		storage = draft.source_image.storage
		image_name = draft.source_image.name
		draft.delete()
		remove_unused_source_after_commit(storage, image_name)
	messages.info(request, gettext('Importutkastet er slettet. Kartmalen er ikke endret.'))
	return redirect("map_editor", map_id=map_template.id)


@require_POST
def image_import_reanalyze(request, map_id, draft_id):
	map_template = get_object_or_404(MapTemplate, id=map_id)
	draft = get_object_or_404(MapImportDraft, id=draft_id, map_template=map_template)
	try:
		threshold, minimum_area, options = import_parameters(request)
		boundary = options["playable_boundary"] or {"x": 0, "y": 0, "width": draft.preview_data["width"], "height": draft.preview_data["height"]}
		if (draft.preview_data.get("geometry_data", {}).get("import_partition_version")
			and threshold == draft.preview_data.get("threshold") and minimum_area == draft.preview_data.get("minimum_area")
			and options["detail_tolerance"] == draft.preview_data.get("detail_tolerance", DEFAULT_DETAIL_TOLERANCE)
			and options["border_limit"] == draft.preview_data.get("border_limit", DEFAULT_BORDER_LIMIT)
			and boundary == draft.preview_data.get("playable_boundary", {"x": 0, "y": 0, "width": draft.preview_data["width"], "height": draft.preview_data["height"]})):
			messages.info(request, gettext('Innstillingene er uendret. Den lagrede forhåndsvisningen brukes uten ny beregning.'))
			return redirect("image_import_review", map_id=map_id, draft_id=draft_id)
		from .map_jobs import jobs_enabled, enqueue_job, queued_response
		if jobs_enabled():
			try:
				job = enqueue_job(request, map_template, "reanalyze", {"threshold": threshold, "minimum_area": minimum_area, **options}, source_draft=draft)
			except ValidationError as error:
				messages.error(request, " ".join(error.messages))
				return redirect("image_import_review", map_id=map_id, draft_id=draft_id)
			return queued_response(request, job)
		with draft.source_image.open("rb") as source_image:
			image_bytes = source_image.read(MAX_IMAGE_BYTES + 1)
		preview_data = analyze_image(image_bytes, draft.source_image.name, threshold, minimum_area, **options)
		if "base_fingerprint" in draft.preview_data:
			preview_data["base_fingerprint"] = draft.preview_data["base_fingerprint"]
	except (ImageImportError, ValueError) as error:
		messages.error(request, str(error))
		return redirect("image_import_review", map_id=map_id, draft_id=draft_id)

	draft.preview_data = preview_data
	draft.save(update_fields=["preview_data"])
	messages.success(request, gettext('Forhåndsvisningen er beregnet på nytt. Kartet er ikke endret.'))
	return redirect("image_import_review", map_id=map_id, draft_id=draft_id)


@require_POST
def accept_image_import(request, map_id, draft_id):
	map_template = get_object_or_404(MapTemplate, id=map_id)
	draft = get_object_or_404(MapImportDraft, id=draft_id, map_template=map_template)
	all_regions = draft.preview_data["regions"]
	region_ids = {region["id"] for region in all_regions}
	excluded_ids = set(request.POST.getlist("excluded_region_ids"))
	if not excluded_ids <= region_ids:
		return HttpResponseBadRequest(gettext('Ukjent region i utelukkingslisten.'))
	approved_regions = [region for region in all_regions if region["id"] not in excluded_ids]
	if not approved_regions:
		messages.error(request, gettext('Velg minst ett område som skal beholdes.'))
		return redirect("image_import_review", map_id=map_id, draft_id=draft_id)

	had_existing_regions = bool(map_template.map_data.get("regions"))
	if had_existing_regions and request.POST.get("confirm_replace") != "on":
		context = import_review_context(map_template, draft)
		context["confirmation_error"] = True
		return render(request, "home/image_import_review.html", context, status=400)

	if draft.preview_data.get("geometry_data"):
		geometry_data = deepcopy(draft.preview_data["geometry_data"])
		geometry_data["objects"]["regions"]["geometries"] = [geometry for geometry in geometry_data["objects"]["regions"]["geometries"] if geometry["id"] not in excluded_ids]
	else:
		geometry_data = build_topology(draft.preview_data["width"], draft.preview_data["height"], approved_regions)
	geometry_data["unassigned"] = deepcopy(draft.preview_data.get("unassigned", []))
	for region in all_regions:
		if region["id"] in excluded_ids:
			geometry_data["unassigned"].append({key: deepcopy(region[key]) for key in ("id", "name", "polygons", "path", "center", "area_pixels", "touches_edge")})
			geometry_data["unassigned"][-1]["kind"] = "excluded_area"
	geometry_data["import_settings"] = {
		"threshold": draft.preview_data["threshold"],
		"minimum_area": draft.preview_data["minimum_area"],
		"detail_tolerance": draft.preview_data.get("detail_tolerance", DEFAULT_DETAIL_TOLERANCE),
		"border_limit": draft.preview_data.get("border_limit", DEFAULT_BORDER_LIMIT),
	}
	new_regions = [
		{
			"id": region["id"],
			"name": region["name"],
			"terrain": "land",
			"supply_center": False,
		}
		for region in approved_regions
	]
	new_map_data = {
		"schema_version": 1,
		"id": str(map_template.id),
		"version": map_template.map_data.get("version", 1) + 1,
		"regions": new_regions,
		"connections": [],
	}
	from .connections import recompute_connections
	new_map_data = recompute_connections(new_map_data, geometry_data)

	draft_image_name = draft.source_image.name

	with transaction.atomic():
		lock_source_map(map_id)
		map_template = get_object_or_404(MapTemplate.objects.select_for_update(), id=map_id)
		# A cancelled/deleted import must not be resurrected with a missing image.
		get_object_or_404(MapImportDraft.objects.select_for_update(), id=draft_id, map_template=map_template)
		old_image_name = map_template.source_image.name
		from .geometry_views import fingerprint
		if draft.preview_data.get("base_fingerprint") and draft.preview_data["base_fingerprint"] != fingerprint(map_template):
			messages.error(request, gettext('Kartet er endret etter at importutkastet ble laget. Importen kan ikke overskrive nyere navn, terreng, SC eller geometri. Forkast utkastet og lag en ny forhåndsvisning.'))
			return render(request, "home/image_import_review.html", import_review_context(map_template, draft), status=409)
		# On the PC: the map as it was before the import replaced it
		# (home/desktop_versions.py). A new, empty map has nothing to keep.
		from .desktop_versions import remember
		if map_template.map_data.get("regions"):
			remember(map_template, "before_import")
		map_template.map_data = new_map_data
		map_template.geometry_data = geometry_data
		map_template.editor_state = wizard_state(map_template)
		map_template.editor_state.update(step=2, import_accepted=True, selected_region_id="")
		map_template.editor_state["ui"]["original_visible"] = False
		map_template.editor_state["ui"].update(step2_selected_ids=[], step2_selected_part_id="")
		map_template.editor_state["ui"].update(import_threshold=draft.preview_data["threshold"],
			import_minimum_area=draft.preview_data["minimum_area"],
			import_detail_tolerance=draft.preview_data.get("detail_tolerance", DEFAULT_DETAIL_TOLERANCE),
			import_border_limit=draft.preview_data.get("border_limit", DEFAULT_BORDER_LIMIT),
			import_playable_boundary=deepcopy(geometry_data.get("playable_boundary")))
		if geometry_data.get("import_partition_version"):
			map_template.editor_state["ui"].update(geometry_smoothing=0,
				geometry_threshold=draft.preview_data["threshold"], geometry_minimum_area=draft.preview_data["minimum_area"])
		# Original bytes are immutable. Approval transfers the existing reference
		# instead of reading/writing a second image merely to change directories.
		map_template.source_image = draft_image_name
		map_template.save(update_fields=["map_data", "geometry_data", "source_image", "editor_state", "updated_at"])
		draft.delete()
		# On the PC the old image stays, so a version from before the import
		# gets its own helper image back when it is restored.
		if not desktop_versions_enabled():
			remove_unused_source_after_commit(map_template.source_image.storage, old_image_name)
	messages.success(request, (gettext('Bildet er importert med %(value1)s regioner.') % {'value1': len(approved_regions)}))
	return redirect("map_editor", map_id=map_template.id)


def editor_context(map_template, selected_region_id=""):
	geometry_data = render_geometry(map_template)
	# A huge map is built by one thread at a time (home/heavy_maps.py).
	with heavy_map(geometry_data):
		return _editor_context(map_template, selected_region_id, geometry_data)


def _editor_context(map_template, selected_region_id, geometry_data):
	analysis = geometry_analysis(geometry_data)
	from .map_symbols import json_copy
	map_data = json_copy(map_template.map_data)
	for region in map_data.get("regions", []):
		kind, override = region_settings(region)
		region.update(region_kind=kind, coast_override=override)
	symbols = symbol_context(geometry_data, map_data.get("regions", []), analysis=analysis)
	state = wizard_state(map_template)
	context = {
		"map_template": map_template,
		"map_data": map_data,
		"selected_region_id": selected_region_id,
		"wizard_step": state["step"], "wizard_state": state,
		"wizard_import_ready": import_ready(map_template),
		# The PC program saves by itself and keeps versions (16 December 2026).
		"desktop_versions": desktop_versions_enabled(),
		"desktop_autosave_seconds": max(0, int(getattr(settings, "DESKTOP_AUTOSAVE_SECONDS", 0) or 0)) if getattr(settings, "DESKTOP_WORKSHOP", False) else 0,
		"wizard_save_url": reverse("wizard_save", kwargs={"map_id": map_template.id}),
		# Only its ID is shown; the import preview itself can be large.
		"latest_import_draft": MapImportDraft.objects.filter(map_template=map_template).defer("preview_data").order_by("-created_at").first(),
	}
	context["svg_regions"] = svg_region_context(geometry_data, map_data.get("regions", []), analysis=analysis, open_sea_slots=False)
	from .map_layout_payload import _open_sea_rows
	context["open_sea_slots"] = _open_sea_rows(map_data, geometry_data, analysis)
	from .map_validation import coast_preparation_signature
	context["coast_preparation_ready"] = state.get("coast_preparation") == coast_preparation_signature(map_template.map_data, map_template.geometry_data)
	from .map_symbols import selection_part_context
	# A region with one part has the same outline as the region itself; the
	# browser reuses the drawn region path instead of receiving it twice.
	context["step2_parts"] = [dict(part, path="") if part["part_count"] == 1 else part
		for part in selection_part_context(geometry_data, map_data.get("regions", []), analysis=analysis)]
	for region in context["svg_regions"]:
		region.update(symbols.get(region["id"], {}))
	for region in map_data.get("regions", []):
		properties = analysis.properties[region["id"]]
		if properties.get("sc_position"):
			region["sc_position"] = deepcopy(properties["sc_position"])
		from .map_layout import VISUAL_FIELDS
		region["visual"] = {key: deepcopy(properties[key]) for key in VISUAL_FIELDS if key in properties}
	from .coast_names import coast_display_context, snapshot_coast_metadata
	from .map_display_layout import symbol_sizes
	from .map_layout import unit_anchor_context
	context["symbol_sizes"] = symbol_sizes(analysis, map_data.get("regions", []))
	visual_geometry = snapshot_coast_metadata(map_data, geometry_data, analysis=analysis)
	context["coast_display"] = coast_display_context(map_data, visual_geometry)
	# The editor only needs anchor coordinates; outlines are already drawn once.
	context["unit_anchors"] = {location: {key: value for key, value in anchor.items() if key != "path"}
		for location, anchor in unit_anchor_context(map_data, visual_geometry, analysis=geometry_analysis(visual_geometry), coast_display=context["coast_display"]).items()}
	for region in context["svg_regions"]:
		region["coast_labels"] = [{"code": code, **item} for code, item in context["coast_display"].get(region["id"], {}).items()]
	context["geometry_width"] = geometry_data["width"]
	context["geometry_height"] = geometry_data["height"]
	from .connection_views import connection_context
	context["connections_url"] = reverse("map_connections", kwargs={"map_id": map_template.id})
	context["godip_export_url"] = reverse("godip_export", kwargs={"map_id": map_template.id})
	context["connection_graph"] = connection_context(map_template, map_data=map_data, geometry=geometry_data, analysis=analysis)
	from .map_completion import completion_state
	context["completion_state"] = completion_state(map_template, geometry=geometry_data)
	context["map_validation_url"] = reverse("map_validation", kwargs={"map_id": map_template.id})
	context["map_complete_url"] = reverse("map_complete", kwargs={"map_id": map_template.id})
	context["border_path"] = unique_border_path(geometry_data, analysis=analysis)
	context["unassigned_regions"] = unassigned_context(geometry_data, analysis=analysis) if map_template.source_image else []
	context["repair_threshold"] = geometry_data.get("import_settings", {}).get("threshold", 90)
	context["repair_minimum_area"] = geometry_data.get("import_settings", {}).get("minimum_area", 100)
	context["repair_smoothing"] = 0 if geometry_data.get("import_partition_version") else .75
	if map_template.source_image:
		context["source_image_url"] = map_template.source_image.url
	from .geometry_views import fingerprint
	from .models import GeometryRepairDraft
	# A ready copy after «Godta» is not an unfinished edit (geometry_views.prepare_next_draft).
	# The page needs only its ID, not the whole copy of the map.
	draft = (GeometryRepairDraft.objects.filter(map_template=map_template, preview_data__prepared__isnull=True)
		.defer("preview_data").order_by("-created_at").first())
	context["active_geometry_draft"] = draft
	context["geometry_draft_stale"] = bool(draft and draft.base_fingerprint != fingerprint(map_template))
	return context


def import_review_context(map_template, draft):
	from .geometry_views import fingerprint
	preview = draft.preview_data
	border_path = preview.get("shared_border_path", "")
	if not border_path and preview.get("geometry_data"):
		border_path = unique_border_path(preview["geometry_data"])
	elif not border_path:
		border_path = unique_border_path(build_topology(preview["width"], preview["height"], preview["regions"]))
	return {
		"map_template": map_template,
		"draft": draft,
		"preview_data": draft.preview_data,
		"svg_regions": draft.preview_data["regions"],
		"has_existing_regions": bool(map_template.map_data.get("regions")),
		"preview_border_path": border_path,
		"import_draft_stale": bool(preview.get("base_fingerprint") and preview["base_fingerprint"] != fingerprint(map_template)),
	}


def test_map_data(map_id):
	return {
		"schema_version": 1,
		"id": map_id,
		"version": 1,
		"regions": [
			{"id": "northland", "name": "Nordmark", "terrain": "land", "supply_center": True},
			{"id": "heartland", "name": "Sentrumsrike", "terrain": "land", "supply_center": True},
			{"id": "southland", "name": 'Sørrike', "terrain": "coast", "supply_center": False},
			{"id": "easternsea", "name": 'Østhavet', "terrain": "sea", "supply_center": False},
		],
		"connections": [
			{"from": "northland", "to": "heartland", "modes": ["army"]},
			{"from": "heartland", "to": "southland", "modes": ["army"]},
			{"from": "southland", "to": "easternsea", "modes": ["fleet"]},
		],
	}
