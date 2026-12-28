from copy import deepcopy
from html.parser import HTMLParser
import tempfile

import cv2
import numpy as np
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse

from .testing_helpers import login_local_editor
from .image_import import build_topology
from .models import MapImportDraft, MapTemplate


TEST_MAP_ID = "38c5ef91-00fb-4e7f-88ec-ff41b4d92655"


# This fixture deliberately exercises the DEBUG-only ownerless local workshop.
@override_settings(DEBUG=True)
class MapTemplateTests(TestCase):
	def setUp(self):
		login_local_editor(self)
		self.map_template = MapTemplate.objects.get(id=TEST_MAP_ID)
		self.editor_url = reverse("map_editor", kwargs={"map_id": self.map_template.id})

	def test_overview_lists_saved_maps(self):
		response = self.client.get(reverse("workshop"))

		self.assertEqual(response.status_code, 200)
		self.assertContains(response, "Testkart: Øyriket")
		self.assertContains(response, "Opprett kartmal")

	def test_new_map_gets_a_new_map_id_and_stable_region_ids(self):
		response = self.client.post(reverse("map_create"), {"name": "Mitt nye kart"})

		self.assertEqual(response.status_code, 302)
		map_template = MapTemplate.objects.get(name="Mitt nye kart")
		self.assertEqual(map_template.map_data["id"], str(map_template.id))
		self.assertEqual(
			[region["id"] for region in map_template.map_data["regions"]],
			["northland", "heartland", "southland", "easternsea"],
		)

	def test_editor_renders_the_svg_and_region_data(self):
		response = self.client.get(self.editor_url)

		self.assertEqual(response.status_code, 200)
		self.assertContains(response, 'id="test-map-svg"')
		self.assertContains(response, '"id": "northland"')

	def test_region_edits_are_saved_and_keep_the_region_id(self):
		response = self.client.post(
			self.editor_url,
			{
				"region_id": "northland",
				"name": "Nordlige øyer",
				"terrain": "coast",
				"supply_center": "on",
			},
		)

		self.assertRedirects(response, f"{self.editor_url}?region=northland")
		self.map_template.refresh_from_db()
		region = next(
			item for item in self.map_template.map_data["regions"]
			if item["id"] == "northland"
		)
		self.assertEqual(region["name"], "Nordlige øyer")
		self.assertEqual(region["terrain"], "coast")
		self.assertTrue(region["supply_center"])
		self.assertEqual(self.map_template.map_data["version"], 2)

		refreshed_page = self.client.get(response.url)
		self.assertEqual(refreshed_page.status_code, 200)
		self.assertContains(refreshed_page, 'value="northland"')

	def test_sea_regions_cannot_be_supply_centers(self):
		self.client.post(
			self.editor_url,
			{
				"region_id": "easternsea",
				"name": "Østhavet",
				"terrain": "sea",
				"supply_center": "on",
			},
		)

		self.map_template.refresh_from_db()
		sea_region = next(
			item for item in self.map_template.map_data["regions"]
			if item["id"] == "easternsea"
		)
		self.assertFalse(sea_region["supply_center"])

	def test_imported_multipolygon_with_hole_survives_region_edit_and_reload(self):
		main_island = [[10, 10], [70, 10], [70, 70], [10, 70]]
		lake = [[25, 25], [45, 25], [45, 45], [25, 45]]
		small_island = [[95, 10], [115, 10], [115, 30], [95, 30]]
		sea_outline = [[0, 0], [140, 0], [140, 90], [0, 90]]
		self.map_template.geometry_data = build_topology(
			140,
			90,
			[
				{
					"id": "archipelago",
					"polygons": [[main_island, lake], [small_island]],
					"center": [60, 55],
					"area_pixels": 3600,
				},
				{
					"id": "sea",
					"polygons": [[sea_outline, main_island, small_island], [lake]],
					"center": [85, 75],
					"area_pixels": 9000,
				},
			],
		)
		self.map_template.map_data = {
			"schema_version": 1,
			"id": str(self.map_template.id),
			"version": 7,
			"regions": [
				{"id": "archipelago", "name": "Øygruppe", "terrain": "land", "supply_center": False},
				{"id": "sea", "name": "Øyhavet", "terrain": "sea", "supply_center": False},
			],
			"connections": [{"from": "archipelago", "to": "sea", "modes": ["fleet"]}],
		}
		# A stored filename is enough to render the editor; no media file is written.
		self.map_template.source_image = "map_sources/multipolygon-test.png"
		self.map_template.save()
		original_geometry = deepcopy(self.map_template.geometry_data)
		expected_map_data = deepcopy(self.map_template.map_data)
		expected_path = (
			"M 10 10 L 70 10 L 70 70 L 10 70 L 10 10 Z "
			"M 25 25 L 45 25 L 45 45 L 25 45 L 25 25 Z "
			"M 95 10 L 115 10 L 115 30 L 95 30 L 95 10 Z"
		)

		class IslandPathParser(HTMLParser):
			def __init__(self):
				super().__init__()
				self.paths = []

			def handle_starttag(self, tag, attrs):
				attributes = dict(attrs)
				if tag == "path" and attributes.get("id") == "archipelago":
					self.paths.append(attributes)

		def assert_rendered_islands(page):
			self.assertEqual(page.status_code, 200)
			parser = IslandPathParser()
			parser.feed(page.content.decode())
			self.assertEqual(len(parser.paths), 1)
			self.assertEqual(parser.paths[0]["d"], expected_path)
			self.assertEqual(parser.paths[0]["fill-rule"], "evenodd")

		assert_rendered_islands(self.client.get(self.editor_url))
		edited = self.client.post(
			self.editor_url,
			{"region_id": "archipelago", "name": "Nordlige øyer", "terrain": "coast", "supply_center": "on"},
		)
		self.assertRedirects(edited, f"{self.editor_url}?region=archipelago")
		self.map_template.refresh_from_db()
		expected_map_data["version"] += 1
		expected_map_data["regions"][0].update(name="Nordlige øyer", terrain="coast", supply_center=True)
		expected_map_data["regions"][0].update(region_kind="land", coast_override="coast")
		expected_map_data["regions"][1].update(region_kind="sea", coast_override="auto")
		self.assertEqual(self.map_template.map_data, expected_map_data)
		self.assertEqual(self.map_template.geometry_data, original_geometry)
		self.assertEqual(self.map_template.source_image.name, "map_sources/multipolygon-test.png")
		reloaded = self.client.get(edited.url)
		assert_rendered_islands(reloaded)
		self.assertEqual(reloaded.context["selected_region_id"], "archipelago")
		self.assertContains(reloaded, "Nordlige øyer")

	def test_unknown_region_id_is_rejected(self):
		response = self.client.post(
			self.editor_url,
			{"region_id": "not-a-region", "name": "Feil", "terrain": "land"},
		)

		self.assertEqual(response.status_code, 400)


