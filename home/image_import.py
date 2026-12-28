from django.utils.translation import gettext, gettext_lazy
from pathlib import Path

import cv2
import numpy as np

from .import_partition import DEFAULT_BORDER_LIMIT, DEFAULT_DETAIL_TOLERANCE


MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_PIXELS = 16_000_000
MAX_IMAGE_SIDE = 8_000
MAX_REGIONS = 500
ALLOWED_EXTENSIONS = {".png", ".jpg", ".jpeg"}
PREVIEW_COLORS = [
    "#4b9b83",
    "#d77b54",
    "#718bc5",
    "#c39a43",
    "#a178ae",
    "#4d9cac",
    "#cb6880",
    "#729857",
]


class ImageImportError(ValueError):
    pass


def _encoded_dimensions(image_bytes):
    """Read PNG/JPEG dimensions before allocating a decoded image."""
    if image_bytes[:8] == b"\x89PNG\r\n\x1a\n" and len(image_bytes) >= 24:
        return int.from_bytes(image_bytes[16:20], "big"), int.from_bytes(image_bytes[20:24], "big")
    if image_bytes[:2] != b"\xff\xd8":
        return None
    position = 2
    frame_markers = {0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7, 0xc9, 0xca, 0xcb, 0xcd, 0xce, 0xcf}
    while position < len(image_bytes):
        if image_bytes[position] != 0xff:
            return None
        while position < len(image_bytes) and image_bytes[position] == 0xff:
            position += 1
        if position >= len(image_bytes):
            return None
        marker = image_bytes[position]
        position += 1
        if marker in {0xd8, 0x01} or 0xd0 <= marker <= 0xd7:
            continue
        if marker in {0xda, 0xd9} or position + 2 > len(image_bytes):
            return None
        length = int.from_bytes(image_bytes[position:position + 2], "big")
        if length < 2 or position + length > len(image_bytes):
            return None
        if marker in frame_markers and length >= 7:
            return (int.from_bytes(image_bytes[position + 5:position + 7], "big"),
                    int.from_bytes(image_bytes[position + 3:position + 5], "big"))
        position += length
    return None


def _validate_dimensions(width, height):
    if width < 1 or height < 1:
        raise ImageImportError(gettext('Bildet har ugyldig bredde eller høyde. Velg et gyldig PNG- eller JPG-bilde.'))
    if width > MAX_IMAGE_SIDE or height > MAX_IMAGE_SIDE or width * height > MAX_IMAGE_PIXELS:
        raise ImageImportError(
            gettext('Bildeoppløsningen er for høy. Maksimum er 8 000 piksler per side og 16 megapiksler totalt. Bildet er ikke nedskalert. Avgrens originalen i en kopi før opplasting, eller velg uttrykkelig en mindre kopi. Originalfilen din beholdes.')
        )


def analyze_image(image_bytes, filename, threshold, minimum_area, *, detail_tolerance=DEFAULT_DETAIL_TOLERANCE,
                  border_limit=DEFAULT_BORDER_LIMIT, playable_boundary=None):
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise ImageImportError(gettext('Bildet er for stort. Maksimal filstørrelse er 8 MB. Bildet er ikke redusert; velg en PNG/JPG-kopi med mindre filstørrelse.'))
    if Path(filename).suffix.lower() not in ALLOWED_EXTENSIONS:
        raise ImageImportError(gettext('Velg et PNG- eller JPG-bilde.'))
    if not 1 <= threshold <= 254:
        raise ImageImportError(gettext('Linjeterskelen må være mellom 1 og 254.'))
    if not 1 <= minimum_area <= MAX_IMAGE_PIXELS:
        raise ImageImportError(gettext('Minste regionstørrelse må være mellom 1 og 16 000 000 piksler.'))

    dimensions = _encoded_dimensions(image_bytes)
    if dimensions is None:
        raise ImageImportError(gettext('Filinnholdet må være PNG eller JPG; det er ikke nok å endre filnavnet.'))
    suffix = Path(filename).suffix.lower()
    actual_png = image_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    if actual_png != (suffix == ".png"):
        raise ImageImportError(gettext('Filnavnet stemmer ikke med bildeformatet. Lagre bildet på nytt som PNG eller JPG.'))
    _validate_dimensions(*dimensions)
    try:
        encoded_image = np.frombuffer(image_bytes, dtype=np.uint8)
        grayscale = cv2.imdecode(encoded_image, cv2.IMREAD_GRAYSCALE)
    except cv2.error as error:
        raise ImageImportError(gettext('Bildet kunne ikke leses. Prøv å lagre det på nytt som PNG eller JPG.')) from error
    if grayscale is None or grayscale.size == 0:
        raise ImageImportError(gettext('Filen er ikke et gyldig PNG- eller JPG-bilde.'))
    height, width = grayscale.shape
    if (width, height) != dimensions:
        raise ImageImportError(gettext('Bildets oppgitte størrelse stemmer ikke med bildeinnholdet.'))
    _validate_dimensions(width, height)
    from .import_partition import ImportPartitionError, analyze_partition
    try:
        return analyze_partition(grayscale, threshold, minimum_area, detail_tolerance=detail_tolerance,
                                 border_limit=border_limit, playable_boundary=playable_boundary,
                                 maximum_regions=MAX_REGIONS, colors=PREVIEW_COLORS)
    except (ImportPartitionError, cv2.error) as error:
        raise ImageImportError(str(error)) from error


