"""Fleets along the water inside amphibious regions (29 December 2026).

A player made the inland sea of Japan part of an island region. Armies could
cross to the land around that water, but fleets could not, and the player was
not allowed to add the connections by hand either. See home/inner_shores.py.
"""
from copy import deepcopy
from random import Random
from unittest import skipUnless

from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils.translation import override
from shapely.affinity import scale
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

from .coast_names import snapshot_coast_metadata
from .connections import (coast_audit, map_connection_context, recompute_connections, set_connection_override,
                          set_region_coasts, _analysis)
from .engine_runtime import resolve_position
from .geometry_repair import apply_operations, diagnose_and_repair, geometry_shapes
from .godip_export import export_map
from .map_completion import complete_map
from .map_layout import unit_anchor_context
from .map_snapshots import snapshot_map
from .map_symbols import automatic_position, geometry_properties, json_copy
from .map_validation import coast_preparation_signature, prepare_coasts, prepare_completion
from .models import MapTemplate, StartSetup
from .selection_actions import merge_selected
from .setup_rebase import carry_setup
from .setup_service import validate_setup
from .terrain import recompute_terrain
from .test_amphibious_20261221 import split_and_merge, strait_preview, two_nations
from .test_geometry_repair import topology_from_shapes
from .test_godip_export import GO
from .testing_helpers import NorwegianSimpleTestCase, NorwegianTestCase, classic_board
from .water_areas import KEY, water_path

EUROPE = classic_board("traditional_europe.json")
# The routes the player asked for. Without the strait in the lands, two of them always followed it.
ROUTES = {("island", "tip"), ("island", "kyushu"), ("harbour", "plain")}
MISSING = {True: ROUTES, False: {("harbour", "plain")}}


def preview_of(shapes, seas, centres=()):
    """A map as region editing has it: every region in ``seas`` is sea, the rest is land."""
    rules = {"schema_version": 1, "id": "8f3c1a52-7a0b-4a43-9b7e-2f7bb8a10c21", "version": 1, "connections": [],
             "regions": [{"id": key, "name": key.capitalize(), "terrain": "sea" if key in seas else "land",
                          "region_kind": "sea" if key in seas else "land", "coast_override": "auto",
                          "supply_center": key in centres} for key in shapes]}
    _, _, width, height = unary_union(list(shapes.values())).bounds
    with override("nb"):
        return diagnose_and_repair(rules, topology_from_shapes(shapes, int(width), int(height)), smoothing=0, compute_terrain=True)


def amphibious(preview, land, *seas):
    with override("nb"):
        return merge_selected(preview, {"action": "merge_amphibious", "target_id": land, "source_ids": list(seas),
                                        "name_resolution": "target", "sc_resolution": "target"})


def japan(*, strait=False, size=1):
    """The player's map, simplified. The island region has two parts, with the inland sea between them.

    The strait between «tip» and «kyushu» is one half each. With ``strait``
    the halves belong to the two lands, as on the player's map. ``size`` makes
    the picture larger; the browser check uses it too.
    """
    channel = box(18, 20, 20, 30).union(box(18, 30, 30, 40))
    eastern = Polygon([(19, 20), (20, 20), (20, 30), (30, 30), (30, 35), (22, 35), (19, 31)]).intersection(channel)
    main, peninsula = box(40, 35, 60, 45), box(75, 38, 90, 50)
    shapes = {"north": box(0, 0, 100, 10).union(box(0, 10, 20, 20)),
              "pacific": box(30, 50, 110, 60).union(box(100, 0, 110, 50)),
              "tip": box(20, 10, 40, 30), "kyushu": box(0, 20, 18, 50), "cape": box(0, 50, 30, 60),
              "harbour": box(40, 18, 65, 30), "hills": box(40, 10, 65, 18),
              "plain": box(65, 10, 100, 30).union(box(75, 30, 100, 38)).union(box(90, 38, 100, 50)),
              "island": main.union(peninsula), "inland": box(18, 30, 75, 50).difference(main).difference(channel),
              "strait_east": eastern, "strait_west": channel.difference(eastern)}
    shapes = {key: scale(shape, size, size, origin=(0, 0)) for key, shape in shapes.items()}
    preview = preview_of(shapes, {"north", "pacific", "inland", "strait_east", "strait_west"}, {"harbour", "plain", "island"})
    preview = amphibious(preview, "island", "inland")
    if strait:
        preview = amphibious(amphibious(preview, "tip", "strait_east"), "kyushu", "strait_west")
    return preview


