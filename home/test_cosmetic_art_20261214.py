"""Drawn cosmetic art (14 December 2026): Krita templates (.ora), upload by an
administrator, preview, publishing, and display of frames, tag icons, country
patterns and troops. Ordinary test databases and fixture users only.

Supply centre markers came on 1 January 2027: test_sc_skins_20270101.py."""
import importlib.util
import io
import zipfile
from pathlib import Path
from xml.sax.saxutils import quoteattr

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils.translation import override
from PIL import Image, ImageDraw

from . import cosmetic_art
from .chat_service import _profile as chat_profile
from .cosmetic_art import ArtError, process
from .cosmetic_uploads import create, delete_draft, publish, replace
from .cosmetics import (CENTRE, FRAME, KINDS, PATTERN, TAG, UNIT, CosmeticError, equip, grant, invalidate_uploads, item, items,
                        nation_cosmetics, shade, unit_tint)
from .cosmetics_models import CosmeticArt, CosmeticArtImage
from .play_screen import screen_data
from .profiles import public_profile
from .social_models import Profile
from .spectator_service import spectator_data
from .test_parties import fixture_setup
from .test_round_20261118_chat_inactive import GameMixin
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase
from .testing_helpers import VerifiedAdminClient

ROOT = Path(settings.BASE_DIR)
TEMPLATES = ROOT / "art" / "maler"


# ------------------------------------------------------------------ test files

def _png(image):
    data = io.BytesIO()
    image.save(data, "PNG")
    return data.getvalue()


def ora(size, tree, *, mimetype=b"image/openraster", stack_extra=b""):
    """A .ora file written the way Krita writes it: an outer unnamed stack, and each
    layer cropped to what is drawn, placed with x/y.

    ``tree``: a list (topmost first) of ("group", name, [children], attrs) or
    ("layer", name, image, attrs)."""
    files, counter = {}, [0]

    def element(node):
        kind, name, content, attrs = (*node, {})[:4] if len(node) == 3 else node
        attributes = {"name": name, "visibility": "visible", "opacity": "1", "composite-op": "svg:src-over", **attrs}
        if kind == "group":
            inner = "".join(element(child) for child in content)
            text = " ".join(f"{key}={quoteattr(str(value))}" for key, value in attributes.items())
            return f"<stack {text}>{inner}</stack>"
        counter[0] += 1
        source = f"data/layer{counter[0]}.png"
        box = content.getchannel("A").getbbox() or (0, 0, 1, 1)
        files[source] = _png(content.crop(box))
        attributes.update({"src": source, "x": attrs.get("x", box[0]), "y": attrs.get("y", box[1])})
        text = " ".join(f"{key}={quoteattr(str(value))}" for key, value in attributes.items())
        return f"<layer {text}/>"

    body = "".join(element(node) for node in tree)
    stack = (f'<?xml version="1.0" encoding="UTF-8"?>{stack_extra.decode()}<image version="0.0.1" w="{size[0]}" h="{size[1]}">'
             f'<stack name="">{body}</stack></image>')
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(zipfile.ZipInfo("mimetype"), mimetype, compress_type=zipfile.ZIP_STORED)
        archive.writestr("stack.xml", stack)
        for name, content in files.items():
            archive.writestr(name, content)
        archive.writestr("mergedimage.png", _png(Image.new("RGBA", size)))
    return data.getvalue()


def blank(size):
    return Image.new("RGBA", size, (0, 0, 0, 0))


def guide(size):
    image = blank(size)
    ImageDraw.Draw(image).rectangle((0, 0, size[0] - 1, size[1] - 1), outline=(255, 0, 0, 255), width=3)
    return image


def frame_drawing(face=False):
    image = blank((512, 512))
    draw = ImageDraw.Draw(image)
    draw.ellipse((40, 40, 472, 472), outline=(224, 169, 28, 255), width=40)
    if face:
        draw.ellipse((150, 150, 362, 362), fill=(200, 0, 0, 255))
    return image


def frame_file(face=False, **group_attrs):
    return ora((512, 512), [("layer", "VEILEDNING – lastes ikke opp", guide((512, 512)), {"edit-locked": "true"}),
                            ("group", "ramme", [("layer", "tegn her", frame_drawing(face))], group_attrs),
                            ("layer", "bakgrunn – lastes ikke opp", Image.new("RGBA", (512, 512), (255, 255, 255, 255)))])


