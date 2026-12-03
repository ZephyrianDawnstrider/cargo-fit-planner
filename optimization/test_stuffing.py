import csv
import io
from decimal import Decimal

from django.test import SimpleTestCase

from .stuffing import assess, settings


class StuffingTests(SimpleTestCase):
    def test_inclusive_thresholds_and_multiplicative_capacity(self):
        load = {'container': {'inside_mm': dict(length=1000, width=1000, height=1000),
                              'max_payload_kg': 100},
                'totals': {'placed_volume_m3': Decimal('0.912285'), 'placed_weight_kg': 95}}
        config = settings({'volume_buffer_percent': '1'})
        result = assess(load, config)
        self.assertEqual(result['effective_volume_m3'], 0.9603)
        self.assertEqual((result['volume_used_percent'], result['weight_used_percent']), (95, 95))
        self.assertEqual(result['status'], 'qualifies')
        load['totals']['placed_weight_kg'] = Decimal('94.999')
        self.assertEqual(assess(load, config)['reasons'], ['below_weight_minimum'])
        load['totals'].update(placed_weight_kg=95, placed_volume_m3=Decimal('0.960301'))
        self.assertEqual(assess(load, config)['reasons'], ['above_adjusted_volume_capacity'])

    def data(self):
        return {
            'cargo_csv': (
                'item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation\n'
                'DENSE,Dense crate,5896,2350,2250,26790,1,false,fixed\n'
                'LIGHT,Light crate,5896,2350,100,1500,1,false,fixed\n'
            ),
            'container_id': '20std', 'max_containers': '2',
            'origin': 'Delhi', 'destination': 'Mumbai',
            'rate_amount': '100.25', 'rate_currency': 'INR', 'rate_basis': 'trip',
            'rate_container_id': '20std', 'rate_origin': 'Delhi', 'rate_destination': 'Mumbai',
            'rate_valid_from': '2026-01-01', 'rate_valid_until': '2026-12-31',
            'rate_shipment_date': '2026-11-17', 'rate_source': 'Fixture',
            'rate_included': 'Fixture freight estimate',
        }

    def csv(self, path, data):
        response = self.client.post(path, data)
        self.assertEqual(response.status_code, 200, response.content[:200])
        return list(csv.DictReader(io.StringIO(response.content.decode())))

    def test_ready_and_waiting_are_separate_in_ui_quotes_and_exports(self):
        response = self.client.post('/multi/', {**self.data(), 'volume_buffer_percent': '1'})
        self.assertContains(response, '1 stuffed container')
        self.assertContains(response, 'Provisional: cargo waiting')
        self.assertContains(response, 'name="volume_buffer_percent" value="1"')
        result = response.context['result']
        self.assertEqual(result['stuffing']['stuffed_units'], 1)
        self.assertEqual(result['stuffing']['pending_units'], 1)
        self.assertEqual(result['pricing']['amount'], '100.25')
        snapshot = response.context['snapshot']
        rows = self.csv('/multi/export/csv/', snapshot)
        self.assertEqual({r['item_id']: (r['status'], r['stuffing_status']) for r in rows},
            {'DENSE-001': ('placed', 'qualifies'), 'LIGHT-001': ('provisional', 'pending')})
        self.assertEqual([r['item_id'] for r in self.csv('/multi/export/csv/', {**snapshot, 'remaining_only': 'yes'})],
                         ['LIGHT'])
        self.assertEqual(len(self.csv('/multi/export/quotes/', snapshot)), 1)
        exported = self.client.post('/multi/export/json/', snapshot).json()
        self.assertEqual(exported['stuffing'], result['stuffing'])

    def test_user_minima_are_independent_and_no_qualifier_has_no_quote(self):
        data = {**self.data(), 'minimum_volume_percent': '98', 'minimum_weight_percent': '92'}
        response = self.client.post('/multi/', data)
        self.assertContains(response, '0 stuffed containers')
        self.assertContains(response, 'value="98"')
        self.assertContains(response, 'value="92"')
        self.assertNotContains(response, 'Export freight by container CSV')
        result = response.context['result']
        self.assertEqual(result['stuffing']['pending_units'], 2)
        self.assertEqual(result['loads'][0]['stuffing']['reasons'], ['below_volume_minimum'])
        self.assertEqual(self.csv('/multi/export/quotes/', response.context['snapshot']), [])
        invalid = self.client.post('/multi/', {**data, 'volume_buffer_percent': '100'})
        self.assertContains(invalid, 'id="advanced-options" open', status_code=400)

    def test_low_utilization_keeps_candidate_geometry_but_does_not_qualify(self):
        data = {**self.data(), 'minimum_volume_percent': '1', 'minimum_weight_percent': '95'}
        response = self.client.post('/multi/', data)
        result = response.context['result']
        self.assertEqual(result['totals']['placed_count'], 2)
        self.assertEqual(result['stuffing']['stuffed_units'], 1)
        self.assertEqual(result['loads'][1]['stuffing']['reasons'], ['below_weight_minimum'])

    def test_volume_cap_preserves_a_qualifying_subset_during_packing(self):
        data = {
            'cargo_csv': (
                'item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation\n'
                'SLAB,Full-length crate,5896,235,2250,2000,10,false,fixed\n'
            ),
            'container_id': '20std', 'max_containers': '1', 'minimum_weight_percent': '45',
        }
        uncapped_extra = self.client.post('/multi/', data).context['result']
        self.assertEqual(uncapped_extra['stuffing']['stuffed_units'], 10)
        narrower = self.client.post('/multi/', {**data, 'volume_buffer_percent': '30'})
        result = narrower.context['result']
        self.assertContains(narrower, 'Not assigned within the adjusted volume capacity')
        self.assertEqual(result['stuffing']['stuffed_units'], 7)
        self.assertEqual(result['stuffing']['pending_units'], 0)
        self.assertEqual(result['remaining_replan_count'], 3)
        self.assertEqual({item['reason'] for item in result['unplaced']}, {'adjusted_volume_limit'})
        self.assertLessEqual(result['loads'][0]['stuffing']['volume_used_percent'], 100)
