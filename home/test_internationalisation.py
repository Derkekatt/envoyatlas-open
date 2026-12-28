"""Language selection, authenticated navigation and preservation of user content."""
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
import json
import uuid

from django.conf import settings
from django.contrib.auth import get_user_model
from django.http import HttpResponse
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation

from .account_models import AccountRestriction, AccountSecurity
from .i18n_middleware import (AutomaticLanguageMiddleware, preferred_browser_language,
                              request_country)
from .models import Party, PartyParticipant
from .test_parties import fixture_setup


@override_settings(LANGUAGE_COUNTRY_TRUSTED_PROXIES=[], LANGUAGE_GEOIP_DATABASE='')
class AutomaticLanguageTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def test_browser_fallback_supports_norwegian_variants_and_british_english(self):
        examples = {
            'nb-NO,nb;q=0.9,en;q=0.8': 'nb',
            'no-NO,no;q=0.9': 'nb',
            'nn-NO,nn;q=0.8': 'nb',
            'en-US,en;q=0.9': 'en-gb',
            'en-GB': 'en-gb',
            'de-DE,nn;q=0.5,en;q=0.4': 'nb',
            'en;q=0.9,nb;q=0.3': 'en-gb',
            'nb;q=0,en;q=0.5': 'en-gb',
            'fr-FR,de;q=0.5': 'en-gb',
            '*': 'en-gb',
            '': 'en-gb',
            'this is not a language header': 'en-gb',
        }
        for header, expected in examples.items():
            with self.subTest(header=header):
                self.assertEqual(preferred_browser_language(header), expected)

    def test_country_takes_priority_over_browser_without_creating_a_manual_cookie(self):
        middleware = AutomaticLanguageMiddleware(lambda request: HttpResponse())
        for country, browser, expected in [('NO', 'en-GB', 'nb'), ('GB', 'nb-NO', 'en-gb'),
                                           ('US', 'nn-NO', 'en-gb'), (None, 'no', 'nb')]:
            with self.subTest(country=country):
                request = self.factory.get('/', HTTP_ACCEPT_LANGUAGE=browser)
                with patch('home.i18n_middleware.request_country', return_value=country):
                    middleware.process_request(request)
                self.assertEqual(request.META['HTTP_ACCEPT_LANGUAGE'], expected)
                self.assertEqual(request.original_accept_language, browser)
                self.assertEqual(request.language_selection_source, 'country' if country else 'browser')
                self.assertNotIn(settings.LANGUAGE_COOKIE_NAME, request.COOKIES)

    def test_explicit_manual_cookie_wins_and_does_not_even_resolve_country(self):
        middleware = AutomaticLanguageMiddleware(lambda request: HttpResponse())
        for selected in ('nb', 'en-gb'):
            with self.subTest(selected=selected):
                request = self.factory.get('/', HTTP_ACCEPT_LANGUAGE='de-DE')
                request.COOKIES[settings.LANGUAGE_COOKIE_NAME] = selected
                with patch('home.i18n_middleware.request_country') as resolve:
                    middleware.process_request(request)
                resolve.assert_not_called()
                self.assertEqual(request.META['HTTP_ACCEPT_LANGUAGE'], selected)
                self.assertEqual(request.language_selection_source, 'manual')

    def test_unsupported_cookie_cannot_override_country_or_browser(self):
        middleware = AutomaticLanguageMiddleware(lambda request: HttpResponse())
        for invalid in ('en', 'nn', 'fr', '<script>', ''):
            with self.subTest(invalid=invalid):
                request = self.factory.get('/', HTTP_ACCEPT_LANGUAGE='nn')
                request.COOKIES[settings.LANGUAGE_COOKIE_NAME] = invalid
                with patch('home.i18n_middleware.request_country', return_value='GB'):
                    middleware.process_request(request)
                self.assertNotIn(settings.LANGUAGE_COOKIE_NAME, request.COOKIES)
                self.assertEqual(request.META['HTTP_ACCEPT_LANGUAGE'], 'en-gb')

    def test_untrusted_country_header_is_ignored_including_forwarded_ip(self):
        for peer in ('127.0.0.1', '8.8.8.8', 'not-an-ip', ''):
            with self.subTest(peer=peer):
                request = self.factory.get('/', REMOTE_ADDR=peer, HTTP_CF_IPCOUNTRY='NO',
                                           HTTP_X_FORWARDED_FOR='10.1.2.3')
                self.assertIsNone(request_country(request))

    @override_settings(LANGUAGE_COUNTRY_TRUSTED_PROXIES=['10.20.0.0/16', 'invalid-network', '2001:db8:12::/48'])
    def test_country_header_only_from_a_trusted_peer_network(self):
        for peer, header, expected in [('10.20.1.5', 'no', 'NO'), ('10.21.1.5', 'NO', None),
                                        ('2001:db8:12::4', 'GB', 'GB'), ('10.20.1.5', 'XX', None),
                                        ('10.20.1.5', 'ZZ', None), ('10.20.1.5', 'NOR', None),
                                        ('10.20.1.5', '<script>', None)]:
            with self.subTest(peer=peer, header=header):
                request = self.factory.get('/', REMOTE_ADDR=peer, HTTP_CF_IPCOUNTRY=header)
                self.assertEqual(request_country(request), expected)

    @override_settings(LANGUAGE_COUNTRY_TRUSTED_PROXIES=['10.20.0.0/16'],
                       LANGUAGE_COUNTRY_HEADER='HTTP_X_VISITOR_COUNTRY')
    def test_custom_country_header_still_requires_a_trusted_peer(self):
        request = self.factory.get('/', REMOTE_ADDR='10.20.1.5', HTTP_X_VISITOR_COUNTRY='NO',
                                   HTTP_CF_IPCOUNTRY='GB')
        self.assertEqual(request_country(request), 'NO')

    @override_settings(LANGUAGE_GEOIP_DATABASE='optional-local-country.mmdb')
    def test_optional_geoip_uses_public_peer_address_locally(self):
        request = self.factory.get('/', REMOTE_ADDR='8.8.8.8')
        with patch('home.i18n_middleware.Path.is_file', return_value=True), \
                patch('home.i18n_middleware._geoip_reader') as reader:
            reader.return_value.country.return_value = SimpleNamespace(country=SimpleNamespace(iso_code='NO'))
            self.assertEqual(request_country(request), 'NO')
            reader.assert_called_once_with('optional-local-country.mmdb')
            reader.return_value.country.assert_called_once_with('8.8.8.8')

    @override_settings(LANGUAGE_GEOIP_DATABASE='optional-local-country.mmdb')
    def test_missing_corrupt_or_unavailable_geoip_falls_back_without_breaking_requests(self):
        request = self.factory.get('/', REMOTE_ADDR='8.8.8.8')
        with patch('home.i18n_middleware.Path.is_file', return_value=False), \
                patch('home.i18n_middleware._geoip_reader') as reader:
            self.assertIsNone(request_country(request))
            reader.assert_not_called()
        for failure in (ImportError('not installed'), OSError('missing'), ValueError('corrupt'),
                        LookupError('unknown'), RuntimeError('unsupported database')):
            with self.subTest(failure=type(failure).__name__), \
                    patch('home.i18n_middleware.Path.is_file', return_value=True), \
                    patch('home.i18n_middleware._geoip_reader', side_effect=failure):
                self.assertIsNone(request_country(request))

    @override_settings(LANGUAGE_GEOIP_DATABASE='optional-local-country.mmdb')
    def test_private_addresses_are_never_sent_to_geoip(self):
        for peer in ('127.0.0.1', '10.1.2.3', '192.168.1.4', '::1'):
            with self.subTest(peer=peer), patch('home.i18n_middleware._geoip_reader') as reader:
                self.assertIsNone(request_country(self.factory.get('/', REMOTE_ADDR=peer)))
                reader.assert_not_called()

    def test_country_specific_responses_are_private_and_vary_by_language_and_cookie(self):
        middleware = AutomaticLanguageMiddleware(lambda request: HttpResponse())
        request = self.factory.get('/')
        request.language_selection_source = 'country'
        with override_settings(LANGUAGE_COUNTRY_TRUSTED_PROXIES=['10.0.0.0/8']):
            response = middleware.process_response(request, HttpResponse())
        self.assertIn('private', response['Cache-Control'])
        varied = {value.strip().lower() for value in response['Vary'].split(',')}
        self.assertTrue({'cookie', 'accept-language', 'cf-ipcountry'} <= varied)


