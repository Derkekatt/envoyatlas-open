"""Search and link previews, and links to the community (15 December 2026).

- Every ordinary page has a description, Open Graph and a large X card with the
  share picture; the public pages in sitemap.xml also name their canonical
  address. Addresses come from the configured origin, never the Host header.
- An administrator saves the links to Discord, YouTube, TikTok, X and Reddit
  on Administrasjon → Lenker til fellesskapet. Each must go to its own site.
  The saved ones are shown at the foot of every page and on the About page.
"""
import html
import re

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.core.exceptions import ValidationError
from django.test import override_settings
from django.urls import reverse

from .community_links import FIELDS, clean_link, community_links, save_community_links
from .support_models import SiteEmailConfiguration
from .testing_helpers import NorwegianClient, VerifiedAdminClient
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase

LINKS = {"discord_url": "https://discord.gg/abc123", "youtube_url": "https://www.youtube.com/@EnvoyAtlas",
         "tiktok_url": "https://www.tiktok.com/@envoyatlas", "x_url": "https://x.com/EnvoyAtlas",
         "reddit_url": "https://www.reddit.com/r/EnvoyAtlas/"}
ORIGIN = "https://envoyatlas.site"


def meta(page, name):
    """The content of <meta property|name="name"> (or the href of the canonical link)."""
    text = page.content.decode() if hasattr(page, "content") else page
    if name == "canonical":
        found = re.search(r'<link rel="canonical" href="([^"]*)">', text)
    else:
        found = re.search(r'<meta (?:property|name)="%s" content="([^"]*)">' % re.escape(name), text)
    return html.unescape(found.group(1)) if found else None


class CleanLinkTests(SimpleTestCase):
    def test_each_link_must_be_https_on_its_own_site(self):
        for field, url in LINKS.items():
            self.assertEqual(clean_link(field, "  " + url + " "), url)
        for field, url in (("youtube_url", "https://youtu.be/abc"), ("youtube_url", "https://m.youtube.com/@x"),
                           ("x_url", "https://twitter.com/EnvoyAtlas"), ("reddit_url", "https://old.reddit.com/r/x"),
                           ("discord_url", "https://discord.com/invite/abc")):
            self.assertEqual(clean_link(field, url), url)
        self.assertEqual(clean_link("x_url", ""), "")
        refused = {
            "discord_url": ["http://discord.gg/abc", "https://www.youtube.com/@x", "https://discord.gg.example.com/abc",
                            "https://notdiscord.gg/abc", "https://user:pw@discord.gg/abc", "https://discord.gg:8443/abc",
                            "discord.gg/abc", "javascript:alert(1)"],
            "x_url": ["https://x.com.example.net/a", "https://example.com/x.com"],
            "reddit_url": ["https://" + "a" * 300 + ".reddit.com/"],
        }
        for field, values in refused.items():
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValidationError):
                    clean_link(field, value)

    def test_the_share_picture_is_a_static_file(self):
        self.assertTrue(finders.find("home/share-1200x630.jpg"))


