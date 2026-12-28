"""Amphibious regions, «Bytt kartversjon» and the strait plan (21 December 2026)."""
import json
from copy import deepcopy

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils.translation import override
from shapely.geometry import Point, box

from .geometry_repair import apply_operations, diagnose_and_repair, geometry_shapes
from .map_completion import complete_map
from .map_snapshots import snapshot_map
from .map_symbols import geometry_properties, svg_region_context, symbol_context
from .models import MapTemplate, Party, StartSetup
from .region_plan import KNOWN_PLANS, PlanError, edge_diff, read_plan, run_plan
from .selection_actions import merge_selected
from .setup_rebase import carry_setup, referenced_share
from .setup_service import validate_setup
from .test_geometry_repair import topology_from_shapes
from .testing_helpers import NorwegianSimpleTestCase, NorwegianTestCase
from .water_areas import land_part, parse_water_path, water_path, water_shape

STRAIT = box(45, 30, 55, 50)
CUT = [[40, 40], [60, 40]]


def strait_fixture():
    """Two seas that meet only through a strait between two lands."""
    shapes = {"north": box(0, 0, 100, 30), "south": box(0, 50, 100, 80).union(STRAIT),
              "west": box(0, 30, 45, 50), "east": box(55, 30, 100, 50)}
    topology = topology_from_shapes(shapes)
    for geometry in topology["objects"]["regions"]["geometries"]:
        if geometry["id"] == "west":
            geometry["properties"]["sc_position"] = {"x": 20, "y": 40}
    rules = {"schema_version": 1, "id": "8f3c1a52-7a0b-4a43-9b7e-2f7bb8a10c21", "version": 1, "connections": [],
             "regions": [{"id": "north", "name": "Nord", "terrain": "sea", "region_kind": "sea", "coast_override": "auto", "supply_center": False},
                         {"id": "south", "name": "Sør", "terrain": "sea", "region_kind": "sea", "coast_override": "auto", "supply_center": False},
                         {"id": "west", "name": "Vest", "terrain": "coast", "region_kind": "land", "coast_override": "auto", "supply_center": True},
                         {"id": "east", "name": "Øst", "terrain": "coast", "region_kind": "land", "coast_override": "auto", "supply_center": True}]}
    return rules, topology


def strait_preview():
    rules, topology = strait_fixture()
    with override("nb"):
        return diagnose_and_repair(rules, topology, smoothing=0, compute_terrain=True)


def split_and_merge(preview, target="west"):
    with override("nb"):
        split = apply_operations(preview, [{"action": "split_region", "source_id": "south", "split_line": json.dumps(CUT)}])
        piece = split["split_regions"][-1]["target_id"]
        merged = merge_selected(split, {"action": "merge_amphibious", "target_id": target, "source_ids": [piece],
                                        "name_resolution": "target", "sc_resolution": "target"})
    return merged, piece


