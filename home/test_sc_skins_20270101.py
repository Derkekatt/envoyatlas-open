"""Supply centre markers (1 January 2027): the fifth kind of cosmetic, next to frames, tags,
country patterns and troops. A drawing takes the place of the ring on the supply centres a
player owns on the game map. Ordinary test databases and fixture users only."""
import io
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django.utils.translation import override
from PIL import ImageDraw

from .account_deletion import delete_account
from .cosmetic_art import ArtError, process
from .cosmetic_uploads import create, publish
from .cosmetics import CENTRE, KINDS, centre_payload, equip, grant, item, nation_cosmetics, preview_centre
from .cosmetics_models import CosmeticArt
from .cosmetics_views import SAMPLE_COLOURS
from .party_views import region_colours
from .play_screen import screen_data, static_map_payload
from .social_models import Profile
from .spectator_service import spectator_data
from .test_cosmetic_art_20261214 import FreshUploads, blank, make_users, ora, picture, unit_file, upload
from .test_parties import fixture_setup
from .test_round_20261118_chat_inactive import GameMixin
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase
from .testing_helpers import VerifiedAdminClient

STATIC = Path(settings.BASE_DIR) / "home" / "static" / "home"


def centre_file(tone=True, fixed=True, outside=False):
    """A star fort: a grey square for the country colour inside a dark ring."""
    colour, lines = blank((256, 256)), blank((256, 256))
    if tone:
        ImageDraw.Draw(colour).rectangle((70, 70, 186, 186), fill=(128, 128, 128, 255))
    if fixed:
        ImageDraw.Draw(lines).ellipse((32, 32, 224, 224), outline=(20, 20, 30, 255), width=14)
    if outside:
        ImageDraw.Draw(lines).rectangle((0, 0, 40, 40), fill=(20, 20, 30, 255))
    return ora((256, 256), [("group", "faste farger", [("layer", "tegn her", lines)]),
                            ("group", "landfarge", [("layer", "tegn her", colour)])])


class ReadTests(SimpleTestCase):
    def test_the_two_pictures(self):
        result = process("sc", io.BytesIO(centre_file()))
        self.assertEqual((set(result.pictures), result.warnings), ({"tone", "fixed"}, []))
        tone, fixed = picture(result.pictures["tone"]), picture(result.pictures["fixed"])
        self.assertEqual((tone.size, fixed.size), ((96, 96), (96, 96)))
        red, green, blue, alpha = tone.getpixel((48, 48))
        self.assertTrue(red == green == blue and 120 <= red <= 136 and alpha == 255)
        self.assertEqual(fixed.getpixel((48, 48))[3], 0)
        self.assertGreater(fixed.getpixel((48, 15))[3], 200)

    def test_what_the_administrator_is_told(self):
        def warnings(**changes):
            return process("sc", io.BytesIO(centre_file(**changes))).warnings
        self.assertIn("samme farge for alle land", warnings(tone=False)[0])
        self.assertIn("trenger en kant", warnings(fixed=False)[0])
        self.assertIn("oransje ringen", warnings(outside=True)[0])
        for data, text in ((centre_file(tone=False, fixed=False), "er tomme"), (unit_file(), "512 × 256"),
                           (ora((256, 256), [("group", "landfarge", [("layer", "a", blank((256, 256)))])]), "«faste farger»")):
            with self.assertRaises(ArtError) as caught:
                process("sc", io.BytesIO(data))
            self.assertIn(text, str(caught.exception))


class CentreMixin(FreshUploads):
    def setUp(self):
        super().setUp()
        self.admin, self.owner, self.alice, self.bob = make_users("owner", "alice", "bob", admin="admin")

    def marker(self, user=None):
        art = create(self.admin, CENTRE, upload(centre_file()), name_nb="Stjernefort", name_en="Star fort")
        publish(self.admin, art)
        art.refresh_from_db()
        if user:
            grant(self.admin, user, art.key)
            equip(user, {CENTRE: art.key})
        return art