def polygons_to_svg_path(polygons):
    commands = []
    for rings in polygons:
        for ring in rings:
            if not ring:
                continue
            first_x, first_y = ring[0]
            commands.append(f"M {first_x} {first_y}")
            commands.extend(f"L {point_x} {point_y}" for point_x, point_y in ring[1:])
            commands.append("Z")
    return " ".join(commands)


def build_topology(width, height, regions):
    arcs = []
    geometries = []
    for region in regions:
        polygon_arcs = []
        for polygon in region["polygons"]:
            ring_arcs = []
            for ring in polygon:
                closed_ring = list(ring)
                if closed_ring[0] != closed_ring[-1]:
                    closed_ring.append(closed_ring[0])
                ring_arcs.append([len(arcs)])
                arcs.append(_delta_encode(closed_ring))
            polygon_arcs.append(ring_arcs)

        geometry_type = "Polygon" if len(polygon_arcs) == 1 else "MultiPolygon"
        geometry_arcs = polygon_arcs[0] if geometry_type == "Polygon" else polygon_arcs
        geometries.append(
            {
                "type": geometry_type,
                "id": region["id"],
                "properties": {
                    "label_position": region["center"],
                    "pixel_area": region["area_pixels"],
                },
                "arcs": geometry_arcs,
            }
        )

    # Arc references allow neighboring regions to share a boundary in later edits.
    return {
        "type": "Topology",
        "schema_version": 1,
        "coordinate_system": "image-pixel",
        "width": width,
        "height": height,
        "transform": {"scale": [1, 1], "translate": [0, 0]},
        "arcs": arcs,
        "objects": {"regions": {"type": "GeometryCollection", "geometries": geometries}},
    }


def topology_to_svg_regions(topology, regions):
    region_data = {region["id"]: region for region in regions}
    result = []
    geometries = topology.get("objects", {}).get("regions", {}).get("geometries", [])
    for geometry in geometries:
        region_id = geometry.get("id")
        region = region_data.get(region_id)
        if region is None:
            continue
        polygons = geometry.get("arcs", [])
        if geometry.get("type") == "Polygon":
            polygons = [polygons]
        path = _topology_polygons_to_path(polygons, topology.get("arcs", []))
        label_position = geometry.get("properties", {}).get("label_position", [0, 0])
        result.append(
            {
                "id": region_id,
                "name": region.get("name", gettext('Uten navn')),
                "terrain": region.get("terrain", "land"),
                "supply_center": region.get("supply_center", False),
                "path": path,
                "label_x": label_position[0],
                "label_y": label_position[1],
            }
        )
    return result


def _topology_polygons_to_path(polygons, arcs):
    commands = []
    for polygon in polygons:
        for ring_references in polygon:
            points = _decode_ring(ring_references, arcs)
            if len(points) < 3:
                continue
            commands.append(f"M {points[0][0]} {points[0][1]}")
            commands.extend(f"L {point[0]} {point[1]}" for point in points[1:])
            commands.append("Z")
    return " ".join(commands)


def _decode_ring(references, arcs):
    points = []
    for reference in references:
        arc_index = reference if reference >= 0 else ~reference
        encoded_arc = arcs[arc_index]
        current_x = 0
        current_y = 0
        decoded = []
        for delta_x, delta_y in encoded_arc:
            current_x += delta_x
            current_y += delta_y
            decoded.append([current_x, current_y])
        if reference < 0:
            decoded.reverse()
        if points and decoded and points[-1] == decoded[0]:
            decoded = decoded[1:]
        points.extend(decoded)
    return points


def _delta_encode(points):
    encoded = []
    previous_x = 0
    previous_y = 0
    for point_x, point_y in points:
        encoded.append([point_x - previous_x, point_y - previous_y])
        previous_x = point_x
        previous_y = point_y
    return encoded