class WaterPathTests(NorwegianSimpleTestCase):
    def test_outline_round_trip_keeps_holes_and_drops_slivers(self):
        ring = box(0, 0, 40, 40).difference(box(10, 10, 20, 20)).union(box(60, 0, 60.5, 1))
        path = water_path(ring)
        self.assertNotIn("60.5", path)
        shape = parse_water_path(path)
        self.assertAlmostEqual(shape.area, 1500)
        self.assertFalse(shape.contains(Point(15, 15)))
        for bad in ("M 0 0 L 1", "Q 1 2", "M 0 0 L x 1 Z"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_water_path(bad)

    def test_land_part_leaves_the_water_out_but_never_everything(self):
        region = box(0, 0, 100, 10)
        props = {"water_areas": [{"path": water_path(box(50, 0, 100, 10))}]}
        self.assertAlmostEqual(land_part(region, props).area, 500)
        self.assertEqual(land_part(region, {}), region)
        almost_water = {"water_areas": [{"path": water_path(box(0.5, 0, 100, 10))}]}
        self.assertEqual(land_part(region, almost_water), region)


class AmphibiousMergeTests(NorwegianSimpleTestCase):
    def test_strait_becomes_water_in_the_land_and_the_seas_stop_meeting(self):
        preview = strait_preview()
        self.assertIn("south", preview["map_data"]["geographic_neighbors"]["north"])
        before = deepcopy(preview)
        merged, piece = split_and_merge(preview)
        self.assertEqual(preview, before)
        regions = {region["id"]: region for region in merged["map_data"]["regions"]}
        self.assertNotIn(piece, regions)
        self.assertEqual((regions["west"]["region_kind"], regions["west"]["name"]), ("land", "Vest"))
        self.assertTrue(regions["west"]["supply_center"])
        shapes = geometry_shapes(merged["geometry_data"])
        self.assertAlmostEqual(shapes["west"].area, 1000)
        properties = geometry_properties(merged["geometry_data"], "west")
        self.assertTrue(water_shape(properties).equals(box(45, 30, 55, 40)))
        self.assertAlmostEqual(land_part(shapes["west"], properties).area, 900)
        neighbours = merged["map_data"]["geographic_neighbors"]
        self.assertNotIn("south", neighbours["north"])
        self.assertTrue({"north", "south", "east"} <= set(neighbours["west"]))
        self.assertTrue(any("amfibisk region" in message for message in merged["warnings"]))
        # Name and SC marker stay on the land, not in the strait.
        label = properties["label_position"]
        self.assertTrue(box(0, 30, 45, 50).contains(Point(label)))
        self.assertEqual(properties["sc_position"], {"x": 20, "y": 40})
        self.assertFalse(geometry_properties(merged["geometry_data"], "south").get("water_areas"))

    def test_map_views_draw_the_water_and_keep_symbols_on_land(self):
        merged, _piece = split_and_merge(strait_preview())
        regions = merged["map_data"]["regions"]
        drawn = {item["id"]: item for item in svg_region_context(merged["geometry_data"], regions)}
        self.assertEqual(len(drawn["west"]["water"]), 1)
        self.assertEqual(drawn["east"]["water"], [])
        self.assertTrue(parse_water_path(drawn["west"]["water"][0]).equals(box(45, 30, 55, 40)))
        symbols = symbol_context(merged["geometry_data"], regions)
        x, y = symbols["west"]["sc_x"], symbols["west"]["sc_y"]
        self.assertLess(float(x), 45)

    def test_later_edits_carry_the_water_and_a_sea_never_keeps_it(self):
        merged, _piece = split_and_merge(strait_preview())
        with override("nb"):
            split = apply_operations(merged, [{"action": "split_region", "source_id": "west", "split_line": json.dumps([[30, 25], [30, 55]])}])
        # The SC marker (x = 20) keeps «west» in the western part; the water
        # goes with the eastern part, where it lies.
        new_id = split["split_regions"][-1]["target_id"]
        self.assertTrue(water_shape(geometry_properties(split["geometry_data"], new_id)).equals(box(45, 30, 55, 40)))
        self.assertFalse(geometry_properties(split["geometry_data"], "west").get("water_areas"))
        # Merging the land with its water into the sea turns it all into sea.
        with override("nb"):
            sea = merge_selected(merged, {"action": "merge_many", "target_id": "south", "source_ids": ["west"],
                                          "name_resolution": "target", "sc_resolution": "none"})
        self.assertFalse(any(geometry.get("properties", {}).get("water_areas")
                             for geometry in sea["geometry_data"]["objects"]["regions"]["geometries"]))

    def test_wrong_choices_are_refused(self):
        preview = strait_preview()
        with override("nb"):
            for target, sources in (("north", ["west"]), ("west", ["east"]), ("south", ["north"])):
                with self.subTest(target=target), self.assertRaisesMessage(ValueError, "Velg minst én landregion og én sjøregion"):
                    merge_selected(preview, {"action": "merge_amphibious", "target_id": target, "source_ids": sources,
                                             "name_resolution": "target", "sc_resolution": "target"})
            # The far part of a split sea does not touch the land region.
            split = apply_operations(preview, [{"action": "split_region", "source_id": "south", "split_line": json.dumps([[-5, 65], [105, 65]])}])
            far = split["split_regions"][-1]["target_id"]
            self.assertTrue(geometry_shapes(split["geometry_data"])[far].equals(box(0, 65, 100, 80)))
            with self.assertRaisesMessage(ValueError, "henger ikke sammen"):
                merge_selected(split, {"action": "merge_amphibious", "target_id": "west", "source_ids": [far],
                                       "name_resolution": "target", "sc_resolution": "target"})


def two_nations():
    return [{"id": "red", "name": "Rød", "color": "#b84a48"}, {"id": "blue", "name": "Blå", "color": "#4675ab"}]


class CarrySetupTests(NorwegianSimpleTestCase):
    def rules(self, **changes):
        regions = {"a": {"id": "a", "name": "Alfa", "terrain": "coast", "supply_center": True, "coasts": []},
                   "b": {"id": "b", "name": "Beta", "terrain": "land", "supply_center": True},
                   "c": {"id": "c", "name": "Gamma", "terrain": "coast", "supply_center": True, "coasts": ["nc", "sc"]},
                   "s": {"id": "s", "name": "Havet", "terrain": "sea", "supply_center": False}}
        for region_id, change in changes.items():
            if change is None:
                regions.pop(region_id)
            else:
                regions[region_id] = {**regions[region_id], **change}
        return {"schema_version": 1, "id": "x", "version": 2, "regions": list(regions.values()), "connections": []}

    def setup(self):
        return {"schema_version": 1, "nations": two_nations(),
                "territories": {"a": "red", "b": "blue"}, "supply_centers": {"a": "red", "b": "blue", "c": "red"},
                "homes": {"a": "red", "b": "blue"},
                "units": [{"region": "a", "nation": "red", "type": "Fleet"}, {"region": "b", "nation": "blue", "type": "Army"},
                          {"region": "c/nc", "nation": "red", "type": "Fleet"}, {"region": "s", "nation": "blue", "type": "Fleet"}]}

    def test_same_regions_keep_everything(self):
        with override("nb"):
            data, report = carry_setup(self.setup(), self.rules(), self.rules())
        self.assertEqual(data, validate_setup(self.setup(), self.rules()))
        self.assertEqual(report, [])
        self.assertEqual(referenced_share(self.setup(), self.rules()), 1.0)

    def test_what_no_longer_fits_is_left_out_and_listed(self):
        new = self.rules(b=None, a={"supply_center": False}, s={"terrain": "blocked"})
        with override("nb"):
            data, report = carry_setup(self.setup(), self.rules(), new)
        self.assertEqual(data["territories"], {"a": "red"})
        self.assertEqual(data["supply_centers"], {"c": "red"})
        self.assertEqual(data["homes"], {})
        self.assertEqual([unit["region"] for unit in data["units"]], ["a", "c/nc"])
        self.assertEqual(data["nations"], two_nations())
        reasons = {(item["field"], item["region"]): item["reason"] for item in report}
        self.assertIn("finnes ikke", reasons[("territories", "Beta")])
        self.assertIn("ikke et forsyningssenter", reasons[("supply_centers", "Alfa")])
        self.assertIn(("units", "Havet"), reasons)
        self.assertEqual(report[0]["nation"], "Blå")

    def test_fleet_coasts_follow_only_an_unambiguous_change(self):
        new = self.rules(a={"coasts": ["kyst1"]}, c={"coasts": []})
        with override("nb"):
            data, report = carry_setup(self.setup(), self.rules(), new)
        self.assertIn({"region": "a/kyst1", "nation": "red", "type": "Fleet"}, data["units"])
        self.assertIn({"region": "c", "nation": "red", "type": "Fleet"}, data["units"])
        self.assertEqual(sorted(item["region"] for item in report if item.get("changed")), ["Alfa", "Gamma"])
        two = self.rules(a={"coasts": ["nc", "sc"]})
        with override("nb"):
            data, report = carry_setup(self.setup(), self.rules(), two)
        self.assertNotIn("a", [unit["region"].partition("/")[0] for unit in data["units"]])
        self.assertTrue(any(item["region"] == "Alfa" and not item.get("changed") for item in report))


class StraitPlanTests(NorwegianTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="kartbygger", password="test-pass-strait")
        preview = strait_preview()
        self.map = MapTemplate.objects.create(id=preview["map_data"]["id"], owner=self.user, name="Sundkart",
                                              map_data=preview["map_data"], geometry_data=preview["geometry_data"])
        with override("nb"):
            self.map, *_ = complete_map(self.map.pk, self.map.map_data["version"])
        self.version = self.map.map_data["version"]
        snapshot = snapshot_map(self.map, version=self.version)
        data = {"schema_version": 1, "nations": two_nations(), "territories": {"west": "red", "east": "blue"},
                "supply_centers": {"west": "red", "east": "blue"}, "homes": {"west": "red", "east": "blue"},
                "units": [{"region": "west", "nation": "red", "type": "Army"}, {"region": "south", "nation": "blue", "type": "Fleet"},
                          {"region": "north", "nation": "red", "type": "Fleet"}]}
        self.setup = StartSetup.objects.create(owner=self.user, map_template=self.map, name="Sundoppsett",
                                               setup_data=validate_setup(data, snapshot["map_rules"]), **snapshot)
        self.plan = [{"sea": "Sør", "land": "Vest", "line": CUT}]

    def publish_as_official(self):
        approved = self.map.approved_versions.first()
        self.map.is_builtin = self.map.is_shared = True
        self.map.published_data = {"name": approved.name, "description": "", "map_data": deepcopy(approved.map_data),
                                   "geometry_data": deepcopy(approved.geometry_data), "completed": True,
                                   "published_at": "2026-12-21T00:00:00+00:00", "map_rules": deepcopy(approved.map_rules)}
        self.map.save()
        self.setup.is_builtin = self.setup.is_shared = True
        self.setup.published_data = {"name": self.setup.name, "description": "", "map_name": self.setup.map_name,
                                     "map_rules": deepcopy(self.setup.map_rules), "map_geometry": deepcopy(self.setup.map_geometry),
                                     "setup_data": deepcopy(self.setup.setup_data), "revision": 1, "published_at": "2026-12-21T00:00:00+00:00"}
        self.setup.save()

    def test_known_plans_read_and_bad_plans_are_refused(self):
        self.assertEqual(read_plan("traditional-europe-straits"), KNOWN_PLANS["traditional-europe-straits"])
        for text in ("[]", '[{"sea": "x"}]', '[{"sea": "x", "land": "y", "line": [], "piece": "other"}]'):
            with self.subTest(text=text), self.assertRaises(PlanError):
                read_plan(text)

    def test_dry_run_changes_nothing_and_apply_moves_map_publication_and_setup(self):
        self.publish_as_official()
        party_rules = deepcopy(self.setup.published_data["map_rules"])
        before = (deepcopy(self.map.map_data), self.map.approved_versions.count(), deepcopy(self.setup.setup_data))
        with override("nb"):
            summary = run_plan(self.map.pk, self.plan, [self.setup.pk])
        self.assertFalse(summary["applied"])
        self.assertIn(["Nord", "Sør", "fleet"], [list(edge) for edge in summary["removed"]])
        self.map.refresh_from_db()
        self.setup.refresh_from_db()
        self.assertEqual((self.map.map_data, self.map.approved_versions.count(), self.setup.setup_data), before)
        with override("nb"):
            summary = run_plan(self.map.pk, self.plan, [self.setup.pk], apply=True)
        self.map.refresh_from_db()
        self.setup.refresh_from_db()
        new_version = summary["to_version"]
        self.assertGreater(new_version, self.version)
        self.assertEqual(self.map.approved_versions.first().version, new_version)
        self.assertTrue(self.map.is_builtin)
        self.assertEqual(self.map.published_data["map_data"]["version"], new_version)
        self.assertEqual(self.setup.map_rules["version"], new_version)
        self.assertEqual(self.setup.published_data["map_rules"]["version"], new_version)
        self.assertEqual(self.setup.published_data["revision"], self.setup.revision)
        self.assertEqual(len(self.setup.setup_data["units"]), 3)
        self.assertEqual(summary["setups"][str(self.setup.pk)]["changes"], [])
        removed, added = edge_diff(party_rules, self.setup.map_rules)
        self.assertIn(("Nord", "Sør", "fleet"), removed)
        # Running it again is refused: the seas no longer meet through a strait to split.
        with override("nb"), self.assertRaises(Exception):
            run_plan(self.map.pk, [{"sea": "Sør", "land": "Vest", "line": [[46, 1], [54, 1]]}], [], apply=True)

    def test_unfinished_draft_or_foreign_setup_is_refused(self):
        other = MapTemplate.objects.create(owner=self.user, name="Annet", map_data=deepcopy(self.map.map_data),
                                           geometry_data=deepcopy(self.map.geometry_data))
        foreign = StartSetup.objects.create(owner=self.user, map_template=other, name="Fremmed", setup_data=self.setup.setup_data,
                                            map_rules=self.setup.map_rules, map_geometry=self.setup.map_geometry, map_name="Annet")
        with override("nb"), self.assertRaisesMessage(PlanError, "hører ikke til"):
            run_plan(self.map.pk, self.plan, [foreign.pk])
        self.map.map_data["version"] += 1
        self.map.save()
        with override("nb"), self.assertRaisesMessage(PlanError, "uferdig utkast"):
            run_plan(self.map.pk, self.plan, [])

    def test_owner_moves_a_setup_with_bytt_kartversjon(self):
        with override("nb"):
            run_plan(self.map.pk, self.plan, [], apply=True)
        self.client.login(username="kartbygger", password="test-pass-strait")
        url = reverse("setup_rebase", kwargs={"setup_id": self.setup.pk})
        editor = self.client.get(reverse("setup_editor", kwargs={"setup_id": self.setup.pk}))
        self.assertContains(editor, url)
        page = self.client.get(url)
        new_version = self.map.approved_versions.first().version
        key = f"{self.map.pk}:{new_version}"
        self.assertContains(page, f'value="{key}"')
        self.assertNotContains(page, f'value="{self.map.pk}:{self.version}"')
        preview = self.client.get(url, {"version": key})
        self.assertContains(preview, "Ingenting faller bort.")
        unconfirmed = self.client.post(url, {"version": key, "revision": self.setup.revision})
        self.assertEqual(unconfirmed.status_code, 302)
        self.setup.refresh_from_db()
        self.assertEqual(self.setup.map_rules["version"], self.version)
        stale = self.client.post(url, {"version": key, "revision": self.setup.revision + 5, "confirm": "yes"})
        self.setup.refresh_from_db()
        self.assertEqual(self.setup.map_rules["version"], self.version)
        self.assertEqual(stale.status_code, 302)
        done = self.client.post(url, {"version": key, "revision": self.setup.revision, "confirm": "yes"})
        self.assertRedirects(done, reverse("setup_editor", kwargs={"setup_id": self.setup.pk}), fetch_redirect_response=False)
        self.setup.refresh_from_db()
        self.assertEqual(self.setup.map_rules["version"], new_version)
        self.assertEqual(self.setup.revision, 2)
        self.assertEqual(len(self.setup.setup_data["units"]), 3)
        self.assertFalse(Party.objects.exists())

    def test_others_cannot_use_or_see_the_page_and_unknown_versions_are_refused(self):
        stranger = get_user_model().objects.create_user(username="fremmed", password="test-pass-strait")
        url = reverse("setup_rebase", kwargs={"setup_id": self.setup.pk})
        self.client.force_login(stranger)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.user)
        page = self.client.get(url)
        self.assertContains(page, "Det finnes ingen annen ferdig kartversjon")
        refused = self.client.get(url, {"version": f"{self.map.pk}:999"}, follow=True)
        self.assertContains(refused, "Velg en av de ferdige kartversjonene")

    def test_official_map_offers_its_published_version_to_a_copied_setup(self):
        with override("nb"):
            run_plan(self.map.pk, self.plan, [], apply=True)
        self.map.refresh_from_db()
        approved = self.map.approved_versions.first()
        self.map.is_builtin = self.map.is_shared = True
        self.map.published_data = {"name": approved.name, "description": "", "map_data": deepcopy(approved.map_data),
                                   "geometry_data": deepcopy(approved.geometry_data), "completed": True,
                                   "published_at": "2026-12-21T00:00:00+00:00", "map_rules": deepcopy(approved.map_rules)}
        self.map.save()
        player = get_user_model().objects.create_user(username="spiller", password="test-pass-strait")
        copy = StartSetup.objects.create(owner=player, map_template=self.map, name="Min kopi", setup_data=self.setup.setup_data,
                                         map_rules=self.setup.map_rules, map_geometry=self.setup.map_geometry, map_name=self.setup.map_name)
        self.client.force_login(player)
        page = self.client.get(reverse("setup_rebase", kwargs={"setup_id": copy.pk}))
        self.assertContains(page, f'value="{self.map.pk}:{approved.version}"')
        self.assertContains(page, "(samme kart)")


