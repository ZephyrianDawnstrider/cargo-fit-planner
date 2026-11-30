"""Regressions for bounded yaw search and measured-space rejection messages."""
import json
from unittest.mock import patch

from django.test import SimpleTestCase
from django.urls import reverse

from .packing import _candidate, pack_items, parse_csv


HEADER = 'item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation,floor_only\n'


def profile(length, width, height, door_width, door_height):
    return dict(name='Test equipment', inside_mm=dict(length=length, width=width, height=height),
                door_mm=dict(width=door_width, height=door_height), max_payload_kg=200,
                dimensions_source=dict(kind='user_measurement', reference='Test measurements'))


def yaw_manifest(orientation):
    # Larger units stay ahead of the test crate. The long divider blocks every
    # original-orientation candidate; the long, thin cargo builds 2,000+ grid
    # candidates. The permitted yaw fits at the first free lane after the strips.
    return (HEADER + 'Spacer,Spacer,550,200,9999,1,1,false,fixed,true\n'
            'Divider,Divider,1,1000,9999,1,1,false,fixed,true\n'
            + ''.join(f'Strip-{i},Strip,{i},1,9000,1,1,false,fixed,true\n' for i in range(40, 86))
            + f'Crate,Crate,700,500,1,1,1,false,{orientation},true\n')


class OrientationLimitTests(SimpleTestCase):
    def setUp(self):
        self.equipment = profile(1000, 1000, 10000, 1000, 10000)

    def test_yaw_packs_49th_unit_after_first_orientation_hits_cap(self):
        data = dict(cargo_csv=yaw_manifest('yaw'), container_id='custom_dry',
                    custom_profile_json=json.dumps(self.equipment), max_containers='1')
        single = self.client.post(reverse('export-json'), data).json()
        multi = self.client.post(reverse('multi-export-json'), data).json()
        for result in (single, multi['loads'][0]):
            self.assertEqual(result['totals']['placed_count'], 49)
            crate = next(p for p in result['placed'] if p['source_item_id'] == 'Crate')
            self.assertEqual((crate['x'], crate['y'], crate['rotation_deg']), (0, 246, 90))

    def test_fixed_orientation_limit_has_distinct_reason_and_page_message(self):
        manifest = yaw_manifest('fixed')
        result = pack_items(parse_csv(manifest), 'custom_dry', custom_profile=self.equipment)
        self.assertEqual(result['totals']['placed_count'], 48)
        self.assertEqual(result['unplaced'][0]['reason'], 'orientation_search_limit')
        for route in ('upload', 'multi-plan'):
            data = dict(cargo_csv=manifest, container_id='custom_dry',
                        custom_profile_json=json.dumps(self.equipment), max_containers='1')
            self.assertContains(self.client.post(reverse(route), data),
                                'placement-search limit was reached')

    def test_orientation_cap_is_exact_and_shared_budget_still_limits_yaw(self):
        equipment = profile(100, 100, 100, 100, 100)
        item = dict(length_mm=70, width_mm=40, height_mm=20, orientation='yaw', floor_only=True)
        divider = dict(x=60, y=0, z=0, dx=1, dy=100, dz=20)
        with patch('optimization.packing.MAX_CANDIDATE_CHECKS_PER_ORIENTATION', 1):
            for checks in (1, 2):
                with self.subTest(checks=checks):
                    budget = [checks]
                    position, reason = _candidate(item, [divider], budget, equipment)
                    self.assertEqual(budget, [0])
                    if checks == 1:
                        self.assertIsNone(position)
                        self.assertEqual(reason, 'search_budget_exhausted')
                    else:
                        self.assertEqual(position['orientation'], 'yaw')
                        self.assertIsNone(reason)


class AllowanceDiagnosticsTests(SimpleTestCase):
    def test_gap_is_not_part_of_door_or_inside_diagnostic_in_both_workspaces(self):
        data = dict(cargo_csv=HEADER + 'A,Crate,300,1000,300,10,1,false,fixed,true\n'
                    'B,Long,1500,200,200,10,1,false,fixed,true\n',
                    container_id='custom_dry', custom_profile_json=json.dumps(profile(1500,1300,1200,1000,1000)),
                    allowances_json=json.dumps(dict(horizontal_gap_mm=40, door_clearance_mm=25,
                                                    dimension_tolerance_mm=5, wall_clearance_mm=10,
                                                    source_reference='Test clearances')), max_containers='1')
        for route, export in (('upload', 'export-json'), ('multi-plan', 'multi-export-json')):
            with self.subTest(route=route):
                response = self.client.post(reverse(route), data)
                self.assertContains(response, 'Door width: needs 1005 mm, limit 975 mm')
                self.assertContains(response, 'Inside length: needs 1505 mm, limit 1480 mm')
                result = self.client.post(reverse(export), data).json()
                unplaced = {p['source_item_id']: p for p in result['unplaced']}
                self.assertEqual(unplaced['A']['width_mm'], 1000)
                self.assertEqual(unplaced['A']['dimension_failures'][0]['blockers'],
                                 ['Door width: needs 1005 mm, limit 975 mm'])
                self.assertEqual(unplaced['B']['dimension_failures'][0]['blockers'],
                                 ['Inside length: needs 1505 mm, limit 1480 mm'])

    def test_combined_allocation_reports_real_reserved_bay_not_a_fake_door(self):
        data = dict(cargo_csv=HEADER + 'A,Crate,300,640,300,10,1,false,fixed,true\n',
                    container_id='custom_dry', custom_profile_json=json.dumps(profile(1500,1300,1200,1000,1000)),
                    allowances_json=json.dumps(dict(horizontal_gap_mm=40, source_reference='Test clearances')),
                    allocation_json=json.dumps(dict(customers=[dict(
                        id='A', source_item_ids=['A'], weight_percent=100, volume_percent=100,
                        region=dict(axis='y', parts=2, index=0))])))
        unit = self.client.post(reverse('export-json'), data).json()['unplaced'][0]
        self.assertEqual(unit['dimension_failures'][0]['blockers'],
                         ['Reserved bay width: needs 640 mm, limit 610 mm'])