@override_settings(PIONEER_FRAME_UNTIL=None)
class PageTests(CentreMixin, TestCase):
    client_class = VerifiedAdminClient

    def test_upload_preview_give_and_choose(self):
        self.client.force_login(self.admin)
        url = reverse("moderation_cosmetic_art")
        self.assertContains(self.client.get(url), '<option value="sc">SC-punkt (forsyningssenter)</option>', html=True)
        self.client.post(url, {"kind": "sc", "file": upload(centre_file()), "name_nb": "Stjernefort", "name_en": "Star fort"})
        art = CosmeticArt.objects.get()
        self.assertEqual((art.kind, art.key, set(art.pictures)), ("sc", "sc-art-star-fort", {"tone", "fixed"}))
        detail = reverse("moderation_cosmetic_art_detail", args=[art.pk])
        page = self.client.get(detail)
        # Three sizes on each of the sample colours, as on the map.
        self.assertContains(page, f'data-centre-preview="{art.key}"', count=3 * len(SAMPLE_COLOURS))
        self.assertContains(page, "SC-punktet på noen landfarger")
        self.client.post(detail, {"action": "publish"})
        self.client.post(reverse("moderation_user_cosmetics", args=[self.alice.pk]), {"action": "grant", "key": art.key})
        self.assertContains(self.client.get(reverse("moderation_cosmetics")), f'data-centre-preview="{art.key}"')
        self.client.force_login(self.alice)
        account = self.client.get(reverse("account"))
        self.assertContains(account, 'data-cosmetic-kind="sc"')
        self.assertContains(account, "SC-punktet er merket på forsyningssentrene du eier")
        self.assertContains(account, f'data-centre-preview="{art.key}"')
        self.client.post(reverse("account_cosmetics"), {"sc": art.key})
        self.assertEqual(Profile.objects.get(user=self.alice).sc, art.key)
        # Someone without it cannot choose it, and it can be taken off again.
        self.client.force_login(self.bob)
        self.client.post(reverse("account_cosmetics"), {"sc": art.key})
        self.assertEqual(Profile.objects.get_or_create(user=self.bob)[0].sc, "")
        self.client.force_login(self.alice)
        self.client.post(reverse("account_cosmetics"), {"sc": ""})
        self.assertEqual(Profile.objects.get(user=self.alice).sc, "")

    def test_english_pages(self):
        art = self.marker(self.alice)
        self.client.force_login(self.alice)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        page = self.client.get(reverse("account"))
        self.assertContains(page, "<legend>Supply centre marker</legend>", html=True)
        self.assertContains(page, "the mark on the supply centres you own")
        self.assertContains(page, "Star fort")
        with override("en-gb"):
            self.assertEqual(str(item(art.key).name), "Star fort")
            self.assertIn("same colour for every country", process("sc", io.BytesIO(centre_file(tone=False))).warnings[0])

    def test_a_preview_without_decimals(self):
        """Norwegian writes 14,5: a decimal in an SVG attribute would break the picture."""
        art = self.marker()
        for size in (10, 11, 16, 24):
            preview = preview_centre(art.key, px=size)
            self.assertIsInstance(preview["place"], int)
        self.assertIsNone(preview_centre("frame-gold"))
        self.assertIsNone(centre_payload("nothing"))

    def test_deleting_an_account_clears_every_choice(self):
        art = self.marker(self.alice)
        Profile.objects.filter(user=self.alice).update(frame="frame-gold", tag="tag-vip", pattern="pattern-dots", unit="unit-x")
        profile = Profile.objects.get(user=self.alice)
        self.assertTrue(all(getattr(profile, kind) for kind in KINDS))
        with self.captureOnCommitCallbacks(execute=True):
            delete_account(self.alice)
        profile.refresh_from_db()
        self.assertEqual({kind: getattr(profile, kind) for kind in KINDS}, dict.fromkeys(KINDS, ""))
        self.assertTrue(CosmeticArt.objects.filter(key=art.key).exists())