@override_settings(LOCAL_ADMIN_2FA_BYPASS=False, LANGUAGE_COUNTRY_TRUSTED_PROXIES=[],
                   LANGUAGE_GEOIP_DATABASE='', LANGUAGE_COOKIE_SECURE=False,
                   EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class LanguageFlowTests(TestCase):
    password = 'Language-flow-only-password!873'

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.player = users.create_user('Kartverksted', password=cls.password)
        cls.other = users.create_user('Fullfør kart', password=cls.password)
        cls.admin = users.create_superuser('language-admin', '', cls.password)
        cls.pending = users.create_user('language-pending', password=cls.password)
        AccountSecurity.objects.create(user=cls.pending, requires_email_verification=True)
        cls.banned = users.create_user('language-banned', password=cls.password)
        AccountRestriction.objects.create(user=cls.banned, kind='banned', reason='Private moderation reason')
        cls.board, cls.setup = fixture_setup(cls.player, region_count=3, nation_count=2)
        cls.board.name = 'Kartverksted'
        cls.board.map_data['regions'][0]['name'] = 'Sjø'
        cls.board.save(update_fields=['name', 'map_data'])
        cls.setup.name = 'Mine partier'
        cls.setup.save(update_fields=['name'])
        cls.party = Party.objects.create(owner=cls.player, name='Fullfør kart',
            registration_deadline=timezone.now() + timedelta(days=2), victory_sc=2,
            setup_snapshot=cls.setup.setup_data)
        PartyParticipant.objects.create(party=cls.party, user=cls.player, nation='country0')
        PartyParticipant.objects.create(party=cls.party, user=cls.other, nation='country1')

    def new_client(self, language=None, *, csrf=False):
        client = Client(enforce_csrf_checks=csrf)
        if language:
            client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
        return client

    def test_no_country_and_no_browser_uses_english_while_source_language_remains_bokmal(self):
        self.assertEqual(settings.LANGUAGE_CODE, 'nb')
        with patch('home.i18n_middleware.request_country', return_value=None):
            response = self.new_client().get(reverse('login'), HTTP_ACCEPT_LANGUAGE='')
        self.assertContains(response, '<html lang="en-gb"')
        self.assertContains(response, 'Create account')
        self.assertEqual(response['Content-Language'], 'en-gb')

    def test_first_visit_country_priority_and_browser_fallback_are_visible_in_html(self):
        for country, browser, selected, label in [('NO', 'en-GB', 'nb', 'Opprett konto'),
                ('GB', 'nb-NO', 'en-gb', 'Create account'), (None, 'no', 'nb', 'Opprett konto'),
                (None, 'nn', 'nb', 'Opprett konto'), (None, 'fr', 'en-gb', 'Create account')]:
            with self.subTest(country=country, browser=browser), \
                    patch('home.i18n_middleware.request_country', return_value=country):
                response = self.new_client().get(reverse('login'), HTTP_ACCEPT_LANGUAGE=browser)
            self.assertContains(response, f'<html lang="{selected}"')
            self.assertContains(response, label)
            self.assertEqual(response['Content-Language'], selected)
            self.assertNotIn(settings.LANGUAGE_COOKIE_NAME, response.cookies)
            self.assertIn('Cookie', response['Vary'])
            self.assertIn('Accept-Language', response['Vary'])

    def test_language_switch_is_post_only_csrf_protected_and_persistent_for_a_year(self):
        client = self.new_client('en-gb', csrf=True)
        self.assertEqual(client.get(reverse('set_language'), HTTP_ACCEPT_LANGUAGE='en').status_code, 405)
        self.assertEqual(client.post(reverse('set_language'), {'language': 'nb'}, HTTP_ACCEPT_LANGUAGE='en').status_code, 403)
        client.get(reverse('login'), HTTP_ACCEPT_LANGUAGE='en')
        token = client.cookies['csrftoken'].value
        response = client.post(reverse('set_language'), {'language': 'nb', 'next': '/info/',
            'csrfmiddlewaretoken': token}, HTTP_ACCEPT_LANGUAGE='en')
        self.assertRedirects(response, '/info/', fetch_redirect_response=False)
        cookie = response.cookies[settings.LANGUAGE_COOKIE_NAME]
        self.assertEqual(cookie.value, 'nb')
        self.assertEqual(int(cookie['max-age']), 365 * 24 * 60 * 60)
        self.assertEqual(cookie['samesite'], 'Lax')
        self.assertTrue(cookie['httponly'])
        with patch('home.i18n_middleware.request_country', return_value='GB') as country:
            reloaded = client.get(reverse('info_home'), HTTP_ACCEPT_LANGUAGE='en')
        country.assert_not_called()
        self.assertContains(reloaded, '<html lang="nb"')
        self.assertContains(reloaded, 'Informasjon')

    def test_unsupported_language_codes_are_rejected_without_replacing_preference(self):
        client = self.new_client('nb')
        for invalid in ('en', 'en-us', 'nn', 'fr', '../en-gb', ''):
            with self.subTest(invalid=invalid):
                response = client.post(reverse('set_language'), {'language': invalid, 'next': '/info/'},
                                       HTTP_ACCEPT_LANGUAGE='nb')
                self.assertEqual(response.status_code, 400)
                self.assertNotIn(settings.LANGUAGE_COOKIE_NAME, response.cookies)
                self.assertEqual(client.cookies[settings.LANGUAGE_COOKIE_NAME].value, 'nb')

    def test_language_switch_does_not_redirect_to_external_or_unsafe_destinations(self):
        for destination in ('https://example.invalid/', '//example.invalid/', 'javascript:alert(1)'):
            with self.subTest(destination=destination):
                response = self.new_client().post(reverse('set_language'), {'language': 'en-gb', 'next': destination},
                    HTTP_REFERER='http://testserver/info/', HTTP_ACCEPT_LANGUAGE='nb')
                self.assertRedirects(response, 'http://testserver/info/', fetch_redirect_response=False)
                self.assertEqual(response.cookies[settings.LANGUAGE_COOKIE_NAME].value, 'en-gb')

    def test_language_endpoints_remain_public_without_bypassing_account_restrictions(self):
        for user, marker in [(self.admin, 'two_factor_required'), (self.pending, 'verification_required'),
                             (self.banned, 'account_restricted')]:
            with self.subTest(user=user.username):
                client = self.new_client('en-gb')
                client.force_login(user)
                response = client.post(reverse('set_language'), {'language': 'nb', 'next': '/info/'},
                                       HTTP_ACCEPT_LANGUAGE='en')
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.cookies[settings.LANGUAGE_COOKIE_NAME].value, 'nb')
                self.assertEqual(int(client.session['_auth_user_id']), user.pk)
                catalog = client.get(reverse('javascript-catalog'), HTTP_ACCEPT_LANGUAGE='nb')
                self.assertEqual(catalog.status_code, 200)
                self.assertNotIn(b'Private moderation reason', catalog.content)
                protected = client.get(reverse('party_mine'), HTTP_ACCEPT='application/json', HTTP_ACCEPT_LANGUAGE='nb')
                self.assertEqual(protected.status_code, 403)
                self.assertTrue(protected.json()[marker])

    def test_manually_selected_language_survives_password_login_reload_and_private_navigation(self):
        for selected, workshop, setup, party in [('nb', 'Kartverksted', 'Startoppsett', 'Mine partier'),
                ('en-gb', 'Map workshop', 'Starting setups', 'My games')]:
            with self.subTest(selected=selected):
                client = self.new_client()
                response = client.post(reverse('set_language'), {'language': selected, 'next': reverse('login')},
                                       HTTP_ACCEPT_LANGUAGE='en' if selected == 'nb' else 'nb')
                self.assertEqual(response.status_code, 302)
                login = client.post(reverse('login'), {'username': self.player.username, 'password': self.password,
                    'next': reverse('workshop')}, HTTP_ACCEPT_LANGUAGE='en' if selected == 'nb' else 'nb')
                self.assertRedirects(login, reverse('workshop'), fetch_redirect_response=False)
                self.assertEqual(int(client.session['_auth_user_id']), self.player.pk)
                for route in ['workshop', 'setup_list', 'party_mine', 'party_find', 'account']:
                    response = client.get(reverse(route), HTTP_ACCEPT_LANGUAGE='en' if selected == 'nb' else 'nb')
                    self.assertContains(response, f'<html lang="{selected}"')
                    self.assertContains(response, workshop)
                    self.assertContains(response, setup)
                    self.assertContains(response, party)
                    self.assertEqual(response['Content-Language'], selected)
                for route, kwargs in [('map_editor', {'map_id': self.board.pk}),
                                      ('setup_editor', {'setup_id': self.setup.pk})]:
                    response = client.get(reverse(route, kwargs=kwargs), HTTP_ACCEPT_LANGUAGE='fr')
                    self.assertContains(response, f'<html lang="{selected}"')
                    self.assertEqual(response['Content-Language'], selected)

    def test_usernames_map_names_region_names_and_setup_names_are_never_translated(self):
        client = self.new_client('en-gb')
        client.force_login(self.player)
        account = client.get(reverse('account'), HTTP_ACCEPT_LANGUAGE='en')
        self.assertContains(account, 'Kartverksted')
        map_page = client.get(reverse('map_editor', args=[self.board.pk]), HTTP_ACCEPT_LANGUAGE='en')
        self.assertContains(map_page, '<h1>Kartverksted</h1>')
        self.assertContains(map_page, 'aria-label="Sjø"')
        self.assertContains(map_page, 'Save draft')
        setup_page = client.get(reverse('setup_editor', args=[self.setup.pk]), HTTP_ACCEPT_LANGUAGE='en')
        self.assertContains(setup_page, 'Mine partier')
        self.board.refresh_from_db()
        self.setup.refresh_from_db()
        self.assertEqual(self.board.name, 'Kartverksted')
        self.assertEqual(self.board.map_data['regions'][0]['name'], 'Sjø')
        self.assertEqual(self.setup.name, 'Mine partier')

    def test_chat_messages_remain_as_written_when_the_interface_language_changes(self):
        client = self.new_client('en-gb')
        client.force_login(self.player)
        index = client.get(reverse('party_chat_data', args=[self.party.pk]), HTTP_ACCEPT_LANGUAGE='en')
        self.assertEqual(index.status_code, 200)
        conversation = index.json()['conversations'][0]['id']
        text = 'Fullfør kart. Supply centre. Kartverksted. æøå — keep my words.'
        sent = client.post(reverse('party_chat_action', args=[self.party.pk]), json.dumps({
            'action': 'send', 'conversation_id': conversation, 'text': text, 'client_id': str(uuid.uuid4())}),
            content_type='application/json', HTTP_ACCEPT_LANGUAGE='en')
        self.assertEqual(sent.status_code, 200)
        self.assertEqual(sent.json()['message']['text'], text)
        for selected in ('nb', 'en-gb'):
            client.post(reverse('set_language'), {'language': selected, 'next': '/info/'}, HTTP_ACCEPT_LANGUAGE='en')
            messages = client.get(reverse('party_chat_messages', args=[self.party.pk, conversation]),
                                  HTTP_ACCEPT_LANGUAGE='fr')
            self.assertEqual(messages.status_code, 200)
            self.assertEqual(messages.json()['messages'][0]['text'], text)
            self.assertEqual(messages['Content-Language'], selected)

    def test_javascript_catalogue_tracks_the_same_selected_language(self):
        for selected in ('nb', 'en-gb'):
            with self.subTest(selected=selected):
                response = self.new_client(selected).get(reverse('javascript-catalog'), HTTP_ACCEPT_LANGUAGE='fr')
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response['Content-Language'], selected)
                self.assertIn('javascript', response['Content-Type'])
                self.assertContains(response, 'django.gettext')

    def test_standard_django_translation_activation_does_not_change_user_content(self):
        with translation.override('en-gb'):
            self.assertEqual(translation.gettext('Logg inn'), 'Log in')
            self.assertEqual(self.player.username, 'Kartverksted')
        with translation.override('nb'):
            self.assertEqual(translation.gettext('Logg inn'), 'Logg inn')
