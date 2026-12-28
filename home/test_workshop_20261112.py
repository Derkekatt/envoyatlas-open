"""Workshop round 12 November 2026: names table, coasts/canals, open sea,
catalogue previews, no automatic copies and official catalogue handling."""
from copy import deepcopy
import json
import re
from unittest import skipUnless
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone
from shapely.geometry import LineString, Polygon, box

from .catalog import catalog_card_data, decorate_catalog_item, published_setup, published_setup_view
from .catalog_models import CatalogPreview
from .coast_merge import plan_coast_merge
from .coast_names import coast_display_context, location_label, snapshot_coast_metadata
from .connections import recompute_connections
from .godip_export import export_map, validate_export_geometry
from .map_layout import unit_anchor_context
from .map_symbols import geometry_analysis, svg_region_context
from .map_thumbnails import simplified_topology_paths, thumbnail
from .models import MapTemplate, Party, PartyDraft, StartSetup
from .open_sea import engine_board, open_sea_slots, parents, slot_id
from .setup_service import validate_setup
from .test_coast_names import coast_board
from .test_connections import board
from .test_godip_export import GO, topology_from_shapes
from .test_parties import fixture_draft, fixture_setup
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase, NorwegianTestCase as TestCase, VerifiedAdminClient


def ocean_board(slots=3):
    """west/north coasts and east_sea surround one open ocean."""
    shapes = {"ocean": box(10, 0, 40, 30), "west": box(0, 0, 10, 30), "east_sea": box(40, 0, 50, 30),
              "north": box(10, 30, 40, 40), "nw": box(0, 30, 10, 40), "ne": box(40, 30, 50, 40)}
    geometry = topology_from_shapes(shapes, 50, 40)
    data = board(shapes, {"ocean", "east_sea"}, {"nw", "ne"})
    data["id"] = "open-sea-map"
    for region in data["regions"]:
        if region["id"] == "ocean":
            region["open_sea"] = {"slots": slots}
        if region["id"] in {"west", "north"}:
            region["supply_center"] = True
    return recompute_connections(data, geometry), geometry


def fleet_edges(rules):
    return {frozenset((edge["from"], edge["to"])) for edge in rules["connections"] if "fleet" in edge["modes"]}


def path_polygons(path):
    rings = []
    for chunk in re.findall(r"M([^MZ]+)Z", path):
        numbers = [float(value) for value in chunk.split()]
        rings.append(list(zip(numbers[0::2], numbers[1::2])))
    return [Polygon(ring) for ring in rings if len(ring) >= 3]


def segmented(topology):
    """Mimic imported maps: every border segment is its own shared arc."""
    from .image_import import _decode_ring
    arcs, index, result = [], {}, deepcopy(topology)
    for geometry in result["objects"]["regions"]["geometries"]:
        polygons = geometry["arcs"] if geometry["type"] == "MultiPolygon" else [geometry["arcs"]]
        new_polygons = []
        for polygon in polygons:
            new_rings = []
            for ring in polygon:
                points = [tuple(point) for point in _decode_ring(ring, topology["arcs"])]
                references = []
                for first, second in zip(points, points[1:]):
                    if (first, second) in index:
                        references.append(index[(first, second)])
                    elif (second, first) in index:
                        references.append(~index[(second, first)])
                    else:
                        index[(first, second)] = len(arcs)
                        arcs.append([list(first), [second[0] - first[0], second[1] - first[1]]])
                        references.append(index[(first, second)])
                new_rings.append(references)
            new_polygons.append(new_rings)
        geometry["arcs"] = new_polygons if geometry["type"] == "MultiPolygon" else new_polygons[0]
    result["arcs"] = arcs
    return result


