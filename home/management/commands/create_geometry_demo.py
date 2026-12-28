"""Create a separate, clearly classified example; never change existing maps."""
import uuid

import cv2
import numpy as np
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand

from home.image_import import analyze_image, build_topology
from home.models import MapTemplate


class Command(BaseCommand):
	help = "Opprett et eget demokart for tykke grenser, små øyer og flytting av SC."

	def handle(self, *args, **options):
		name = "Demo: Geometri og øyer"
		if MapTemplate.objects.filter(name=name).exists():
			self.stdout.write("Demokartet finnes allerede; ingen kart er endret.")
			return
		image = np.full((200, 320), 255, dtype=np.uint8)
		cv2.rectangle(image, (20, 20), (125, 170), 0, 8)
		cv2.rectangle(image, (125, 50), (145, 135), 0, 8)
		cv2.rectangle(image, (190, 25), (235, 70), 0, 6)
		cv2.rectangle(image, (270, 120), (294, 146), 0, 4)
		cv2.circle(image, (215, 150), 6, 0, 3)
		cv2.circle(image, (195, 110), 3, 0, 5)
		image_bytes = cv2.imencode(".png", image)[1].tobytes()
		analysis = analyze_image(image_bytes, "geometry-demo.png", 90, 100)
		sea = next(region for region in analysis["regions"] if region["touches_edge"])
		land = [region for region in analysis["regions"] if not region["touches_edge"]]
		main = next(region for region in land if region["center"][0] < 120)
		small = next(region for region in land if 120 < region["center"][0] < 150)
		island = next(region for region in land if 180 < region["center"][0] < 240)
		second_part = next(region for region in land if region["center"][0] > 260)
		main["polygons"].extend(second_part["polygons"])
		main["area_pixels"] += second_part["area_pixels"]
		selected = [main, small, island, sea]
		ids = ["demo-mainland", "demo-small-land", "demo-island", "demo-sea"]
		names = ["Fastland og øydel", "Lite grenseland", "Øy som kan beholdes", "Havet"]
		for region, region_id in zip(selected, ids):
			region["id"] = region_id
		geometry = build_topology(320, 200, selected)
		geometry["import_settings"] = {"threshold": 90, "minimum_area": 100}
		map_id = uuid.uuid4()
		map_template = MapTemplate(id=map_id, name=name, geometry_data=geometry, map_data={
			"schema_version": 1, "id": str(map_id), "version": 1,
			"regions": [{"id": region_id, "name": region_name, "terrain": "sea" if region_id == "demo-sea" else "land", "supply_center": region_id == "demo-mainland"} for region_id, region_name in zip(ids, names)],
			"connections": [],
		})
		map_template.source_image.save("geometry-demo.png", ContentFile(image_bytes), save=False)
		map_template.save()
		self.stdout.write(f"Opprettet «{name}»: http://127.0.0.1:8001/maps/{map_id}/")
