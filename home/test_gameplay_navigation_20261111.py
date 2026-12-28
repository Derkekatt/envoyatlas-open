"""Clean game entry keeps accessible forms, private orders and phase history."""
from copy import deepcopy

from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from .gameplay import phase_key, process_phase, save_order
from .party_service import join_party, open_registration, start_party, submit_start_units
from .test_parties import fixture_draft, fixture_setup
from .testing_helpers import NorwegianTestCase as TestCase


class GameplayNavigationTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.alice = users.objects.create_user('navigation-alice', password='ordinary-player-password')
        self.bob = users.objects.create_user('navigation-bob', password='ordinary-player-password')
        self.outsider = users.objects.create_user('navigation-outsider', password='ordinary-player-password')
        self.source, self.setup = fixture_setup(self.alice, region_count=4, nation_count=2)
        self.party = open_registration(fixture_draft(self.alice, self.source, self.setup).pk, self.alice)
        join_party(self.party.pk, self.alice, nation='country0')
        join_party(self.party.pk, self.bob, nation='country1')
        self.party = start_party(self.party.pk, self.alice)
        self.play_url = reverse('party_play', kwargs={'party_id': self.party.pk})
        self.client.force_login(self.alice)

    def test_map_has_one_order_interface_and_direct_history_and_information_links(self):
        response = self.client.get(self.play_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="play-screen"')
        self.assertContains(response, 'href="#play-history"')
        self.assertContains(response, 'id="play-history"')
        self.assertContains(response, self.play_url + '?view=orders')
        self.assertContains(response, reverse('party_lobby', kwargs={'party_id': self.party.pk}) + '?info=1')
        self.assertNotContains(response, 'id="play-fallback"')
        self.assertNotContains(response, 'Ordreskjema og historikk')
        self.assertNotContains(response, 'id="phase-order-form"')
        self.assertNotContains(response, 'home/gameplay.js')

    def test_explicit_simple_view_preserves_order_save_privacy_delete_and_its_location(self):
        simple_url = self.play_url + '?view=orders'
        response = self.client.get(simple_url)
        self.assertContains(response, 'id="phase-order-form"')
        self.assertContains(response, 'id="simple-play-history"')
        self.assertNotContains(response, 'id="play-screen"')
        self.assertNotContains(response, 'home/play-screen.js')
        response = self.client.post(simple_url, {'action': 'save', 'phase_key': phase_key(self.party),
            'kind': 'hold', 'from': 'r0'})
        self.assertRedirects(response, simple_url)
        self.assertEqual(self.party.phase_orders.get(nation='country0').order['kind'], 'hold')
        self.assertEqual(len(self.client.get(simple_url).context['orders']), 1)
        self.client.force_login(self.bob)
        self.assertEqual(self.client.get(simple_url).context['orders'], [])
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(simple_url).status_code, 403)
        self.client.force_login(self.alice)
        response = self.client.post(simple_url, {'action': 'delete', 'phase_key': phase_key(self.party), 'province': 'r0'})
        self.assertRedirects(response, simple_url)
        self.assertFalse(self.party.phase_orders.filter(nation='country0').exists())

    def test_history_stays_available_without_replacing_or_deleting_records(self):
        save_order(self.party.pk, self.alice, 'country0', {'kind': 'hold', 'from': 'r0'}, phase_key(self.party))
        self.assertTrue(process_phase(self.party.pk, now=self.party.phase_deadline))
        records_before = list(self.party.phase_history.values_list('id', 'orders', 'before', 'after'))
        response = self.client.get(self.play_url + '?view=orders')
        self.assertTrue(response.context['history'])
        self.assertContains(response, 'id="simple-play-history"')
        self.client.get(self.play_url)
        self.assertEqual(list(self.party.phase_history.values_list('id', 'orders', 'before', 'after')), records_before)

    def test_saved_start_choices_are_identified_in_json_after_session_replacement(self):
        second = open_registration(fixture_draft(self.alice, self.source, self.setup).pk, self.alice)
        second.rules['start_units']['mode'] = 'players'
        second.save(update_fields=['rules'])
        join_party(second.pk, self.alice, nation='country0')
        join_party(second.pk, self.bob, nation='country1')
        # Leave Bob unconfirmed so the starting phase is still necessary.
        submit_start_units(second.pk, self.alice, 'country0', [{'region': 'r0', 'type': 'Army', 'nation': 'country0'}])
        second = start_party(second.pk, self.alice)
        self.assertEqual(second.position_data['phase']['type'], 'StartUnits')
        saved = deepcopy(second.start_selections)
        data_url = reverse('play_data', kwargs={'party_id': second.pk})
        for client in (self.client, Client()):
            client.force_login(self.alice)
            for _ in range(2):
                data = client.get(data_url).json()
                self.assertTrue(data['start']['saved'])
                self.assertEqual(data['start']['problem'], '')
                self.assertEqual(data['phase']['missing_orders'], 0)
                self.assertEqual(data['start']['selection'], saved['country0'])
        second.refresh_from_db()
        self.assertEqual(second.start_selections, saved)

    def test_navigation_labels_follow_british_english_in_both_views(self):
        for query in ('', '?view=orders'):
            response = self.client.get(self.play_url + query, HTTP_ACCEPT_LANGUAGE='en-GB')
            self.assertContains(response, 'Orders without the map')
            self.assertContains(response, 'History and results')
            self.assertContains(response, 'Game information')
            self.assertNotContains(response, 'Ordreskjema og historikk')