class OneCoastForAllShoresTests(NorwegianTestCase):
    """Denmark in Traditional Europe has one named coast for all its shores."""

    def test_every_new_shore_part_joins_the_one_coast(self):
        from .coast_repair import repair_stale_coasts
        from .connections import recompute_connections, set_region_coasts
        from .map_validation import validation_report
        from .test_connections import report_by_id, split_port
        from .test_godip_export import topology_from_shapes as port_topology
        shapes, data, _ = split_port()
        geometry = port_topology(shapes, width=30, height=30)
        parts = [item["id"] for item in report_by_id(data, geometry)["port"]["coast_components"]]
        self.assertEqual(len(parts), 2)
        data = set_region_coasts(data, geometry, "port", ["kyst1"], {part: "kyst1" for part in parts}, allow_disconnected=True)
        self.assertTrue(validation_report(data, geometry)["valid"])
        # Both shore parts get new IDs, as after the amphibious merge.
        assignments = data["connection_state"]["coast_assignments"]["port"]
        for part in parts:
            assignments["shore-old-" + part[-6:]] = assignments.pop(part)
        data = recompute_connections(data, geometry)
        self.assertFalse(validation_report(data, geometry)["valid"])
        with override("nb"):
            repaired = repair_stale_coasts(data, geometry)
        self.assertEqual(repaired[0]["assignments"], {part: "kyst1" for part in parts})
        data = recompute_connections(data, geometry)
        self.assertTrue(validation_report(data, geometry)["valid"])


