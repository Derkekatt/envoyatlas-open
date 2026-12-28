"""14 December 2026: thanks to the first users, «+ Nytt kart», «Endre navn», an optional setup
name and the recalculation button in the map workshop."""
from datetime import timedelta
from importlib import import_module
from pathlib import Path

from django.apps import apps as django_apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from shapely.geometry import box

from .connections import recompute_connections
from .cosmetics import FRAME, TAG, equip, grant, item, owned, shown
from .cosmetics_models import UserCosmetic
from .early_thanks import PIONEER_ITEM, PLAYTESTER_ITEMS, PIONEER_UNTIL, give_pioneer_frame
from .image_import import build_topology
from .models import MapTemplate, StartSetup
from .social_models import Profile
from .test_setups import board_fixture
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase

STATIC = Path(__file__).resolve().parent / "static" / "home"
MIGRATION = import_module("home.migrations.0030_early_thanks")


def english_client(user=None):
    client = Client(HTTP_ACCEPT_LANGUAGE="en-gb")
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
    if user is not None:
        client.force_login(user)
    return client


class ItemTests(SimpleTestCase):
    def test_the_new_items_exist_and_have_their_own_look(self):
        self.assertEqual(item("frame-beta", FRAME).key, "frame-beta")
        self.assertEqual(item(PIONEER_ITEM, FRAME).key, PIONEER_ITEM)
        self.assertEqual(item("tag-beta", TAG).key, "tag-beta")
        css = (STATIC / "cosmetics.css").read_text(encoding="utf-8")
        for key in ("frame-beta", PIONEER_ITEM):
            self.assertIn(f'.avatar-frame[data-frame="{key}"]', css)
            self.assertIn(f'.avatar-frame[data-frame="{key}"]::before', css)

    def test_the_last_day_is_new_years_eve_in_norway(self):
        self.assertEqual(PIONEER_UNTIL.isoformat(), "2027-01-01T00:00:00+01:00")
        self.assertEqual(MIGRATION.PIONEER_UNTIL, PIONEER_UNTIL)
        self.assertEqual(MIGRATION.PLAYTESTER_ITEMS, PLAYTESTER_ITEMS)


class PioneerFrameTests(TestCase):
    @override_settings(PIONEER_FRAME_UNTIL=timezone.now() + timedelta(days=30))
    def test_a_new_account_owns_the_frame_but_does_not_show_it(self):
        user = get_user_model().objects.create_user("pioneer-new", password="Long-pioneer-password-11")
        row = UserCosmetic.objects.get(user=user, key=PIONEER_ITEM)
        self.assertEqual((row.source, row.granted_by), ("pioneer", None))
        self.assertEqual([entry.key for entry in owned(user)[FRAME]], [PIONEER_ITEM])
        self.assertEqual(shown(Profile.objects.filter(user=user).first())["frame"], "")
        equip(user, {"frame": PIONEER_ITEM})
        self.assertEqual(Profile.objects.get(user=user).frame, PIONEER_ITEM)
        # Saving the account again gives nothing twice.
        user.first_name = "Pia"
        user.save()
        self.assertFalse(give_pioneer_frame(user))
        self.assertEqual(UserCosmetic.objects.filter(user=user).count(), 1)

    @override_settings(PIONEER_FRAME_UNTIL=timezone.now() - timedelta(minutes=1))
    def test_an_account_made_after_the_last_day_gets_nothing(self):
        user = get_user_model().objects.create_user("pioneer-late", password="Long-pioneer-password-12")
        self.assertFalse(UserCosmetic.objects.filter(user=user).exists())

    @override_settings(PIONEER_FRAME_UNTIL=None)
    def test_the_setting_can_turn_it_off(self):
        user = get_user_model().objects.create_user("pioneer-off", password="Long-pioneer-password-13")
        self.assertFalse(UserCosmetic.objects.filter(user=user).exists())

    @override_settings(PIONEER_FRAME_UNTIL=timezone.now() + timedelta(days=30))
    def test_registration_gives_the_frame(self):
        response = self.client.post(reverse("register"), {
            "username": "pioneer-signup", "email": "pioneer@example.invalid", "password1": "Long-signup-password-58",
            "password2": "Long-signup-password-58", "accept_terms": "on"})
        self.assertEqual(response.status_code, 302)
        user = get_user_model().objects.get(username="pioneer-signup")
        self.assertTrue(UserCosmetic.objects.filter(user=user, key=PIONEER_ITEM).exists())