class OpenSeaRuleTests(SimpleTestCase):
    def test_export_replaces_ocean_with_circles_that_share_all_its_neighbours(self):
        data, geometry = ocean_board()
        rules = export_map(data, geometry)
        slots = [slot_id("ocean", index) for index in (1, 2, 3)]
        self.assertEqual(rules["open_seas"], {"ocean": slots})
        by_id = {region["id"]: region for region in rules["regions"]}
        for slot in slots:
            self.assertEqual(by_id[slot]["terrain"], "sea")
            self.assertFalse(by_id[slot]["supply_center"])
        edges = fleet_edges(rules)
        for slot in slots:
            for neighbour in ("west", "north", "east_sea"):
                self.assertIn(frozenset((slot, neighbour)), edges)
            for other in slots:
                self.assertNotIn(frozenset((slot, other)), edges)
        # The ocean surface itself is scenery: no unit can move there.
        self.assertFalse([edge for edge in rules["connections"] if "ocean" in (edge["from"], edge["to"])])
        self.assertNotIn("open_seas", engine_board(rules))
        self.assertEqual(engine_board(rules)["regions"], rules["regions"])
        validate_export_geometry(rules, snapshot_coast_metadata(data, geometry))
        # Exporting an already exported rule set does not expand it again.
        self.assertEqual(export_map(rules), rules)

    def test_ordinary_maps_export_exactly_as_before(self):
        data, geometry = ocean_board()
        for region in data["regions"]:
            region.pop("open_sea", None)
        rules = export_map(data, geometry)
        self.assertNotIn("open_seas", rules)
        self.assertEqual({region["id"] for region in rules["regions"]}, {"ocean", "west", "east_sea", "north", "nw", "ne"})

    def test_circles_lie_inside_the_ocean_apart_and_are_frozen_in_snapshots(self):
        data, geometry = ocean_board(5)
        analysis = geometry_analysis(geometry)
        slots = open_sea_slots(data, geometry, analysis=analysis)["ocean"]
        self.assertEqual([slot["index"] for slot in slots], [1, 2, 3, 4, 5])
        shape = analysis.shapes["ocean"]
        for slot in slots:
            circle = box(slot["x"] - slot["r"], slot["y"] - slot["r"], slot["x"] + slot["r"], slot["y"] + slot["r"])
            self.assertTrue(shape.contains(circle), slot)
        for index, first in enumerate(slots):
            for second in slots[index + 1:]:
                distance = ((first["x"] - second["x"]) ** 2 + (first["y"] - second["y"]) ** 2) ** .5
                self.assertGreater(distance, first["r"] + second["r"])
        visual = snapshot_coast_metadata(data, geometry)
        self.assertEqual(len(visual["open_sea_layout"]["ocean"]), 5)
        rules = export_map(data, geometry)
        frozen = open_sea_slots(rules, visual)["ocean"]
        self.assertEqual([(slot["x"], slot["y"]) for slot in frozen], [(slot["x"], slot["y"]) for slot in slots])

    def test_drawing_anchors_names_and_setup_rules_use_the_circles(self):
        data, geometry = ocean_board()
        rules = export_map(data, geometry)
        visual = snapshot_coast_metadata(data, geometry)
        rows = svg_region_context(visual, rules["regions"])
        circles = [row for row in rows if row.get("open_sea_slot")]
        self.assertEqual(len(circles), 3)
        self.assertTrue(all(row["path"].startswith("M ") and " A " in row["path"] for row in circles))
        ocean = next(row for row in rows if row["id"] == "ocean")
        self.assertEqual(ocean["terrain"], "sea")
        self.assertTrue(ocean["open_sea_parent"])
        anchors = unit_anchor_context(rules, visual)
        self.assertEqual(anchors[slot_id("ocean", 2)]["terrain"], "sea")
        self.assertEqual(location_label(rules, visual, slot_id("ocean", 2)), "Ocean 2")
        nations = [{"id": "red", "name": "Red", "color": "#aa0000"}]
        setup = {"schema_version": 1, "nations": nations, "territories": {}, "supply_centers": {}, "homes": {},
                 "units": [{"region": slot_id("ocean", 1), "nation": "red", "type": "Fleet"}]}
        validate_setup(setup, rules)
        setup["units"] = [{"region": "ocean", "nation": "red", "type": "Fleet"}]
        with self.assertRaisesMessage(ValueError, "åpent hav"):
            validate_setup(setup, rules)
        # The editor draws circles as decoration, never as extra selectable regions.
        editor_rows = svg_region_context(geometry, data["regions"], open_sea_slots=False)
        self.assertFalse([row for row in editor_rows if row.get("open_sea_slot")])

    @skipUnless(GO, "Go is required for real open-sea movement checks.")
    def test_godip_moves_into_any_circle_and_out_to_any_neighbour(self):
        from .engine_runtime import initialize_position, resolve_position
        data, geometry = ocean_board()
        rules = export_map(data, geometry)
        setup = {"id": "open-sea-setup", "map_id": rules["id"], "map_version": rules["version"],
                 "nations": ["Red", "Blue"], "homes": {"Red": ["west"], "Blue": ["north"]}}
        initialize_position(rules, setup)
        spring = {"year": 1901, "season": "Spring", "type": "Movement"}
        one, two = slot_id("ocean", 1), slot_id("ocean", 2)
        cases = (("west", two, True), ("north", one, True), (one, "east_sea", True), (one, "west", True),
                 (one, two, False), ("west", "ocean", False), ("east_sea", one, True))
        for source, target, legal in cases:
            with self.subTest(source=source, target=target):
                position = {"phase": spring, "units": {source: {"type": "Fleet", "nation": "Red"}}}
                resolved = resolve_position(rules, setup, position, [{"kind": "move", "from": source, "to": target}])
                self.assertEqual(resolved["resolutions"][source] == "OK", legal, resolved)
        # Two fleets can stand in the same ocean at once, in two circles.
        position = {"phase": spring, "units": {"west": {"type": "Fleet", "nation": "Red"}, "north": {"type": "Fleet", "nation": "Blue"}}}
        resolved = resolve_position(rules, setup, position, [{"kind": "move", "from": "west", "to": one},
                                                               {"kind": "move", "from": "north", "to": two}])
        self.assertIn(one, resolved["units"])
        self.assertIn(two, resolved["units"])