def tag_file():
    icon = blank((128, 128))
    ImageDraw.Draw(icon).ellipse((16, 16, 112, 112), fill=(46, 125, 50, 255), outline=(20, 20, 20, 255), width=8)
    return ora((128, 128), [("group", "merke", [("layer", "tegn her", icon)])])


def pattern_file(name="mønster", cover=False):
    tile = blank((256, 256))
    draw = ImageDraw.Draw(tile)
    if cover:
        draw.rectangle((0, 0, 255, 255), fill=(0, 0, 0, 255))
    else:
        for offset in range(-256, 512, 64):
            draw.line((offset, 0, offset + 256, 256), fill=(0, 0, 0, 255), width=16)
    return ora((256, 256), [("group", name, [("layer", "tegn her", tile)])])


def unit_file(fleet=True, outside=False):
    tone, fixed = blank((512, 256)), blank((512, 256))
    for left in ((0, 256) if fleet else (0,)):
        ImageDraw.Draw(tone).ellipse((left + 48, 48, left + 208, 208), fill=(128, 128, 128, 255))
        ImageDraw.Draw(fixed).ellipse((left + 48, 48, left + 208, 208), outline=(20, 20, 30, 255), width=12)
    if outside:
        ImageDraw.Draw(fixed).rectangle((0, 0, 40, 40), fill=(20, 20, 30, 255))
    return ora((512, 256), [("group", "faste farger", [("layer", "tegn her", fixed)]),
                            ("group", "landfarge", [("layer", "tegn her", tone)])])


def upload(data, name="tegning.ora"):
    return SimpleUploadedFile(name, data, content_type="application/zip")


def picture(data):
    return Image.open(io.BytesIO(data)).convert("RGBA")


# ------------------------------------------------------------------ reading