@override_settings(PIONEER_FRAME_UNTIL=None)
class MapTests(CentreMixin, GameMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.art = self.marker(self.alice)
        self.board, self.setup = fixture_setup(self.owner, region_count=6, nation_count=3)
        self.party = self.game(self.board, self.setup, [(self.alice, "country0"), (self.bob, "country1")])
        self.pictures = {"key": self.art.key, **{part: reverse("cosmetic_art_image", args=[self.art.pictures[part]]) for part in ("tone", "fixed")}}

    def regions(self, data, compact=False):
        return data["regions"] if compact else {region["id"]: region for region in data["map"]["regions"]}

    def test_the_marker_follows_the_owner_of_the_centre(self):
        for compact in (True, False):
            data = screen_data(self.party, "country1", compact=compact)
            self.assertEqual(data["sc_skins"], {"country0": self.pictures})
            regions = self.regions(data, compact)
            self.assertEqual((regions["r0"]["sc_nation"], regions["r1"]["sc_nation"]), ("country0", "country1"))
            self.assertNotIn("sc_nation", regions.get("r5", {}))
        spectator = spectator_data(self.party)
        self.assertEqual(spectator["sc_skins"], {"country0": self.pictures})
        self.assertEqual(self.regions(spectator)["r0"]["sc_nation"], "country0")
        # Alice takes r1: her marker goes there too. An occupied centre keeps its owner's marker until the autumn.
        self.party.position_data["supply_centers"]["r1"] = "country0"
        self.party.position_data["units"] = {"r0": {"nation": "country1", "type": "Army"}}
        self.party.save(update_fields=["position_data"])
        regions = self.regions(screen_data(self.party, "country1", compact=True), True)
        self.assertEqual((regions["r1"]["sc_nation"], regions["r0"]["sc_nation"], regions["r0"]["occupier"]), ("country0", "country0", "country1"))

    def test_the_still_map_says_nothing_about_owners(self):
        """The map's drawing is shared by every game on it and kept by the browser."""
        body = static_map_payload(self.party)["body"].decode()
        self.assertNotIn("sc_nation", body)
        self.assertNotIn(self.art.key, body)

    def test_taken_off_and_anonymous(self):
        self.party.rules = {**self.party.rules, "anonymous": True}
        self.assertEqual(nation_cosmetics(self.party), ({}, {}, {}))
        self.assertEqual(screen_data(self.party, "country1", compact=True)["sc_skins"], {})
        self.party.rules = {**self.party.rules, "anonymous": False}
        self.assertEqual(nation_cosmetics(self.party)[2], {"country0": self.pictures})
        equip(self.alice, {CENTRE: ""})
        self.assertEqual(nation_cosmetics(self.party), ({}, {}, {}))

    def test_one_question_to_the_database(self):
        nation_cosmetics(self.party)  # the uploads are read once and then kept
        with self.assertNumQueries(1):
            nation_cosmetics(self.party)

    def test_a_closed_account_shows_nothing(self):
        get_user_model().objects.filter(pk=self.alice.pk).update(is_active=False)
        self.assertEqual(nation_cosmetics(self.party), ({}, {}, {}))

    def test_a_centre_at_sea_and_before_the_start(self):
        """Not coloured like land, but the centre still has an owner."""
        regions = [{"id": "bay", "terrain": "sea", "supply_center": True}, {"id": "moor", "terrain": "land"}]
        setup = {"nations": [{"id": "a", "name": "A", "color": "#336699"}], "supply_centers": {"bay": "a", "moor": "gone"}}
        for game_view in (True, False):
            colours = region_colours(regions, setup, game_view=game_view)
            self.assertEqual((colours["bay"]["sc_nation"], colours["bay"]["sc_color"]), ("a", "#336699"))
            self.assertNotIn("fill_nation", colours["bay"])
            self.assertNotIn("sc_nation", colours["moor"])

    def test_the_scripts(self):
        skins, play, spectator, zoom = ((STATIC / name).read_text(encoding="utf-8")
                                        for name in ("map-skins.js", "play-screen.js", "spectator.js", "map-zoom.js"))
        self.assertIn("window.mapSkins = {layer, unit, centre};", skins)
        self.assertIn('window.mapSkins?.centre?.(defs, data.sc_skins?.[item.sc_nation], item.sc_color, "play")', play)
        self.assertIn('window.mapSkins?.centre?.(defs, data.sc_skins?.[region.sc_nation], region.sc_color, "spectator")', spectator)
        # Made larger and smaller with the zoom like the ring.
        self.assertIn('.sc-star,.sc-star-halo,.map-sc-art', zoom)