def pond(shape, *, regions=("a", "b")):
    """Two lands side by side between two seas. The eastern one holds this water."""
    first, second = regions
    preview = preview_of({"north": box(0, 0, 100, 20), "south": box(0, 40, 100, 60),
                          first: box(0, 20, 40, 40), second: box(40, 20, 100, 40)}, {"north", "south"})
    if shape is not None:
        geometry_properties(preview["geometry_data"], second)[KEY] = [{"path": water_path(shape)}]
    return preview


def older(preview, *, locked=False, water=True):
    """The same map as step 4 left it before 29 December 2026: the rules saw only the land.

    ``locked`` gives the copy that a finished version, a setup or a party got of it.
    Without ``water`` the rules still see only the land, as they did then.
    """
    dry = json_copy(preview)
    saved = {region["id"]: geometry_properties(dry["geometry_data"], region["id"]).pop(KEY, None) for region in dry["map_data"]["regions"]}
    data = prepare_completion(recompute_terrain(dry["map_data"], dry["geometry_data"]), dry["geometry_data"])["map_data"]
    geometry = dry["geometry_data"]
    if locked:
        data, geometry = export_map(data), snapshot_coast_metadata(data, geometry)
    for region_id, areas in saved.items():
        if areas and water:
            geometry_properties(geometry, region_id)[KEY] = areas
    return data, geometry


def by_id(data):
    return {region["id"]: region for region in data["regions"]}


def fleets(data):
    """Pairs of regions that a fleet can move between, whatever coast it stands on."""
    return {tuple(sorted(edge[end].partition("/")[0] for end in ("from", "to")))
            for edge in data["connections"] if "fleet" in edge["modes"]}


def places(data, region_id):
    """What a fleet reaches from each place in this region."""
    found = {}
    for edge in data["connections"]:
        for here, there in ((edge["from"], edge["to"]), (edge["to"], edge["from"])):
            if "fleet" in edge["modes"] and here.partition("/")[0] == region_id:
                found.setdefault(here, set()).add(there.partition("/")[0])
    return found


def reach(data):
    """For each region: what a fleet reaches from each of its coasts."""
    found = {key: sorted(sorted(regions) for regions in places(data, key).values()) for key in by_id(data)}
    return {key: coasts for key, coasts in found.items() if coasts}


def merged_reach(data, into):
    """What ``reach`` should be when each sea in ``into`` becomes water inside that land.

    ``data`` is the map before that, where the rules see an ordinary sea. Such a
    sea is now one place with every coast that met it; nothing else changes.
    """
    found = {}
    for key in by_id(data):
        coasts = found.setdefault(into.get(key, key), [])
        for regions in places(data, key).values():
            merged = {key} & into.keys()
            for other in [coast for coast in coasts if merged & coast[1] or coast[0] & regions]:
                coasts.remove(other)
                merged, regions = merged | other[0], regions | other[1]
            coasts.append((merged, regions))
    result = {key: sorted(sorted({into.get(other, other) for other in regions} - {key}) for _, regions in coasts)
              for key, coasts in found.items()}
    return {key: [regions for regions in coasts if regions] for key, coasts in result.items() if any(coasts)}


def bricks(seed):
    """A random map of bricks: regions of any shape, but never four of them in one point."""
    random, frame = Random(seed), box(0, 0, 70, 50)
    cells = [box(10 * x + 5 * (y % 2), 10 * y, 10 * x + 5 * (y % 2) + 10, 10 * y + 10).intersection(frame) for y in range(5) for x in range(-1, 7)]
    cells = [cell for cell in cells if cell.area > 1]
    near = {one: [other for other, shape in enumerate(cells) if other != one and cells[one].boundary.intersection(shape.boundary).length > 1]
            for one in range(len(cells))}
    owner = {cell: f"r{number:02}" for number, cell in enumerate(random.sample(range(len(cells)), 10))}
    while len(owner) < len(cells):
        cell = random.choice([cell for cell in near if cell not in owner and any(other in owner for other in near[cell])])
        owner[cell] = owner[random.choice([other for other in near[cell] if other in owner])]
    shapes = {key: unary_union([cells[cell] for cell in owner if owner[cell] == key]) for key in sorted(set(owner.values()))}
    seas = set(random.sample(sorted(shapes), 5))
    into, lands = {}, sorted(set(shapes) - seas)
    for sea in random.sample(sorted(seas), 3):
        beside = [land for land in lands if shapes[land].boundary.intersection(shapes[sea].boundary).length > 1]
        if beside:
            into[sea] = random.choice(beside)
    return shapes, seas, into


