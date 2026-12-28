"""Public landing boundaries and the reorganised, fully functional wizard."""
from html.parser import HTMLParser

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import translation

from .account_models import AccountSecurity
from .party_forms import PartySettingsForm
from .test_parties import fixture_draft, fixture_setup, settings_data


class FormInputs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.names = []
        self.ids = set()
        self.advanced_open = None
    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if values.get('id'):
            self.ids.add(values['id'])
        if tag in {'input', 'select', 'textarea'} and values.get('name'):
            self.names.append(values['name'])
        if tag == 'details' and 'data-party-advanced' in values:
            self.advanced_open = 'open' in values


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class PartyFlowInterfaceTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('interface-organiser', password='fixture!safe-Pw8349')
        self.board, self.setup = fixture_setup(self.user, region_count=4, nation_count=2)
        self.draft = fixture_draft(self.user, self.board, self.setup)
        self.client.force_login(self.user)

    def test_form_preserves_every_visible_control_once_and_opens_advanced_errors(self):
        url = reverse('party_wizard', kwargs={'draft_id': self.draft.pk})
        with translation.override('nb'):
            response = self.client.get(url, {'step': 3})
        self.assertEqual(response.status_code, 200)
        parsed = FormInputs()
        parsed.feed(response.content.decode())
        expected = PartySettingsForm().fields
        lists = response.context['form'].choice_list_fields
        for name in expected:
            if name in lists:
                # Lists and check boxes have one input per choice (16 December 2026).
                self.assertEqual(parsed.names.count(name), len(expected[name].choices), name)
            elif name not in {'movement_days', 'retreat_hours', 'build_hours', 'start_units_hours', 'rules_version'}:
                self.assertEqual(parsed.names.count(name), 1, name)
        self.assertFalse(parsed.advanced_open)
        for field in response.context['form'].visible_fields():
            if field.help_text:
                self.assertIn(field.auto_id + '_helptext', parsed.ids, field.name)
        data = settings_data()
        data.update(step=3, action='next', rules_version='1', victory_sc_enabled='on', victory_sc_target='99999')
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 400)
        parsed = FormInputs()
        parsed.feed(response.content.decode())
        self.assertTrue(parsed.advanced_open)

    def test_advanced_values_survive_save_reload_and_wizard_navigation(self):
        url = reverse('party_wizard', kwargs={'draft_id': self.draft.pk})
        data = settings_data(start_year=1947, public_spectators=True, coring_enabled=True)
        data.update(step=3, action='save', rules_version='1', victory_sc_enabled='on', victory_sc_target=3)
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.settings_data['start_year'], 1947)
        self.assertTrue(self.draft.settings_data['public_spectators'])
        self.assertTrue(self.draft.settings_data['rules']['variants']['coring'])
        response = self.client.get(url, {'step': 3})
        self.assertEqual(response.context['form']['start_year'].value(), 1947)
        self.assertTrue(response.context['form']['coring_enabled'].value())

    def test_unverified_account_can_visit_landing_but_private_tools_still_require_verification(self):
        AccountSecurity.objects.create(user=self.user, requires_email_verification=True)
        self.assertEqual(self.client.get(reverse('home')).status_code, 200)
        self.assertEqual(self.client.head(reverse('home')).status_code, 200)
        self.assertRedirects(self.client.get(reverse('workshop')), reverse('account_email'), fetch_redirect_response=False)
        self.assertRedirects(self.client.get(reverse('party_mine')), reverse('account_email'), fetch_redirect_response=False)

    @override_settings(EMAIL_TWO_FACTOR_ENABLED=True, LOCAL_ADMIN_2FA_BYPASS=False)
    def test_pending_admin_factor_can_visit_landing_without_unlocking_private_tools(self):
        administrator = get_user_model().objects.create_superuser('landing-admin', 'admin@example.invalid', 'Fixture!admin8483')
        client = Client()
        client.force_login(administrator)
        response = client.get(reverse('home'))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'src="/static/home/social.js"')
        self.assertRedirects(client.get(reverse('workshop')), reverse('account_email_two_factor_verify'), fetch_redirect_response=False)
        self.assertEqual(client.get(reverse('party_mine'), HTTP_ACCEPT='application/json').status_code, 403)
