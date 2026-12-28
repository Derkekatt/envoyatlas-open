"""Steps «site» and «setup»: the map workshop's own code finishes the map.

Runs inside Django (the CLI points it at a throwaway database in the project's
build folder, never at the user's maps). Every change goes through the same
views and checks as clicks in the workshop: image import, step 2 names and
terrain, step 3 coasts and connections, coast merges for canals, step 4
supply centres, approval («Fullfør»), and a starting setup that GoDip must be
able to start and play one phase with.

The region IDs the site gives are kept in build/state.json as {id: CODE}.
"""
import json
import math
import secrets
from collections import Counter
from pathlib import Path

import cv2
import numpy as np

from .geo import edges


class SiteError(ValueError):
    pass


def _json(response):
    try:
        return response.json()
    except ValueError:
        return {"error": response.content[:500].decode("utf-8", errors="replace")}


def distinct_names(names):
    """{coast: name} with no two names alike (case and spaces ignored, as the workshop checks): "Sea", "Sea 2"."""
    seen, result = set(), {}
    for coast, name in names.items():
        candidate, number = name.strip() or coast, 2
        while candidate.casefold() in seen:
            candidate, number = f"{name.strip() or coast} {number}", number + 1
        seen.add(candidate.casefold())
        result[coast] = candidate
    return result


def build_user(username="aimap"):
    from django.contrib.auth import get_user_model
    user = get_user_model().objects.filter(username=username).first()
    if user is None:
        user = get_user_model().objects.create_user(username, password=secrets.token_urlsafe(24))
    return user


