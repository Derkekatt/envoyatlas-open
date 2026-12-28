"""Request-scoped UI text, with player-authored names/messages left intact."""
from pathlib import Path
from types import SimpleNamespace

from django.conf import settings
from django.test import SimpleTestCase
from django.utils.translation import ngettext, override

from .chat_service import _message_data
from .management.commands.build_translations import used_messages
from .party_forms import PartySettingsForm
from .play_screen import ACTION_NAMES, order_text, phase_label
from .setup_service import _ready_issues
from .system_messages import render_system_message
from .cached_notices import localise_geometry_preview, render_cached_notice


class PythonTranslationTests(SimpleTestCase):
    def setUp(self):
        self.board = {"regions": [
            {"id": "from", "name": "Øya mi", "terrain": "coast"},
            {"id": "to", "name": "Havet mitt", "terrain": "sea"},
        ]}

    def test_phase_names_follow_active_language_without_changing_engine_data(self):
        phase = {"year": 1902, "season": "Fall", "type": "Retreat"}
        with override("en-gb"):
            self.assertEqual(phase_label(phase), "Autumn 1902 – retreats – dislodged units only")
        with override("nb"):
            self.assertEqual(phase_label(phase), "Høst 1902 – retrett – bare fordrevne enheter")
        self.assertEqual(phase, {"year": 1902, "season": "Fall", "type": "Retreat"})

    def test_counted_texts_in_templates_are_in_english_too(self):
        """{% blocktranslate count %} was not collected before 27 December 2026, and stayed Norwegian."""
        pairs = used_messages(Path(settings.BASE_DIR))[2]
        self.assertIn(('%(count)s startoppsett laget av en annen spiller', '%(count)s startoppsett laget av andre spillere'), pairs)
        with override("en-gb"):
            for pair in pairs:
                for count in (1, 2):
                    self.assertNotIn(ngettext(*pair, count), pair)

    def test_order_text_uses_natural_english_and_preserves_region_names(self):
        units = {"from": {"type": "Army", "nation": "Norge"}}
        with override("en-gb"):
            self.assertEqual(order_text({"kind": "hold", "from": "from"}, self.board, {}, units),
                             "The army in Øya mi holds")
            self.assertEqual(order_text({"kind": "move_via_convoy", "from": "from", "to": "to"}, self.board, {}, units),
                             "The army in Øya mi moves to Havet mitt via convoy")
            self.assertEqual(order_text({"kind": "build", "from": "from", "unit_type": "Fleet"}, self.board, {}),
                             "Build a fleet in Øya mi")
        self.assertEqual(self.board["regions"][0]["name"], "Øya mi")

    def test_class_and_module_labels_are_lazy_and_never_stick_to_one_language(self):
        with override("en-gb"):
            self.assertEqual(str(PartySettingsForm.base_fields["name"].label), "Game name")
            self.assertEqual(str(ACTION_NAMES["support_move"]), "Support a move")
        with override("nb"):
            self.assertEqual(str(PartySettingsForm.base_fields["name"].label), "Partinavn")
            self.assertEqual(str(ACTION_NAMES["support_move"]), "Støtt en flytting")

    def test_generated_validation_messages_translate_but_power_names_do_not(self):
        setup = {"nations": [{"id": "norge", "name": "Norge"}], "homes": {}, "supply_centers": {}, "units": []}
        with override("en-gb"):
            self.assertEqual(_ready_issues(setup)[-1],
                             "Norge is missing home supply centre, starting supply centre, starting unit.")

    def test_existing_system_notices_render_in_each_language(self):
        with override("en-gb"):
            self.assertEqual(render_system_message("Ble med i gruppen."), "Joined the group.")
            self.assertEqual(render_system_message("Fjernet Øyriket fra gruppen."), "Removed Øyriket from the group.")
            text = "Administrator avbrøt partiet. Begrunnelse: Eg skal testa dette!"
            self.assertEqual(render_system_message(text),
                             "An administrator cancelled the game. Reason: Eg skal testa dette!")
        with override("nb"):
            self.assertEqual(render_system_message("Ble med i gruppen."), "Ble med i gruppen.")
            self.assertEqual(render_system_message("Joined the group."), "Ble med i gruppen.")
            self.assertEqual(render_system_message("Removed Øyriket from the group."), "Fjernet Øyriket fra gruppen.")

    def test_actual_chat_messages_are_never_translated_even_if_they_match_ui_text(self):
        row = SimpleNamespace(pk=12, client_id=None, sender_id=None,
                              kind="message", text="Ble med i gruppen.",
                              sent_at=SimpleNamespace(isoformat=lambda: "2026-10-17T12:00:00+00:00"))
        with override("en-gb"):
            self.assertEqual(_message_data(row, None, {})["text"], "Ble med i gruppen.")
            row.kind = "system"
            self.assertEqual(_message_data(row, None, {})["text"], "Joined the group.")

    def test_django_admin_labels_translate_without_rewriting_model_metadata(self):
        from django.contrib import admin
        from django.contrib.auth import get_user_model
        from django.test import RequestFactory
        from .models import MapTemplate

        request = RequestFactory().get("/admin/home/maptemplate/")
        request.user = get_user_model()(username="admin", is_active=True, is_superuser=True, is_staff=True)
        model_admin = admin.site._registry[MapTemplate]
        original_name = MapTemplate._meta.verbose_name
        with override("en-gb"):
            form = model_admin.get_form(request)
            self.assertEqual(str(form.base_fields["is_builtin"].label), "Official")
            self.assertEqual(str(model_admin.opts.verbose_name_plural), "map templates")
        with override("nb"):
            form = model_admin.get_form(request)
            self.assertEqual(str(form.base_fields["source_image"].label), "Originalbilde")
            self.assertEqual(str(model_admin.opts.verbose_name_plural), "kartmaler")
        self.assertEqual(MapTemplate._meta.verbose_name, original_name)

    def test_localised_admin_columns_keep_stable_sort_callbacks(self):
        from django.contrib import admin
        from django.test import RequestFactory
        from .models import MapTemplate

        request = RequestFactory().get("/admin/home/maptemplate/")
        model_admin = admin.site._registry[MapTemplate]
        first = model_admin.get_list_display(request)
        second = model_admin.get_list_display(request)
        self.assertEqual(first, second)
        self.assertEqual(first[0].admin_order_field, "name")

    def test_admin_site_header_follows_language_without_reimporting_admin(self):
        from django.conf import settings
        from django.contrib import admin

        with override("en-gb"):
            self.assertEqual(str(admin.site.site_header), settings.SITE_NAME + " – administration")
        with override("nb"):
            self.assertEqual(str(admin.site.site_header), settings.SITE_NAME + " – administrasjon")

    def test_saved_geometry_notices_switch_both_ways_without_translating_parameters(self):
        from django.utils.translation import gettext

        source = "SC-plasseringen i «%(value1)s» lå utenfor landflaten og er tilbakestilt i forhåndsvisningen."
        name = "Ble med i gruppen. – Øya mi 100%"
        norwegian = source % {"value1": name}
        with override("en-gb"):
            english = gettext(source) % {"value1": name}
            self.assertNotEqual(english, norwegian)
            self.assertEqual(render_cached_notice(norwegian), english)
            self.assertIn(name, render_cached_notice(norwegian))
        with override("nb"):
            self.assertEqual(render_cached_notice(english), norwegian)

    def test_cached_preview_changes_only_display_notices_and_never_mutates_saved_data(self):
        from copy import deepcopy
        from unittest.mock import patch

        source = "Flater overlapper eller har ugyldige grenser. Utjevning ble hoppet over."
        preview = {"warnings": [source], "conflicts": [{"kind": "overlap", "message": source,
                    "name": "Ble med i gruppen."}],
                   "map_data": {"regions": [{"id": "r1", "name": "Ble med i gruppen.", "description": source}]},
                   "geometry_data": {"arcs": [[[0, 0], [3, 4]]]}, "unassigned": []}
        original = deepcopy(preview)
        with override("en-gb"), patch("home.geometry_repair.diagnose_and_repair") as calculate:
            result = localise_geometry_preview(preview)
            self.assertNotEqual(result["warnings"][0], source)
            self.assertEqual(result["map_data"], original["map_data"])
            self.assertEqual(result["geometry_data"], original["geometry_data"])
            self.assertEqual(result["conflicts"][0]["name"], "Ble med i gruppen.")
            self.assertEqual(preview, original)
            calculate.assert_not_called()
        with override("nb"):
            self.assertEqual(localise_geometry_preview(result)["warnings"], [source])

    def test_unknown_cached_notices_remain_verbatim(self):
        text = "Mi heilt eiga forklaring med Øyer og hovudland."
        with override("en-gb"):
            self.assertEqual(render_cached_notice(text), text)

    def test_victory_condition_codes_have_localised_labels_without_changing_result(self):
        from .models import Party
        party = Party(result={"condition": "sc+full+movement_limit", "winners": ["Øyriket"]})
        with override("en-gb"):
            self.assertEqual(party.result_condition_label, "Supply centres + Full control + Movement phase limit")
        with override("nb"):
            self.assertEqual(party.result_condition_label, "Forsyningssentre + Full kontroll + Bevegelsesgrense")
        self.assertEqual(party.result, {"condition": "sc+full+movement_limit", "winners": ["Øyriket"]})

    def test_cached_terrain_classification_is_a_label_but_region_name_is_not_translated(self):
        source = ("Ufordelt flate %(candidate_id)s (%(value2)s kartpiksler) tilføyes «%(name)s» "
                  "(%(target_id)s) som %(classification)s. Navn, region-ID, SC og eksisterende "
                  "tilordninger beholdes; naboforbindelser beregnes på nytt.")
        saved = source % {"candidate_id": "c1", "value2": "8", "name": "Sjø og kyst", "target_id": "r1", "classification": "sea"}
        with override("en-gb"):
            rendered = render_cached_notice(saved)
            self.assertIn("as Sea.", rendered)
            self.assertIn("Sjø og kyst", rendered)
        with override("nb"):
            self.assertIn("som Sjø.", render_cached_notice(saved))