@override_settings(PIONEER_FRAME_UNTIL=None)
class PlaytesterMigrationTests(TestCase):
    def setUp(self):
        model = get_user_model()
        self.admin = model.objects.create_superuser("thanks-admin", "admin@example.invalid", "Long-admin-password-21")
        self.alice = model.objects.create_user("thanks-alice", password="Long-alice-password-22")
        self.gone = model.objects.create_user("thanks-gone", password="Long-gone-password-23", is_active=False)
        self.late = model.objects.create_user("thanks-late", password="Long-late-password-24")
        # Fixed dates, so the test means the same after New Year.
        model.objects.update(date_joined=PIONEER_UNTIL - timedelta(days=18))
        model.objects.filter(pk=self.late.pk).update(date_joined=PIONEER_UNTIL + timedelta(seconds=1))

    def keys(self, user):
        return dict(UserCosmetic.objects.filter(user=user).values_list("key", "source"))

    def test_every_active_account_gets_the_tag_and_both_frames_once(self):
        grant(self.admin, self.alice, "tag-beta", note="Fra før")
        MIGRATION.give(django_apps, None)
        MIGRATION.give(django_apps, None)
        self.assertEqual(self.keys(self.alice), {"tag-beta": "admin", "frame-beta": "playtest", PIONEER_ITEM: "pioneer"})
        self.assertEqual(self.keys(self.admin), {"tag-beta": "playtest", "frame-beta": "playtest", PIONEER_ITEM: "pioneer"})
        self.assertEqual(self.keys(self.late), {"tag-beta": "playtest", "frame-beta": "playtest"})
        self.assertEqual(self.keys(self.gone), {})
        self.assertEqual(Profile.objects.filter(frame__gt="").count() + Profile.objects.filter(tag__gt="").count(), 0)

    def test_reversing_removes_only_what_the_migration_gave(self):
        grant(self.admin, self.alice, "tag-beta")
        MIGRATION.give(django_apps, None)
        equip(self.alice, {"frame": "frame-beta", "tag": "tag-beta"})
        MIGRATION.take_back(django_apps, None)
        self.assertEqual(self.keys(self.alice), {"tag-beta": "admin"})
        profile = Profile.objects.get(user=self.alice)
        self.assertEqual((profile.frame, profile.tag), ("", "tag-beta"))

    def test_the_account_page_offers_the_new_items(self):
        MIGRATION.give(django_apps, None)
        self.client.force_login(self.alice)
        page = self.client.get(reverse("account"))
        for key in ("frame-beta", PIONEER_ITEM, "tag-beta"):
            self.assertContains(page, f'value="{key}"')
        self.assertContains(page, "Pionerramme 2026")
        english = english_client(self.alice).get(reverse("account"))
        self.assertContains(english, "Pioneer frame 2026")
        self.assertContains(english, "Beta tester frame")


