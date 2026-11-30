import csv
import io
from copy import deepcopy
from unittest.mock import patch

from django.test import SimpleTestCase

from . import packing_watch as watch
from .benchmark import CASES, fixture
from .multi_container import pack_multiple


class PackingWatchTests(SimpleTestCase):
    def setUp(self):
        self.items = fixture(CASES[0][1])

    def test_win_loss_and_already_full(self):
        for (_, dims), (status, count) in zip(CASES, [('adopted', 10), ('no_gain', 7), ('nothing_to_retry', 8)]):
            with self.subTest(status=status):
                plan = watch.pack_with_watch(fixture(dims))
                self.assertEqual(plan['watcher']['status'], status)
                self.assertEqual(plan['totals']['placed_count'], count)
                self.assertEqual(len(plan['loads']), 2)

    def test_tie_keeps_exact_baseline(self):
        base = pack_multiple(self.items)
        with patch.object(watch, 'pack_multiple', side_effect=[deepcopy(base), deepcopy(base)]):
            got = watch.pack_with_watch(self.items)
        self.assertEqual(got.pop('watcher')['status'], 'no_gain')
        self.assertEqual(got, base)

    def test_constraints_and_manifest_conservation(self):
        extra = [dict(self.items[0], item_id=ident, **kwargs) for ident, kwargs in [
            ('dg', {'is_dg': True}), ('cold', {'requires_temperature_control': True}),
            ('over', {'weight_kg': 30000}), ('long', {'length_mm': 6000, 'orientation': 'fixed'})]]
        got = watch.pack_with_watch(self.items + extra)
        self.assertEqual(got['watcher']['status'], 'adopted')
        self.assertEqual(dict((p['item_id'], p['reason']) for p in got['unplaced']),
                         {'dg': 'manual_compliance_hold', 'cold': 'temperature_control_manual_hold',
                          'over': 'payload_limit', 'long': 'door_or_container_dimensions'})
        self.assertEqual(got['totals']['manual_review_hold_count'], 2)

    def test_invalid_candidate_or_exhaustion_leaves_exact_baseline(self):
        base = pack_multiple(self.items)
        alt = pack_multiple(self.items, _item_order='footprint')
        modes = {
            'coordinates': lambda p: p['loads'][0]['placed'][0].update(x=100_000),
            'duplicate': lambda p: p['unplaced'].append(deepcopy(p['loads'][0]['placed'][0])),
            'omission': lambda p: p['loads'][0]['placed'].pop(),
            'cap': lambda p: p['loads'].append(deepcopy(p['loads'][0])),
            'exhausted': lambda p: p['planning'].update(candidate_checks_used=watch.WATCH_CHECKS),
        }
        for name, mutate in modes.items():
            with self.subTest(name=name):
                bad = deepcopy(alt)
                mutate(bad)
                with patch.object(watch, 'pack_multiple', side_effect=[deepcopy(base), bad]):
                    got = watch.pack_with_watch(self.items)
                self.assertEqual(got.pop('watcher')['status'], 'budget_exhausted' if name == 'exhausted' else 'invalid_trial')
                self.assertEqual(got, base)
        with patch.object(watch, 'pack_multiple', side_effect=[deepcopy(base), TimeoutError()]):
            got = watch.pack_with_watch(self.items)
        self.assertEqual(got.pop('watcher')['status'], 'time_limit')
        self.assertEqual(got, base)

    def test_positive_allowances_keep_existing_solver(self):
        plan = watch.pack_with_watch(self.items, allowances={'horizontal_gap_mm': 10, 'source_reference': 'Synthetic'})
        self.assertEqual(plan['watcher']['status'], 'allowances_not_supported')
        self.assertIn('allowances', plan)

    def test_opt_in_preview_and_both_exports_use_same_plan(self):
        fields = 'item_id name length_mm width_mm height_mm weight_kg orientation floor_only stackable quantity'.split()
        out = io.StringIO()
        writer = csv.DictWriter(out, fieldnames=fields)
        writer.writeheader()
        writer.writerows(dict(item, quantity=1) for item in self.items)
        data = {'cargo_csv': out.getvalue(), 'packing_watch': 'on', 'max_containers': '2'}
        response = self.client.post('/multi/', data)
        if response.status_code != 200:
            self.fail(response.content.decode().split('role="alert"')[1].split('</p>')[0])
        self.assertContains(response, '1 additional unit placed')
        watched = self.client.post('/multi/export/json/', data).json()
        self.assertEqual(watched['totals']['placed_count'], 10)
        self.assertEqual(watched['watcher']['status'], 'adopted')
        exported = self.client.post('/multi/export/csv/', data)
        rows = list(csv.DictReader(io.StringIO(exported.content.decode())))
        self.assertEqual({(r['item_id'], int(r['load_number'])) for r in rows},
                         {(p['item_id'], load['load_number']) for load in watched['loads'] for p in load['placed']})
        usual = self.client.post('/multi/export/json/', {**data, 'packing_watch': ''}).json()
        self.assertNotIn('watcher', usual)
        self.assertEqual(usual['totals']['placed_count'], 9)