# This fixture deliberately exercises the DEBUG-only ownerless local workshop.
@override_settings(DEBUG=True)
class ImageImportTests(TestCase):
	def setUp(self):
		login_local_editor(self)
		self.media_directory = tempfile.TemporaryDirectory()
		self.media_override = override_settings(MEDIA_ROOT=self.media_directory.name)
		self.media_override.enable()
		self.addCleanup(self.media_override.disable)
		self.addCleanup(self.media_directory.cleanup)
		self.map_template = MapTemplate.objects.get(id=TEST_MAP_ID)
		self.original_map_data = self.map_template.map_data.copy()
		self.preview_url = reverse("image_import_preview", kwargs={"map_id": self.map_template.id})

	def test_closed_boundaries_keep_edge_background_as_an_excludable_region(self):
		response = self.preview(make_boundary_image())

		self.assertEqual(response.status_code, 302)
		draft = MapImportDraft.objects.get(map_template=self.map_template)
		self.assertEqual(len(draft.preview_data["regions"]), 3)
		self.assertTrue(any(region["touches_edge"] for region in draft.preview_data["regions"]))
		self.assertEqual(self.map_template.map_data, self.original_map_data)
		self.assertFalse(self.map_template.source_image)
		preview_page = self.client.get(response.url)
		self.assertContains(preview_page, 'x="5" y="5"')
		image = cv2.imdecode(np.frombuffer(make_boundary_image(), dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
		labels = cv2.connectedComponentsWithStats((image > 100).astype(np.uint8), connectivity=4)[1]
		self.assertEqual(labels[5, 5], 1)

	def test_jpg_upload_is_accepted(self):
		decoded = cv2.imdecode(np.frombuffer(make_boundary_image(), dtype=np.uint8), cv2.IMREAD_COLOR)
		encoded, jpg_image = cv2.imencode(".jpg", decoded)
		self.assertTrue(encoded)
		response = self.client.post(
			self.preview_url,
			{
				"image": SimpleUploadedFile("map.jpg", jpg_image.tobytes(), content_type="image/jpeg"),
				"line_threshold": "100",
				"minimum_area": "50",
			},
		)

		self.assertEqual(response.status_code, 302)
		self.assertEqual(MapImportDraft.objects.count(), 1)

	def test_oversized_upload_is_rejected_before_image_decoding(self):
		response = self.client.post(
			self.preview_url,
			{
				"image": SimpleUploadedFile("large.png", b"x" * (8 * 1024 * 1024 + 1), content_type="image/png"),
				"line_threshold": "100",
				"minimum_area": "50",
			},
		)

		self.assertEqual(response.status_code, 400)
		self.assertContains(response, "Maksimal filstørrelse er 8 MB", status_code=400)
		self.assertEqual(MapImportDraft.objects.count(), 0)

	def test_open_boundary_merges_the_two_inner_areas(self):
		response = self.preview(make_boundary_image(open_partition=True))

		self.assertEqual(response.status_code, 302)
		draft = MapImportDraft.objects.get(map_template=self.map_template)
		self.assertEqual(len(draft.preview_data["regions"]), 2)

	def test_preview_can_reanalyze_saved_image_without_changing_map(self):
		self.preview(make_boundary_image())
		draft = MapImportDraft.objects.get(map_template=self.map_template)
		original_image_name = draft.source_image.name
		reanalyze_url = reverse(
			"image_import_reanalyze",
			kwargs={"map_id": self.map_template.id, "draft_id": draft.id},
		)

		response = self.client.post(
			reanalyze_url,
			{"line_threshold": "120", "minimum_area": "5000"},
		)

		self.assertRedirects(
			response,
			reverse("image_import_review", kwargs={"map_id": self.map_template.id, "draft_id": draft.id}),
		)
		draft.refresh_from_db()
		self.assertEqual(draft.source_image.name, original_image_name)
		self.assertEqual(draft.preview_data["threshold"], 120)
		self.assertEqual(draft.preview_data["minimum_area"], 5000)
		self.assertEqual(len(draft.preview_data["regions"]), 2)
		self.map_template.refresh_from_db()
		self.assertEqual(self.map_template.map_data, self.original_map_data)
		self.assertFalse(self.map_template.source_image)

	def test_island_hole_and_approved_import_survive_reload(self):
		response = self.preview(make_boundary_image(island=True))
		self.assertEqual(response.status_code, 302)
		draft = MapImportDraft.objects.get(map_template=self.map_template)
		self.assertEqual(len(draft.preview_data["regions"]), 3)

		kept_regions = [region for region in draft.preview_data["regions"] if not region["touches_edge"]]
		sea_region = max(kept_regions, key=lambda region: region["area_pixels"])
		island_region = min(kept_regions, key=lambda region: region["area_pixels"])
		self.assertEqual(len(sea_region["polygons"][0]), 2)

		accept_url = reverse(
			"accept_image_import",
			kwargs={"map_id": self.map_template.id, "draft_id": draft.id},
		)
		accepted = self.client.post(
			accept_url,
			{
				"excluded_region_ids": [
					next(region["id"] for region in draft.preview_data["regions"] if region["touches_edge"])
				],
				"confirm_replace": "on",
			},
		)
		self.assertEqual(accepted.status_code, 302)

		self.map_template.refresh_from_db()
		self.assertEqual(self.map_template.map_data["version"], self.original_map_data["version"] + 1)
		self.assertEqual(
			{region["id"] for region in self.map_template.map_data["regions"]},
			{sea_region["id"], island_region["id"]},
		)
		self.assertEqual(self.map_template.geometry_data["type"], "Topology")
		sea_geometry = next(
			geometry
			for geometry in self.map_template.geometry_data["objects"]["regions"]["geometries"]
			if geometry["id"] == sea_region["id"]
		)
		self.assertEqual(len(sea_geometry["arcs"]), 2)
		self.assertTrue(self.map_template.source_image.storage.exists(self.map_template.source_image.name))
		self.assertEqual(MapImportDraft.objects.count(), 0)

		imported_region_ids = {region["id"] for region in self.map_template.map_data["regions"]}
		region_to_edit = island_region["id"]
		editor_url = reverse("map_editor", kwargs={"map_id": self.map_template.id})
		edited = self.client.post(
			editor_url,
			{
				"region_id": region_to_edit,
				"name": "Den lille øya",
				"terrain": "coast",
				"supply_center": "on",
			},
		)
		self.assertRedirects(edited, f"{editor_url}?region={region_to_edit}")
		self.map_template.refresh_from_db()
		self.assertEqual(self.map_template.map_data["version"], self.original_map_data["version"] + 2)
		self.assertEqual({region["id"] for region in self.map_template.map_data["regions"]}, imported_region_ids)
		self.assertEqual(
			next(region for region in self.map_template.map_data["regions"] if region["id"] == region_to_edit)["name"],
			"Den lille øya",
		)
		self.assertEqual(
			{geometry["id"] for geometry in self.map_template.geometry_data["objects"]["regions"]["geometries"]},
			imported_region_ids,
		)

		reloaded_page = self.client.get(edited.url)
		self.assertEqual(reloaded_page.status_code, 200)
		self.assertContains(reloaded_page, self.map_template.source_image.url)
		self.assertContains(reloaded_page, region_to_edit)
		self.assertContains(reloaded_page, f'data-supply-for="{region_to_edit}"')

	def test_existing_regions_need_explicit_replacement_confirmation(self):
		self.preview(make_boundary_image())
		draft = MapImportDraft.objects.get(map_template=self.map_template)
		accept_url = reverse(
			"accept_image_import",
			kwargs={"map_id": self.map_template.id, "draft_id": draft.id},
		)
		response = self.client.post(accept_url, {})

		self.assertEqual(response.status_code, 400)
		self.map_template.refresh_from_db()
		self.assertEqual(self.map_template.map_data, self.original_map_data)
		self.assertFalse(self.map_template.source_image)

	def test_cancelling_import_deletes_only_the_draft(self):
		self.preview(make_boundary_image())
		draft = MapImportDraft.objects.get(map_template=self.map_template)
		draft_image_name = draft.source_image.name
		cancel_url = reverse(
			"cancel_image_import",
			kwargs={"map_id": self.map_template.id, "draft_id": draft.id},
		)

		with self.captureOnCommitCallbacks(execute=True):
			response = self.client.post(cancel_url)

		self.assertRedirects(response, reverse("map_editor", kwargs={"map_id": self.map_template.id}))
		self.assertFalse(draft.source_image.storage.exists(draft_image_name))
		self.assertEqual(MapImportDraft.objects.count(), 0)
		self.map_template.refresh_from_db()
		self.assertEqual(self.map_template.map_data, self.original_map_data)
		self.assertFalse(self.map_template.source_image)

	def test_upload_rejects_non_images_with_a_clear_error(self):
		response = self.client.post(
			self.preview_url,
			{"image": SimpleUploadedFile("not-an-image.gif", b"GIF89a", content_type="image/gif")},
		)

		self.assertEqual(response.status_code, 400)
		self.assertContains(response, "Velg et PNG- eller JPG-bilde", status_code=400)
		self.assertEqual(MapImportDraft.objects.count(), 0)

	def preview(self, image, **options):
		payload = {
			"image": SimpleUploadedFile("map.png", image, content_type="image/png"),
			"line_threshold": "100",
			"minimum_area": "50",
		}
		payload.update(options)
		return self.client.post(self.preview_url, payload)


def make_boundary_image(open_partition=False, island=False):
	image = np.full((160, 160), 255, dtype=np.uint8)
	cv2.rectangle(image, (10, 10), (149, 149), 0, 4)
	if island:
		cv2.circle(image, (80, 80), 28, 0, 4)
	else:
		cv2.line(image, (80, 10), (80, 149), 0, 4)
		if open_partition:
			cv2.line(image, (80, 70), (80, 80), 255, 7)
	return cv2.imencode(".png", image)[1].tobytes()
