from django.test import SimpleTestCase

from .equipment_catalog import ISO_SIZE_TYPE_SOURCE_URL, REFERENCE_EQUIPMENT
from .packing import DEMO_CSV


class EquipmentCatalogTests(SimpleTestCase):
    def test_special_equipment_is_reference_only(self):
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['equipment_iso_source_url'], ISO_SIZE_TYPE_SOURCE_URL)
        profiles = response.context['reference_equipment']
        self.assertEqual(profiles, REFERENCE_EQUIPMENT)
        self.assertEqual({p['iso_code'] for p in profiles}, {'22U1', '45R1', '45P3'})
        self.assertEqual(
            {p['id'] for p in response.context['container_choices']},
            {'20std', '40std', '40hc'},
        )
        for profile in profiles:
            rejected = self.client.post('/', {
                'cargo_csv': DEMO_CSV,
                'container_id': profile['iso_code'],
            })
            self.assertEqual(rejected.status_code, 200)
            self.assertIn('Select one of the listed container profile examples.', rejected.context['error'])
            self.assertIsNone(rejected.context.get('result'))

    def test_distinct_published_measurement_basis(self):
        open_top, reefer, flat_rack = REFERENCE_EQUIPMENT
        self.assertEqual(dict(open_top['measurements'])['Roof opening (L × W)'], '5,338 × 2,230 mm')
        self.assertEqual(dict(reefer['measurements'])['Inside (L × W × H)'].split(' × ')[-1], '2,425 mm')
        self.assertEqual(dict(reefer['measurements'])['End-door opening (W × H)'].split(' × ')[-1], '2,557 mm')
        self.assertIn('load line', reefer['notice'])
        self.assertNotIn('Inside (L × W × H)', dict(flat_rack['measurements']))
        self.assertIn('ends upright', flat_rack['nominal_exterior'])
