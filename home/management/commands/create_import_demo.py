"""Create an unapproved import on a fresh map, without replacing user maps."""
import cv2
import numpy as np
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand
from django.db import transaction

from home.geometry_views import fingerprint
from home.image_import import analyze_image
from home.models import MapImportDraft, MapTemplate


class Command(BaseCommand):
	help = "Opprett et eget importutkast med tykke, buede og skrå grenser, øyer og et treveis kryss."

	def handle(self, *args, **options):
		name = "Importtest: tykke grenser og øyer"
		existing = MapTemplate.objects.filter(name=name).first()
		if existing:
			self.stdout.write(f"Testkartet finnes allerede; ingen kart er endret: http://127.0.0.1:8001/maps/{existing.id}/")
			return
		image = np.full((420, 600), 255, dtype=np.uint8)
		cv2.rectangle(image, (20, 20), (579, 399), 0, 13)
		cv2.line(image, (220, 20), (320, 240), 0, 13)
		cv2.line(image, (320, 240), (579, 140), 0, 13)
		cv2.line(image, (320, 240), (320, 399), 0, 13)
		cv2.ellipse(image, (130, 240), (65, 100), 0, 0, 360, 0, 9)
		cv2.circle(image, (445, 315), 25, 0, 5)
		cv2.circle(image, (490, 315), 7, 0, 3)
		cv2.circle(image, (500, 350), 2, 0, -1)
		image_bytes = cv2.imencode(".png", image)[1].tobytes()
		preview = analyze_image(image_bytes, "import-quality-demo.png", 90, 100)
		with transaction.atomic():
			map_template = MapTemplate(name=name, editor_state={"step": 1, "import_accepted": False})
			map_template.map_data = {"schema_version": 1, "id": str(map_template.id), "version": 1, "regions": [], "connections": []}
			map_template.save()
			preview["base_fingerprint"] = fingerprint(map_template)
			draft = MapImportDraft(map_template=map_template, preview_data=preview)
			draft.source_image.save("import-quality-demo.png", ContentFile(image_bytes), save=False)
			draft.save()
		self.stdout.write(f"Opprettet nytt, ikke godkjent utkast: http://127.0.0.1:8001/maps/{map_template.id}/import/preview/{draft.id}/")
		self.stdout.write("Eksisterende kart er bevart. Tegningen avgjør ikke land eller sjø; bekreft terrenget selv etter import.")
