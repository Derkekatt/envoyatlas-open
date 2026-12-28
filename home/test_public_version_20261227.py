"""A corrected map must be what other people see (27 December 2026).

The user's official «ROMAN EMPIRE in 125 AD» was taken off the official list,
corrected and finished as version 8. «Gjør offisielt» then showed version 2
again: it kept the old publication, and nothing on the site said so.
"""
from copy import deepcopy
import uuid

from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from shapely.geometry import box

from .catalog import catalog_queryset, decorate_catalog_item
from .map_completion import complete_map
from .map_snapshots import snapshot_map
from .models import MapTemplate, StartSetup
from .setup_service import publication_issues
from .test_godip_export import topology_from_shapes
from .testing_helpers import NorwegianTestCase, VerifiedAdminClient

IDS = ("a", "b", "c", "d")


def striped_map(owner, name="Roma"):
    map_id = uuid.uuid4()
    regions = [{"id": key, "name": key.upper(), "terrain": "land", "supply_center": key != "d"} for key in IDS]
    return MapTemplate.objects.create(id=map_id, owner=owner, name=name, map_data={
        "schema_version": 1, "id": str(map_id), "version": 1, "regions": regions, "connections": []},
        geometry_data=topology_from_shapes({key: box(25 * i, 0, 25 * i + 25, 100) for i, key in enumerate(IDS)}))