class CanalAndCoastTests(SimpleTestCase):
    def test_canal_merges_two_coasts_and_draws_a_canal_across_land(self):
        data, geometry, _ = coast_board()
        plan = plan_coast_merge(data, geometry, "port", ["north", "south"], "north", canal=True)
        summary = plan["summary"]
        self.assertTrue(summary["can_apply"], summary)
        self.assertTrue(summary["canal"])
        self.assertTrue(summary["collapsed"])
        self.assertTrue(summary["canal_path"].startswith("M "))
        port = next(region for region in plan["map_data"]["regions"] if region["id"] == "port")
        self.assertEqual(port["coasts"], [])
        rows = svg_region_context(plan["geometry_data"], plan["map_data"]["regions"])
        self.assertEqual(next(row for row in rows if row["id"] == "port")["canals"], [summary["canal_path"]])
        # One remaining coast: no separate coast name anywhere.
        self.assertEqual(coast_display_context(plan["map_data"], plan["geometry_data"])["port"], {})
        self.assertEqual(location_label(plan["map_data"], plan["geometry_data"], "port"), "port")
        # The canal crosses the land between the two shores.
        line = LineString([tuple(map(float, pair.split())) for pair in summary["canal_path"][2:].split(" L ")])
        self.assertTrue(box(10, 10, 20, 20).buffer(.01).covers(line))
        self.assertGreater(line.length, 9)

    def test_canal_needs_exactly_two_coasts_and_changes_the_confirmation_token(self):
        data, geometry, _ = coast_board()
        with self.assertRaisesMessage(ValueError, "nøyaktig to kyster"):
            plan_coast_merge(data, geometry, "port", ["north", "south"], "north", canal="yes")
        plain = plan_coast_merge(data, geometry, "port", ["north", "south"], "north")
        canal = plan_coast_merge(data, geometry, "port", ["north", "south"], "north", canal=True)
        self.assertNotEqual(plain["fingerprint"], canal["fingerprint"])
        self.assertFalse(plain["summary"]["canal"])
        self.assertNotIn("canals", json.dumps(plain["geometry_data"]))

    @skipUnless(GO, "Go is required for the canal movement check.")
    def test_fleet_enters_from_one_side_and_leaves_from_the_other(self):
        from .engine_runtime import resolve_position
        data, geometry, _ = coast_board()
        for region in data["regions"]:
            if region["id"] in {"west", "east"}:
                region["supply_center"] = True
        plan = plan_coast_merge(data, geometry, "port", ["north", "south"], "north", canal=True)
        rules = export_map(plan["map_data"], plan["geometry_data"])
        setup = {"id": "canal-test", "map_id": rules["id"], "map_version": rules["version"], "nations": ["Red", "Blue"],
                 "homes": {"Red": ["west"], "Blue": ["east"]}}
        spring = {"year": 1901, "season": "Spring", "type": "Movement"}
        for source, target, legal in (("north_sea", "port", True), ("south_sea", "port", True), ("port", "south_sea", True),
                                      ("port", "north_sea", True), ("north_sea", "south_sea", False)):
            with self.subTest(source=source, target=target):
                position = {"phase": spring, "units": {source: {"type": "Fleet", "nation": "Red"}}}
                resolved = resolve_position(rules, setup, position, [{"kind": "move", "from": source, "to": target}])
                self.assertEqual(resolved["resolutions"][source] == "OK", legal, resolved)


