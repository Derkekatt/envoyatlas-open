"""Read-only, validated snapshots for reusable setups and parties."""
from django.utils.translation import gettext, gettext_lazy
from copy import deepcopy

from .connection_views import connection_context
from .coast_names import snapshot_coast_metadata
from .godip_export import export_map
from .map_symbols import geometry_analysis, render_geometry


def snapshot_map(map_template, version=None):

    if getattr(map_template, "_catalog_publication", False):
        if version is not None and version != map_template.map_data.get("version"):
            raise ValueError(gettext('Bare den uttrykkelig publiserte kartversjonen er tilgjengelig. Lag egen kopi for å bruke kartet.'))
        geometry = render_geometry(map_template)
        analysis = geometry_analysis(geometry)
        public = map_template.published_data
        if public.get("completed"):
            # A publication freezes the same approved graph as MapVersion.
            # Recomputing it here could change separate-coast decisions and
            # reject a map that its owner can use without recalculation.
            rules = deepcopy(public.get("map_rules")) or export_map(map_template.map_data)
        else:
            rules = export_map(map_template.map_data, geometry, analysis=analysis)
        return {"map_rules": rules, "map_geometry": snapshot_coast_metadata(map_template.map_data, geometry, analysis=analysis),
                "map_name": map_template.name}

    # Approved snapshots remain available while a newer draft is being edited.
    approved = map_template.approved_versions.filter(version=version).first() if version is not None else map_template.approved_versions.first()
    if approved is not None:
        return {"map_rules": deepcopy(approved.map_rules),
                "map_geometry": snapshot_coast_metadata(approved.map_data, approved.geometry_data), "map_name": approved.name}
    if version is not None:
        raise ValueError(gettext('Den valgte ferdige kartversjonen finnes ikke. Fullfør kartet eller velg en eksisterende ferdig versjon.'))
    geometry = render_geometry(map_template)
    analysis = geometry_analysis(geometry)
    graph = connection_context(map_template, geometry=geometry, analysis=analysis)
    if not graph["saved"]:
        raise ValueError(gettext('Lagre forbindelsene i kartredigererens steg 3 eller 6 før du lager et startoppsett.'))
    rules = export_map(map_template.map_data, geometry, analysis=analysis)
    return {"map_rules": deepcopy(rules),
            "map_geometry": snapshot_coast_metadata(map_template.map_data, geometry, analysis=analysis), "map_name": map_template.name}
