import csv
import io
import json
from decimal import Decimal

from django.test import SimpleTestCase

from .stuffing import adjusted_payload_kg, adjusted_volume_mm3, assess, settings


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

    def test_independent_modes_defaults_equivalence_and_physical_clamping(self):
        box = {'inside_mm': dict(length=1000, width=1000, height=1000), 'max_payload_kg': 1000}
        default = settings({})
        self.assertEqual((default['minimum_volume_percent'], default['minimum_weight_percent']), (95, 95))
        self.assertEqual((adjusted_volume_mm3(box, default), adjusted_payload_kg(box, default)), (970_000_000, 1000))
        percent = settings({'volume_buffer_percent': '10', 'weight_buffer_percent': '10',
                            'max_volume_m3': '0.5', 'max_weight_kg': '600'})
        mixed = settings({'volume_buffer_mode': 'absolute', 'max_volume_m3': '0.873',
                          'volume_buffer_percent': '99', 'weight_buffer_percent': '10'})
        absolute = settings({'volume_buffer_mode': 'absolute', 'max_volume_m3': '0.873',
                             'weight_buffer_mode': 'absolute', 'max_weight_kg': '900'})
        for config in (percent, mixed, absolute):
            self.assertEqual((adjusted_volume_mm3(box, config), adjusted_payload_kg(box, config)), (873_000_000, 900))
        clamped = settings({'volume_buffer_mode': 'absolute', 'max_volume_m3': '100',
                           'weight_buffer_mode': 'absolute', 'max_weight_kg': '2000'})
        self.assertEqual((adjusted_volume_mm3(box, clamped), adjusted_payload_kg(box, clamped)), (970_000_000, 1000))

    def test_buffer_values_validate_only_the_selected_mode(self):
        invalid = (
            {'volume_buffer_mode': 'absolute', 'max_volume_m3': ''},
            {'volume_buffer_mode': 'absolute', 'max_volume_m3': '0'},
            {'weight_buffer_mode': 'absolute', 'max_weight_kg': 'Infinity'},
            {'weight_buffer_mode': 'absolute', 'max_weight_kg': '-1'},
            {'weight_buffer_percent': '100'},
            {'weight_buffer_mode': 'other'},
        )
        for values in invalid:
            with self.subTest(values=values), self.assertRaises(ValueError):
                settings(values)
        config = settings({'volume_buffer_mode': 'absolute', 'max_volume_m3': '22.5',
                           'volume_buffer_percent': 'invalid', 'weight_buffer_percent': '1'})
        self.assertIsNone(config['volume_buffer_percent'])
        self.assertEqual(config['weight_buffer_percent'], 1)

    def test_weight_cap_is_enforced_in_construction_and_exports_with_default_minima(self):
        data = {
            'cargo_csv': (
                'item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation\n'
                'SLAB,Full-length crate,5896,235,2250,2000,10,false,fixed\n'
            ),
            'container_id': '20std', 'max_containers': '1',
            'volume_buffer_percent': '33', 'weight_buffer_mode': 'absolute', 'max_weight_kg': '14200',
        }
        # 33% volume reserve permits six; the slightly looser 30% reserve permits seven.
        six = self.client.post('/multi/', data).context['result']
        self.assertEqual(six['totals']['placed_count'], 6)
        response = self.client.post('/multi/', {**data, 'volume_buffer_percent': '30'})
        self.assertContains(response, 'Not assigned within the adjusted payload capacity')
        result = response.context['result']
        self.assertEqual(result['stuffing']['stuffed_units'], 7)
        load = result['loads'][0]
        self.assertEqual(load['totals']['placed_weight_kg'], 14000)
        self.assertEqual(load['totals']['placed_volume_m3'], 21.82257)
        self.assertEqual(load['stuffing']['effective_payload_kg'], 14200)
        self.assertAlmostEqual(load['stuffing']['effective_volume_m3'], 22.5132300932)
        snapshot = response.context['snapshot']
        exported = self.client.post('/multi/export/json/', snapshot).json()
        self.assertEqual(exported['stuffing'], result['stuffing'])
        self.assertEqual(exported['loads'][0]['stuffing'], load['stuffing'])
        replan = self.csv('/multi/export/csv/', {**snapshot, 'remaining_only': 'yes'})
        self.assertEqual([(r['item_id'], r['quantity'], r['unit_indices']) for r in replan], [('SLAB', '3', '8|9|10')])

    def test_absolute_caps_apply_to_each_box_in_a_mixed_fleet(self):
        data = {
            'cargo_csv': (
                'item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation\n'
                'SMALL,Short,5896,2350,1000,2000,1,false,fixed\n'
                'LARGE,Long,11000,2300,1000,3000,1,false,fixed\n'
            ),
            'container_id': 'auto', 'max_containers': '2', 'mix_1': '20std', 'mix_2': '40std',
            'volume_buffer_mode': 'absolute', 'max_volume_m3': '50',
            'weight_buffer_mode': 'absolute', 'max_weight_kg': '28500',
        }
        response = self.client.post('/multi/', data)
        self.assertEqual(response.status_code, 200, response.content[:200])
        small, large = [load['stuffing'] for load in response.context['result']['loads']]
        self.assertAlmostEqual(small['effective_volume_m3'], 32.161757276)
        self.assertEqual(small['effective_payload_kg'], 28200)
        self.assertEqual((large['effective_volume_m3'], large['effective_payload_kg']), (50, 28500))

    def test_underfilled_preview_tries_one_alternative_and_preserves_all_units(self):
        profile = dict(name='Synthetic slab box', inside_mm=dict(length=10000, width=1000, height=1000),
                       door_mm=dict(width=1000, height=1000), max_payload_kg=1000,
                       dimensions_source=dict(kind='user_measurement', reference='Synthetic QA'))
        manifest = chr(10).join((
            'item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation',
            'A,Large slab,5820,1000,1000,350,1,false,fixed',
            'B,Middle slab,4850,1000,1000,500,1,false,fixed',
            'C,Small slab,4462,1000,1000,460,1,false,fixed', '',
        ))
        data = {'container_id': 'custom_dry', 'custom_profile_json': json.dumps(profile),
                'max_containers': '1', 'cargo_csv': manifest}
        response = self.client.post('/multi/', data)
        self.assertContains(response, '1 stuffed container')
        self.assertContains(response, 'Deferred to keep a box meeting both stuffing targets')
        result = response.context['result']
        load = result['loads'][0]
        self.assertEqual((load['stuffing']['volume_used_percent'], load['stuffing']['weight_used_percent']), (96, 96))
        self.assertEqual((load['totals']['placed_volume_m3'], load['totals']['placed_weight_kg']), (9.312, 960))
        self.assertEqual({unit['item_id'] for unit in load['placed']}, {'B-001', 'C-001'})
        self.assertEqual([item['item_id'] for item in result['unplaced']], ['A-001'])
        self.assertEqual(result['stuffing']['stuffed_units'], 2)
        self.assertEqual(result['remaining_replan_count'], 1)
        self.assertLessEqual(result['planning']['candidate_checks_used'], result['planning']['candidate_budget'])
        snapshot = response.context['snapshot']
        self.assertCountEqual([(row['item_id'], row['status']) for row in self.csv('/multi/export/csv/', snapshot)],
                              [('A-001', 'unplaced'), ('B-001', 'placed'), ('C-001', 'placed')])
        replan = self.csv('/multi/export/csv/', {**snapshot, 'remaining_only': 'yes'})
        self.assertEqual([(row['item_id'], row['quantity'], row['unit_indices']) for row in replan], [('A', '1', '1')])

        two = self.client.post('/multi/', {**data, 'max_containers': '2'}).context['result']
        self.assertEqual(two['stuffing']['stuffed_units'], 2)
        self.assertEqual(two['stuffing']['pending_units'], 1)
        self.assertCountEqual([unit['item_id'] for box in two['loads'] for unit in box['placed']],
                              ['A-001', 'B-001', 'C-001'])
        self.assertEqual(two['unplaced'], [])

    def test_each_box_must_independently_meet_both_targets_to_be_quoted(self):
        for first_weight, expected in ((940, 0), (960, 1)):
            with self.subTest(first_weight=first_weight):
                data = {
                    **self.data(),
                    'cargo_csv': chr(10).join((
                        'item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation',
                        f'A,Long crate,4850,2000,2000,{first_weight},1,false,fixed',
                        'B,Short crate,4700,2000,2000,970,1,false,fixed', '',
                    )),
                    'volume_buffer_mode': 'absolute', 'max_volume_m3': '20',
                    'weight_buffer_mode': 'absolute', 'max_weight_kg': '1000',
                }
                response = self.client.post('/multi/', data)
                self.assertContains(response, f'{expected} stuffed container')
                snapshot = response.context['snapshot']
                exported = self.client.post('/multi/export/json/', snapshot).json()
                first, second = [load['stuffing'] for load in exported['loads']]
                self.assertEqual([(box['effective_volume_m3'], box['effective_payload_kg'])
                                  for box in (first, second)], [(20, 1000), (20, 1000)])
                self.assertEqual((first['volume_used_percent'], first['weight_used_percent']),
                                 (97, first_weight / 10))
                self.assertEqual((second['volume_used_percent'], second['weight_used_percent']), (94, 97))
                self.assertEqual(first['status'], 'qualifies' if expected else 'pending')
                self.assertEqual(second['status'], 'pending')
                self.assertEqual(exported['stuffing']['stuffed_containers'], expected)
                self.assertEqual(exported['stuffing']['pending_units'], 2 - expected)
                self.assertEqual(exported['pricing']['amount'], '100.25' if expected else None)
                quotes = self.csv('/multi/export/quotes/', snapshot)
                self.assertEqual([row['load_number'] for row in quotes], ['1'] if expected else [])
                button = 'Export freight by container CSV'
                (self.assertContains if expected else self.assertNotContains)(response, button)