class ReadTests(SimpleTestCase):
    def test_a_frame(self):
        result = process("frame", io.BytesIO(frame_file()))
        self.assertEqual(result.warnings, [])
        frame = picture(result.pictures["frame"])
        self.assertEqual(frame.size, (256, 256))
        # The ring is there, the middle (the face) and the guide and background are not.
        self.assertGreater(frame.getpixel((128, 30))[3], 200)
        self.assertEqual(frame.getpixel((128, 128))[3], 0)
        self.assertEqual(frame.getpixel((1, 1))[3], 0)
        covered = process("frame", io.BytesIO(frame_file(face=True)))
        self.assertIn("ansiktet", covered.warnings[0])

    def test_layers_are_combined_like_krita(self):
        under, over = blank((512, 512)), blank((10, 10))
        ImageDraw.Draw(under).rectangle((100, 0, 160, 30), fill=(0, 0, 255, 255))
        over.paste((255, 0, 0, 255), (0, 0, 10, 10))
        tree = [("group", "Ramme ", [("layer", "skjult", Image.new("RGBA", (512, 512), (0, 255, 0, 255)), {"visibility": "hidden"}),
                                     ("layer", "over", over, {"x": "-5", "y": "0", "opacity": "0.5"}),
                                     ("layer", "under", under)])]
        frame = picture(process("frame", io.BytesIO(ora((512, 512), tree))).pictures["frame"])
        # Hidden layers are skipped, a layer partly outside the canvas is cut, opacity counts.
        self.assertEqual(frame.getpixel((0, 2))[3] > 0, True)
        self.assertLess(frame.getpixel((0, 2))[3], 200)
        self.assertEqual(frame.getpixel((65, 5))[:3], (0, 0, 255))
        self.assertEqual(frame.getpixel((128, 128))[3], 0)

    def test_refusals(self):
        def refused(kind, data, text):
            with self.assertRaises(ArtError) as caught:
                process(kind, io.BytesIO(data))
            self.assertIn(text, str(caught.exception))
        refused("frame", b"not a zip", "OpenRaster")
        refused("frame", ora((512, 512), [], mimetype=b"image/png"), "OpenRaster")
        refused("frame", ora((512, 512), [], stack_extra=b'<!DOCTYPE image [<!ENTITY x "y">]>'), "kan ikke leses")
        refused("frame", ora((500, 512), [("group", "ramme", [("layer", "a", frame_drawing())])]), "500 × 512")
        refused("frame", ora((512, 512), [("group", "rammen", [("layer", "a", frame_drawing())])]), "«ramme»")
        refused("frame", ora((512, 512), [("group", "ramme", [("layer", "tom", blank((512, 512)))])]), "er tom")
        refused("frame", ora((512, 512), [("group", "ramme", [("layer", "skygge", frame_drawing(), {"composite-op": "svg:multiply"})])]),
                "«skygge» bruker blandingsmodusen «multiply»")
        refused("unit", unit_file(fleet=False), "Flåten")
        refused("pattern", ora((256, 256), [("group", "mønster", [("layer", "hvitt", Image.new("RGBA", (256, 256), (255, 255, 255, 255)))])]),
                "er tom")
        with self.assertRaises(ArtError):
            process("nothing", io.BytesIO(frame_file()))

    def test_a_tag_icon(self):
        icon = picture(process("tag", io.BytesIO(tag_file())).pictures["icon"])
        self.assertEqual(icon.size, (64, 64))
        self.assertEqual(icon.getpixel((32, 32))[:3], (46, 125, 50))

    def test_a_pattern_keeps_only_the_strength(self):
        result = process("pattern", io.BytesIO(pattern_file(name="Monster")))
        tile = picture(result.pictures["tile"])
        self.assertEqual(tile.size, (256, 256))
        self.assertEqual({tile.getpixel((x, x))[:3] for x in range(0, 256, 16)}, {(255, 255, 255)})
        self.assertEqual(tile.getpixel((128, 128))[3], 255)
        self.assertEqual(tile.getpixel((160, 128))[3], 0)
        self.assertEqual(result.warnings, [])
        self.assertIn("dekker 100 %", process("pattern", io.BytesIO(pattern_file(cover=True))).warnings[0])

    def test_troops_in_two_layers(self):
        result = process("unit", io.BytesIO(unit_file()))
        self.assertEqual(set(result.pictures), {"army_tone", "army_fixed", "fleet_tone", "fleet_fixed"})
        tone, fixed = picture(result.pictures["army_tone"]), picture(result.pictures["fleet_fixed"])
        self.assertEqual(tone.size, (128, 128))
        red, green, blue, alpha = tone.getpixel((64, 64))
        self.assertTrue(red == green == blue and 120 <= red <= 136 and alpha == 255)
        self.assertEqual(fixed.getpixel((64, 64))[3], 0)
        self.assertEqual(result.warnings, [])
        self.assertIn("oransje ringen", process("unit", io.BytesIO(unit_file(outside=True))).warnings[0])

    def test_the_real_templates_are_read(self):
        """The templates in art/maler have the right sizes and group names; empty, they are refused as empty."""
        for name, kind, text in (("profilramme.ora", "frame", "«ramme» er tom"), ("merke-ikon.ora", "tag", "«merke» er tom"),
                                 ("landmonster.ora", "pattern", "«mønster» er tom"), ("enheter.ora", "unit", "Hæren"),
                                 ("sc-punkt.ora", "sc", "Både «landfarge» og «faste farger» er tomme")):
            with self.subTest(name), (TEMPLATES / name).open("rb") as handle:
                with self.assertRaises(ArtError) as caught:
                    process(kind, handle)
                self.assertIn(text, str(caught.exception))

    def test_the_template_maker_uses_the_same_numbers(self):
        spec = importlib.util.spec_from_file_location("templates", ROOT / "scripts" / "art" / "make_cosmetic_templates.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for name in ("FRAME_SIZE", "FRAME_PICTURE_RADIUS", "FRAME_CLEAR_RADIUS", "TAG_SIZE", "TAG_MARGIN", "PATTERN_SIZE", "UNIT_SIZE",
                     "UNIT_LIMIT_RADIUS", "CENTRE_SIZE", "CENTRE_RING_RADIUS", "CENTRE_LIMIT_RADIUS"):
            self.assertEqual(getattr(module, name), getattr(cosmetic_art, name), name)
        for name, make in module.TEMPLATES.items():
            size, nodes = make()
            kind = {"profilramme.ora": "frame", "merke-ikon.ora": "tag", "landmonster.ora": "pattern", "enheter.ora": "unit",
                    "sc-punkt.ora": "sc"}[name]
            self.assertEqual(size, cosmetic_art.SPECS[kind][0], name)
            groups = {node.name for node in nodes if isinstance(node, module.Group)}
            self.assertTrue(set(cosmetic_art.SPECS[kind][1]) & groups or groups >= {"landfarge", "faste farger"}, name)

    def test_the_tint_matrix(self):
        self.assertEqual(unit_tint("#ff8000"), "1.0000 0 0 0 0 0 0.5020 0 0 0 0 0 0.0000 0 0 0 0 0 1 0")
        self.assertEqual(unit_tint("bad"), unit_tint("#698d78"))


