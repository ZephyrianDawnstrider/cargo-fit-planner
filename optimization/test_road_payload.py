import csv
import io
import json

from django.test import SimpleTestCase

from .packing import CONTAINERS


CARGO = (
    'item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation\n'
    'A,Heavy box,1000,800,700,6000.125,1,false,fixed\n'
    'B,Light box,800,600,500,2999.876,1,false,fixed\n'
)
VERIFIED = dict(road_cargo_cap_kg='9000', road_cap_reference='Vehicle load sheet #7', road_cap_confirmed='yes')


class RoadPayloadTests(SimpleTestCase):
    def payload(self, **extra):
        return dict(cargo_csv=CARGO, container_id='20std', **extra)

    def test_binding_cap_and_submitted_exports_and_manual_layout(self):
        payload = self.payload(**VERIFIED)
        rating = CONTAINERS['20std']['max_payload_kg']
        page = self.client.post('/', payload)
        self.assertContains(page, 'The road cap is lower than the container rating.')
        self.assertContains(page, 'Would exceed the submitted road cargo cap')
        self.assertContains(page, 'name="road_cargo_cap_kg" value="9000"', count=2)
        self.assertEqual(page.context['payload_remaining_kg'], 2999.875)
        result = self.client.post('/export/json/', payload).json()
        self.assertEqual(result['container']['id'], '20std')
        self.assertEqual(result['container']['max_payload_kg'], rating)
        self.assertEqual(result['road_payload']['effective_cap_kg'], 9000)
        self.assertEqual(result['road_payload']['source_status'], 'user_confirmed_not_independently_verified')
        self.assertEqual([item['item_id'] for item in result['placed']], ['A-001'])
        self.assertEqual(result['unplaced'][0]['reason'], 'road_cargo_cap')
        self.assertEqual(result['unverified_checks']['forklift_axle_load'], 'UNVERIFIED')

        edits = [dict(item_id='A-001', x=200, y=0, z=0, rotation_deg=0)]
        edited = self.client.post('/layout/validate/', {**payload, 'manual_layout_json': json.dumps(edits)}).json()
        self.assertEqual(edited['placed'][0]['x'], 200)
        self.assertEqual(edited['road_payload'], result['road_payload'])
        for route in ('/export/csv/', '/export/quotes/'):
            response = self.client.post(route, payload)
            self.assertEqual(response.status_code, 200)
            rows = list(csv.DictReader(io.StringIO(response.content.decode())))
            self.assertTrue(rows)
            for row in rows:
                self.assertEqual(row['payload_limit_kg'], str(rating))
                self.assertEqual(float(row['effective_payload_cap_kg']), 9000)
                self.assertEqual(row['road_cap_reference'], VERIFIED['road_cap_reference'])

    def test_blank_and_nonbinding_cap_leave_rating_and_fit(self):
        base = self.client.post('/export/json/', self.payload()).json()
        self.assertEqual(base['road_payload']['source_status'], 'not_supplied')
        self.assertIsNone(base['road_payload']['user_cap_kg'])
        self.assertContains(self.client.post('/', self.payload()), 'Road cargo cap unknown or not supplied.')
        high = self.client.post('/export/json/', self.payload(**{**VERIFIED, 'road_cargo_cap_kg': '90000'})).json()
        self.assertEqual(high['container'], base['container'])
        self.assertEqual(high['placed'], base['placed'])
        self.assertEqual(high['road_payload']['effective_cap_kg'], base['container']['max_payload_kg'])
        self.assertFalse(high['road_payload']['binding'])

    def test_bad_or_unconfirmed_inputs_fail_closed_and_allocations_are_explicitly_out(self):
        for changes in (
            {'road_cargo_cap_kg': '0'}, {'road_cargo_cap_kg': '9000.0001'},
            {'road_cargo_cap_kg': 'NaN'}, {'road_cap_reference': ''},
            {'road_cap_confirmed': ''}, {'allocation_json': '{}'},
        ):
            with self.subTest(changes=changes):
                rejected = self.client.post('/export/json/', self.payload(**{**VERIFIED, **changes}))
                self.assertEqual(rejected.status_code, 400)

    def test_cap_still_applies_with_positive_clearances(self):
        options = {**VERIFIED, 'allowances_json': json.dumps({
            'horizontal_gap_mm': 50, 'wall_clearance_mm': 10, 'source_reference': 'Load sheet',
        })}
        result = self.client.post('/export/json/', self.payload(**options)).json()
        self.assertEqual(result['placed'][0]['x'], 10)
        self.assertEqual(result['container']['id'], '20std')
        self.assertEqual(result['unplaced'][0]['reason'], 'road_cargo_cap')