def codes(data, field="conflicts"):
    return {(item["code"], item.get("region_id")) for item in data["connection_state"][field]}


class RouteTests(NorwegianSimpleTestCase):
    def test_the_players_map_gets_the_fleet_routes_the_player_asked_for(self):
        for strait, size in ((False, 1), (True, 1), (True, 9)):
            with self.subTest(strait=strait, size=size), override("nb"):
                preview = japan(strait=strait, size=size)
                old, _ = older(preview)
                self.assertEqual(ROUTES - fleets(old), MISSING[strait])
                done = prepare_completion(preview["map_data"], preview["geometry_data"])
                data = done["map_data"]
                self.assertEqual(done["report"]["errors"], [])
                self.assertLessEqual(ROUTES, fleets(data))
                self.assertLess(fleets(old), fleets(data))
                # The two lands meet no sea of their own along that water, and get no sea as a new neighbour.
                self.assertEqual(by_id(old)["harbour"]["terrain"], "land")
                self.assertEqual(by_id(data)["harbour"]["terrain"], "coast")
                seas = {key for key, region in by_id(data).items() if region["terrain"] == "sea"}
                self.assertEqual({pair for pair in fleets(data) - fleets(old) if seas & set(pair)}, set())
                self.assertNotIn(("north", "pacific"), fleets(data) - fleets(old))
                # «plain» has the ocean on one side and the inland sea on the other, with land between: two coasts.
                self.assertEqual(by_id(data)["plain"]["coasts"], ["kyst1", "kyst2"])
                reach = places(data, "plain")
                inner = next(place for place, regions in reach.items() if "harbour" in regions)
                self.assertNotIn("pacific", reach[inner])
                self.assertEqual({place for place, regions in reach.items() if "pacific" in regions}, set(reach) - {inner})

    def test_the_connections_can_also_be_added_by_hand(self):
        preview = japan()
        with override("nb"):
            for first, second in (("island", "tip"), ("kyushu", "island")):
                data = set_connection_override(preview["map_data"], preview["geometry_data"], first, second, "fleet", "add")
                self.assertIn(tuple(sorted((first, second))), fleets(data))
            with self.assertRaises(ValueError):
                set_connection_override(preview["map_data"], preview["geometry_data"], "island", "hills", "fleet", "add")

    def test_region_editing_shows_the_routes_at_once(self):
        merged, _ = split_and_merge(strait_preview())
        self.assertIn(("east", "west"), fleets(merged["map_data"]))
        self.assertNotIn(("north", "south"), fleets(merged["map_data"]))
        # A new border through the land gives the water, and its shore, to the part where it lies.
        with override("nb"):
            split = apply_operations(merged, [{"action": "split_region", "source_id": "west", "split_line": "[[30, 25], [30, 55]]"}])
        new_id = split["split_regions"][-1]["target_id"]
        self.assertIn(tuple(sorted(("east", new_id))), fleets(split["map_data"]))
        self.assertNotIn(("east", "west"), fleets(split["map_data"]))

    def test_water_that_does_not_lie_along_a_border_changes_nothing(self):
        dry = pond(None)
        plain = recompute_connections(dry["map_data"], dry["geometry_data"])
        corner = Polygon([(40, 30), (50, 25), (60, 30), (50, 35)])
        for name, shape in (("inside", box(60, 28, 70, 32)), ("corner", corner)):
            with self.subTest(name):
                wet = pond(shape)
                self.assertEqual(recompute_connections(wet["map_data"], wet["geometry_data"]), plain)
        # The same water on the border: now the shore between the two lands is wet.
        wet = pond(box(40, 28, 50, 32))
        data = recompute_connections(wet["map_data"], wet["geometry_data"])
        physical = _analysis(data, wet["geometry_data"], None)
        self.assertEqual(len(physical["components"]["a"]), 3)
        self.assertEqual([item["water_ids"] for item in physical["components"]["a"] if not item["sea_ids"]], [("b",)])

    def assert_as_before_the_merge(self, shapes, seas, into):
        """Compare with the rules for an ordinary sea, which never come to home/inner_shores.py."""
        before = preview_of(shapes, seas)
        after = before
        for sea, land in into.items():
            after = amphibious(after, land, sea)
        with override("nb"):
            before, after = (prepare_completion(preview["map_data"], preview["geometry_data"])["map_data"] for preview in (before, after))
        self.assertEqual((codes(before), codes(after)), (set(), set()))
        self.assertEqual(reach(after), merged_reach(before, into))
        return after

    def test_random_maps_get_the_routes_they_had_when_the_water_was_a_sea(self):
        merged = 0
        for seed in range(25):
            shapes, seas, into = bricks(seed)
            merged += len(into)
            with self.subTest(seed=seed, into=into):
                self.assert_as_before_the_merge(shapes, seas, into)
        self.assertGreater(merged, 50)

    def test_an_unbroken_shoreline_is_one_coast_where_two_waters_only_meet_in_a_point(self):
        # The land «x» goes round a corner from the water in «a» to the ordinary sea.
        corner = {"w": box(0, 0, 40, 20), "x": box(40, 0, 80, 20), "a": box(0, 20, 40, 40), "s": box(40, 20, 80, 40)}
        self.assertEqual(reach(self.assert_as_before_the_merge(corner, {"w", "s"}, {"w": "a"}))["x"], [["a", "s"]])
        # The land «a» itself ends in a point, with its own water on one side and the ordinary sea on the other.
        point = {"x": box(0, 0, 10, 40), "w": Polygon([(10, 0), (40, 0), (20, 40), (10, 40)]),
                 "a": Polygon([(40, 0), (60, 40), (20, 40)]), "s": Polygon([(40, 0), (80, 0), (80, 40), (60, 40)])}
        self.assertEqual(reach(self.assert_as_before_the_merge(point, {"w", "s"}, {"w": "a"}))["a"], [["s", "x"]])
        # Two parts of «x» meet in a point, and both lie by the same water. Each gets its own shore there.
        parts = {"x": box(0, 0, 40, 20).union(box(40, 20, 80, 60)), "w": box(40, 0, 80, 20), "s": box(0, 20, 40, 60), "a": box(80, 0, 100, 60)}
        self.assertEqual(reach(self.assert_as_before_the_merge(parts, {"w", "s"}, {"w": "a"}))["x"], [["a", "s"]])

    def test_waters_that_meet_where_four_regions_meet(self):
        # «x» follows the water in «a», «y» the next water. The two waters meet, so a fleet can sail round the point.
        four = {"x": box(0, 0, 40, 20), "w": box(40, 0, 80, 20), "s": box(40, 20, 80, 40), "y": box(0, 20, 40, 40),
                "a": box(80, 0, 100, 20), "b": box(80, 20, 100, 40), "south": box(0, 40, 100, 60)}
        for into in ({"w": "a"}, {"w": "a", "s": "b"}):
            with self.subTest(into=into):
                self.assertIn(("x", "y"), fleets(self.assert_as_before_the_merge(four, {"w", "s", "south"}, into)))
        # Both waters are in «a», and its own land lies on both sides of the point: one coast.
        own = {"z": box(0, 0, 20, 20), "v": box(20, 0, 60, 20), "w": box(60, 20, 100, 40), "x": box(60, 40, 100, 60),
               "a": box(60, 0, 100, 20).union(box(0, 20, 60, 60)), "south": box(0, 60, 100, 80)}
        self.assertEqual(reach(self.assert_as_before_the_merge(own, {"v", "w", "south"}, {"v": "a", "w": "a"}))["a"], [["south", "x"], ["x", "z"]])

    def test_a_short_shore_that_goes_on_along_the_water_is_no_import_error(self):
        shapes = {"x": box(0, 0, 40, 20), "w": box(40, 0, 80, 19), "s": box(40, 19, 80, 60), "d": box(0, 20, 40, 60), "a": box(80, 0, 100, 60)}
        for merge, noted in ((True, False), (False, False)):
            preview = preview_of(shapes, {"w", "s"})
            preview = amphibious(preview, "a", "w") if merge else preview
            with self.subTest(merge=merge), override("nb"):
                data = prepare_completion(preview["map_data"], preview["geometry_data"])["map_data"]
                notes = coast_audit(export_map(data), snapshot_coast_metadata(data, preview["geometry_data"]))
                self.assertEqual("very_short_coast_contact" in {note["code"] for note in notes}, noted)

    def test_a_region_the_author_keeps_inland_has_no_fleets(self):
        preview = japan()
        data = deepcopy(preview["map_data"])
        by_id(data)["harbour"]["coast_override"] = "inland"
        with override("nb"):
            data = prepare_completion(recompute_terrain(data, preview["geometry_data"]), preview["geometry_data"])["map_data"]
        self.assertEqual(by_id(data)["harbour"]["terrain"], "land")
        self.assertFalse([pair for pair in fleets(data) if "harbour" in pair])
        self.assertIn(("island", "plain"), fleets(data))

    def test_a_fleet_stands_by_the_water_it_can_use(self):
        preview = japan()
        with override("nb"):
            data = prepare_completion(preview["map_data"], preview["geometry_data"])["map_data"]
        shape = geometry_shapes(preview["geometry_data"])["harbour"]
        shore = LineString([(40, 30), (65, 30)])
        anchor = unit_anchor_context(data, preview["geometry_data"])["harbour"]
        middle = automatic_position(shape)
        self.assertTrue(shape.contains(Point(anchor["fleet_x"], anchor["fleet_y"])))
        self.assertLess(Point(anchor["fleet_x"], anchor["fleet_y"]).distance(shore), Point(middle["x"], middle["y"]).distance(shore) - 1)

    @skipUnless(GO, "Go is needed to play a move.")
    def test_the_game_engine_lets_the_fleet_sail(self):
        preview = japan(strait=True)
        with override("nb"):
            data = prepare_completion(preview["map_data"], preview["geometry_data"])["map_data"]
        rules = export_map(data)
        setup = {"id": "inland-sea", "map_id": rules["id"], "map_version": rules["version"], "nations": ["Red", "Blue"],
                 "homes": {"Red": ["harbour"], "Blue": ["plain"]}}
        inner = next(place for place, regions in places(data, "plain").items() if "harbour" in regions)
        outer = next(place for place in places(data, "plain") if place != inner)
        for source, target, legal in (("island", "tip", True), ("kyushu", "island", True), ("harbour", inner, True),
                                      ("harbour", outer, False), (inner, "pacific", False), (outer, "pacific", True)):
            with self.subTest(source=source, target=target):
                position = {"phase": {"year": 1901, "season": "Spring", "type": "Movement"},
                            "units": {source: {"type": "Fleet", "nation": "Red"}}}
                resolved = resolve_position(rules, setup, position, [{"kind": "move", "from": source, "to": target}])
                self.assertEqual(target in resolved["units"], legal, resolved)