# ------------------------------------------------------------------ uploading

def make_users(*names, admin=None):
    model = get_user_model()
    users = [model.objects.create_user(f"art-{name}", password="x-pass-1234") for name in names]
    if admin:
        users.insert(0, model.objects.create_superuser(f"art-{admin}", password="x-pass-1234"))
    return users


class FreshUploads:
    def setUp(self):
        super().setUp()
        invalidate_uploads()
        self.addCleanup(invalidate_uploads)


@override_settings(PIONEER_FRAME_UNTIL=None)
class UploadTests(FreshUploads, TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        super().setUp()
        self.admin, self.alice = make_users("alice", admin="admin")

    def texts(self, **changes):
        return {"name_nb": "Dragering", "name_en": "Dragon ring", **changes}

    def test_only_administrators(self):
        with self.assertRaises(CosmeticError):
            create(self.alice, FRAME, upload(frame_file()), **self.texts())
        self.client.force_login(self.alice)
        for url in (reverse("moderation_cosmetic_art"),):
            self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.client.post(url, {"kind": FRAME, "file": upload(frame_file()), **self.texts()}).status_code, 403)
        self.assertFalse(CosmeticArt.objects.exists())

    def test_upload_preview_publish_and_give(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("moderation_cosmetics")), reverse("moderation_cosmetic_art"))
        response = self.client.post(reverse("moderation_cosmetic_art"), {"kind": FRAME, "file": upload(frame_file()), **self.texts()})
        art = CosmeticArt.objects.get()
        self.assertRedirects(response, reverse("moderation_cosmetic_art_detail", args=[art.pk]), fetch_redirect_response=False)
        self.assertEqual((art.key, art.status, art.created_by), ("frame-art-dragon-ring", CosmeticArt.DRAFT, self.admin))
        self.assertEqual(set(art.pictures), {"frame"})
        self.assertTrue(CosmeticArtImage.objects.filter(art=art, part="source").exists())
        page = self.client.get(reverse("moderation_cosmetic_art_detail", args=[art.pk]))
        image_url = reverse("cosmetic_art_image", args=[art.pictures["frame"]])
        self.assertContains(page, image_url)
        self.assertContains(page, 'data-preview-panel="dark"')
        self.assertContains(page, "data-cosmetic-art-publish")
        # A draft: only administrators see the picture, and it is not in the catalogue.
        draft = self.client.get(image_url)
        self.assertEqual((draft.status_code, draft["Cache-Control"]), (200, "private, no-store"))
        self.assertIsNone(item(art.key))
        self.client.force_login(self.alice)
        self.assertEqual(self.client.get(image_url).status_code, 404)
        self.client.force_login(self.admin)
        self.client.post(reverse("moderation_cosmetic_art_detail", args=[art.pk]), {"action": "publish"})
        art.refresh_from_db()
        self.assertEqual(art.status, CosmeticArt.PUBLISHED)
        self.assertIsNotNone(art.published_at)
        self.client.logout()
        public = self.client.get(image_url)
        self.assertEqual((public.status_code, public["Content-Type"]), (200, "image/png"))
        self.assertEqual(public["Cache-Control"], "public, max-age=31536000, immutable")
        self.assertEqual(public["X-Content-Type-Options"], "nosniff")
        self.assertEqual(picture(public.content).size, (256, 256))
        self.assertEqual(self.client.get(reverse("cosmetic_art_image", args=["0" * 32])).status_code, 404)
        # Given and chosen like any other frame.
        self.assertIn(art.key, [entry.key for entry in items(FRAME)])
        self.client.force_login(self.admin)
        url = reverse("moderation_user_cosmetics", args=[self.alice.pk])
        self.assertContains(self.client.get(url), f'<option value="{art.key}"')
        self.client.post(url, {"action": "grant", "key": art.key})
        self.client.force_login(self.alice)
        account = self.client.get(reverse("account"))
        self.assertContains(account, f'value="{art.key}"')
        self.assertContains(account, 'class="avatar-frame-art"')
        self.client.post(reverse("account_cosmetics"), {"frame": art.key})
        profile = public_profile(get_user_model().objects.get(pk=self.alice.pk))
        self.assertEqual((profile["frame"], profile["frame_art"]), (art.key, image_url))
        page = self.client.get(reverse("player_profile", args=[self.alice.pk])).content.decode()
        self.assertIn(f'<span class="avatar-frame has-art" data-frame="{art.key}">', page)
        self.assertIn(f'<img class="avatar-frame-art" src="{image_url}" alt="">', page)
        # Published items cannot be deleted; a new file gives a new address, and the old one still works.
        with self.assertRaises(CosmeticError):
            delete_draft(self.admin, art)
        replace(self.admin, art, upload(frame_file(face=True)))
        art.refresh_from_db()
        self.assertNotEqual(reverse("cosmetic_art_image", args=[art.pictures["frame"]]), image_url)
        self.assertTrue(art.warnings)
        self.assertEqual(self.client.get(image_url).status_code, 200)
        self.assertEqual(CosmeticArtImage.objects.filter(art=art, part="source").count(), 1)
        self.assertEqual(public_profile(get_user_model().objects.get(pk=self.alice.pk))["frame_art"],
                         reverse("cosmetic_art_image", args=[art.pictures["frame"]]))

    def test_upload_errors_and_both_languages(self):
        self.client.force_login(self.admin)
        url = reverse("moderation_cosmetic_art")
        self.assertContains(self.client.post(url, {"kind": FRAME, "file": upload(b"nope"), **self.texts()}), "OpenRaster", status_code=400)
        self.assertContains(self.client.post(url, {"kind": UNIT, "file": upload(frame_file()), **self.texts()}), "512 × 256", status_code=400)
        self.assertContains(self.client.post(url, {"kind": TAG, "file": upload(tag_file()), **self.texts(label_nb="Drage")}),
                            "både på norsk og engelsk", status_code=400)
        self.assertEqual(self.client.post(url, {"kind": FRAME, "file": upload(frame_file()), "name_nb": "Bare norsk"}).status_code, 400)
        self.assertFalse(CosmeticArt.objects.exists())

    def test_a_tag_in_both_languages(self):
        art = create(self.admin, TAG, upload(tag_file()), name_nb="Dragemerke", name_en="Dragon tag", label_nb="Drage",
                     label_en="Dragon", style="gold")
        publish(self.admin, art)
        art.refresh_from_db()
        grant(self.admin, self.alice, art.key)
        equip(self.alice, {"tag": art.key})
        icon = reverse("cosmetic_art_image", args=[art.pictures["icon"]])
        for language, label in (("nb", "Drage"), ("en-gb", "Dragon")):
            with override(language):
                profile = public_profile(get_user_model().objects.get(pk=self.alice.pk))
                self.assertEqual((profile["tag_label"], profile["tag_icon"], profile["tag_style"]), (label, icon, "gold"))
        self.client.force_login(self.alice)
        page = self.client.get(reverse("player_profile", args=[self.alice.pk])).content.decode()
        self.assertIn(f'<span class="role-badge cosmetic-tag has-icon" data-tag="{art.key}" data-tag-style="gold">'
                      f'<img class="cosmetic-tag-icon" src="{icon}" alt="">Drage</span>', page)

    def test_drafts_can_be_renamed_and_deleted(self):
        art = create(self.admin, PATTERN, upload(pattern_file()), **self.texts(style="darker"))
        self.assertEqual(art.style, "darker")
        self.client.force_login(self.admin)
        url = reverse("moderation_cosmetic_art_detail", args=[art.pk])
        page = self.client.get(url)
        self.assertContains(page, "texts-pattern_tone")
        self.assertNotContains(page, "texts-label_nb")
        self.client.post(url, {"action": "texts", "texts-name_nb": "Striper", "texts-name_en": "Stripes", "texts-pattern_tone": "lighter"})
        art.refresh_from_db()
        self.assertEqual((art.name_nb, art.name_en, art.style), ("Striper", "Stripes", "lighter"))
        self.assertEqual(self.client.post(url, {"action": "steal"}).status_code, 400)
        self.assertRedirects(self.client.post(url, {"action": "delete"}), reverse("moderation_cosmetic_art"), fetch_redirect_response=False)
        self.assertFalse(CosmeticArt.objects.exists())
        self.assertFalse(CosmeticArtImage.objects.exists())

    def test_keys_never_clash(self):
        first = create(self.admin, FRAME, upload(frame_file()), name_nb="Gull", name_en="Gold")
        second = create(self.admin, FRAME, upload(frame_file()), name_nb="Gull", name_en="Gold")
        self.assertEqual((first.key, second.key), ("frame-art-gold", "frame-art-gold-2"))
        self.assertNotIn(first.key, {"frame-gold"})
        self.assertEqual(set(KINDS), {FRAME, TAG, PATTERN, UNIT, CENTRE})


