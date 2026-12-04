import csv
import io
import json
from unittest.mock import patch

from django.test import Client, SimpleTestCase
from django.urls import reverse

from . import mvp_views
from .admission import ComputeRateLimitMiddleware
from .packing import DEMO_CSV


def _relaxed(data):
    """Pricing/replay fixtures are tiny; make the test's relaxed targets explicit."""
    return {**data, 'minimum_volume_percent': '0', 'minimum_weight_percent': '0'}


class MultiViewsTests(SimpleTestCase):
    def data(self):
        return {'cargo_csv': 'item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation\nA,Large QA,5896,2350,100,10,3,false,fixed\n',
                'container_id': '20std', 'max_containers': '2'}

    def quote(self):
        return dict(origin='Delhi',destination='Mumbai',rate_amount='100.25',rate_currency='INR',
            rate_basis='trip',rate_container_id='20std',rate_origin='Delhi',rate_destination='Mumbai',
            rate_valid_from='2026-01-01',rate_valid_until='2026-12-31',rate_shipment_date='2026-11-17',
            rate_source='Synthetic fixture',rate_included='Fixture charge',rate_excluded='Tax excluded')

    def test_partial_plan_labels_status_csv_and_keeps_holds_out_of_replanning(self):
        manifest = (
            'item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation,'
            'requires_temperature_control,temperature_min_c,temperature_max_c,handling_source\n'
            'PAL,Machine parts pallet,1200,1000,950,480,4,false,yaw,false,,,\n'
            'CR,Long tooling crate,6300,1300,1100,1750,1,false,fixed,false,,,\n'
            'COLD,Chilled samples,800,600,800,150,1,false,fixed,true,2,8,Shipper handling note\n'
        )
        data = {'cargo_csv':manifest, 'container_id':'20std', 'max_containers':'1'}
        page = self.client.post('/multi/',data)
        for copy in ('Partial packing plan.', 'Review the 2 remaining units and next steps.',
                     'Export all items and packing statuses CSV', 'Inside length: needs 6300 mm, limit 5896 mm',
                     'compare equipment with the required inside and door clearances',
                     'Paths are checked in a simplified model, not verified for actual loading.',
                     'Floor concentrated loads: UNVERIFIED'):
            self.assertContains(page,copy)
        self.assertNotContains(page,'Export assigned items CSV')
        result = page.context['result']
        self.assertEqual(result['loads'][0]['loading_preview']['status'],'checked')
        self.assertEqual(len(result['loads'][0]['loading_preview']['steps']),4)
        inputs = page.context['snapshot']
        all_rows = list(csv.DictReader(io.StringIO(
            self.client.post('/multi/export/csv/',inputs).content.decode())))
        self.assertEqual(len(all_rows),6)
        self.assertEqual([(row['item_id'],row['reason']) for row in all_rows if row['status']=='unplaced'],
                         [('CR-001','door_or_container_dimensions'),('COLD-001','temperature_control_manual_hold')])
        remaining_rows = list(csv.DictReader(io.StringIO(
            self.client.post('/multi/export/csv/',{**inputs,'remaining_only':'yes'}).content.decode())))
        self.assertEqual([row['item_id'] for row in remaining_rows],['PAL','CR'])
        complete = self.client.post('/multi/',_relaxed({**data,'cargo_csv':''.join(manifest.splitlines(keepends=True)[:2])}))
        self.assertContains(complete,'Export assigned items CSV')
        self.assertNotContains(complete,'Partial packing plan.')

    def test_scoped_quote_controls_are_optional_and_server_feedback_opens_section(self):
        page = self.client.get('/multi/')
        self.assertContains(page, 'id="scoped-quote"><summary>')
        self.assertContains(page, 'Leave the quoted amount blank to plan without a scoped quote.')
        self.assertContains(page, 'id="rate_amount" name="rate_amount" type="number" inputmode="decimal" min="0" max="1000000000000" step="0.01"')
        self.assertContains(page, 'id="rate_valid_from" name="rate_valid_from" type="date"')
        self.assertContains(page, 'id="rate_valid_until" name="rate_valid_until" type="date"')
        self.assertContains(page, 'id="rate_shipment_date" name="rate_shipment_date" type="date"')
        self.assertContains(page, 'id="rate_basis" name="rate_basis"')
        for value in ('trip', 'tonne', 'm3', '20std', '40std', '40hc'):
            self.assertContains(page, f'<option value="{value}"')
        self.assertNotContains(page, '<option value="custom_dry">')
        packing_only = self.client.post('/multi/', {**self.data(), 'rate_amount': '', 'rate_currency': 'US'})
        self.assertEqual(packing_only.status_code, 200)
        invalid = self.client.post('/multi/', {**self.data(), **self.quote(), 'rate_amount': '-1'})
        self.assertContains(invalid, 'id="scoped-quote" open', status_code=400)
        self.assertContains(invalid, 'href="#scoped-quote">Quoted amount must be nonnegative', status_code=400)
        bad_basis = self.client.post('/multi/', {**self.data(), **self.quote(), 'rate_basis': 'kg'})
        self.assertContains(bad_basis, '<option value="kg" selected>Previous entry (not a listed option): kg</option>', status_code=400)
        good_quote = self.client.post('/multi/', {**self.data(), **self.quote()})
        self.assertContains(good_quote, '<option value="trip" selected>Per container (trip)</option>')
        self.assertContains(good_quote, '<option value="20std" selected>')

    def test_get_and_rendered_plan(self):
        page = self.client.get('/multi/')
        self.assertContains(page, 'Plan multiple containers')
        self.assertContains(page, 'href="/multi/?demo=loading">Try the loading demo</a>', count=1)
        self.assertContains(page, '<details class="cargo-examples"><summary>Try a freight example</summary>')
        self.assertContains(page, 'name="cargo_csv"')
        self.assertNotContains(page, 'class="demo-cargo"')
        first_form = page.content.decode().split('id="multi-plan-form"',1)[1].split('</form>',1)[0]
        self.assertEqual(first_form.count('type="submit"'), 1)
        own_flow = ('Shipment mode', 'id="multi-copy-csv"', 'id="plan-containers"',
                    '?demo=loading', 'Try a freight example', 'Equipment settings (optional)')
        actions = first_form.split('<div class="plan-action">', 1)[1].split('</div>', 1)[0]
        self.assertIn('?demo=loading', actions)
        self.assertEqual([first_form.index(part) for part in own_flow],
                         sorted(first_form.index(part) for part in own_flow))
        r=self.client.post('/multi/',_relaxed(self.data()))
        self.assertEqual(r.status_code,200,r.content)
        self.assertNotContains(r, '?demo=loading')
        for text in ('Container 1','Container 2','1</strong>units remaining','container_limit_reached',
                     'UNVERIFIED','Export full plan JSON','not a batch 3D editor'):
            self.assertContains(r,text)
        self.assertIn('no-store',r['Cache-Control'])
        self.assertNotContains(r,'Export freight by container CSV (scoped carrier quote)')
        self.assertContains(self.client.post('/multi/',_relaxed({**self.data(),**self.quote()})),
                            'Export freight by container CSV (scoped carrier quote)')
        for text in ('Candidate containers are not necessarily stuffed or the minimum fleet.', 'Compare another standard size',
                     'Previous size · read-only comparison', 'data-used="2"', 'data-placed="2"',
                     'data-remaining="1"', 'data-weight="20.0"'):
            self.assertContains(r, text)

    def test_demo_reveals_preview_after_planning_without_hiding_normal_cargo(self):
        for query in ('?restore=multi', '?from=single', '?demo=lanes'):
            self.assertNotContains(self.client.get('/multi/' + query), '?demo=loading')
        demo = self.client.get('/multi/?demo=loading')
        self.assertNotContains(demo, '?demo=loading')
        self.assertContains(demo, '<details class="demo-cargo"><summary>View or edit demo cargo and settings</summary>')
        self.assertContains(demo, '<button type="submit" autofocus>Plan the demo</button>')
        self.assertEqual(demo.content.decode().split('id="multi-plan-form"',1)[1].split('</form>',1)[0].count('type="submit"'), 1)
        preview = self.client.post('/multi/', demo.context['snapshot'])
        self.assertContains(preview, '10</strong>units in candidate layouts')
        self.assertContains(preview, '2</strong>candidate containers')
        for n in (1, 2):
            label = f'href="#loading-order-{n}">Open loading preview · Container {n}</a>'
            self.assertContains(preview, label)
            self.assertLess(preview.content.decode().index(label), preview.content.decode().index('Why planning stopped:'))
        self.assertContains(preview, 'id="loading-order-1" tabindex="-1"')
        self.assertContains(preview, 'Floor concentrated loads: UNVERIFIED')
        self.assertNotContains(preview, 'class="demo-cargo"')

        failed = self.client.post('/multi/', {**demo.context['snapshot'], 'cargo_csv': ''})
        self.assertContains(failed, 'role="alert"', status_code=400)
        self.assertContains(failed, 'name="cargo_csv"', status_code=400)
        self.assertNotContains(failed, 'class="demo-cargo"', status_code=400)

    def test_csv_validation_preserves_draft_and_offers_focused_fix_and_details(self):
        data = {**self.data(), 'cargo_csv': 'id,wrong,weight\nA,Test,10'}
        failed = self.client.post('/multi/', data)
        self.assertContains(failed, 'href="#multi-copy-csv">Fix cargo CSV</a>', status_code=400)
        self.assertContains(failed, 'aria-invalid="true"', status_code=400)
        self.assertContains(failed, 'CSV error details (12)', status_code=400)
        self.assertContains(failed, '<code>weight</code>: unexpected column', status_code=400)
        self.assertContains(failed, data['cargo_csv'], status_code=400)
        unrelated = self.client.post('/multi/', {**self.data(), 'max_containers': '8'})
        self.assertNotContains(unrelated, 'Fix cargo CSV', status_code=400)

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
        self.assertContains(repacked, '3</strong>units in candidate layouts')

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
        result=self.client.post('/multi/export/json/',_relaxed(data)).json()
        self.assertEqual(result['pricing']['amount'],'200.50')
        self.assertEqual([l['pricing']['amount'] for l in result['loads']],['100.25','100.25'])
        data['rate_shipment_date']='2027-01-01'
        result=self.client.post('/multi/export/json/',_relaxed(data)).json()
        self.assertEqual(result['pricing']['status'],'unpriced');self.assertIsNone(result['pricing']['amount'])
        data['rate_amount']='wrong'
        self.assertEqual(self.client.post('/multi/export/json/',_relaxed(data)).status_code,400)

    def test_freight_csv_one_estimate_per_load_not_per_item(self):
        data = {**self.data(), **self.quote()}
        data['cargo_csv'] = data['cargo_csv'].replace('5896,2350,100,10,3', '2948,2350,100,10,5')

        def export(path):
            response = self.client.post(path, _relaxed(data))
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