class OlderMapTests(NorwegianSimpleTestCase):
    """Maps saved before 29 December 2026: what changes, and what the author has chosen that does not."""
    def setUp(self):
        self.enterContext(override("nb"))
        self.data, self.geometry = older(split_and_merge(strait_preview())[0])
        # Two coasts each, one on either side of the strait: no fleet could sail in and out again.
        self.assertEqual(self.coasts(self.data), [["kyst1", "kyst2"]] * 2)
        self.assertFalse([place for place, regions in places(self.data, "west").items() if {"north", "south"} <= regions])

    def coasts(self, data):
        return [by_id(data)[key].get("coasts") or [] for key in ("west", "east")]

    def test_two_automatic_coasts_become_one_when_the_water_joins_them(self):
        before = deepcopy(self.data)
        prepared = prepare_coasts(self.data, self.geometry)
        self.assertEqual(self.data, before)
        self.assertEqual(self.coasts(prepared["map_data"]), [[], []])
        self.assertEqual([item["message"] for item in prepared["coast_proposals"]],
                         [f"{name}: vannet inne i regionen binder sammen kyster til én flåtekyst." for name in ("Vest", "Øst")])
        data = recompute_connections(prepared["map_data"], self.geometry)
        self.assertEqual(places(data, "west"), {"west": {"north", "south", "east"}})
        self.assertNotIn(("north", "south"), fleets(data))
        self.assertEqual((codes(data), codes(data, "warnings")), (set(), set()))
        # Once is enough.
        self.assertEqual(prepare_coasts(data, self.geometry)["map_data"], data)

    def test_coasts_that_the_author_has_named_placed_or_used_are_kept(self):
        def named(data, geometry):
            by_id(data)["west"]["coast_names"] = {"kyst1": "Nordre havn", "kyst2": "Søndre havn"}

        def placed(data, geometry):
            geometry_properties(geometry, "west")["coast_positions"] = {"kyst1": {"x": 20, "y": 31}}

        def used(data, geometry):
            data["connection_state"]["overrides"] = [{"from": "north", "to": "west/kyst1", "mode": "fleet", "action": "remove"}]

        for choice in (named, placed, used):
            with self.subTest(choice.__name__):
                data, geometry = deepcopy(self.data), deepcopy(self.geometry)
                choice(data, geometry)
                data = recompute_connections(prepare_coasts(data, geometry)["map_data"], geometry)
                self.assertEqual(self.coasts(data), [["kyst1", "kyst2"], []])
                self.assertEqual(codes(data), set())
                self.assertEqual(codes(data, "warnings"), {("water_coasts_can_share", "west")})
                # The routes along the water come anyway, on the coast that has them.
                self.assertIn(("east", "west"), fleets(data))
        warning = data["connection_state"]["warnings"][0]["message"]
        self.assertIn("trykk «Samle entydige øykyster»", warning)
        # That button joins them, and a marker of the lost coast does not stop the author from moving the other.
        region = next(item for item in map_connection_context(data, geometry)["regions"] if item["id"] == "west")
        proposal = region["logical_coast_proposal"]
        joined = set_region_coasts(data, geometry, "west", proposal["coasts"], proposal["assignments"], names=proposal["names"])
        self.assertEqual(len(by_id(joined)["west"]["coasts"]), 1)
        self.assertEqual(codes(joined, "warnings"), set())

    def test_coasts_that_the_author_has_divided_by_hand_stay_divided(self):
        data = prepare_coasts(self.data, self.geometry)["map_data"]
        shores = _analysis(data, self.geometry, None)["components"]["west"]
        self.assertEqual(len(shores), 2)
        divided = set_region_coasts(data, self.geometry, "west", ["coast1", "coast2"],
                                    {shore["id"]: f"coast{number}" for number, shore in enumerate(shores, 1)})
        self.assertEqual(prepare_coasts(divided, self.geometry)["map_data"], divided)

    def test_a_coast_the_author_confirmed_for_all_shores_covers_the_new_one(self):
        preview = pond(box(40, 28, 50, 32))
        geometry = preview["geometry_data"]
        data = recompute_connections(preview["map_data"], geometry)
        sea = sorted(item["id"] for item in _analysis(data, geometry, None)["components"]["a"] if item["sea_ids"])
        self.assertEqual(len(sea), 2)
        data["connection_state"]["coast_groups"] = {"a": {"": sea}}
        data = recompute_connections(prepare_coasts(data, geometry)["map_data"], geometry)
        self.assertEqual(by_id(data)["a"].get("coasts") or [], [])
        self.assertNotIn("a", {region_id for _, region_id in codes(data)})
        self.assertEqual(places(data, "a"), {"a": {"north", "south", "b"}})

    def test_a_new_shore_gets_a_coast_beside_those_the_region_has(self):
        preview = pond(box(40, 28, 50, 32))
        data, geometry = older(preview)
        self.assertEqual(by_id(data)["a"]["coasts"], ["kyst1", "kyst2"])
        by_id(data)["a"]["coast_names"] = {"kyst1": "Nordkyst", "kyst2": "Sørkyst"}
        saved = deepcopy(data["connection_state"]["coast_assignments"]["a"])
        data = recompute_connections(prepare_coasts(data, geometry)["map_data"], geometry)
        region = by_id(data)["a"]
        self.assertEqual((region["coasts"], region["coast_names"]), (["kyst1", "kyst2", "kyst3"], {"kyst1": "Nordkyst", "kyst2": "Sørkyst"}))
        self.assertLess(saved.items(), data["connection_state"]["coast_assignments"]["a"].items())
        self.assertEqual({place: regions for place, regions in places(data, "a").items() if "b" in regions and len(regions) == 1},
                         {"a/kyst3": {"b"}})

    def test_the_authors_correction_follows_a_coast_that_gets_a_code(self):
        data, geometry = older(japan())
        self.assertEqual(by_id(data)["plain"].get("coasts") or [], [])
        data = set_connection_override(data, geometry, "north", "plain", "fleet", "remove")
        data = recompute_connections(prepare_coasts(data, geometry)["map_data"], geometry)
        outer = next(place for place, regions in places(data, "plain").items() if "pacific" in regions)
        self.assertIn("/", outer)
        self.assertEqual([(item["from"], item["to"]) for item in data["connection_state"]["overrides"]], [("north", outer)])
        self.assertNotIn(("north", "plain"), fleets(data))
        self.assertEqual(codes(data), set())

    def test_a_locked_copy_is_told_to_recompute_and_not_that_it_is_wrong(self):
        for name, preview in (("strait", split_and_merge(strait_preview())[0]), ("japan", japan(strait=True)), ("pond", pond(box(40, 28, 50, 32)))):
            with self.subTest(name):
                then, now = (coast_audit(*older(preview, locked=True, water=water)) for water in (False, True))
                self.assertEqual([note["code"] for note in now[:-1]], [note["code"] for note in then])
                self.assertEqual(now[-1]["code"], "movement_graph_needs_recompute")
                self.assertIn("låste startoppsett og partier bruker fortsatt sine opprinnelige forbindelser", now[-1]["message"])

    def test_only_a_map_with_such_water_has_to_be_prepared_again(self):
        dry, wet = pond(None), pond(box(40, 28, 50, 32))
        self.assertNotEqual(coast_preparation_signature(dry["map_data"], dry["geometry_data"]),
                            coast_preparation_signature(dry["map_data"], wet["geometry_data"]))

    def test_the_classic_board_keeps_its_connections(self):
        rules, geometry = EUROPE["map_snapshot"], EUROPE["geometry_snapshot"]
        self.assertTrue(any(geometry_properties(geometry, region["id"]).get(KEY) for region in rules["regions"]))
        self.assertNotIn("movement_graph_needs_recompute", {note["code"] for note in coast_audit(rules, geometry)})


