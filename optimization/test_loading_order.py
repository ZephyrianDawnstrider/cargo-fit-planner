from html import unescape
import csv
import io
import re

from django.test import SimpleTestCase

from .loading_order import loading_order


def box(ident, x, y, dx, dy, *, z=0, dz=20):
    return dict(item_id=ident, x=x, y=y, dx=dx, dy=dy, z=z, dz=dz)


def load(*boxes, door_width=100):
    return dict(placed=boxes, container=dict(inside_mm=dict(length=200, width=100, height=100),
                                             door_mm=dict(width=door_width, height=90)))


class LoadingPathTests(SimpleTestCase):
    def test_blocking_crate_goes_last_instead_of_crossing_the_barrier(self):
        plan = loading_order(load(box('near', 160, 0, 40, 100), box('deep', 10, 0, 40, 100)))
        self.assertEqual(plan['status'], 'checked')
        self.assertEqual([s['item_id'] for s in plan['steps']], ['deep', 'near'])
        self.assertEqual(plan['steps'][0]['waypoints'], [[200, 0], [10, 0]])

    def test_centered_opening_requires_one_lateral_shift(self):
        plan = loading_order(load(box('left', 10, 0, 30, 20), door_width=50))
        self.assertEqual(plan['steps'][0]['waypoints'], [[200, 25], [10, 25], [10, 0]])
        self.assertEqual(loading_order(load(box('wide', 10, 0, 30, 60), door_width=50))['status'], 'no_path')

    def test_no_invented_stacking_allowances_or_budget_route(self):
        stacked = loading_order(load(box('bottom', 0, 0, 50, 50), box('top', 0, 0, 50, 50, z=20)))
        allowance = loading_order({**load(box('left', 10, 0, 30, 20)), 'allowances': {'gap': 10}})
        exhausted = loading_order(load(box('a', 0, 0, 50, 50), box('b', 80, 0, 50, 50)), check_limit=1)
        for result, status in zip((stacked, allowance, exhausted), ('stacked', 'allowances', 'work_limit')):
            self.assertEqual(result['status'], status)
            self.assertEqual(result['steps'], [])

    def test_invalid_layout_rejected_not_animated(self):
        cases = [load(box('a', 0, 0, 20, 20), box('b', 1, 1, 20, 20)),
                 load(box('a', 190, 0, 30, 20)), load(box('a', -4, 0, 30, 20)),
                 load(box('a', 0, 0, 20, 20), box('a', 100, 0, 20, 20))]
        for data in cases:
            self.assertEqual(loading_order(data)['status'], 'invalid')

    def test_demo_form_and_exports_share_numbered_collision_free_steps(self):
        form = self.client.get('/multi/?demo=loading')
        self.assertContains(form, '10 example crates and a limit of two containers are ready')
        html = form.content.decode()
        manifest = unescape(re.search(r'<textarea name="cargo_csv"[^>]*>(.*?)</textarea>', html, re.S)[1])
        data = dict(cargo_csv=manifest, max_containers='2', container_id='20std', packing_watch='on')
        response = self.client.post('/multi/', data)
        self.assertContains(response, 'Play checked loading paths · 5 steps', count=2)
        self.assertContains(response, 'id="loading-order-1" tabindex="-1">Container 1 · Suggested loading order</h3>')
        self.assertContains(response, 'id="loading-order-2" tabindex="-1">Container 2 · Suggested loading order</h3>')
        self.assertContains(response, '<strong>Suggested first crate: Crate 5 (D5-001)</strong>', count=1)
        self.assertContains(response, '<strong>Suggested first crate: Crate 10 (D10-001)</strong>', count=1)
        for number, first in [(1, 'Crate 5 (D5-001)'), (2, 'Crate 10 (D10-001)')]:
            self.assertRegex(response.content.decode(),
                             rf'id="loading-order-{number}"[^>]+>[^<]+</h3>\s*'
                             rf'<p><strong>Suggested first crate: {re.escape(first)}</strong></p>')
        self.assertContains(response, 'Paths are checked in a simplified model, not verified for actual loading.', count=2)
        self.assertContains(response, 'prefers-reduced-motion')
        self.assertContains(response, '1 additional unit placed')
        response = self.client.post('/multi/export/json/', data)
        self.assertEqual(response.status_code, 200)
        result = response.json()
        assigned = {}
        for selected in result['loads']:
            preview = selected['loading_preview']
            self.assertEqual(preview['status'], 'checked')
            self.assertEqual([step['number'] for step in preview['steps']], list(range(1,6)))
            units = {p['item_id']: p for p in selected['placed']}
            existing = []
            for step in preview['steps']:
                points = step['waypoints']
                dx, dy = step['dx'], step['dy']
                self.assertEqual(points[0][0], preview['length'])
                self.assertGreaterEqual(points[0][1], preview['door_lo'])
                self.assertLessEqual(points[0][1]+dy, preview['door_hi'])
                unit = units[step['item_id']]
                self.assertEqual(points[-1], [unit['x'], unit['y']])
                self.assertEqual(unit['z'], 0)
                for a, b in zip(points, points[1:]):
                    self.assertTrue(a[0] == b[0] or a[1] == b[1])
                    left, right = min(a[0],b[0]), max(a[0],b[0])+dx
                    top, bottom = min(a[1],b[1]), max(a[1],b[1])+dy
                    for u in existing:
                        self.assertFalse(left < u['x']+u['dx'] and u['x'] < right and
                                         top < u['y']+u['dy'] and u['y'] < bottom)
                existing.append(unit)
                assigned[step['item_id']] = (str(selected['load_number']), str(step['number']), 'checked')
        csv_response = self.client.post('/multi/export/csv/', data)
        self.assertEqual(csv_response.status_code, 200)
        rows = list(csv.DictReader(io.StringIO(csv_response.content.decode())))
        self.assertEqual({r['item_id']:(r['load_number'],r['loading_order'],r['loading_path_status']) for r in rows}, assigned)

    def test_stacked_solve_displays_explanation_not_animation(self):
        data = dict(cargo_csv=(
            'item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation,max_supported_load_kg,stacking_rating_source\n'
            'A,Bottom,5896,2350,100,10,1,true,fixed,100,Fixture rating\n'
            'B,Top,5896,2350,100,5,1,false,fixed,,\n'
        ), max_containers='1')
        page = self.client.post('/multi/', data)
        self.assertContains(page, 'No suggested order. No preview: this load contains stacked cargo.')
        self.assertContains(page, 'Why no loading preview? · Container 1')
        self.assertNotContains(page, 'Open loading preview')
        self.assertNotContains(page, 'Paths are checked in a simplified model')
        self.assertNotContains(page, 'Play checked loading paths')
        self.assertNotContains(page, 'Suggested first crate:')
        response = self.client.post('/multi/export/json/', data).json()
        self.assertTrue(all(p['loading_order'] is None for p in response['loads'][0]['placed']))
