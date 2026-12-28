"""Loading the page again in the installed app, 9 December 2026.

Feedback: in the app on the phone and on the PC it was hard to load a page
again, to update the map or after a failed login. The app window has no
browser buttons. Now:
- the top bar has «Tilbake» and «Last inn på nytt» in the installed app;
- error pages have the site's look and a way on, instead of Django's bare page;
- a form that is too old (CSRF) gives «Prøv igjen», which fetches the form's
  page again, and scripts get a short JSON answer;
- the game page fetches the game as soon as one comes back to it.
"""
import json
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.test import Client, RequestFactory
from django.urls import reverse
from django.views import defaults

from .testing_helpers import NorwegianClient, NorwegianTestCase

STATIC = Path(settings.BASE_DIR) / "home" / "static" / "home"
TEMPLATES = Path(settings.BASE_DIR) / "home" / "templates"


def english(client):
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
    return {"HTTP_ACCEPT_LANGUAGE": "en-gb"}


class AppControlsTests(NorwegianTestCase):
    def test_every_page_layout_has_back_and_reload_for_the_app(self):
        page = NorwegianClient().get(reverse("login") + "?next=/parties/").content.decode()
        self.assertIn('class="app-controls"', page)
        self.assertIn('data-history-back aria-label="Tilbake"', page)
        # A plain GET of the same address, so a login form is never sent twice.
        self.assertIn('href="/accounts/login/?next=/parties/" data-reload-page aria-label="Last inn på nytt"', page)
        for layout in ("party_base", "map_editor", "geometry_review", "image_import_review"):
            with self.subTest(layout=layout):
                self.assertIn("{% include 'home/app_controls.html' %}",
                              (TEMPLATES / "home" / f"{layout}.html").read_text(encoding="utf-8"))

    def test_the_buttons_are_only_shown_in_the_installed_app(self):
        css = (STATIC / "theme.css").read_text(encoding="utf-8")
        self.assertIn(".app-controls { display: none;", css)
        self.assertIn("@media (display-mode: standalone)", css)
        self.assertIn("html.is-installed-app .app-controls { display: inline-flex; }", css)
        script = (STATIC / "pwa.js").read_text(encoding="utf-8")
        self.assertIn('navigator.standalone === true', script)
        self.assertIn('window.location.replace(window.location.href.split("#")[0])', script)

    def test_the_buttons_in_english(self):
        client = NorwegianClient()
        page = client.get(reverse("home"), **english(client)).content.decode()
        self.assertIn('aria-label="Back"', page)
        self.assertIn('aria-label="Reload"', page)


class ErrorPageTests(NorwegianTestCase):
    password = "Independent-and-long-test-password!874"

    def test_a_missing_page_has_the_top_bar_and_a_way_on(self):
        response = NorwegianClient().get("/finnes-ikke/")
        self.assertEqual(response.status_code, 404)
        page = response.content.decode()
        for text in ("Fant ikke siden", "Siden finnes ikke, eller den er flyttet.", 'data-history-back>Tilbake',
                     ">Til forsiden<", 'class="app-controls"', 'class="topbar party-topbar"'):
            self.assertIn(text, page)

    def test_a_missing_page_in_english(self):
        client = NorwegianClient()
        page = client.get("/does-not-exist/", **english(client)).content.decode()
        self.assertIn("Page not found", page)
        self.assertIn("The page does not exist, or it has moved.", page)

    def test_no_access_shows_the_reason_and_reload(self):
        user = get_user_model().objects.create_user("ordinary", password=self.password)
        client = NorwegianClient()
        self.assertTrue(client.login(username=user.username, password=self.password))
        response = client.get(reverse("test_games"))
        self.assertEqual(response.status_code, 403)
        page = response.content.decode()
        self.assertIn("Ingen tilgang", page)
        self.assertIn("administrator", page)
        self.assertIn('data-reload-page>Last inn på nytt', page)

    def test_no_access_without_a_reason_offers_logging_in(self):
        request = RequestFactory().get("/noe/")
        from django.contrib.auth.models import AnonymousUser
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.contrib.sessions.backends.db import SessionStore
        request.user, request.session = AnonymousUser(), SessionStore()
        request._messages = FallbackStorage(request)
        response = defaults.permission_denied(request, PermissionDenied())
        page = response.content.decode()
        self.assertIn("Du har ikke tilgang til denne siden.", page)
        self.assertIn('href="/accounts/login/?next=/noe/"', page)

    def test_a_server_error_page_needs_no_request_and_no_database(self):
        with self.assertNumQueries(0):
            response = defaults.server_error(RequestFactory().get("/"))
        self.assertEqual(response.status_code, 500)
        page = response.content.decode()
        for text in ("Noe gikk galt", "Prøv igjen om litt", 'data-reload-page>Prøv igjen', 'href="/">Til forsiden'):
            self.assertIn(text, page)

    def test_a_bad_request_page_needs_no_context(self):
        response = defaults.bad_request(RequestFactory().get("/"), Exception("x"))
        self.assertEqual(response.status_code, 400)
        self.assertIn("Noe var galt med forespørselen", response.content.decode())

    def test_a_request_for_another_host_gets_the_400_page(self):
        # Stopped before the login is read, so the page has no user at all.
        response = NorwegianClient().get("/", HTTP_HOST="evil.example")
        self.assertEqual(response.status_code, 400)
        self.assertIn("Noe var galt med forespørselen", response.content.decode())