class SetupTests(NorwegianSimpleTestCase):
    def test_a_fleet_stays_on_the_side_where_it_stood(self):
        data, geometry = older(japan())
        old = export_map(data)
        with override("nb"):
            new = export_map(prepare_completion(data, geometry)["map_data"])
        setup = {"schema_version": 1, "nations": two_nations(), "territories": {"plain": "red"}, "supply_centers": {}, "homes": {},
                 "units": [{"region": "plain", "nation": "red", "type": "Fleet"}]}
        outer = next(place for place, regions in places(new, "plain").items() if "pacific" in regions)
        with override("nb"):
            carried, report = carry_setup(setup, old, new)
        self.assertEqual([unit["region"] for unit in carried["units"]], [outer])
        self.assertEqual([item["reason"] for item in report], ["Flåten står nå på kysten som finnes på den nye kartversjonen."])
        # If no coast reaches everything it reached before, the author chooses.
        cut = deepcopy(new)
        cut["connections"] = [edge for edge in cut["connections"] if {edge["from"], edge["to"]} != {outer, "pacific"}]
        with override("nb"):
            carried, report = carry_setup(setup, old, cut)
        self.assertEqual((carried["units"], [item.get("changed") for item in report]), ([], [None]))


class EditorTests(NorwegianTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="kartbygger", password="test-pass-strait")
        self.client.force_login(self.user)

    def board(self, preview):
        data, geometry = older(preview)
        return MapTemplate.objects.create(owner=self.user, name="Eldre kart", map_data=data, geometry_data=geometry,
                                          editor_state={"step": 4, "import_accepted": True})

    def recompute(self, board):
        board.refresh_from_db()
        answer = self.client.post(reverse("map_connections", kwargs={"map_id": board.pk}),
                                  {"action": "recompute", "revision": board.map_data["version"]}, content_type="application/json")
        self.assertEqual(answer.status_code, 200, answer.content)
        board.refresh_from_db()
        return answer.json()

    def test_the_button_alone_is_enough_for_an_older_map(self):
        with override("nb"):
            board = self.board(japan(strait=True))
        self.assertFalse(ROUTES & fleets(board.map_data))
        geometry = deepcopy(board.geometry_data)
        answer = self.recompute(board)
        self.assertLessEqual(ROUTES, fleets(board.map_data))
        self.assertEqual(board.geometry_data, geometry)
        self.assertEqual((answer["graph"]["conflicts"], answer["graph"]["export_ready"], answer["graph"]["saved"]), ([], True, True))
        messages = {item["region_id"]: item["message"] for item in answer["repaired_coasts"]}
        self.assertEqual(messages["harbour"], "Harbour: regionen møter vannet i en amfibisk region og er nå kyst.")
        self.assertIn("plain", messages)
        self.assertEqual({region["id"]: region["terrain"] for region in answer["regions"]}["harbour"], "coast")
        self.assertIn("visual_layout", answer)
        # The shores name the water they lie along.
        shore = next(region for region in answer["graph"]["regions"] if region["id"] == "harbour")["coast_components"]
        self.assertEqual([(item["sea_ids"], item["water_ids"]) for item in shore], [([], ["island"])])
        self.assertTrue(shore[0]["path"])
        # Pressed again it says nothing, and the map keeps its version.
        version = board.map_data["version"]
        self.assertNotIn("repaired_coasts", self.recompute(board))
        self.assertEqual(board.map_data["version"], version)

    def test_an_ordinary_save_does_the_same_and_says_so_once(self):
        with override("nb"):
            board = self.board(japan(strait=True))
        answers = []
        for _ in range(2):
            board.refresh_from_db()
            answer = self.client.post(reverse("wizard_save", kwargs={"map_id": board.pk}),
                                      {"revision": board.map_data["version"], "step": 4, "changes": []}, content_type="application/json")
            self.assertEqual(answer.status_code, 200, answer.content)
            answers.append(answer.json())
        board.refresh_from_db()
        self.assertLessEqual(ROUTES, fleets(board.map_data))
        self.assertIn("Harbour: regionen møter vannet i en amfibisk region og er nå kyst.", [item["message"] for item in answers[0]["repaired_coasts"]])
        self.assertNotIn("repaired_coasts", answers[1])
        self.assertEqual(answers[0]["revision"], answers[1]["revision"])
        # A map without such water has coasts to prepare too, but nothing the author must be told.
        dry = pond(None)
        prepared = prepare_coasts(dry["map_data"], dry["geometry_data"])
        self.assertEqual((len(prepared["coast_proposals"]), prepared["changes"]), (2, []))

    def test_the_messages_are_in_the_readers_language(self):
        with override("nb"):
            boards = [self.board(preview) for preview in (japan(), split_and_merge(strait_preview())[0])]
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        texts = [item["message"] for board in boards for item in self.recompute(board)["repaired_coasts"]]
        self.assertIn("Harbour: the region meets the water in an amphibious region and is now coastal.", texts)
        self.assertIn("Vest: the water inside the region joins coasts into one fleet coast.", texts)
        self.assertFalse([text for text in texts if "regionen" in text or "kyst " in text])

    def test_finished_versions_setups_and_their_copies_stay_as_they_are(self):
        with override("nb"):
            board = self.board(japan())
            old = export_map(board.map_data)
            board.approved_versions.create(version=board.map_data["version"], name=board.name, map_data=deepcopy(board.map_data),
                                           map_rules=old, geometry_data=deepcopy(board.geometry_data), fingerprint="x", validation={})
            snapshot = snapshot_map(board, version=board.map_data["version"])
            data = {"schema_version": 1, "nations": two_nations(), "territories": {"plain": "red"}, "supply_centers": {}, "homes": {},
                    "units": [{"region": "plain", "nation": "red", "type": "Fleet"}]}
            setup = StartSetup.objects.create(owner=self.user, map_template=board, name="Oppsett",
                                              setup_data=validate_setup(data, snapshot["map_rules"]), **snapshot)
        self.assertEqual(snapshot["map_rules"], old)
        self.recompute(board)
        with override("nb"):
            finished, *_ = complete_map(board.pk, board.map_data["version"])
        self.assertEqual(finished.approved_versions.count(), 2)
        self.assertEqual(finished.approved_versions.last().map_rules, old)
        self.assertLessEqual(ROUTES, fleets(finished.approved_versions.first().map_rules))
        setup.refresh_from_db()
        self.assertEqual((setup.map_rules, setup.setup_data["units"][0]["region"]), (old, "plain"))

    def test_a_marker_from_a_joined_coast_does_not_stop_the_others(self):
        with override("nb"):
            board = self.board(split_and_merge(strait_preview())[0])
        properties = geometry_properties(board.geometry_data, "west")
        properties["coast_positions"] = {"kyst1": {"x": 20, "y": 31}, "kyst2": {"x": 20, "y": 49}}
        board.save()
        region = next(item for item in map_connection_context(board.map_data, board.geometry_data)["regions"] if item["id"] == "west")
        proposal = region["logical_coast_proposal"]
        answer = self.client.post(reverse("map_connections", kwargs={"map_id": board.pk}),
                                  {"action": "define_coasts", "region_id": "west", "coasts": proposal["coasts"], "assignments": proposal["assignments"],
                                   "coast_names": proposal["names"], "revision": board.map_data["version"]}, content_type="application/json")
        self.assertEqual(answer.status_code, 200, answer.content)
        board.refresh_from_db()
        (kept,) = by_id(board.map_data)["west"]["coasts"]
        # The editor sends every saved marker, with the moved one changed.
        moved = {**geometry_properties(board.geometry_data, "west")["coast_positions"], kept: {"x": 30, "y": 32}}
        answer = self.client.post(reverse("wizard_save", kwargs={"map_id": board.pk}),
                                  {"revision": board.map_data["version"], "step": 4, "changes": [{"id": "west", "coast_positions": moved}]},
                                  content_type="application/json")
        self.assertEqual(answer.status_code, 200, answer.content)
        board.refresh_from_db()
        self.assertEqual(geometry_properties(board.geometry_data, "west")["coast_positions"], {kept: {"x": 30.0, "y": 32.0}})
