import csv
import io
import json
from unittest.mock import patch

from django.test import Client, SimpleTestCase
from django.urls import reverse

from . import mvp_views
from .admission import ComputeRateLimitMiddleware
from .packing import DEMO_CSV


class MultiViewsTests(SimpleTestCase):
    def data(self):
        return {'cargo_csv': 'item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation\nA,Large QA,5896,2350,100,10,3,false,fixed\n',
                'container_id': '20std', 'max_containers': '2'}

    def quote(self):
        return dict(origin='Delhi',destination='Mumbai',rate_amount='100.25',rate_currency='INR',
            rate_basis='trip',rate_container_id='20std',rate_origin='Delhi',rate_destination='Mumbai',
            rate_valid_from='2026-01-01',rate_valid_until='2026-12-31',rate_shipment_date='2026-11-17',
            rate_source='Synthetic fixture',rate_included='Fixture charge',rate_excluded='Tax excluded')

    def test_get_and_rendered_plan(self):
        page = self.client.get('/multi/')
        self.assertContains(page, 'Plan multiple containers')
        self.assertContains(page, '>Try the loading demo</a>')
        self.assertContains(page, 'name="cargo_csv"')
        self.assertNotContains(page, 'class="demo-cargo"')
        r=self.client.post('/multi/',self.data())
        self.assertEqual(r.status_code,200,r.content)
        for text in ('Container 1','Container 2','1</strong>units remaining','container_limit_reached',
                     'UNVERIFIED','Export full plan JSON','not a batch 3D editor','Export freight by container CSV'):
            self.assertContains(r,text)
        self.assertIn('no-store',r['Cache-Control'])
        for text in ('Containers found, not the minimum.', 'Compare another standard size',
                     'Previous size · read-only comparison', 'data-used="2"', 'data-placed="2"',
                     'data-remaining="1"', 'data-weight="20.0"'):
            self.assertContains(r, text)

    def test_demo_reveals_preview_after_planning_without_hiding_normal_cargo(self):
        demo = self.client.get('/multi/?demo=loading')
        self.assertContains(demo, '<details class="demo-cargo"><summary>View or edit demo cargo and settings</summary>')
        self.assertContains(demo, '<button type="submit" autofocus>Plan the demo</button>')
        preview = self.client.post('/multi/', demo.context['snapshot'])
        self.assertContains(preview, '10</strong>units placed')
        self.assertContains(preview, '2</strong>containers found')
        self.assertContains(preview, 'href="#loading-order-1">Open loading preview</a>')
        self.assertContains(preview, 'id="loading-order-1" tabindex="-1"')
        self.assertContains(preview, 'Floor concentrated loads: UNVERIFIED')
        self.assertNotContains(preview, 'class="demo-cargo"')

        failed = self.client.post('/multi/', {**demo.context['snapshot'], 'cargo_csv': ''})
        self.assertContains(failed, 'role="alert"', status_code=400)
        self.assertContains(failed, 'name="cargo_csv"', status_code=400)
        self.assertNotContains(failed, 'class="demo-cargo"', status_code=400)

    def test_export_and_preview_are_in_the_submitted_snapshot_not_a_failed_repack(self):
        data = self.data()
        result = self.client.post(reverse('multi-plan'), data)
        page = result.content.decode()
        self.assertContains(result, 'id="multi-plan-form"')
        self.assertContains(result, 'id="multi-draft-status" role="status"')
        self.assertContains(result, 'form="multi-plan-form">Repack updated cargo')
        self.assertLess(page.index('id="multi-submitted-result"'), page.index('Export full plan JSON'))
        self.assertLess(page.index('id="multi-submitted-result"'), page.index('Suggested loading order'))
        self.assertLess(page.index('id="multi-submitted-result"'), page.index('Remaining cargo and review holds'))
        invalid = self.client.post(reverse('multi-plan'), {**data, 'cargo_csv': ''})
        self.assertNotContains(invalid, 'id="multi-submitted-result"', status_code=400)
        self.assertNotContains(invalid, 'Export full plan JSON', status_code=400)
        repacked = self.client.post(reverse('multi-plan'), {**data, 'max_containers': '3'})
        self.assertContains(repacked, 'Container 3')
        self.assertContains(repacked, 'Export full plan JSON')
        self.assertContains(repacked, '3</strong>units placed')

    def test_authoritative_json_csv_conservation(self):
        data=self.data();r=self.client.post('/multi/export/json/',data)
        self.assertEqual(r.status_code,200,r.content)
        result=r.json();self.assertEqual(len(result['loads']),2)
        self.assertEqual(result['loads'][0]['capacity']['payload_remaining_kg'],28190)
        self.assertIn('not necessarily usable',result['loads'][0]['capacity']['notice'])
        self.assertLessEqual(result['planning']['candidate_checks_used'],100000)
        self.assertEqual(result['totals']['input_count'],3)
        self.assertEqual(result['totals']['placed_count'],2)
        self.assertEqual(result['totals']['unplaced_count'],1)
        response=self.client.post('/multi/export/csv/',data)
        rows=list(csv.DictReader(io.StringIO(response.content.decode())))
        self.assertEqual(len(rows),3);self.assertEqual(len({r['item_id'] for r in rows}),3)
        self.assertEqual([r['load_number'] for r in rows],['1','2',''])
        self.assertEqual(rows[-1]['status'],'unplaced')
        for row, load in zip(rows[:2], result['loads']):
            self.assertIn('Real access', row['loading_path_notice'])
            self.assertEqual(row['loading_path_notice'], load['loading_preview']['notice'])
            self.assertEqual(row['loading_path_status'], load['loading_preview']['status'])
        self.assertEqual(rows[-1]['loading_path_notice'], 'No loading sequence for unassigned cargo.')

        for row in rows:
            self.assertEqual(row['floor_concentrated_load_check'],'UNVERIFIED')
            self.assertIn('Freight is not an item charge',row['pricing_notice'])
            self.assertTrue(json.loads(row['equipment_json']))

    def test_observed_stack_rating_blocker_renders_and_exports_without_changing_reason(self):
        data = {**self.data(), 'max_containers': '1', 'cargo_csv': (
            'item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation,max_supported_load_kg,stacking_rating_source\n'
            'BASE,Base,5896,2350,400,9,1,true,fixed,9.999,Fixture\n'
            'MID,Middle,5896,2350,300,6,1,true,fixed,8,Fixture\n'
            'TOP,Top,5896,2350,200,4,1,false,fixed,,\n'
        )}
        response = self.client.post('/multi/', data)
        self.assertContains(response, 'exceeded the declared cumulative top-load rating of BASE-001')
        response = self.client.post('/multi/export/json/', data)
        self.assertEqual(response.status_code, 200)
        unit = response.json()['unplaced'][0]
        self.assertEqual(unit['item_id'], 'TOP-001')
        self.assertEqual(unit['reason'], 'no_feasible_space_found_by_heuristic')
        self.assertEqual(unit['observed_support_blocker']['support_item_id'], 'BASE-001')

    def test_csv_appends_planning_provenance_when_watcher_is_off_or_completes(self):
        expected_fields = ['planning_stop_reason', 'planning_selected_method', 'watcher_status',
                           'watcher_baseline_placed', 'watcher_baseline_containers',
                           'watcher_trial_placed', 'watcher_trial_containers', 'watcher_selected_containers']
        adopted = self.client.get('/multi/?demo=loading').context['snapshot']
        for data, status, selected in [
            (self.data(), 'not_requested', 'baseline'),
            ({**self.data(), 'packing_watch': 'on'}, 'no_gain', 'baseline'),
            (adopted, 'adopted', 'watcher_trial'),
        ]:
            with self.subTest(status=status):
                result = self.client.post('/multi/export/json/', data).json()
                result_csv = self.client.post('/multi/export/csv/', data)
                self.assertEqual(result_csv.status_code, 200)
                reader = csv.DictReader(io.StringIO(result_csv.content.decode()))
                self.assertEqual(reader.fieldnames[-len(expected_fields)-1:], expected_fields + ['loading_path_notice'])
                watcher = result.get('watcher', {})
                expected = [
                    result['planning']['stop_reason'], selected, status,
                    watcher.get('baseline_placed', result['totals']['placed_count']),
                    watcher.get('baseline_containers', len(result['loads'])),
                    watcher.get('trial_placed'), watcher.get('trial_containers'), len(result['loads']),
                ]
                rows = list(reader)
                self.assertEqual(len(rows), result['totals']['input_count'])
                for row in rows:
                    self.assertEqual([row[key] for key in expected_fields],
                                     ['' if value is None else str(value) for value in expected])

    def test_scoped_per_container_quotes_and_total(self):
        data={**self.data(),**self.quote()}
        result=self.client.post('/multi/export/json/',data).json()
        self.assertEqual(result['pricing']['amount'],'200.50')
        self.assertEqual([l['pricing']['amount'] for l in result['loads']],['100.25','100.25'])
        data['rate_shipment_date']='2027-01-01'
        result=self.client.post('/multi/export/json/',data).json()
        self.assertEqual(result['pricing']['status'],'unpriced');self.assertIsNone(result['pricing']['amount'])
        data['rate_amount']='wrong'
        self.assertEqual(self.client.post('/multi/export/json/',data).status_code,400)

    def test_freight_csv_one_estimate_per_load_not_per_item(self):
        data = {**self.data(), **self.quote()}
        data['cargo_csv'] = data['cargo_csv'].replace('5896,2350,100,10,3', '2948,2350,100,10,5')

        def export(path):
            response = self.client.post(path, data)
            self.assertEqual(response.status_code, 200, response.content)
            return response, list(csv.DictReader(io.StringIO(response.content.decode())))

        _, items = export('/multi/export/csv/')
        self.assertEqual([r['load_number'] for r in items], ['1', '1', '2', '2', ''])
        self.assertTrue(all(r['whole_container_estimate'] == r['quote_json'] == '' for r in items))
        response, prices = export('/multi/export/quotes/')
        self.assertIn('cargo-multi-freight-by-container.csv', response['Content-Disposition'])
        self.assertIn('no-store', response['Cache-Control'])
        self.assertEqual([r['load_number'] for r in prices], ['1', '2'])
        self.assertEqual([r['whole_container_estimate'] for r in prices], ['100.25', '100.25'])
        self.assertTrue(all(r['cost_currency'] == 'INR' and r['cost_status'] == 'estimate' for r in prices))
        self.assertEqual(json.loads(prices[0]['quote_json'])['rate_source'], 'Synthetic fixture')
        self.assertEqual(self.client.get('/multi/export/quotes/').status_code, 405)

        data['rate_shipment_date'] = '2027-01-01'
        _, expired = export('/multi/export/quotes/')
        self.assertTrue(all(r['cost_status'] == 'unpriced' and r['whole_container_estimate'] == '' for r in expired))
        data['cargo_csv'] = data['cargo_csv'].replace('2948,2350,100', '9999,2350,100')
        self.assertEqual(export('/multi/export/quotes/')[1], [])

    def test_special_holds_once_and_no_load_means_unpriced(self):
        data={'cargo_csv':'item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation,is_dg,requires_temperature_control\nD,DG,100,100,100,1,2,false,fixed,true,false\nT,Cold,100,100,100,1,1,false,fixed,false,true\n',
              'max_containers':'5'}
        result=self.client.post('/multi/export/json/',data).json()
        self.assertEqual(result['loads'],[]);self.assertEqual(len(result['unplaced']),3)
        self.assertEqual(result['totals']['manual_review_hold_count'],3)
        self.assertIsNone(result['pricing']['amount'])
        self.assertEqual(self.client.post('/multi/',data).status_code,200)

    def test_bad_inputs_fail_closed(self):
        variations=[{'max_containers':'6'},{'max_containers':'0'},{'max_containers':'2.0'},
                    {'allocation_json':'{}'},{'manual_layout_json':'[]'},
                    {'container_id':'reefer'},{'custom_profile_json':'{}'},
                    {'allowances_json':'bad'},{'allowances_json':'{"horizontal_gap_mm":1}'},
                    {'cargo_csv':'a'*262145},{'cargo_csv':self.data()['cargo_csv'].replace(',3,false',',101,false')}]
        for changes in variations:
            with self.subTest(changes=changes):
                for path in ('/multi/','/multi/export/json/','/multi/export/csv/'):
                    self.assertEqual(self.client.post(path,{**self.data(),**changes}).status_code,400)

    def test_custom_and_positive_allowance_export(self):
        profile={'name':'Synthetic box','inside_mm':{'length':1000,'width':1000,'height':1000},
                 'door_mm':{'width':1000,'height':1000},'max_payload_kg':1000,
                 'dimensions_source':{'kind':'user_measurement','reference':'Synthetic fixture'}}
        data={'cargo_csv':DEMO_CSV,'container_id':'custom_dry','custom_profile_json':json.dumps(profile),
              'max_containers':'5','allowances_json':json.dumps({'horizontal_gap_mm':10,'source_reference':'Synthetic QA'})}
        result=self.client.post('/multi/export/json/',data).json()
        self.assertTrue(result['loads'])
        for load in result['loads']:
            self.assertIn('allowances',load)
            self.assertTrue(all(p['z']==0 for p in load['placed']))
        self.assertContains(self.client.post('/multi/',data),'floor-only')

    def test_html_escape_and_csv_formula(self):
        data=self.data();data['cargo_csv']=data['cargo_csv'].replace('Large QA','<script>alert(1)</script>')
        response=self.client.post('/multi/',data)
        self.assertNotIn(b'<script>alert(1)</script>',response.content)
        self.assertIn(b'&lt;script&gt;',response.content)
        data['cargo_csv']=data['cargo_csv'].replace('<script>alert(1)</script>','=2+2')
        response=self.client.post('/multi/export/csv/',data)
        rows=list(csv.DictReader(io.StringIO(response.content.decode())))
        self.assertTrue(all(row['name']=="'=2+2" for row in rows))

    def test_methods_csrf_and_shared_compute_slot(self):
        for path in ('/multi/export/json/','/multi/export/csv/'):
            self.assertEqual(self.client.get(path).status_code,405)
        client=Client(enforce_csrf_checks=True)
        self.assertEqual(client.post('/multi/',self.data()).status_code,403)
        page=client.get('/multi/');token=page.cookies['csrftoken'].value
        self.assertEqual(client.post('/multi/',{**self.data(),'csrfmiddlewaretoken':token}).status_code,200)
        self.assertTrue(mvp_views._COMPUTE_SLOT.acquire(blocking=False))
        try:
            for path in ('/multi/','/multi/export/json/','/multi/export/csv/'):
                response=self.client.post(path,self.data());self.assertEqual(response.status_code,503)
                self.assertIn('Retry-After',response)
        finally:mvp_views._COMPUTE_SLOT.release()
        self.assertEqual(self.client.post('/multi/export/json/',self.data()).status_code,200)
        self.assertTrue({'/multi/','/multi/export/json/','/multi/export/csv/','/multi/export/quotes/'}<=ComputeRateLimitMiddleware.PATHS)