class Builder:
    def __init__(self, project, spec, user, *, log=print):
        from django.test import Client
        self.project, self.spec, self.user, self.log = Path(project), spec, user, log
        self.build = self.project / "build"
        self.out = self.project / "out"
        self.client = Client(HTTP_HOST="127.0.0.1")
        self.client.force_login(user)
        self.state_path = self.build / "state.json"
        self.state = json.loads(self.state_path.read_text(encoding="utf-8")) if self.state_path.exists() else {}
        self.board = None
        if self.state.get("map_id"):
            from home.models import MapTemplate
            self.board = MapTemplate.objects.filter(id=self.state["map_id"]).first()

    # ---- helpers -------------------------------------------------------
    def save_state(self):
        self.build.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8")

    @property
    def code_of(self):
        return self.state["regions"]

    @property
    def id_of(self):
        return {code: region_id for region_id, code in self.state["regions"].items()}

    def regions(self):
        self.board.refresh_from_db()
        return {region["id"]: region for region in self.board.map_data["regions"]}

    def revision(self):
        self.board.refresh_from_db()
        return self.board.map_data.get("version", 1)

    def wizard(self, step, changes, token=""):
        from django.urls import reverse
        body = {"step": step, "revision": self.revision(), "changes": changes}
        if token:
            body["blocked_confirmation_token"] = token
        response = self.client.post(reverse("wizard_save", args=[self.board.id]), json.dumps(body),
                                    content_type="application/json")
        data = _json(response)
        if response.status_code == 409 and data.get("blocked_confirmation_token") and not token:
            return self.wizard(step, changes, data["blocked_confirmation_token"])
        if response.status_code != 200:
            raise SiteError(f"workshop step {step} refused the change ({response.status_code}): "
                            f"{json.dumps(data, ensure_ascii=False)[:1200]}")
        return data

    def connections(self, body=None):
        from django.urls import reverse
        url = reverse("map_connections", args=[self.board.id])
        if body is None:
            return _json(self.client.get(url))["graph"]
        body = dict(body, revision=self.revision())
        response = self.client.post(url, json.dumps(body), content_type="application/json")
        data = _json(response)
        if response.status_code != 200:
            raise SiteError(f"connections ({body.get('action')}) refused ({response.status_code}): "
                            f"{json.dumps(data, ensure_ascii=False)[:1200]}")
        return data

    # ---- 1. image import ----------------------------------------------
    def import_image(self):
        from django.core.files.base import ContentFile
        from django.urls import reverse

        from home.geometry_views import fingerprint
        from home.image_import import analyze_image
        from home.models import MapImportDraft, MapTemplate
        meta = json.loads((self.build / "labels.json").read_text(encoding="utf-8"))
        labels = np.load(self.build / "labels.npy")
        image = (self.build / "borders.png").read_bytes()
        self.client.post(reverse("map_create"), {"name": self.spec["name"]})
        self.board = MapTemplate.objects.filter(owner=self.user).order_by("-created_at").first()
        if self.board is None:
            raise SiteError("the workshop did not create a map")
        smallest = min(info.get("px", 100) for info in meta["table"].values())
        preview = analyze_image(image, "borders.png", 128, max(10, min(100, smallest // 3)))
        if preview.get("unassigned"):
            self.log(f"  note: the import left {len(preview['unassigned'])} small areas unassigned")
        preview["base_fingerprint"] = fingerprint(self.board)
        draft = MapImportDraft(map_template=self.board, preview_data=preview)
        draft.source_image.save("borders.png", ContentFile(image), save=False)
        draft.save()
        response = self.client.post(reverse("accept_image_import", args=[self.board.id, draft.id]), {"confirm_replace": "on"})
        if response.status_code not in (200, 302):
            raise SiteError(f"the image import was refused ({response.status_code})")
        self.board.refresh_from_db()
        mapping, problems = self._match(labels, meta)
        codes = {info["code"] for info in meta["table"].values()}
        missing = sorted(codes - set(mapping.values()))
        if missing:
            problems.append(f"regions lost in the import (too small or not closed): {', '.join(missing)}")
        self.state = {"map_id": str(self.board.id), "regions": mapping,
                      "kinds": {info["code"]: info["kind"] for info in meta["table"].values()},
                      "names": {info["code"]: info["name"] for info in meta["table"].values()}}
        self.save_state()
        if problems:
            raise SiteError("image import: " + "; ".join(problems))
        self.log(f"  imported {len(mapping)} regions")

    def _match(self, labels, meta):
        from home.map_symbols import geometry_analysis, render_geometry
        analysis = geometry_analysis(render_geometry(self.board))
        # Compare inside the regions only: the border lines belong to one side in our labels but are
        # shared out differently by the import, which matters for small islands with long coasts.
        inside = ~edges(labels)
        mapping, problems, seen = {}, [], {}
        for region in self.board.map_data["regions"]:
            shape = analysis.shapes.get(region["id"])
            if shape is None or shape.is_empty:
                problems.append(f"imported region {region['id']} has no shape")
                continue
            mask = np.zeros(labels.shape, np.uint8)
            parts = list(shape.geoms) if shape.geom_type == "MultiPolygon" else [shape]
            for part in parts:
                cv2.fillPoly(mask, [np.round(np.array(part.exterior.coords) * 8).astype(np.int32)], 1, shift=3)
                for ring in part.interiors:
                    cv2.fillPoly(mask, [np.round(np.array(ring.coords) * 8).astype(np.int32)], 0, shift=3)
            counts = Counter(labels[mask.astype(bool) & inside].tolist())
            if not counts:
                problems.append(f"imported region {region['id']} is outside the picture")
                continue
            value, hits = counts.most_common(1)[0]
            code = meta["table"][str(value)]["code"]
            share = hits / max(1, sum(counts.values()))
            if share < 0.85:
                problems.append(f"an imported region is only {share:.0%} {code}")
            if code in seen:
                problems.append(f"{code} was imported as two regions (it is drawn in two pieces)")
            seen[code] = region["id"]
            mapping[region["id"]] = code
        return mapping, problems

    def straits(self):
        """Mark the water inside the regions of «straits», like the workshop's own amphibious merge."""
        if not self.spec["straits"]:
            return
        from shapely import make_valid
        from shapely.geometry import Polygon
        from shapely.ops import unary_union

        from home.map_symbols import geometry_analysis
        from home.water_areas import KEY, settle
        image = cv2.imread(str(self.build / "straits.png"), cv2.IMREAD_GRAYSCALE)
        outlines, tree = cv2.findContours(image, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
        shapes, holes = [], []
        for index, outline in enumerate(outlines):
            if len(outline) >= 3:
                (shapes if tree[0][index][3] < 0 else holes).append(make_valid(Polygon(outline[:, 0, :].astype(float))))
        water = unary_union(shapes).difference(unary_union(holes))
        self.board.refresh_from_db()
        geometry = self.board.geometry_data
        settle(geometry, self.board.map_data["regions"], geometry_analysis(geometry).shapes, water)
        self.board.save(update_fields=["geometry_data"])
        wet = {self.code_of.get(item.get("id")) for item in geometry["objects"]["regions"]["geometries"]
               if item.get("properties", {}).get(KEY)}
        dry = sorted(set(self.spec["straits"]) - wet)
        if dry:
            raise SiteError(f"straits: no water was left in {', '.join(dry)}")
        self.log(f"  straits: water inside {', '.join(sorted(wet))}")

    # ---- 1b. a copy of an existing map --------------------------------
    def import_base(self, package_path, codes):
        from home.map_package import create_map, read_package
        with open(package_path, "rb") as handle:
            package = read_package(handle)
        package["name"] = self.spec["name"]
        package["approved"] = False
        self.board, _ = create_map(self.user, package)
        mapping = {info["id"]: code for code, info in codes.items()}
        regions = self.regions()
        missing = [code for code, info in codes.items() if info["id"] not in regions]
        if missing:
            raise SiteError(f"the base package lacks regions {missing}")
        self.state = {"map_id": str(self.board.id), "regions": mapping, "base": True,
                      "kinds": {code: ("blocked" if info["terrain"] == "blocked" else
                                       "sea" if info["terrain"] == "sea" else "land") for code, info in codes.items()},
                      "names": {code: info["name"] for code, info in codes.items()}}
        self.save_state()
        self.log(f"  copied {len(mapping)} regions from the base map")

    # ---- 2. names and terrain, coasts and connections -----------------
    def terrain(self):
        changes = []
        for region_id, code in self.code_of.items():
            kind = self.state["kinds"][code]
            change = {"id": region_id, "name": self.state["names"][code], "supply_center": False}
            if kind == "land":
                change.update(region_kind="land", coast_override="auto")
            else:
                change["region_kind"] = kind
            changes.append(change)
        self.wizard(2, changes)
        self.wizard(3, [])
        regions = self.regions()
        counts = Counter(region.get("terrain") for region in regions.values())
        self.log(f"  terrain: {dict(counts)}")

    # ---- 3. canals and coast names ------------------------------------
    def coast_seas(self, graph=None):
        """{region_id: {coast: [sea codes]}} for regions with separate coasts."""
        graph = graph or self.connections()
        regions = self.regions()
        result = {}
        for region_id, region in regions.items():
            if len(region.get("coasts") or []) > 1:
                result[region_id] = {coast: [] for coast in region["coasts"]}
        for connection in graph["connections"]:
            if "fleet" not in connection.get("modes", []):
                continue
            for end, other in (("from", "to"), ("to", "from")):
                base, _, coast = connection[end].partition("/")
                if base in result and coast in result[base]:
                    other_code = self.code_of.get(connection[other].split("/")[0])
                    if other_code and self.state["kinds"].get(other_code) == "sea" and other_code not in result[base][coast]:
                        result[base][coast].append(other_code)
        return result

    def canals(self):
        for code in self.spec["canals"]:
            region_id = self.id_of[code]
            joined = 0
            # The workshop joins exactly two coasts at a time: join them pairwise into the first.
            while True:
                coasts = self.regions()[region_id].get("coasts") or []
                if len(coasts) < 2 or joined > 12:
                    break
                body = {"action": "preview_coast_merge", "region_id": region_id, "coasts": coasts[:2],
                        "target_coast": coasts[0], "canal": True}
                summary = self.connections(body)["coast_merge"]
                self.connections(dict(body, action="merge_coasts", confirmed=True, token=summary.get("token")))
                joined += 1
            if joined:
                self.log(f"  canal {code}: {joined + 1} coasts joined")
            else:
                self.log(f"  canal {code}: the region has one coast already (fleets reach all its seas)")

    def coast_names(self):
        from home.map_symbols import geometry_analysis, render_geometry
        separate = self.coast_seas()
        if not separate:
            return
        analysis = geometry_analysis(render_geometry(self.board))
        centre = {region_id: shape.centroid for region_id, shape in analysis.shapes.items() if not shape.is_empty}
        regions = self.regions()
        for region_id, coasts in separate.items():
            code = self.code_of[region_id]
            wanted = self.spec["coast_names"].get(code, {})
            existing = regions[region_id].get("coast_names") or {}
            if self.state.get("base") and not wanted and all(existing.get(coast) for coast in coasts):
                continue  # a copy keeps the names its maker gave
            names = {}
            for coast, seas in coasts.items():
                chosen = next((wanted[sea] for sea in seas if sea in wanted), None)
                if chosen:
                    names[coast] = chosen
            if len(names) < len(coasts):
                auto = self._compass(region_id, coasts, centre)
                for coast in coasts:
                    names.setdefault(coast, auto[coast])
            if len(set(n.casefold() for n in names.values())) < len(names):
                names = {coast: " / ".join(self.state["names"][sea] for sea in seas) if seas else coast
                         for coast, seas in coasts.items()}
            names = distinct_names(names)
            self.log(f"  coasts of {code}: " + ", ".join(f"{name} ({'/'.join(coasts[coast]) or '-'})"
                                                       for coast, name in names.items()))
            self.wizard(4, [{"id": region_id, "coast_names": names}])

    def _compass(self, region_id, coasts, centre):
        here = centre.get(region_id)
        result = {}
        for ways in (4, 8):
            result = {}
            for coast, seas in coasts.items():
                points = [centre[self.id_of[sea]] for sea in seas if self.id_of.get(sea) in centre]
                if here is None or not points:
                    result[coast] = coast
                    continue
                dx = sum(p.x for p in points) / len(points) - here.x
                dy = here.y - sum(p.y for p in points) / len(points)
                angle = math.degrees(math.atan2(dy, dx)) % 360
                names = (["East", "North", "West", "South"] if ways == 4 else
                         ["East", "North-East", "North", "North-West", "West", "South-West", "South", "South-East"])
                result[coast] = names[int((angle + 180 / ways) // (360 / ways)) % ways]
            if len(set(result.values())) == len(result):
                return result
        return result

    # ---- 4. supply centres, description, approval ---------------------
    def supply_centres(self):
        centres = set(self.spec["supply_centres"]) | {code for nation in self.spec["nations"] for code in nation["homes"]}
        changes = [{"id": region_id, "supply_center": code in centres} for region_id, code in self.code_of.items()
                   if self.state["kinds"][code] == "land"]
        self.wizard(4, changes)
        self.log(f"  supply centres: {len(centres)}")

    def complete(self):
        from django.urls import reverse

        from home.models import MapTemplate
        description = self.spec["description"] or f"{self.spec['name']}, made with the AI map workshop."
        MapTemplate.objects.filter(id=self.board.id).update(description=description[:2000])
        response = self.client.post(reverse("map_complete", args=[self.board.id]),
                                    json.dumps({"revision": self.revision()}), content_type="application/json")
        result = _json(response)
        if response.status_code != 200 or not result.get("completed"):
            raise SiteError(f"approval («Fullfør») failed ({response.status_code}): "
                            f"{json.dumps(result, ensure_ascii=False)[:2500]}")
        self.board.refresh_from_db()
        version = self.board.approved_versions.first()
        self.state["approved_version"] = version.version
        self.save_state()
        self.log(f"  approved as version {version.version}")

    # ---- the graph in codes -------------------------------------------
    def write_graph(self):
        graph = self.connections()
        regions = self.regions()
        out = {"regions": {}, "army": {}, "fleet": {}, "conflicts": graph.get("conflicts", []),
               "warnings": graph.get("warnings", [])}
        for region_id, region in regions.items():
            code = self.code_of.get(region_id)
            if not code:
                continue
            out["regions"][code] = {"id": region_id, "name": region.get("name"), "terrain": region.get("terrain"),
                                    "sc": bool(region.get("supply_center")), "coasts": region.get("coasts") or [],
                                    "coast_names": region.get("coast_names") or {}}

        def name(location):
            base, _, coast = location.partition("/")
            code = self.code_of.get(base, base)
            return f"{code}/{coast}" if coast else code

        for connection in graph["connections"]:
            a, b = name(connection["from"]), name(connection["to"])
            for mode in connection.get("modes", []):
                table = out["army" if mode == "army" else "fleet"]
                table.setdefault(a, [])
                table.setdefault(b, [])
                if b not in table[a]:
                    table[a].append(b)
                if a not in table[b]:
                    table[b].append(a)
        out["coast_seas"] = {self.code_of[rid]: coasts for rid, coasts in self.coast_seas(graph).items()}
        (self.build / "graph.json").write_text(json.dumps(out, ensure_ascii=False, indent=0), encoding="utf-8")
        return out

    # ---- 5. the starting setup ----------------------------------------
    def setup_data(self, graph):
        problems = []
        id_of = self.id_of
        nations, homes, centres, territories, units = [], {}, {}, {}, []
        regions = graph["regions"]

        def location(code, unit, nation):
            region = regions[code]
            if unit == "A":
                if region["terrain"] not in ("land", "coast"):
                    problems.append(f"{nation['name']}: an army cannot start in {code} ({region['terrain']})")
                return id_of[code]
            sea = unit[2:] if unit.startswith("F@") else ""
            if region["terrain"] != "coast":
                problems.append(f"{nation['name']}: a fleet cannot start in {code}: it has no coast")
                return id_of[code]
            if region["coasts"]:
                seas = graph["coast_seas"].get(code, {})
                if not sea:
                    options = ", ".join(f"F@{s[0]}" for s in seas.values() if s)
                    problems.append(f"{nation['name']}: {code} has separate coasts; write one of {options}")
                    return id_of[code]
                coast = next((c for c, s in seas.items() if sea in s), None)
                if coast is None:
                    problems.append(f"{nation['name']}: no coast of {code} touches {sea}")
                    return id_of[code]
                return f"{id_of[code]}/{coast}"
            if sea and sea not in graph["fleet"].get(code, []):
                problems.append(f"{nation['name']}: {code} does not touch {sea}")
            return id_of[code]

        for nation in self.spec["nations"]:
            nations.append({"id": nation["id"], "name": nation["name"], "color": nation["color"]})
            for code, unit in nation["homes"].items():
                region_id = id_of[code]
                homes[region_id] = centres[region_id] = territories[region_id] = nation["id"]
                if unit:
                    units.append({"region": location(code, unit, nation), "nation": nation["id"],
                                  "type": "Army" if unit == "A" else "Fleet"})
            for code in nation["territory"]:
                territories[id_of[code]] = nation["id"]
            for code, unit in nation["units"].items():
                if unit:
                    units.append({"region": location(code, unit, nation), "nation": nation["id"],
                                  "type": "Army" if unit == "A" else "Fleet"})
        if problems:
            raise SiteError("setup: " + "; ".join(problems))
        return {"schema_version": 1, "nations": nations, "homes": homes, "supply_centers": centres,
                "territories": territories, "units": units}

    def setup(self):
        """Create the starting setup and check it the way a party with pre-placed units starts."""
        from home.map_snapshots import snapshot_map
        from home.models import StartSetup
        from home.setup_service import validate_setup
        graph = self.write_graph()
        if not self.spec["nations"]:
            self.log("  no nations in the spec yet: no starting setup")
            return None
        data = self.setup_data(graph)
        snapshot = snapshot_map(self.board, version=self.state["approved_version"])
        try:
            data = validate_setup(data, snapshot["map_rules"], require_ready=True)
        except ValueError as error:
            raise SiteError(f"the workshop refused the setup: {error}") from None
        StartSetup.objects.filter(owner=self.user, map_template=self.board).delete()
        setup = StartSetup.objects.create(owner=self.user, map_template=self.board, name=self.spec["setup"]["name"],
                                          description=self.spec["setup"]["description"][:2000], setup_data=data,
                                          **snapshot)
        result = verify_setup(setup)
        self.state["setup_id"] = str(setup.id)
        self.save_state()
        self.log(f"  setup «{setup.name}»: {result['nations']} nations, {result['units']} units, "
                 f"{result['supply_centres']} SC, {result['win']} to win; GoDip: {result['engine']}")
        for line in result["notes"]:
            self.log(f"  note: {line}")
        return setup

    # ---- 6. files for the PC workshop ---------------------------------
    def write_outputs(self):
        from home.map_package import build_package, package_filename
        from home.models import StartSetup
        self.out.mkdir(parents=True, exist_ok=True)
        for old in self.out.glob("*.envoyatlas-map.zip"):
            old.unlink()
        self.board.refresh_from_db()
        package = self.out / package_filename(self.board)
        # The package carries the setup too, so an administrator can upload both on the website.
        package.write_bytes(build_package(self.board, setups_of=self.user))
        setup = StartSetup.objects.filter(id=self.state.get("setup_id")).first()
        saved = {"map_name": self.board.name, "codes": self.state["regions"]}
        if setup:
            saved.update(name=setup.name, description=setup.description, setup_data=setup.setup_data)
        (self.out / "setup.json").write_text(json.dumps(saved, ensure_ascii=False, indent=1), encoding="utf-8")
        self.log(f"  wrote {package.name} and setup.json in {self.out}")
        return package


def verify_setup(setup):
    """Start the setup in GoDip like a party with pre-placed units, then play one phase (all hold)."""
    from home.engine_runtime import initialize_position, resolve_position
    from home.godip_export import export_map, validate_export_geometry
    from home.setup_service import export_setup, validate_setup
    data = validate_setup(setup.setup_data, setup.map_rules, require_ready=True)
    rules = export_setup(setup)
    validate_export_geometry(setup.map_rules, setup.map_geometry)
    board = export_map(setup.map_rules)
    position = initialize_position(board, rules)
    if len(position.get("units", {})) != len(data["units"]):
        raise SiteError(f"GoDip placed {len(position.get('units', {}))} of {len(data['units'])} units")
    after = resolve_position(board, rules, position, [])
    phase = after.get("phase", {})
    centres = sum(1 for region in setup.map_rules["regions"] if region.get("supply_center"))
    notes = []
    stuck = _stuck_units(setup.map_rules, data)
    if stuck:
        notes.append("units with nowhere to move: " + ", ".join(stuck))
    return {"nations": len(data["nations"]), "units": len(data["units"]), "supply_centres": centres,
            "win": centres // 2 + 1, "engine": f"started in Spring 1901 and adjudicated a turn where all units hold "
            f"(next phase {phase.get('season')} {phase.get('year')} {phase.get('type')})", "notes": notes}


def _stuck_units(map_rules, data):
    moves = {}
    for edge in map_rules.get("connections", []):
        for mode in edge.get("modes", edge.get("types", [])) or []:
            moves.setdefault((edge.get("from"), mode), set()).add(edge.get("to"))
            moves.setdefault((edge.get("to"), mode), set()).add(edge.get("from"))
    if not moves:
        return []
    names = {region["id"]: region.get("name", region["id"]) for region in map_rules["regions"]}
    stuck = []
    for unit in data["units"]:
        mode = "army" if unit["type"] == "Army" else "fleet"
        if not moves.get((unit["region"], mode)):
            stuck.append(f"{names.get(unit['region'].split('/')[0])} ({unit['type']})")
    return stuck