class ThumbnailTests(SimpleTestCase):
    def test_imported_style_maps_get_a_small_gap_free_preview(self):
        wiggle = [(20 + (index % 2) * .4, index * .25) for index in range(0, 161)]
        left = Polygon([(0, 0)] + wiggle + [(0, 40)])
        right = Polygon([(40, 0), (40, 40)] + list(reversed(wiggle)))
        topology = segmented(topology_from_shapes({"left": left, "right": right}, 40, 40))
        self.assertGreater(len(topology["arcs"]), 150)
        paths, border = simplified_topology_paths(topology, detail=60)
        first, second = path_polygons(paths["left"])[0], path_polygons(paths["right"])[0]
        # Both neighbours reuse the same simplified border chain: no slivers.
        shared = first.boundary.intersection(second.boundary)
        self.assertGreater(shared.length, 39)
        self.assertLess(first.intersection(second).area, 1e-6)
        self.assertLess(len(paths["left"]), len(" ".join(f"{x} {y}" for x, y in left.exterior.coords)))
        preview = thumbnail({"regions": [{"id": "left", "terrain": "land", "supply_center": True},
                                         {"id": "right", "terrain": "sea"}]}, topology)
        self.assertEqual({row["id"] for row in preview["regions"]}, {"left", "right"})
        self.assertTrue(preview["regions"][0].get("supply_center"))