class AutomaticEquipmentTests(SimpleTestCase):
    header = 'item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation\n'

    def profile(self, name, length):
        return {'name':name,'inside_mm':{'length':length,'width':2350,'height':2300},
                'door_mm':{'width':2350,'height':2250},'max_payload_kg':10000,
                'dimensions_source':{'kind':'user_measurement','reference':'Synthetic measurement only'}}

    def test_fresh_page_auto_and_mixed_result_exports(self):
        landing = self.client.get('/multi/')
        self.assertEqual(landing.context['snapshot']['container_id'],'auto')
        self.assertEqual(landing.context['snapshot']['cargo_csv'],'')
        self.assertNotContains(landing,'Equipment slot')
        data = {'container_id':'auto', 'max_containers':'3','cargo_csv':self.header+
                'LONG,Long,7000,2300,2000,10,1,false,fixed\nMED,Medium,5800,2300,2000,10,1,false,fixed\n'}
        response = self.client.post('/multi/',data)
        self.assertContains(response,'Recommended mix')
        self.assertContains(response,'Try a different mix')
        result = response.context['result']
        self.assertEqual(result['totals']['placed_count'],2)
        self.assertEqual([p['container']['id'] for p in result['loads']],['40std','20std'])
        self.assertLessEqual(result['planning']['candidate_checks_used'],75000)
        exported = self.client.post('/multi/export/json/',response.context['snapshot']).json()
        self.assertEqual(exported['loads'], result['loads'])
        rows = list(csv.DictReader(io.StringIO(self.client.post('/multi/export/csv/',data).content.decode())))
        self.assertEqual({r['source_item_id']:r['container_id'] for r in rows},{'LONG':'40std','MED':'20std'})

    def test_alternative_measured_mix_keeps_original_and_exact_leftovers(self):
        data = {'container_id':'auto','max_containers':'3',
                'mix_1':'40std','mix_2':'measured_2','mix_3':'measured_1',
                'measured_equipment_json':json.dumps([self.profile('Measured 9 ft example',2700),self.profile('Measured 18 ft example',5400),self.profile('Measured 24 ft example',7300)]),
                'cargo_csv':self.header + ('A,Long,10400,2300,2000,10,1,false,fixed\n'
                'B,Medium,5100,2300,2000,10,1,false,fixed\nC,Small,2600,2300,2000,10,1,false,fixed\n'
                'LEFT,Left for next job,13000,2300,2000,10,1,false,fixed\n')}
        response = self.client.post('/multi/',data)
        self.assertContains(response,'Original automatic plan:')
        self.assertContains(response,'Your alternative mix')
        result = response.context['result']
        self.assertEqual([load['equipment_key'] for load in result['loads']],['40std','measured_2','measured_1'])
        self.assertEqual([u['source_item_id'] for u in result['unplaced']],['LEFT'])
        self.assertEqual(result['planning']['planned_mix'],['40std','measured_2','measured_1'])
        self.assertLessEqual(result['planning']['candidate_checks_used'],100000)
        self.assertEqual(self.client.post('/multi/export/json/',response.context['snapshot']).json()['loads'],result['loads'])
        for changes in [{'mix_1':'reefer'}, {'measured_equipment_json':'[{"name":"9 ft"}]'}, {'max_containers':'2'}]:
            self.assertEqual(self.client.post('/multi/',{**data,**changes}).status_code,400)

    def test_measured_form_uses_opening_not_nominal_length(self):
        data = {'container_id':'auto', 'max_containers':'2','mix_1':'measured_1',
                'box_1_name':'Measured dry box', 'box_1_length':'2700','box_1_width':'2200',
                'box_1_height':'2000','box_1_door_width':'1800','box_1_door_height':'1850',
                'box_1_payload':'1000','box_1_reference':'Synthetic site measurement',
                'cargo_csv':self.header+'WIDE,Wide crate,1000,1810,1000,1,1,false,fixed\n'
                +'FIT,Fit crate,1000,1700,1000,800,1,false,fixed\n'
                +'HEAVY,Heavy crate,300,300,300,1100,1,false,fixed\n'}
        page = self.client.post('/multi/',data)
        self.assertEqual(page.status_code,200)
        result=page.context['result']
        self.assertEqual(result['loads'][0]['container']['name'],'Measured dry box')
        self.assertEqual([unit['source_item_id'] for unit in result['loads'][0]['placed']],['FIT'])
        self.assertEqual({unit['source_item_id'] for unit in result['unplaced']},{'WIDE','HEAVY'})
        self.assertEqual(result['totals']['unplaced_volume_m3'],1.837)
        self.assertEqual(self.client.post('/multi/',{**data,'box_1_payload':''}).status_code,400)

    def test_unusable_custom_profile_is_skipped_but_not_silently_used(self):
        tiny = self.profile('Tiny measured box',100)
        data = {'container_id':'auto', 'max_containers':'2',
                'measured_equipment_json':json.dumps([tiny]),
                'allowances_json':json.dumps({'wall_clearance_mm':50,'source_reference':'Synthetic clearance'}),
                'cargo_csv':self.header+'FIT,Fit crate,100,100,100,1,1,false,fixed\n'}
        page = self.client.post('/multi/',data)
        self.assertContains(page,'Not tested because the current clearances leave no usable space: Tiny measured box.')
        self.assertEqual(page.context['result']['totals']['placed_count'],1)
        self.assertContains(self.client.post('/multi/',{**data,'mix_1':'20std'}),'Your alternative mix')
        self.assertContains(self.client.post('/multi/',{**data,'mix_1':'measured_1'}),'Tiny measured box',status_code=400)

    def test_remaining_csv_reimports_only_unassigned_non_held_units(self):
        from .packing import parse_csv
        header = self.header.strip()+',is_dg,hs_code\n'
        data = {'container_id':'auto','max_containers':'1','mix_1':'20std','remaining_only':'yes',
                'cargo_csv':header+'A,Long crate,5890,2300,2000,10,3,false,fixed,false,010121\n'
                +'DG,Held item,100,100,100,1,1,false,fixed,true,\n'}
        page = self.client.post('/multi/',_relaxed(data))
        self.assertContains(page,'Back to original recommendation')
        self.assertContains(page,'target="_blank" rel="noopener"')
        self.assertEqual(page.context['result']['remaining_replan_count'],2)
        response = self.client.post('/multi/export/csv/',_relaxed(data))
        self.assertEqual(response.status_code,200)
        self.assertIn('cargo-remaining-for-replanning.csv',response['Content-Disposition'])
        items = parse_csv(response.content.decode())
        self.assertEqual([item['item_id'] for item in items], ['A-002', 'A-003'])
        self.assertNotIn(page.context['result']['loads'][0]['placed'][0]['item_id'],
                         {item['item_id'] for item in items})
        self.assertEqual([(i['source_item_id'],i['hs_code'],i['length_mm'],i['weight_kg']) for i in items],
                         [('A','010121',5890,10),('A','010121',5890,10)])

    def test_joint_efficiency_before_container_count_and_require_same_cargo(self):
        from .multi_container import _rank_mixes
        def row(idx, boxes, volume, payload, price, ids=('A','B'), qualifying=None):
            return (idx,{'totals':{'placed_count':len(ids)},
                         'loads':[{'placed':[{'item_id':item} for item in ids]}]+[{'placed':[]} for _ in range(boxes-1)]},
                    {'volume_pct':volume,'payload_pct':payload,'trip_cost_cents':price,
                     'qualifying_units':len(ids) if qualifying is None else qualifying})
        efficient=row(0,3,95,95,3700)
        much_emptier=row(1,2,90,95,1000)
        swap_cargo=row(2,1,94,94,500,ids=('A','C'))
        too_expensive=row(3,2,94,94,4100)
        partial=row(4,1,95,95,1,ids=('A',))
        comparable=row(5,2,94,96,3200)
        chosen, options=_rank_mixes([efficient,much_emptier,swap_cargo,too_expensive,partial],{'paid':1},'')
        self.assertEqual(chosen[0],0)
        chosen, options=_rank_mixes([efficient,much_emptier,swap_cargo,too_expensive,partial,comparable],{'paid':1},'')
        self.assertEqual(chosen[0],5)
        self.assertEqual(dict(options)['cost'][0],5)
        self.assertEqual(dict(options)['efficiency'][0],0)
        more_candidates = row(6,3,95,95,1000,ids=('A','B','C'),qualifying=0)
        chosen, _ = _rank_mixes([more_candidates, partial], {}, '')
        self.assertEqual(chosen[0],4)

    def test_road_and_sea_amounts_are_separate_and_not_guessed(self):
        text=self.header+'A,Cargo,10400,2300,2000,23000,1,false,fixed\n'
        data={'container_id':'auto','max_containers':'1','cargo_csv':text,
              'mix_1':'40std','lane_pricing':'yes','mix_currency':'INR','mix_cost_scope':'both',
              'sea_departure':'Transfer','sea_arrival':'Final','road_pickup':'Origin','road_delivery':'Transfer',
              'lane_transfer_direction':'road_sea','lane_transfer_confirmed':'yes',
              'road_local_per_usd':'1','lane_fx_date':'2026-12-01',
              'mix_cost_reference':'Synthetic rate example','cost_road_40std':'800.55'}
        incomplete=self.client.post('/multi/',_relaxed(data))
        self.assertContains(incomplete,'Full estimate unavailable')
        self.assertIsNone(incomplete.context['result']['planning']['efficiency']['trip_cost'])
        complete=self.client.post('/multi/',_relaxed({**data,'cost_sea_40std':'2499.45'}))
        self.assertContains(complete,'USD 3300.00')
        result=complete.context['result']
        self.assertAlmostEqual(result['planning']['efficiency']['payload_pct'],23000/28800*100)
        self.assertAlmostEqual(result['planning']['efficiency']['volume_pct'],47.84/67.6665484*100,places=2)
        exact=self.client.post('/multi/export/json/',_relaxed(complete.context['snapshot']))
        self.assertEqual(exact.json()['planning']['efficiency']['trip_cost'],'3300.00')
        self.assertEqual(self.client.post('/multi/',_relaxed({**data,'cost_sea_40std':'-3'})).status_code,400)
        self.assertEqual(self.client.post('/multi/',_relaxed({**data,'cost_sea_measured_2':'100'})).status_code,400)

    def test_supplied_price_ratios_distinguish_equipment_mixes(self):
        data={'container_id':'auto','max_containers':'3','mix_cost_scope':'road','mix_currency':'INR',
              'measured_equipment_json':json.dumps([
                  self.profile('Measured 9 ft example',2700),self.profile('Measured 18 ft example',5400)]),
              'cost_road_40std':'8000','cost_road_measured_1':'1000','cost_road_measured_2':'1600',
              'cargo_csv':self.header+('A,Long,10400,2300,2000,18500,1,false,fixed\n'
                'B,Medium,5100,2300,2000,9400,1,false,fixed\nC,Small,2600,2300,2000,8800,1,false,fixed\n')}
        compact=self.client.post('/multi/',_relaxed(data))
        self.assertEqual(compact.status_code,200)
        plan=compact.context['result']
        self.assertEqual([box['equipment_key'] for box in plan['loads']],['40std','measured_2','measured_1'])
        self.assertEqual(plan['planning']['efficiency']['trip_cost'],'10600.00')
        two=self.client.post('/multi/',_relaxed({**data,'mix_1':'40std','mix_2':'40std'}))
        self.assertEqual(two.context['result']['planning']['efficiency']['trip_cost'],'16000.00')

    def test_lane_currency_display_and_estimate_disclaimer(self):
        data={'container_id':'auto','max_containers':'1','lane_pricing':'yes','mix_currency':'INR',
              'mix_cost_scope':'both','mix_1':'40std','road_pickup':'Delhi, India','road_delivery':'Nhava Sheva, India',
              'sea_departure':'Nhava Sheva, India','sea_arrival':'Jebel Ali','road_local_per_usd':'80',
              'lane_transfer_direction':'road_sea','lane_transfer_confirmed':'yes',
              'lane_fx_date':'2026-12-01','cost_road_40std':'80000','cost_sea_40std':'2500.25',
              'mix_cost_reference':'Synthetic comparable quote, tolls included',
              'cargo_csv':self.header+'A,Long,10400,2300,2000,18500,1,false,fixed\n'}
        page=self.client.post('/multi/',_relaxed(data))
        for phrase in ('Sea estimate: USD 2500.25','Road estimate: INR 80000.00','USD 1000.00',
                       'Road + sea estimate: USD 3500.25','logistics company or freight forwarder you choose',
                       'Estimate basis:', 'Nhava Sheva, India → Jebel Ali'):
            self.assertContains(page,phrase)
        result=page.context['result']
        self.assertEqual(result['loads'][0]['planning_trip_costs']['sea']['amount'],'2500.25')
        converted=self.client.post('/multi/',_relaxed({**data,'sea_display_currency':'EUR','sea_display_per_usd':'0.8'}))
        self.assertContains(converted,'Sea estimate: EUR 2000.20')
        self.assertContains(converted,'USD 2500.25 before conversion')
        self.assertEqual(self.client.post('/multi/export/json/',_relaxed(converted.context['snapshot'])).json()['planning']['efficiency']['trip_cost'],'3500.25')
        self.assertEqual(self.client.post('/multi/',_relaxed({**data,'sea_departure':''})).status_code,400)
        self.assertEqual(self.client.post('/multi/',_relaxed({**data,'lane_fx_date':''})).status_code,400)
        nofx=self.client.post('/multi/',_relaxed({**data,'road_local_per_usd':''}))
        self.assertContains(nofx,'Road estimate: INR 80000.00')
        self.assertContains(nofx,'Full estimate unavailable')
        self.assertIsNone(nofx.context['result']['planning']['efficiency']['trip_cost'])
        noprice=self.client.post('/multi/',_relaxed({**data,'cost_road_40std':'','cost_sea_40std':''}))
        self.assertContains(noprice,'Cargo Fit does not fetch live freight rates')
        self.assertIsNone(noprice.context['result']['planning']['efficiency']['trip_cost'])

    def test_editable_demo_keeps_provenance_and_matches_separate_export(self):
        blank=self.client.get('/multi/')
        for field in ('sea_departure','road_pickup','road_local_per_usd','cost_road_40std'):
            self.assertEqual(blank.context['snapshot'][field],'')
        self.assertEqual(blank.context['snapshot']['mix_currency'],'')
        self.assertEqual(blank.context['snapshot']['sea_display_currency'],'USD')
        sample=self.client.get('/multi/?demo=lanes')
        self.assertContains(sample,'Editable example')
        self.assertContains(sample,'Plan example')
        data={**sample.context['snapshot'],'cost_road_40std':'88000'}
        page=self.client.post('/multi/',_relaxed(data))
        self.assertContains(page,'Road + sea estimate: USD 3600.25')
        self.assertContains(page,'not a carrier quote')
        self.assertContains(page,'Export lane estimates CSV')
        json_reply=self.client.post('/multi/export/json/',_relaxed(data))
        self.assertTrue(json_reply.json()['is_lane_example'])
        self.assertEqual(json_reply.json()['planning']['mix_pricing']['provenance'],'illustrative_example')
        out=self.client.post('/multi/export/quotes/',_relaxed({**data,'lane_only':'yes'}))
        self.assertIn('illustrative-cargo-lane-estimates.csv',out['Content-Disposition'])
        row=next(csv.DictReader(io.StringIO(out.content.decode())))
        self.assertEqual((row['road_amount'],row['road_usd'],row['sea_usd'],row['combined_usd']),
                         ('88000.00','1100.00','2500.25','3600.25'))
        self.assertEqual(row['provenance'],'illustrative_example')
        self.assertNotIn('whole_container_estimate',row)
        scoped=self.client.post('/multi/export/quotes/',_relaxed(data))
        self.assertEqual(next(csv.DictReader(io.StringIO(scoped.content.decode())))['cost_status'],'unpriced')

    def test_unconnected_or_unconfirmed_legs_do_not_combine_or_rank(self):
        demo=self.client.get('/multi/?demo=lanes').context['snapshot']
        base={**demo,'container_id':'auto','mix_1':'40std','lane_example':''}
        for update in ({'road_delivery':'Mumbai warehouse'},{'lane_transfer_confirmed':''},{'lane_transfer_direction':'sea_road'}):
            data={**base,**update}
            page=self.client.post('/multi/',_relaxed(data))
            self.assertContains(page,'Sea estimate: USD 2500.25')
            self.assertContains(page,'Road estimate: INR 80000.00')
            self.assertNotContains(page,'Road + sea estimate:')
            self.assertContains(page,'href="#lane_transfer_direction"')
            self.assertEqual(page.context['result']['planning']['fully_priced_candidates'] if 'fully_priced_candidates' in page.context['result']['planning'] else 0,0)
            out=self.client.post('/multi/export/quotes/',_relaxed({**data,'lane_only':'yes'}))
            self.assertEqual(next(csv.DictReader(io.StringIO(out.content.decode())))['combined_usd'],'')
        reverse={**base,'lane_transfer_direction':'sea_road','road_pickup':'AEJEA','road_delivery':'Dubai warehouse'}
        self.assertContains(self.client.post('/multi/',_relaxed(reverse)),'Road + sea estimate: USD 3500.25')

    def test_fixed_equipment_validates_and_links_precise_missing_input(self):
        base=self.client.get('/multi/?demo=lanes').context['snapshot']
        bad=self.client.post('/multi/',_relaxed({**base,'cost_road_40std':'not-a-rate'}))
        self.assertContains(bad,'Enter nonnegative trip costs',status_code=400)
        missing=self.client.post('/multi/',_relaxed({**base,'cost_sea_40std':'','road_local_per_usd':''}))
        self.assertContains(missing,'href="#cost_sea_40std"')
        self.assertContains(missing,'href="#road_local_per_usd"')
        self.assertNotContains(missing,'href="#cost_sea_20std"')
        self.assertNotContains(missing,'Road + sea estimate:')

    def test_road_quote_currency_is_explicit_and_equipment_specific(self):
        data={'container_id':'40std','max_containers':'1','lane_pricing':'yes','mix_cost_scope':'road',
              'road_pickup':'Ankara','road_delivery':'Istanbul','cost_road_20std':'20000','cost_road_40std':'30000',
              'cargo_csv':self.header+'A,Example,5000,2200,2000,1000,1,false,fixed\n'}
        response=self.client.post('/multi/',_relaxed(data))
        self.assertContains(response,'href="#mix_currency"',status_code=400)
        unpriced=self.client.post('/multi/',_relaxed({**data,'cost_road_20std':'','cost_road_40std':''}))
        self.assertContains(unpriced,'Full estimate unavailable')
        in_try=self.client.post('/multi/',_relaxed({**data,'mix_currency':'TRY','road_local_per_usd':'40','lane_fx_date':'2026-12-01'}))
        self.assertContains(in_try,'Road estimate: TRY 30000.00')
        self.assertContains(in_try,'USD 750.00')
        self.assertContains(self.client.post('/multi/',_relaxed({**data,'container_id':'20std','mix_currency':'EUR'})),
                            'Road estimate: EUR 20000.00')
        self.assertContains(self.client.post('/multi/',_relaxed({**data,'mix_currency':'USD'})),'Road estimate: USD 30000.00')

    def test_switching_currency_does_not_silently_relabel_existing_rates(self):
        demo=self.client.get('/multi/?demo=lanes').context['snapshot']
        self.assertEqual(demo['road_quote_rate_currency'],'INR')
        switched={**demo,'mix_currency':'EUR','road_local_per_usd':'','mix_cost_scope':'road'}
        self.assertContains(self.client.post('/multi/',_relaxed(switched)),'href="#road_quote_currency_confirm"',status_code=400)
        corrected=self.client.post('/multi/',_relaxed({**switched,'road_quote_currency_confirm':'yes','cost_road_40std':'450'}))
        self.assertContains(corrected,'Road estimate: EUR 450.00')
        self.assertNotContains(corrected,'USD 1000.00')
        self.assertEqual(corrected.context['snapshot']['road_quote_rate_currency'],'EUR')

    def test_one_equipment_quote_does_not_price_another_equipment(self):
        data={'container_id':'40std','max_containers':'1','lane_pricing':'yes','mix_cost_scope':'road',
              'road_pickup':'Ankara','road_delivery':'Istanbul','mix_currency':'EUR','cost_road_20std':'250',
              'cargo_csv':self.header+'A,Example,5000,2200,2000,1000,1,false,fixed\n'}
        page=self.client.post('/multi/',_relaxed(data))
        self.assertContains(page,'href="#cost_road_40std"')
        self.assertNotContains(page,'Road estimate: EUR 250.00')
        exported=self.client.post('/multi/export/quotes/',_relaxed({**data,'lane_only':'yes'}))
        row=next(csv.DictReader(io.StringIO(exported.content.decode())))
        self.assertEqual((row['road_amount'],row['combined_usd']),('',''))

    def test_cost_table_never_uses_partial_leg_as_full_total(self):
        data={'container_id':'auto','max_containers':'2','lane_pricing':'yes','mix_cost_scope':'road',
              'road_pickup':'Ankara','road_delivery':'Istanbul','mix_currency':'EUR','cost_road_40std':'450',
              'mix_1':'40std','mix_2':'20std','cargo_csv':self.header+
              'LONG,Example long,10400,2200,2000,1000,1,false,fixed\nSHORT,Example short,5000,2200,2000,1000,1,false,fixed\n'}
        page=self.client.post('/multi/',_relaxed(data))
        self.assertContains(page,'Freight cost by container')
        self.assertContains(page,'Only 1 of 2 priced')
        self.assertContains(page,'Shipment total: not available')
        self.assertContains(page,'Road rate missing')
        self.assertEqual(page.context['result']['planning']['efficiency']['partial_leg_costs']['road']['amount'],'450.00')

    def test_ecb_conversion_is_pinned_and_manual_is_preferred(self):
        inputs=self.client.get('/multi/?demo=lanes').context['snapshot']
        data={**inputs,'lane_example':'','fx_mode':'ecb','road_local_per_usd':'','lane_fx_date':'','sea_display_currency':'EUR'}
        quoted={'date':'2026-11-30','rates':{'USD':'1.25','INR':'100','EUR':'1'}}
        with patch('optimization.ecb_fx.latest_snapshot',return_value=quoted) as feed:
            page=self.client.post('/multi/',_relaxed(data))
            self.assertEqual(feed.call_count,1)
        self.assertContains(page,'Road + sea estimate: USD 3500.25')
        self.assertContains(page,'Sea estimate: EUR 2000.20')
        self.assertContains(page,'ECB daily reference · as of 2026-11-30')
        self.assertContains(page,'Freight cost by container')
        self.assertTrue(page.context['snapshot']['ecb_snapshot'])
        with patch('optimization.ecb_fx.latest_snapshot',side_effect=AssertionError('Exports must not fetch')):
            snapshot=page.context['snapshot']
            js=self.client.post('/multi/export/json/',_relaxed(snapshot)).json()
            self.assertEqual(js['planning']['efficiency']['trip_cost'],'3500.25')
            export=self.client.post('/multi/export/quotes/',_relaxed({**snapshot,'lane_only':'yes'}))
            row=next(csv.DictReader(io.StringIO(export.content.decode())))
            self.assertEqual((row['road_fx_source'],row['road_fx_date'],row['combined_usd']),
                             ('ECB daily reference','2026-11-30','3500.25'))
            invalid=self.client.post('/multi/export/json/',_relaxed({**snapshot,'ecb_snapshot':'not-signed'}))
            self.assertContains(invalid,'Return to the planner and repack before exporting.',status_code=400)
            self.assertNotIn('Content-Disposition', invalid)
        with patch('optimization.ecb_fx.latest_snapshot',return_value=quoted):
            override=self.client.post('/multi/',_relaxed({**data,'road_local_per_usd':'100','lane_fx_date':'2026-12-01'}))
        self.assertContains(override,'Road + sea estimate: USD 3300.25')
        self.assertContains(override,'Manual override · as of 2026-12-01')
        with patch('optimization.ecb_fx.latest_snapshot',return_value=None):
            outage=self.client.post('/multi/',_relaxed(data))
        self.assertContains(outage,'ECB reference unavailable')
        self.assertContains(outage,'Road estimate: INR 80000.00')
        self.assertContains(outage,'Shipment total: not available')
        with patch('optimization.ecb_fx.latest_snapshot',side_effect=AssertionError('Exports must not fetch')):
            replay=self.client.post('/multi/export/json/',_relaxed(outage.context['snapshot']))
        self.assertIsNone(replay.json()['planning']['efficiency']['trip_cost'])

    def test_expired_ecb_snapshot_cannot_silently_change_cost_selected_equipment(self):
        data={'container_id':'auto','max_containers':'1','mix_goal':'cost','lane_pricing':'yes',
              'mix_cost_scope':'both','mix_currency':'TRY','road_pickup':'Ankara','road_delivery':'Istanbul',
              'sea_departure':'Istanbul','sea_arrival':'Hamburg','lane_transfer_direction':'road_sea',
              'lane_transfer_confirmed':'yes','cost_road_20std':'4000','cost_sea_20std':'500',
              'cost_road_40std':'4000','cost_sea_40std':'100','fx_mode':'ecb',
              'cargo_csv':self.header+'A,Crate,500,500,500,10,1,false,fixed\n'}
        quoted={'date':'2026-12-01','rates':{'USD':'1.25','TRY':'50'}}
        clock=1_800_000_000
        with patch('django.core.signing.time.time',return_value=clock):
            with patch('optimization.ecb_fx.latest_snapshot',return_value=quoted):
                page=self.client.post('/multi/',_relaxed(data))
            snapshot=page.context['snapshot']
            replay=self.client.post('/multi/export/json/',_relaxed(snapshot)).json()
            self.assertEqual(replay['loads'][0]['equipment_key'],'40std')
            self.assertEqual(replay['planning']['efficiency']['trip_cost'],'200.00')
        with patch('django.core.signing.time.time',return_value=clock+86_401):
            with patch('optimization.ecb_fx.latest_snapshot',side_effect=AssertionError('Exports must not fetch')):
                for path,options in (('json',{}),('csv',{}),('quotes',{'lane_only':'yes'})):
                    with self.subTest(path=path):
                        expired=self.client.post(f'/multi/export/{path}/',_relaxed({**snapshot,**options}))
                        self.assertContains(expired,'Return to the planner and repack before exporting.',status_code=400)
                        self.assertNotIn('Content-Disposition',expired)
            with patch('optimization.ecb_fx.latest_snapshot',return_value=quoted) as refresh:
                repacked=self.client.post('/multi/',_relaxed(snapshot))
            refresh.assert_called_once()
            self.assertEqual(repacked.context['result']['loads'][0]['equipment_key'],'40std')

    def test_auto_geometry_explains_the_bound_of_the_named_last_box(self):
        data={'container_id':'auto','max_containers':'2',
              'cargo_csv':self.header+'A,Long crate,13000,2200,1800,1000,1,false,fixed\n'}
        page=self.client.post('/multi/',data)
        item=page.context['result']['unplaced'][0]
        self.assertEqual(item['reason'],'equipment_mix_exhausted')
        self.assertEqual(item['last_attempt']['reason'],'door_or_container_dimensions')
        self.assertContains(page,'In the last attempted box ('+item['last_attempt']['equipment']+')')
        self.assertContains(page,'Inside length: needs 13000 mm, limit 5896 mm')
        self.assertEqual(page.context['result']['planning']['stop_reason'],'equipment_mix_exhausted')

    def test_scope_first_modes_and_three_isolated_examples(self):
        from html.parser import HTMLParser
        class Controls(HTMLParser):
            tags=[]
            def handle_starttag(self,tag,attrs):
                self.tags.append((tag,dict(attrs)))
        blank=self.client.get('/multi/')
        text=blank.content.decode()
        self.assertLess(text.index('Shipment mode'),text.index('Cargo CSV'))
        self.assertContains(blank,'?demo=lanes-road')
        self.assertContains(blank,'?demo=lanes-sea')
        self.assertEqual(blank.context['snapshot']['volume_buffer_mode'], 'percent')
        self.assertEqual(blank.context['snapshot']['weight_buffer_mode'], 'percent')
        self.assertEqual(blank.context['snapshot']['max_volume_m3'], '')
        self.assertEqual(blank.context['snapshot']['max_weight_kg'], '')
        for demo,scope,leg,amount in (
            ('lanes-road','road','road','18000.00'),
            ('lanes-sea','sea','sea','165000.00'),
            ('lanes','both','sea','2500.25'),
        ):
            response=self.client.get(f'/multi/?demo={demo}')
            data=response.context['snapshot']
            self.assertEqual(data['mix_cost_scope'],scope)
            controls=Controls();controls.tags=[];controls.feed(response.content.decode())
            for _,attrs in controls.tags:
                group=attrs.get('data-lane-scope')
                if group:
                    self.assertEqual('hidden' in attrs,scope!='both' and group!=scope)
            result=self.client.post('/multi/',data)
            self.assertContains(result,'synthetic per-box operating caps')
            self.assertContains(result,'Both targets apply to each container separately.')
            pack = result.context['result']
            self.assertEqual(pack['stuffing']['minimum_volume_percent'], 95)
            self.assertEqual(pack['stuffing']['minimum_weight_percent'], 95)
            self.assertEqual(pack['stuffing']['stuffed_containers'], 1)
            load = pack['loads'][0]
            if demo == 'lanes':
                self.assertEqual((data['volume_buffer_mode'], data['volume_buffer_percent'], data['max_volume_m3']),
                                 ('percent', '0', ''))
                self.assertEqual((data['weight_buffer_mode'], data['max_weight_kg']), ('absolute', '26000'))
                self.assertContains(result, 'Combined 40-ft preset before edits')
                self.assertContains(result, 'clears the example door by only 1.4 cm')
                self.assertEqual(pack['stuffing']['stuffed_units'], 10)
                self.assertEqual(pack['unplaced'], [])
                self.assertEqual((load['totals']['placed_volume_m3'], load['totals']['placed_weight_kg']),
                                 (62.54700475, 24800))
                self.assertAlmostEqual(load['stuffing']['effective_volume_m3'], 65.632676992)
                self.assertEqual(load['stuffing']['effective_payload_kg'], 26000)
                self.assertEqual(load['loading_preview']['status'], 'checked')
                self.assertCountEqual([(row['x'], row['y'], row['z']) for row in load['placed']],
                                      [(x, y, 0) for x, width in ((0, 1170), (2400, 1165), (4795, 1160),
                                                                  (7185, 1155), (9570, 1150)) for y in (0, width)])
                self.assertEqual({row['source_item_id'] for row in load['placed']},
                                 {'PEL', 'MACH', 'BALE', 'CART', 'SUP'})
                json_pack = self.client.post('/multi/export/json/', result.context['snapshot']).json()
                self.assertEqual(json_pack['stuffing'], pack['stuffing'])
                self.assertEqual(json_pack['loads'][0]['stuffing'], load['stuffing'])
            elif demo == 'lanes-sea':
                self.assertContains(result, 'Sea 20-ft preset before edits')
                self.assertEqual((data['volume_buffer_mode'], data['volume_buffer_percent'], data['max_volume_m3']),
                                 ('percent', '2', ''))
                self.assertEqual((load['totals']['placed_volume_m3'], load['totals']['placed_weight_kg']),
                                 (30.210747, 11700))
                self.assertAlmostEqual(load['stuffing']['effective_volume_m3'], 31.51852213048)
                self.assertEqual(load['stuffing']['effective_payload_kg'], 12000)
                self.assertEqual(pack['stuffing']['stuffed_units'], 4)
                self.assertEqual([(item['item_id'], item['reason']) for item in pack['unplaced']],
                                 [('SPARE-001', 'adjusted_payload_limit')])
                snapshot = result.context['snapshot']
                replan = self.client.post('/multi/export/csv/', {**snapshot, 'remaining_only': 'yes'})
                self.assertEqual([(row['item_id'],row['quantity']) for row in
                                  csv.DictReader(io.StringIO(replan.content.decode()))], [('SPARE','1')])
            else:
                self.assertEqual(load['stuffing']['effective_volume_m3'], float(data['max_volume_m3']))
                self.assertEqual(load['stuffing']['effective_payload_kg'], float(data['max_weight_kg']))
            quote = self.client.post('/multi/export/quotes/',{**result.context['snapshot'],'lane_only':'yes'})
            self.assertContains(quote,'Illustrative example with example operating caps, not a carrier quote.')
            rows = list(csv.DictReader(io.StringIO(quote.content.decode())))
            self.assertEqual(len(rows), 1)
            if demo == 'lanes':
                self.assertEqual(rows[0]['combined_usd'], '3500.25')
            elif demo == 'lanes-sea':
                self.assertEqual((rows[0]['sea_usd'], rows[0]['placed_units'], rows[0]['total_units'],
                                  rows[0]['excluded_units']), ('1100.00','4','5','1'))
                self.assertIn('full shipment not priced', rows[0]['notice'])
            self.assertEqual(result.context['result']['planning']['efficiency']['leg_costs'][leg]['amount'],amount)
            self.assertEqual(result.context['result']['planning']['mix_pricing']['provenance'],'illustrative_example')
            self.assertContains(result,'Start a blank shipment')
        self.assertEqual(blank.context['snapshot']['road_pickup'],'')

    def test_inactive_lane_bad_inputs_do_not_block_selected_quote(self):
        road=self.client.get('/multi/?demo=lanes-road').context['snapshot']
        sea=self.client.get('/multi/?demo=lanes-sea').context['snapshot']
        response=self.client.post('/multi/',_relaxed({**road,'cost_sea_20std':'unfinished','sea_display_currency':'??','sea_display_per_usd':'incomplete'}))
        self.assertContains(response,'Road estimate: TRY 18000.00')
        self.assertEqual(response.context['snapshot']['cost_sea_20std'],'unfinished')
        response=self.client.post('/multi/',_relaxed({**sea,'cost_road_20std':'unfinished','mix_currency':'??','road_local_per_usd':'garbage'}))
        self.assertContains(response,'Sea estimate: JPY 165000.00')
        self.assertEqual(response.context['snapshot']['cost_road_20std'],'unfinished')

    def test_sea_submission_preserves_inactive_road_currency_binding(self):
        road = self.client.get('/multi/?demo=lanes-road').context['snapshot']
        road_saved = self.client.post('/multi/',_relaxed(road)).context['snapshot']
        self.assertEqual(road_saved['road_quote_rate_currency'],'TRY')
        sea = {**road_saved, 'mix_cost_scope':'sea','mix_currency':'USD',
               'cost_sea_20std':'1100','sea_departure':'Yokohama','sea_arrival':'Hamburg'}
        for hidden_confirmation in ('','yes'):
            sea_result = self.client.post('/multi/',_relaxed({**sea,'road_quote_currency_confirm':hidden_confirmation}))
            self.assertContains(sea_result,'Sea estimate: USD 1100.00')
            sea_saved = sea_result.context['snapshot']
            self.assertEqual(sea_saved['road_quote_rate_currency'],'TRY')
            self.assertEqual(sea_saved['road_quote_currency_confirm'],'')
            self.assertEqual(sea_saved['cost_road_20std'],'18000')
            back_to_road = {**sea_saved,'mix_cost_scope':'road'}
            self.assertContains(self.client.post('/multi/',_relaxed(back_to_road)),
                                'The road billing currency changed.',status_code=400)
            approved = self.client.post('/multi/',_relaxed({**back_to_road,'road_quote_currency_confirm':'yes'}))
            self.assertContains(approved,'Road estimate: USD 18000.00')
            self.assertEqual(approved.context['snapshot']['road_quote_rate_currency'],'USD')

    def test_lane_export_and_visible_amount_identify_unpriced_cargo_across_modes(self):
        base = dict(container_id='20std', max_containers='1',lane_pricing='yes',mix_currency='USD',
                    cost_road_20std='900',cost_sea_20std='1200',road_pickup='Origin',road_delivery='Port',
                    sea_departure='Port',sea_arrival='Destination',lane_transfer_direction='road_sea',
                    lane_transfer_confirmed='yes',cargo_csv=self.header+
                    'A,Long crate,5890,2300,2000,10,2,false,fixed\n')
        for scope in ('road','sea','both'):
            with self.subTest(scope=scope):
                page=self.client.post('/multi/',_relaxed({**base,'mix_cost_scope':scope}))
                self.assertContains(page,'Qualifying cargo only: 1 of 2 units; full shipment not priced.')
                self.assertContains(page,'Freight cost by container · Qualifying cargo only (1 of 2 units)')
                self.assertNotContains(page,'Shipment total (')
                self.assertContains(page,'Export lane estimates CSV')
                exported=self.client.post('/multi/export/quotes/',_relaxed({**page.context['snapshot'],'lane_only':'yes'}))
                row=next(csv.DictReader(io.StringIO(exported.content.decode())))
                self.assertEqual((row['placed_units'],row['total_units'],row['excluded_units'],row['cargo_coverage']),
                                 ('1','2','1','placed_cargo_only'))
                self.assertIn('full shipment not priced',row['notice'])
                if scope=='both':
                    self.assertEqual(row['combined_usd'],'2100.00')
        sea_only_rates={**base,'mix_cost_scope':'both','cost_road_20std':'','lane_transfer_confirmed':''}
        page=self.client.post('/multi/',_relaxed(sea_only_rates))
        self.assertContains(page,'Export lane estimates CSV')
        self.assertNotContains(page,'Export freight by container CSV (scoped carrier quote)')
        exported=self.client.post('/multi/export/quotes/',_relaxed({**page.context['snapshot'],'lane_only':'yes'}))
        row=next(csv.DictReader(io.StringIO(exported.content.decode())))
        self.assertEqual((row['sea_usd'],row['combined_usd']),('1200.00',''))

    def test_remaining_csv_preserves_literal_and_formula_like_source_item_ids(self):
        from .packing import parse_csv
        base={'container_id':'20std','max_containers':'1','remaining_only':'yes'}
        for source,escaped in (('A','A'),('=A',"'=A"),("'=A","''=A")):
            with self.subTest(source=source):
                data={**base,'cargo_csv':self.header+f'{source},Long crate,5890,2300,2000,10,2,false,fixed\n'}
                exported=self.client.post('/multi/export/csv/',_relaxed(data))
                row=next(csv.DictReader(io.StringIO(exported.content.decode())))
                self.assertEqual((row['item_id'],row['unit_indices']),(escaped,'2'))
                self.assertEqual(parse_csv(exported.content.decode())[0]['item_id'],source+'-002')
        for indices in ('2','2|2','1|101','1|abc'):
            invalid = self.header.strip()+',unit_indices\n'+f'A,Crate,100,100,100,10,2,false,fixed,{indices}\n'
            self.assertContains(self.client.post('/multi/',_relaxed({**base,'cargo_csv':invalid})),
                                'unit_indices',status_code=400)
