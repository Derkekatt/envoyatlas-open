"""Fresh visual defaults shared by draft navigation and coast-name edits."""
from .coast_names import coast_display_context, snapshot_coast_metadata
from .map_layout import unit_anchor_context
from .map_symbols import geometry_analysis, svg_region_context


def visual_layout_payload(map_data, geometry, *, analysis=None):
    """Return coordinates and coast labels without persisting automatic points.

    Explicit positions stay in the author's geometry. Defaults belong only to
    this response and to newly approved snapshots, never existing versions.
    """
    analysis = analysis if analysis is not None else geometry_analysis(geometry)
    visual = snapshot_coast_metadata(map_data, geometry, analysis=analysis)
    coasts = coast_display_context(map_data, visual)
    return {
        "visual_layout": svg_region_context(geometry, map_data.get("regions", []), analysis=analysis, open_sea_slots=False),
        "open_sea_slots": _open_sea_rows(map_data, geometry, analysis),
        "coast_display": coasts,
        # The vector cache is shared, but properties must come from the fresh
        # visual copy rather than an older draft's cached automatic points.
        "unit_anchors": {location: {key: value for key, value in anchor.items() if key != "path"}
                         for location, anchor in unit_anchor_context(map_data, visual, analysis=geometry_analysis(visual), coast_display=coasts).items()},
    }


def _open_sea_rows(map_data, geometry, analysis):
    """Editor-only decorative circles; the ocean itself stays selectable."""
    from .open_sea import open_sea_slots
    return [{"id": slot["id"], "parent": slot["parent"], "index": slot["index"], "kind": slot["kind"], "x": slot["x"], "y": slot["y"], "r": slot["r"]}
            for slots in open_sea_slots(map_data, geometry, analysis=analysis).values() for slot in slots]