@override_settings(PIONEER_FRAME_UNTIL=None)
class NewMapTests(TestCase):
    def setUp(self):
        model = get_user_model()
        self.user = model.objects.create_user("new-map-owner", password="Long-map-password-31")
        self.other = model.objects.create_user("new-map-other", password="Long-map-password-32")
        self.client.force_login(self.user)

    def test_the_workshop_has_one_button_and_no_name_field(self):
        page = self.client.get(reverse("workshop"))
        self.assertContains(page, 'id="map-create-new"')
        self.assertNotContains(page, 'id="map-name"')
        self.assertContains(english_client(self.user).get(reverse("workshop")), "New map")

    def test_new_maps_get_free_working_names_and_open_rename(self):
        first = self.client.post(reverse("map_create"))
        board = MapTemplate.objects.get(owner=self.user)
        self.assertEqual(board.name, "Nytt kart")
        self.assertRedirects(first, reverse("map_editor", args=[board.pk]) + "?new=1", fetch_redirect_response=False)
        self.client.post(reverse("map_create"))
        self.client.post(reverse("map_create"), {"name": "  "})
        self.assertEqual(sorted(MapTemplate.objects.filter(owner=self.user).values_list("name", flat=True)),
                         ["Nytt kart", "Nytt kart 2", "Nytt kart 3"])
        page = self.client.get(reverse("map_editor", args=[board.pk]) + "?new=1")
        self.assertContains(page, '<details id="map-rename" class="map-rename" open>', html=False)
        self.assertContains(page, "autofocus")
        self.assertNotContains(self.client.get(reverse("map_editor", args=[board.pk])), "map-rename\" open")

    def test_a_named_map_keeps_its_name_and_opens_normally(self):
        response = self.client.post(reverse("map_create"), {"name": "Mitt kart"})
        board = MapTemplate.objects.get(owner=self.user)
        self.assertEqual(board.name, "Mitt kart")
        self.assertRedirects(response, reverse("map_editor", args=[board.pk]), fetch_redirect_response=False)
        self.client.post(reverse("map_create"), {"name": "x" * 101})
        self.assertEqual(MapTemplate.objects.filter(owner=self.user).count(), 1)

    def test_rename_changes_only_the_name_for_the_owner(self):
        self.client.post(reverse("map_create"))
        board = MapTemplate.objects.get(owner=self.user)
        before = (board.map_data, board.geometry_data, board.editor_state)
        url = reverse("map_rename", args=[board.pk])
        response = self.client.post(url, {"name": "  Romerriket   125  "}, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["name"], "Romerriket 125")
        board.refresh_from_db()
        self.assertEqual(board.name, "Romerriket 125")
        self.assertEqual((board.map_data, board.geometry_data, board.editor_state), before)
        self.assertEqual(self.client.post(url, {"name": ""}, HTTP_ACCEPT="application/json").status_code, 400)
        self.assertEqual(self.client.post(url, {"name": "x" * 101}, HTTP_ACCEPT="application/json").status_code, 400)
        self.assertRedirects(self.client.post(url, {"name": "Uten JavaScript"}), reverse("map_editor", args=[board.pk]),
                             fetch_redirect_response=False)
        board.refresh_from_db()
        self.assertEqual(board.name, "Uten JavaScript")
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(url, {"name": "Stjålet"}, HTTP_ACCEPT="application/json").status_code, 403)
        board.refresh_from_db()
        self.assertEqual(board.name, "Uten JavaScript")
        english = english_client(self.user).post(url, {"name": ""}, HTTP_ACCEPT="application/json")
        self.assertEqual(english.json()["error"], "Enter a name of up to 100 characters.")

    def test_the_editor_has_the_recalculation_button(self):
        self.client.post(reverse("map_create"))
        board = MapTemplate.objects.get(owner=self.user)
        page = self.client.get(reverse("map_editor", args=[board.pk]))
        self.assertContains(page, 'id="connection-quick-recompute"')
        self.assertContains(page, 'data-wizard-steps="3,4,6"')
        self.assertContains(page, "map-rename.js")
        english = english_client(self.user).get(reverse("map_editor", args=[board.pk]))
        self.assertContains(english, "Recalculate coasts and connections")
        self.assertContains(english, "Rename")