@override_settings(PIONEER_FRAME_UNTIL=None)
class MapTests(FreshUploads, GameMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.admin, self.owner, self.alice, self.bob = make_users("owner", "alice", "bob", admin="admin")
        self.pattern = create(self.admin, PATTERN, upload(pattern_file()), name_nb="Striper", name_en="Stripes")
        self.troops = create(self.admin, UNIT, upload(unit_file()), name_nb="Riddere", name_en="Knights")
        for art in (self.pattern, self.troops):
            publish(self.admin, art)
            art.refresh_from_db()
            grant(self.admin, self.alice, art.key)
        equip(self.alice, {"pattern": self.pattern.key, "unit": self.troops.key})
        self.board, self.setup = fixture_setup(self.owner, region_count=6, nation_count=3)

    def start(self, **changes):
        return self.game(self.board, self.setup, [(self.alice, "country0"), (self.bob, "country1")], **changes)

    def test_drawn_patterns_and_troops_on_the_maps(self):
        party = self.start()
        tile = reverse("cosmetic_art_image", args=[self.pattern.pictures["tile"]])
        army = reverse("cosmetic_art_image", args=[self.troops.pictures["army_tone"]])
        for compact in (True, False):
            data = screen_data(party, "country1", compact=compact)
            self.assertEqual(data["skins"]["country0"], {"key": self.pattern.key, "color": shade("#336699"), "size": 32, "rotate": 0, "image": tile})
            self.assertEqual(set(data["unit_skins"]), {"country0"})
            self.assertEqual(data["unit_skins"]["country0"]["army"]["tone"], army)
            self.assertEqual(set(data["unit_skins"]["country0"]["fleet"]), {"tone", "fixed"})
        spectator = spectator_data(party)
        self.assertEqual(spectator["unit_skins"]["country0"]["army"]["tone"], army)
        self.assertEqual(spectator["skins"]["country0"]["image"], tile)
        equip(self.alice, {"unit": ""})
        self.assertEqual(nation_cosmetics(party)[1], {})

    def test_nothing_in_anonymous_parties(self):
        party = self.start()
        party.rules = {**party.rules, "anonymous": True}
        party.save(update_fields=["rules"])
        self.assertEqual(nation_cosmetics(party), ({}, {}, {}))
        data = screen_data(party, "country1", compact=True)
        self.assertEqual((data["skins"], data["unit_skins"]), ({}, {}))

    def test_choosing_troops_on_the_account_page(self):
        self.client.force_login(self.alice)
        page = self.client.get(reverse("account"))
        self.assertContains(page, 'data-cosmetic-kind="unit"')
        self.assertContains(page, f'data-unit-preview="{self.troops.key}"')
        self.client.post(reverse("account_cosmetics"), {"unit": ""})
        self.assertEqual(Profile.objects.get(user=self.alice).unit, "")
        self.client.post(reverse("account_cosmetics"), {"unit": self.troops.key})
        self.assertEqual(Profile.objects.get(user=self.alice).unit, self.troops.key)
        # Someone else's troops cannot be chosen.
        self.client.force_login(self.bob)
        self.client.post(reverse("account_cosmetics"), {"unit": self.troops.key})
        self.assertEqual(Profile.objects.get_or_create(user=self.bob)[0].unit, "")

    def test_the_chat_and_the_map_scripts(self):
        frame = create(self.admin, FRAME, upload(frame_file()), name_nb="Ring", name_en="Ring")
        publish(self.admin, frame)
        frame.refresh_from_db()
        grant(self.admin, self.alice, frame.key)
        equip(self.alice, {"frame": frame.key})
        party = self.start()
        person = chat_profile(party, get_user_model().objects.get(pk=self.alice.pk), "country0")
        self.assertEqual(person["frame_art"], reverse("cosmetic_art_image", args=[frame.pictures["frame"]]))
        static = ROOT / "home" / "static" / "home"
        chat = (static / "party-chat.js").read_text(encoding="utf-8")
        self.assertIn("avatar-frame-art", chat)
        self.assertIn("cosmetic-tag-icon", chat)
        skins = (static / "map-skins.js").read_text(encoding="utf-8")
        self.assertIn("feColorMatrix", skins)
        self.assertIn("skin.image", skins)
        self.assertIn("window.mapSkins?.unit?.(state.mapDefs", (static / "play-screen.js").read_text(encoding="utf-8"))
        self.assertIn("window.mapSkins?.unit?.(defs", (static / "spectator.js").read_text(encoding="utf-8"))