class PublicVersionTests(NorwegianTestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        users = get_user_model()
        self.admin = users.objects.create_superuser("public-version-admin", "admin@example.invalid", "isolated-fixture-password")
        self.other = users.objects.create_user("public-version-player")
        self.client.force_login(self.admin)
        self.board = striped_map(self.admin)
        self.finish(1)
        self.publish()
        self.old = self.board.published_data["map_data"]["version"]

    def finish(self, version):
        self.board, _, _, _ = complete_map(self.board.pk, version)
        return self.board.approved_versions.first()

    def publish(self, **data):
        response = self.client.post(reverse("map_share", args=[self.board.pk]), {"shared": "yes", **data}, follow=True)
        self.board.refresh_from_db()
        return response

    def correct(self, *, finish=True):
        """Move the supply centre from A to D, as the user moved one on the Rome map."""
        self.board.refresh_from_db()
        data = deepcopy(self.board.map_data)
        for region in data["regions"]:
            if region["id"] in {"a", "d"}:
                region["supply_center"] = region["id"] == "d"
        data["version"] += 1
        self.board.map_data = data
        self.board.save()
        if finish:
            return self.finish(data["version"]).version
        return data["version"]

    def official_url(self, item=None, kind="map"):
        return reverse("catalog_official", kwargs={"kind": kind, "target_id": (item or self.board).pk})

    def official(self, item=None, kind="map", **extra):
        page = self.client.get(self.official_url(item, kind))
        return self.client.post(self.official_url(item, kind), {
            "official": "yes" if page.context["official_enabled"] else "no", "confirm": "yes",
            "revision": page.context["official_revision"], **extra}, follow=True)

    def detail(self, item=None, kind="map"):
        return self.client.get(reverse("catalog_detail", kwargs={"kind": kind, "target_id": (item or self.board).pk}))

    def centres_others_see(self):
        class Request:
            user, GET, META, path = self.other, {}, {}, "/"
        item = catalog_queryset(Request, "map").get(pk=self.board.pk)
        decorate_catalog_item(Request, "map", item)
        return {row["id"] for row in item.catalog_preview["regions"] if row.get("supply_center")}, item

    def make_setup(self, owner=None, name="Romas oppsett"):
        nations = [{"id": key, "name": f"Land {key}", "color": color, "position": place}
                   for place, (key, color) in enumerate((("n1", "#b84a48"), ("n2", "#365f91")))]
        places = {"b": "n1", "c": "n2"}
        setup = StartSetup.objects.create(owner=owner or self.admin, map_template=self.board, name=name, **snapshot_map(self.board),
            setup_data={"schema_version": 1, "nations": nations, "territories": dict(places), "supply_centers": dict(places), "homes": dict(places),
                        "units": [{"type": "Army", "nation": nation, "region": region} for region, nation in places.items()]})
        self.assertEqual(publication_issues(setup.setup_data, setup.map_rules), [])
        return setup

    def test_official_again_after_a_correction_shows_the_new_map(self):
        self.official()
        self.official()
        new = self.correct()
        self.assertEqual(self.centres_others_see()[0], {"a", "b", "c"})
        page = self.client.get(self.official_url())
        self.assertContains(page, '<input type="radio" name="snapshot" value="newest" checked>')
        self.assertContains(page, f"Versjon {new} – din nyeste ferdige versjon.")
        self.assertContains(page, f"Versjon {self.old} – den som er publisert nå.")
        self.assertNotContains(page, "Nyere private redigeringer publiseres ikke")
        done = self.official(snapshot="newest")
        self.assertContains(done, f"Innholdet er nå offisielt. Alle ser versjon {new}.")
        centres, item = self.centres_others_see()
        self.assertEqual((centres, item.catalog_version), ({"b", "c", "d"}, new))
        self.board.refresh_from_db()
        approved = self.board.approved_versions.first()
        self.assertTrue(self.board.is_builtin and self.board.published_data["completed"])
        self.assertEqual(self.board.published_data["map_rules"], approved.map_rules)

    def test_the_old_version_is_kept_when_that_is_chosen_or_nothing_is_said(self):
        self.correct()
        before = deepcopy(self.board.published_data)
        for extra in ({"snapshot": "published"}, {}):
            done = self.official(**extra)
            self.assertContains(done, f"Alle ser versjon {self.old}.")
            self.board.refresh_from_db()
            self.assertEqual(self.board.published_data, before)
            self.official()

    def test_the_choice_is_only_for_the_owner_and_only_for_a_finished_version(self):
        draft = self.correct(finish=False)
        page = self.client.get(self.official_url())
        self.assertNotContains(page, 'name="snapshot"')
        self.assertContains(page, f"versjon {self.old}")
        refused = self.client.post(self.official_url(), {"official": "yes", "confirm": "yes", "snapshot": "newest",
                                                         "revision": page.context["official_revision"]})
        self.assertContains(refused, "Det finnes ingen nyere ferdig versjon å publisere.", status_code=409)
        self.finish(draft)
        second = get_user_model().objects.create_superuser("public-version-second", "second@example.invalid", "isolated-fixture-password")
        client = VerifiedAdminClient()
        client.force_login(second)
        page = client.get(self.official_url())
        self.assertNotContains(page, 'name="snapshot"')
        refused = client.post(self.official_url(), {"official": "yes", "confirm": "yes", "snapshot": "newest",
                                                    "revision": page.context["official_revision"]})
        self.assertEqual(refused.status_code, 409)
        self.board.refresh_from_db()
        self.assertFalse(self.board.is_builtin)
        self.assertEqual(self.board.published_data["map_data"]["version"], self.old)

    def test_your_card_says_others_see_an_older_version_until_it_is_published(self):
        self.assertNotContains(self.detail(), "data-catalog-older-public")
        new = self.correct()
        text = f"Andre ser fortsatt versjon {self.old}. Versjon {new} er ferdig, men ikke publisert."
        self.assertContains(self.detail(), text)
        listed = self.client.get(reverse("workshop") + "?category=mine")
        self.assertContains(listed, text)
        self.assertContains(listed, f"Publiser versjon {new}")
        self.board.description = "Beskrivelsen blir stående"
        self.board.save()
        done = self.publish()
        self.assertRedirects(done, reverse("catalog_detail", kwargs={"kind": "map", "target_id": self.board.pk}))
        self.assertContains(done, f"Versjon {new} av kartet er publisert for kopiering.")
        self.assertNotContains(done, "data-catalog-older-public")
        self.assertEqual(self.board.description, "Beskrivelsen blir stående")
        self.assertEqual(self.centres_others_see()[0], {"b", "c", "d"})
        self.client.force_login(self.other)
        self.correct()
        self.assertNotContains(self.detail(), "data-catalog-older-public")

    def test_changes_that_are_not_finished_are_named_before_and_after_publishing(self):
        self.correct(finish=False)
        page = self.detail()
        self.assertContains(page, "data-catalog-draft-newer")
        self.assertContains(page, f"ellers er det versjon {self.old} som publiseres")
        self.assertNotContains(page, "data-catalog-older-public")
        done = self.publish()
        self.assertContains(done, f"Du har endret kartet etter versjon {self.old}. Endringene er ikke med.")
        self.assertEqual(self.board.published_data["map_data"]["version"], self.old)

    def test_setups_that_still_use_the_old_map_are_pointed_out(self):
        setup = self.make_setup()
        theirs = self.make_setup(self.other, "Hemmelig oppsett")
        new = self.correct()
        page = self.detail(setup, "setup")
        self.assertContains(page, f"Oppsettet bruker kartversjon {self.old}. Kartet ditt har en nyere ferdig versjon ({new}).")
        self.assertContains(page, reverse("setup_rebase", args=[setup.pk]))
        StartSetup.objects.filter(pk=setup.pk).update(is_builtin=True, is_shared=True)
        done = self.publish()
        self.assertContains(done, "Disse startoppsettene bruker fortsatt en eldre versjon av kartet: «Romas oppsett».")
        self.assertContains(done, "må du velge «Fjern offisiellstatus» før du kan endre det")
        self.assertNotContains(done, "Hemmelig oppsett")
        # Another person's setup on your map: your unpublished version stays private.
        self.correct()
        self.client.force_login(self.other)
        page = self.detail(theirs, "setup")
        self.assertNotContains(page, "data-catalog-older-map")
        StartSetup.objects.filter(pk=setup.pk).update(map_rules=self.board.approved_versions.first().map_rules)
        self.client.force_login(self.admin)
        self.assertNotContains(self.publish(), "bruker fortsatt en eldre versjon")

    def test_a_changed_setup_can_become_official_as_it_is_now(self):
        setup = self.make_setup()
        self.client.post(reverse("setup_share", args=[setup.pk]), {"shared": "yes", "confirm_map_share": "yes"})
        setup.refresh_from_db()
        setup.name, setup.revision = "Rettet oppsett", setup.revision + 1
        setup.save()
        self.assertContains(self.detail(setup, "setup"), "Andre ser fortsatt versjon 1 av oppsettet. Versjon 2 er ikke publisert.")
        broken = deepcopy(setup.setup_data)
        StartSetup.objects.filter(pk=setup.pk).update(setup_data={**broken, "homes": {}})
        self.assertNotContains(self.client.get(self.official_url(setup, "setup")), 'name="snapshot"')
        StartSetup.objects.filter(pk=setup.pk).update(setup_data=broken)
        self.assertContains(self.client.get(self.official_url(setup, "setup")), "Versjon 2 – slik oppsettet ditt er nå.")
        self.official(setup, "setup", snapshot="newest")
        setup.refresh_from_db()
        self.assertTrue(setup.is_builtin)
        self.assertEqual((setup.published_data["name"], setup.published_data["revision"]), ("Rettet oppsett", 2))

    def test_british_english(self):
        self.make_setup()
        new = self.correct()
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        self.assertContains(self.detail(), f"Other people still see version {self.old}. Version {new} is finished but not published.")
        self.assertContains(self.client.get(self.official_url()), "Which version should everyone see?")
        done = self.publish()
        self.assertContains(done, f"Version {new} of the map has been published for copying.")
        self.assertContains(done, "These starting setups still use an older version of the map: “Romas oppsett”.")