@override_settings(PIONEER_FRAME_UNTIL=None)
class NewSetupTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("new-setup-owner", password="Long-setup-password-41")
        self.client.force_login(self.user)
        shapes = {"a": box(0, 0, 50, 100), "b": box(50, 0, 100, 100)}
        geometry = build_topology(100, 100, [{"id": region_id, "polygons": [[list(shape.exterior.coords)]],
                                             "center": [shape.centroid.x, shape.centroid.y], "area_pixels": shape.area}
                                            for region_id, shape in shapes.items()])
        rules = board_fixture()
        rules["regions"] = [{"id": key, "name": key, "terrain": "land", "supply_center": True} for key in shapes]
        rules = recompute_connections(rules, geometry)
        self.map = MapTemplate.objects.create(id=rules["id"], owner=self.user, name="Romerriket",
                                              map_data=rules, geometry_data=geometry)

    def test_the_list_has_a_new_button(self):
        self.assertContains(self.client.get(reverse("setup_list")), 'id="setup-create-new"')
        self.assertContains(english_client(self.user).get(reverse("setup_list")), "New starting setup")

    def test_the_name_and_button_come_with_the_chosen_map(self):
        empty = self.client.get(reverse("setup_create"))
        self.assertNotContains(empty, 'id="setup-name"')
        self.assertContains(empty, "Du kan gi oppsettet et navn etterpå")
        response = self.client.get(reverse("setup_create") + "?map=" + str(self.map.pk))
        page = response.content.decode()
        chosen = page.index('class="party-notice setup-create-chosen"')
        catalogue = page.index("Eller velg et annet kart")
        self.assertLess(chosen, page.index('id="setup-name"'))
        self.assertLess(page.index('id="setup-name"'), catalogue)
        self.assertNotIn('id="setup-name" name="name" maxlength="100" value="" required', page)
        self.assertIn('placeholder="Romerriket"', page)
        # A draft map that passes the check can be completed from the top, next to a link to the check.
        self.assertTrue(response.context["map_preflight"]["report"]["valid"])
        top = page[chosen:catalogue]
        self.assertIn('name="action" value="complete"', top)
        self.assertIn('href="#setup-map-preflight"', top)
        self.assertIn("Kartet består kontrollen", top)

    def test_completing_from_the_top_without_a_name(self):
        preflight = self.client.get(reverse("setup_create") + "?map=" + str(self.map.pk)).context["map_preflight"]
        response = self.client.post(reverse("setup_create"), {
            "map_id": str(self.map.pk), "name": "", "action": "complete", "preview_map": preflight["map_id"],
            "map_revision": preflight["revision"], "map_fingerprint": preflight["fingerprint"]})
        self.assertEqual(response.status_code, 302, response.content)
        self.assertEqual(list(StartSetup.objects.filter(owner=self.user).values_list("name", flat=True)), ["Romerriket"])

    def test_without_a_name_the_setup_gets_the_maps_name(self):
        for _ in range(2):
            response = self.client.post(reverse("setup_create"), {"map_id": str(self.map.pk), "name": "", "action": "create"})
            self.assertEqual(response.status_code, 302, response.content)
        self.assertEqual(sorted(StartSetup.objects.filter(owner=self.user).values_list("name", flat=True)),
                         ["Romerriket", "Romerriket 2"])
        self.client.post(reverse("setup_create"), {"map_id": str(self.map.pk), "name": "Eget navn", "action": "create"})
        self.assertTrue(StartSetup.objects.filter(owner=self.user, name="Eget navn").exists())


class SetupEditorSpacingTests(SimpleTestCase):
    def test_the_middle_panel_has_inner_space_and_the_toolbar_room_above(self):
        css = (STATIC / "parties.css").read_text(encoding="utf-8")
        self.assertIn(".setup-map { min-width: 0; padding: 1rem; }", css)
        self.assertIn("margin: 1rem 0; }", css[css.index(".setup-toolbar {"):])
        template = (Path(__file__).resolve().parent / "templates" / "home" / "setup_editor.html").read_text(encoding="utf-8")
        self.assertEqual(template.count('class="setup-map-control"'), 2)