class OldFormTests(NorwegianTestCase):
    password = "Independent-and-long-test-password!874"

    def setUp(self):
        self.user = get_user_model().objects.create_user("player", password=self.password)
        self.client = Client(enforce_csrf_checks=True, HTTP_ACCEPT_LANGUAGE="nb")
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "nb"

    def old_login(self, **headers):
        self.client.get(reverse("login"))  # sets the CSRF cookie
        return self.client.post(reverse("login") + "?next=/parties/", {
            "username": self.user.username, "password": self.password, "csrfmiddlewaretoken": "x" * 64}, **headers)

    def test_an_old_login_form_offers_to_try_again_on_the_same_page(self):
        referer = "http://testserver/accounts/login/?next=/parties/"
        response = self.old_login(HTTP_REFERER=referer)
        self.assertEqual(response.status_code, 403)
        page = response.content.decode()
        self.assertIn("Siden var for gammel", page)
        self.assertIn("Derfor ble ingenting sendt.", page)
        self.assertIn(f'href="{referer}">Prøv igjen', page)
        self.assertNotIn("informasjonskapsler", page)
        self.assertNotIn("_auth_user_id", self.client.session)
        # «Prøv igjen» gives a fresh form, and logging in then works.
        self.client.get(referer)
        token = self.client.cookies[settings.CSRF_COOKIE_NAME].value
        response = self.client.post(reverse("login") + "?next=/parties/", {
            "username": self.user.username, "password": self.password, "csrfmiddlewaretoken": token, "next": "/parties/"})
        self.assertRedirects(response, "/parties/", fetch_redirect_response=False)

    def test_another_sites_address_is_never_used_for_trying_again(self):
        page = self.old_login(HTTP_REFERER="https://evil.example/login/").content.decode()
        self.assertIn('href="/">Prøv igjen', page)
        self.assertNotIn("evil.example", page)

    def test_without_the_cookie_the_page_mentions_cookies(self):
        response = self.client.post(reverse("login"), {"username": "x", "password": "y"})
        self.assertEqual(response.status_code, 403)
        self.assertIn("informasjonskapsler (cookies)", response.content.decode())

    def test_scripts_get_a_short_json_answer(self):
        response = self.client.post(reverse("account_theme"), data=json.dumps({}), content_type="application/json")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"ok": False, "error": "Siden er for gammel, så ingenting ble lagret. Last inn siden på nytt og prøv igjen."})

    def test_the_old_form_page_in_english(self):
        client = Client(enforce_csrf_checks=True)
        client.post(reverse("login"), {"username": "x"}, **english(client))
        page = client.post(reverse("login"), {"username": "x"}, **english(client)).content.decode()
        self.assertIn("The page was too old", page)
        self.assertIn("Try again", page)


class GamePageTests(NorwegianTestCase):
    def test_the_game_page_recovers_without_a_reload(self):
        script = (STATIC / "play-screen.js").read_text(encoding="utf-8")
        # Back in the app: fetch the game at once.
        self.assertIn('document.addEventListener("visibilitychange"', script)
        self.assertIn('event.persisted', script)
        # A failed automatic update is cleared by the next one that works.
        self.assertIn("if (!quiet || state.refreshFailed) showError(\"\");", script)
        # An expired login says so, and the error has «Last inn på nytt».
        self.assertIn("Du er ikke logget inn lenger.", script)
        template = (TEMPLATES / "home" / "gameplay.html").read_text(encoding="utf-8")
        self.assertIn('<span id="play-error-text"></span> <a class="play-error-reload"', template)
