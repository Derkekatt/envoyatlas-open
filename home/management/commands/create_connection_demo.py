"""Create a separate graph example; never replace an existing user map."""
import cv2
import numpy as np
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError

from home.connections import map_connection_context, set_region_coasts
from home.geometry_repair import apply_operations, diagnose_and_repair
from home.godip_export import export_map
from home.image_import import analyze_image
from home.models import MapTemplate
from home.terrain import recompute_terrain


class Command(BaseCommand):
	help = "Opprett et eget kontrollkart med separate flåtekyster, sjøforbindelser og en region med to øyer."

	def handle(self, *args, **options):
		name = "Demo: Forbindelser og separate kyster"
		existing = MapTemplate.objects.filter(name=name).first()
		if existing:
			self.stdout.write(f"Demokartet finnes allerede og er bevart: http://127.0.0.1:8001/maps/{existing.id}/")
			return
		image = np.full((200, 200), 255, dtype=np.uint8)
		for x in (80, 120):
			cv2.line(image, (x, 0), (x, 199), 0, 2)
		for y in (40, 160):
			cv2.line(image, (80, y), (120, y), 0, 2)
		cv2.line(image, (0, 100), (80, 100), 0, 2)
		cv2.rectangle(image, (20, 20), (40, 40), 0, 2)
		cv2.rectangle(image, (20, 120), (40, 140), 0, 2)
		source = cv2.imencode(".png", image)[1].tobytes()
		preview = analyze_image(source, "connections-demo.png", 90, 15, detail_tolerance=0)
		ids, regions = {}, []
		names = {"west_top": "Vestsjø nord", "west_bottom": "Vestsjø sør", "east": "Østsjø", "north": "Nordland",
			"port": "Halvøya", "shore": "Sørland", "island_top": "Øygruppen", "island_bottom": "Øy sør"}
		# The drawing is an authored fixture: these explicit choices do not infer
		# real-world land/sea from a black-and-white upload.
		for region in preview["regions"]:
			x, y = region["center"]
			if x < 80:
				key = ("island_top" if y < 100 else "island_bottom") if region["area_pixels"] < 1000 else ("west_top" if y < 100 else "west_bottom")
			elif x > 120:
				key = "east"
			else:
				key = "north" if y < 40 else "port" if y < 160 else "shore"
			if key in ids:
				raise CommandError("Demotegningen ga uventet inndeling; ingen kart er lagret.")
			ids[key] = region["id"]
			sea = key in {"west_top", "west_bottom", "east"}
			regions.append({"id": region["id"], "name": names[key], "terrain": "sea" if sea else "land", "region_kind": "sea" if sea else "land",
				"coast_override": "inland" if key == "north" else "auto", "supply_center": key in {"north", "shore"}})
		map_template = MapTemplate(name=name, editor_state={"step": 3, "import_accepted": True, "selected_region_id": ids["port"], "ui": {"geometry_smoothing": 0}})
		data = {"schema_version": 1, "id": str(map_template.id), "version": 1, "regions": regions, "connections": []}
		data = recompute_terrain(data, preview["geometry_data"])
		copy = diagnose_and_repair(data, preview["geometry_data"], source, smoothing=0)
		copy = apply_operations(copy, [{"action": "attach", "source_id": ids["island_bottom"], "target_id": ids["island_top"], "name_resolution": "target", "coast_resolution": "target"}])
		if copy["conflicts"]:
			raise CommandError("Demokartets øytilknytning må kontrolleres; ingen kart er lagret.")
		data, geometry = copy["map_data"], copy["geometry_data"]
		for key in ("port", "shore", "island_top"):
			region = next(item for item in map_connection_context(data, geometry)["regions"] if item["id"] == ids[key])
			assignments = {}
			for component in region["coast_components"]:
				coast = ("north" if ids["west_top"] in component["sea_ids"] else "south") if key == "island_top" else "east" if ids["east"] in component["sea_ids"] else "west"
				assignments[component["id"]] = coast
			data = set_region_coasts(data, geometry, ids[key], sorted(set(assignments.values())), assignments)
		export_map(data, geometry)  # Check complete geometry and a resolvable graph.
		map_template.map_data, map_template.geometry_data = data, geometry
		map_template.source_image.save("connections-demo.png", ContentFile(source), save=False)
		map_template.save()
		self.stdout.write(f"Opprettet eget demokart: http://127.0.0.1:8001/maps/{map_template.id}/")
		self.stdout.write("Eksisterende kart er urørt. Åpne kontrollen for forbindelser i steg 3 eller 6.")