@override_settings(ACCOUNT_SITE_URL=ORIGIN)
class ShareTagTests(TestCase):
    def page(self, name, language="nb", **extra):
        client = NorwegianClient()
        client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
        response = client.get(reverse(name), HTTP_ACCEPT_LANGUAGE=language, **extra)
        self.assertEqual(response.status_code, 200)
        return response

    def test_the_front_page_in_norwegian(self):
        page = self.page("home")
        self.assertTrue(meta(page, "description").startswith("Gratis strategispill i nettleseren om forhandling og svik"))
        self.assertEqual(meta(page, "og:description"), meta(page, "description"))
        self.assertEqual(meta(page, "og:title"), "Diplomacy med venner og nye motspillere · EnvoyAtlas")
        self.assertEqual(meta(page, "og:image"), ORIGIN + "/static/home/share-1200x630.jpg")
        self.assertEqual((meta(page, "og:image:width"), meta(page, "og:image:height")), ("1200", "630"))
        self.assertEqual(meta(page, "og:locale"), "nb_NO")
        self.assertEqual(meta(page, "og:type"), "website")
        self.assertEqual(meta(page, "twitter:card"), "summary_large_image")
        self.assertEqual(meta(page, "canonical"), ORIGIN + "/")
        self.assertEqual(meta(page, "og:url"), ORIGIN + "/")

    def test_the_front_page_in_english(self):
        page = self.page("home", "en-gb")
        self.assertTrue(meta(page, "description").startswith("Free browser strategy games of negotiation and betrayal"))
        self.assertEqual(meta(page, "og:title"), "Diplomacy with friends and new opponents · EnvoyAtlas")
        self.assertEqual(meta(page, "og:locale"), "en_GB")
        self.assertIn("A good move starts with a conversation", meta(page, "og:image:alt"))

    def test_canonical_only_on_public_pages_and_never_from_the_host_header(self):
        about = self.page("info_about", HTTP_HOST="127.0.0.1")
        self.assertEqual(meta(about, "canonical"), ORIGIN + reverse("info_about"))
        self.assertEqual(meta(about, "og:url"), ORIGIN + reverse("info_about"))
        login = self.page("login")
        self.assertIsNone(meta(login, "canonical"))
        # Still a preview when a login or invitation link is shared.
        self.assertEqual(meta(login, "og:url"), ORIGIN + reverse("login"))
        self.assertEqual(meta(login, "og:image"), ORIGIN + "/static/home/share-1200x630.jpg")


class SavedLinkTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("c15-admin", password="x-pass-1234")

    def test_without_links_nothing_is_shown(self):
        self.assertEqual(community_links(), [])
        self.assertNotContains(self.client.get(reverse("home")), "site-community-links")
        self.assertNotContains(self.client.get(reverse("home")), "landing-community")
        self.assertNotContains(self.client.get(reverse("info_about")), "data-community-about")

    def test_saved_links_at_the_foot_and_on_the_about_page_in_a_fixed_order(self):
        save_community_links(self.admin, {"reddit_url": LINKS["reddit_url"], "discord_url": LINKS["discord_url"]})
        self.assertEqual([link["name"] for link in community_links()], ["Discord", "Reddit"])
        home = self.client.get(reverse("home"))
        self.assertContains(home, '<p class="site-community-links"><span>Følg EnvoyAtlas:</span> '
                                  '<a href="https://discord.gg/abc123" target="_blank" rel="noopener noreferrer" data-community-link="discord_url"><svg')
        self.assertContains(home, "</svg>\nReddit</a></p>")
        self.assertNotContains(home, "data-community-link=\"x_url\"")
        # The front page also says what you find at each place.
        self.assertContains(home, "Bli med i fellesskapet")
        self.assertContains(home, 'rel="noopener noreferrer" data-landing-community="discord_url">')
        self.assertContains(home, "<strong>Discord</strong><small>Finn motspillere, vis fram kart og still spørsmål.</small>")
        self.assertNotContains(home, "data-landing-community=\"x_url\"")
        about = self.client.get(reverse("info_about"))
        self.assertContains(about, "<h2>Følg oss</h2>")
        self.assertContains(about, '<li><a href="https://www.reddit.com/r/EnvoyAtlas/" target="_blank" rel="noopener noreferrer"><svg')
        self.assertContains(about, "Reddit</a> – Innlegg om kart og varianter.</li>")
        english = NorwegianClient(HTTP_ACCEPT_LANGUAGE="en-gb")
        english.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        self.assertContains(english.get(reverse("home"), HTTP_ACCEPT_LANGUAGE="en-gb"), "<span>Follow EnvoyAtlas:</span>")
        self.assertContains(english.get(reverse("home"), HTTP_ACCEPT_LANGUAGE="en-gb"), "Find opponents, show your maps and ask questions.")
        self.assertContains(english.get(reverse("info_about"), HTTP_ACCEPT_LANGUAGE="en-gb"), "<h2>Follow us</h2>")

    def test_every_platform_has_an_icon_and_a_text(self):
        from django.template.loader import render_to_string
        from .community_links import ABOUT, FIELDS
        self.assertEqual(set(ABOUT), set(FIELDS))
        icons = {render_to_string("home/community_icon.html", {"link": {"field": field}}) for field in FIELDS}
        self.assertEqual(len(icons), len(FIELDS))
        self.assertTrue(all(icon.count("<path") == 1 for icon in icons))

    def test_a_link_changed_in_the_database_to_another_site_is_not_shown(self):
        save_community_links(self.admin, LINKS)
        SiteEmailConfiguration.objects.filter(pk=1).update(x_url="https://example.com/x")
        self.assertEqual([link["name"] for link in community_links()], ["Discord", "YouTube", "TikTok", "Reddit"])

    def test_saving_keeps_the_other_site_settings(self):
        SiteEmailConfiguration.objects.create(site_name="Eget navn", support_url="https://buymeacoffee.com/x")
        save_community_links(self.admin, LINKS)
        row = SiteEmailConfiguration.objects.get()
        self.assertEqual((row.site_name, row.support_url), ("Eget navn", "https://buymeacoffee.com/x"))
        self.assertEqual({field: getattr(row, field) for field in FIELDS}, LINKS)