class WorkshopViewTests(TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        users = get_user_model().objects
        self.owner = users.create_user("kartskaper", password="testpassword")
        self.other = users.create_user("spiller", password="testpassword")
        self.admin = users.create_superuser("admin", "admin@example.invalid", "testpassword")

    def publish(self, setup):
        setup.is_shared = True
        setup.published_data = published_setup(setup)
        setup.published_data["published_at"] = timezone.now().isoformat()
        setup.save(update_fields=["is_shared", "published_data"])

    def test_name_table_saves_hundreds_of_names_in_one_draft_save(self):
        regions = [{"id": f"r{index}", "name": f"Region {index}", "terrain": "land", "supply_center": False}
                   for index in range(700)]
        board_map = MapTemplate.objects.create(owner=self.owner, name="Stort kart", editor_state={"import_accepted": True, "step": 4},
                                               map_data={"schema_version": 1, "id": "big", "version": 3, "regions": regions, "connections": []})
        self.client.force_login(self.owner)
        changes = [{"id": f"r{index}", "name": f"  Rettet {index} "} for index in range(700)]
        response = self.client.post(reverse("wizard_save", args=[board_map.pk]), json.dumps({"step": 2, "revision": 3, "changes": changes}),
                                    content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        board_map.refresh_from_db()
        self.assertEqual(board_map.map_data["regions"][699]["name"], "Rettet 699")
        self.assertEqual(board_map.map_data["version"], 4)
        self.client.force_login(self.other)
        denied = self.client.post(reverse("wizard_save", args=[board_map.pk]), json.dumps({"step": 2, "revision": 4, "changes": []}),
                                  content_type="application/json")
        self.assertEqual(denied.status_code, 403)

    def test_editor_saves_open_sea_choice_and_rejects_invalid_values(self):
        data, geometry = ocean_board()
        data.update(id="ocean-editor", version=2)
        for region in data["regions"]:
            region.pop("open_sea", None)
        board_map = MapTemplate.objects.create(owner=self.owner, name="Hav", map_data=data, geometry_data=geometry,
                                               editor_state={"import_accepted": True, "step": 3})
        self.client.force_login(self.owner)
        url = reverse("wizard_save", args=[board_map.pk])
        response = self.client.post(url, json.dumps({"step": 2, "revision": 2, "changes": [{"id": "ocean", "open_sea": 4}]}),
                                    content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(len(response.json()["open_sea_slots"]), 4)
        board_map.refresh_from_db()
        self.assertEqual(next(r for r in board_map.map_data["regions"] if r["id"] == "ocean")["open_sea"], {"slots": 4})
        page = self.client.get(reverse("map_editor", args=[board_map.pk]))
        self.assertContains(page, 'id="names-table-section"')
        self.assertContains(page, '<option value="open_sea">')
        self.assertContains(page, 'id="region-open-slots"')
        self.assertContains(page, 'id="open-sea-slot-data"')
        for change, message in (({"id": "ocean", "open_sea": 20}, "mellom 2 og 12"), ({"id": "west", "open_sea": 3}, "Bare sjøregioner")):
            response = self.client.post(url, json.dumps({"step": 2, "revision": 3, "changes": [change]}), content_type="application/json")
            self.assertEqual(response.status_code, 400)
            self.assertIn(message, response.json()["error"])
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        response = self.client.post(url, json.dumps({"step": 2, "revision": 3, "changes": [{"id": "ocean", "open_sea": 1}]}), content_type="application/json")
        self.assertIn("between 2 and 12", response.json()["error"])
        # Turning the ocean into land removes its circles.
        response = self.client.post(url, json.dumps({"step": 3, "revision": 3, "changes": [{"id": "ocean", "region_kind": "land"}]}),
                                    content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        board_map.refresh_from_db()
        self.assertNotIn("open_sea", next(r for r in board_map.map_data["regions"] if r["id"] == "ocean"))

    def test_large_maps_get_cached_catalogue_previews(self):
        source, setup = fixture_setup(self.owner, region_count=4, nation_count=2)
        # Make the stored geometry look like an imported map with many arcs.
        source.geometry_data = segmented(source.geometry_data)
        source.geometry_data["arcs"] += [[[0, 0], [0, 0]]] * 3200
        source.save(update_fields=["geometry_data"])
        self.client.force_login(self.owner)
        request = RequestFactory().get("/")
        request.user = self.owner
        from .catalog import catalog_queryset
        item = catalog_queryset(request, "map").get(pk=source.pk)
        self.assertIn("geometry_data", item.get_deferred_fields())
        decorate_catalog_item(request, "map", item)
        self.assertTrue(item.catalog_preview)
        self.assertEqual(CatalogPreview.objects.filter(kind="map", target_id=source.pk, scope="own").count(), 1)
        item = catalog_queryset(request, "map").get(pk=source.pk)
        with patch("home.catalog._compute_card", side_effect=AssertionError("must reuse the stored preview")):
            decorate_catalog_item(request, "map", item)
        self.assertTrue(item.catalog_preview)
        page = self.client.get(reverse("workshop"))
        self.assertContains(page, "catalog-preview-region")
        self.assertNotContains(page, "Forhåndsvisning er ikke tilgjengelig")

    def test_setup_and_party_from_published_content_add_no_copies(self):
        source, setup = fixture_setup(self.owner, region_count=4, nation_count=2)
        source.is_shared = True
        source.published_data = {"name": source.name, "description": "", "map_data": deepcopy(source.map_data),
                                 "geometry_data": deepcopy(source.geometry_data), "completed": False,
                                 "published_at": timezone.now().isoformat()}
        source.save(update_fields=["is_shared", "published_data"])
        self.publish(setup)
        frozen = deepcopy(setup.published_data)
        setup.setup_data["nations"][0]["name"] = "Privat endring"
        setup.save(update_fields=["setup_data"])
        self.client.force_login(self.other)
        maps_before = MapTemplate.objects.count()
        response = self.client.post(reverse("setup_create"), {"map_id": str(source.pk), "name": "Mitt oppsett"})
        self.assertEqual(response.status_code, 302, response.content)
        created = StartSetup.objects.get(owner=self.other)
        self.assertEqual(created.map_template_id, source.pk)
        self.assertEqual(MapTemplate.objects.count(), maps_before)
        self.assertNotContains(self.client.get(reverse("workshop"), {"category": "mine"}), "– kopi")
        response = self.client.post(reverse("setup_party", args=[setup.pk]))
        draft = PartyDraft.objects.get(owner=self.other)
        self.assertEqual(draft.setup_id, setup.pk)
        self.assertEqual(StartSetup.objects.filter(owner=self.other).count(), 1)
        draft = fixture_draft(self.other, source, setup)
        from .party_service import open_registration
        with patch("home.engine_runtime.initialize_position", return_value={}):
            party = open_registration(draft.pk, self.other)
        self.assertEqual(party.setup_snapshot["nations"][0]["name"], frozen["setup_data"]["nations"][0]["name"])
        self.assertNotIn("Privat endring", json.dumps(party.setup_snapshot))
        self.assertEqual(party.setup_rules["id"], str(setup.pk))
        # Unpublished setups can no longer be used for a new party.
        setup.is_shared = False
        setup.save(update_fields=["is_shared"])
        draft = fixture_draft(self.other, source, setup)
        with self.assertRaisesMessage(ValueError, "ikke lenger publisert"):
            open_registration(draft.pk, self.other)

    def test_administrator_marks_own_or_published_maps_official(self):
        source, setup = fixture_setup(self.admin, region_count=4, nation_count=2)
        self.client.force_login(self.admin)
        page = self.client.get(reverse("catalog_detail", args=["map", source.pk]))
        self.assertContains(page, reverse("catalog_official", args=["map", source.pk]))
        confirm = self.client.get(reverse("catalog_official", args=["map", source.pk]))
        self.assertEqual(confirm.status_code, 200)
        response = self.client.post(reverse("catalog_official", args=["map", source.pk]), {
            "confirm": "yes", "official": "yes", "confirm_publication": "yes",
            "revision": confirm.context["official_revision"]})
        self.assertEqual(response.status_code, 302, getattr(response, "content", b"")[:500])
        source.refresh_from_db()
        self.assertTrue(source.is_builtin)
        listing = self.client.get(reverse("workshop"), {"category": "official"})
        self.assertContains(listing, source.name)
        # Another creator's private map is not offered; their published one is.
        private, _ = fixture_setup(self.owner, region_count=4, nation_count=2)
        self.assertEqual(self.client.get(reverse("catalog_official", args=["map", private.pk])).status_code, 404)
        # Copy, adjust and swap: the copy replaces the old official map in one step.
        self.client.post(reverse("map_copy", args=[source.pk]))
        copy = MapTemplate.objects.filter(owner=self.admin, is_builtin=False).exclude(pk=source.pk).latest("created_at")
        confirm = self.client.get(reverse("catalog_official", args=["map", copy.pk]))
        self.assertContains(confirm, 'name="replaces"')
        self.assertContains(confirm, f'value="{source.pk}"')
        response = self.client.post(reverse("catalog_official", args=["map", copy.pk]), {
            "confirm": "yes", "official": "yes", "confirm_publication": "yes", "replaces": str(source.pk),
            "revision": confirm.context["official_revision"]})
        self.assertEqual(response.status_code, 302)
        source.refresh_from_db()
        copy.refresh_from_db()
        self.assertTrue(copy.is_builtin)
        self.assertFalse(source.is_builtin)
        self.assertTrue(source.is_shared)