class DiscordPictureTests(NorwegianSimpleTestCase):
    def test_water_is_painted_over_the_owner_colour_with_islands_kept(self):
        from io import BytesIO
        from PIL import Image
        from .discord_map import render_data
        water = water_path(box(50, 0, 100, 50).difference(box(70, 20, 80, 30)))
        data = {"map": {"width": 100, "height": 50, "border_path": "", "symbol_sizes": {},
                        "regions": [{"path": "M0 0 L100 0 L100 50 L0 50 Z", "fill": "#aa2222", "name": "Danmark",
                                     "label_x": 25, "label_y": 25, "water": [water]}]},
                "units": [], "orders": [], "locations": [], "phase": {"type": "Movement"}, "sc_counts": []}
        image = Image.open(BytesIO(render_data(data, long_side=400))).convert("RGB")
        scale = 400 / 100
        # The picture has a header above the map: start at the first red row.
        offset = next(row for row in range(image.height) if image.getpixel((round(10 * scale), row)) == (170, 34, 34))

        def colour(x, y):
            return image.getpixel((round(x * scale), round(y * scale + offset)))
        self.assertEqual(colour(10, 10), (170, 34, 34))
        self.assertEqual(colour(60, 10), (167, 213, 234))
        self.assertEqual(colour(75, 25), (170, 34, 34))