class AdministrationPageTests(TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        users = get_user_model().objects
        self.admin = users.create_superuser("c15-admin", password="x-pass-1234")
        self.alice = users.create_user("c15-alice", password="x-pass-1234")
        self.url = reverse("moderation_community_links")

    def test_only_administrators_open_the_page(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.alice)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, LINKS).status_code, 403)
        self.assertEqual(community_links(), [])
        self.client.force_login(self.admin)
        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "<h1>Lenker til fellesskapet</h1>")
        self.assertContains(page, "Ingen lenker er lagret ennå.")
        self.assertContains(page, 'placeholder="https://discord.gg/…"')
        self.assertContains(self.client.get(reverse("moderation_dashboard")), 'href="%s"' % self.url)

    def test_saving_refusing_and_clearing(self):
        self.client.force_login(self.admin)
        bad = self.client.post(self.url, {**LINKS, "x_url": "https://www.youtube.com/@x", "tiktok_url": "http://tiktok.com/@x"})
        self.assertEqual(bad.status_code, 400)
        self.assertContains(bad, "Lenken må gå til X, for eksempel https://x.com/…", status_code=400)
        self.assertContains(bad, "Skriv en hel adresse som begynner med https://, for eksempel https://www.tiktok.com/@…", status_code=400)
        self.assertEqual(community_links(), [])  # nothing is saved while one field is wrong
        saved = self.client.post(self.url, LINKS, follow=True)
        self.assertContains(saved, "Lenkene er lagret. Nederst på alle sider og på Om-siden vises nå 5 av 5.")
        self.assertContains(saved, 'data-community-link="tiktok_url"><svg')
        self.assertContains(saved, 'value="https://x.com/EnvoyAtlas"')
        cleared = self.client.post(self.url, {**LINKS, "youtube_url": "", "tiktok_url": ""}, follow=True)
        self.assertContains(cleared, "vises nå 3 av 5.")
        self.assertEqual([link["name"] for link in community_links()], ["Discord", "X", "Reddit"])

    def test_the_page_in_english(self):
        self.client.force_login(self.admin)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        page = self.client.get(self.url, HTTP_ACCEPT_LANGUAGE="en-gb")
        self.assertContains(page, "<h1>Community links</h1>")
        self.assertContains(page, ">Save the links</button>")
        bad = self.client.post(self.url, {"discord_url": "https://example.com/"}, HTTP_ACCEPT_LANGUAGE="en-gb")
        self.assertContains(bad, "The link must go to Discord, for example https://discord.gg/…", status_code=400)
