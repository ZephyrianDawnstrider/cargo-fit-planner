import csv
import io
import json
from copy import deepcopy
from django.test import Client, SimpleTestCase
from django.urls import reverse
from .admission import ComputeRateLimitMiddleware
from .mvp_views import _COMPUTE_SLOT
from .packing import DEMO_CSV, parse_csv, pack_items
from .pricing import estimate

class PricingTests(SimpleTestCase):
    def setUp(self):
        self.result=pack_items(parse_csv(DEMO_CSV))
        self.shipment={'origin':'Delhi','destination':'Mumbai'}
        self.quote={'rate_amount':'1000.00','rate_currency':'inr','rate_basis':'trip','rate_container_id':'20std','rate_origin':'Delhi','rate_destination':'Mumbai','rate_valid_from':'2026-01-01','rate_valid_until':'2026-12-31','rate_shipment_date':'2026-11-17','rate_source':'Synthetic test quote','rate_included':'Test freight','rate_excluded':'Taxes (test)'}
    def test_default_unpriced(self):
        p=estimate(self.result,self.shipment,{})
        self.assertEqual(p['status'],'unpriced');self.assertIsNone(p['amount'])
    def test_scoped_quote_and_units(self):
        p=estimate(self.result,self.shipment,self.quote)
        self.assertEqual((p['amount'],p['currency']),('1000.00','INR'))
        q={**self.quote,'rate_basis':'tonne'}
        self.assertEqual(estimate(self.result,self.shipment,q)['amount'],'292.00')
        q={**self.quote,'rate_basis':'m3'}
        self.assertEqual(estimate(self.result,self.shipment,q)['amount'],'840.00')
    def test_no_free_price_for_mismatch(self):
        for k,v in [('rate_container_id','40std'),('rate_origin','Elsewhere'),('rate_shipment_date','2027-01-01')]:
            with self.subTest(k=k):self.assertIsNone(estimate(self.result,self.shipment,{**self.quote,k:v})['amount'])
    def test_input_validation(self):
        for k,v in [('rate_amount','NaN'),('rate_amount','-1'),('rate_amount','1e999'),('rate_amount','1.001'),('rate_currency','xxxx'),('rate_basis','free'),('rate_source',''),('rate_valid_from','20260101'),('rate_valid_from','2027-01-01')]:
            with self.subTest(k=k,v=v),self.assertRaises(ValueError):estimate(self.result,self.shipment,{**self.quote,k:v})
    def test_explicit_zero_quote_is_distinct(self):
        self.assertEqual(estimate(self.result,self.shipment,{**self.quote,'rate_amount':'0'})['amount'],'0.00')
    def test_empty_load_and_input_immutability(self):
        before=deepcopy(self.result);estimate(self.result,self.shipment,self.quote);self.assertEqual(before,self.result)
        before['placed']=[];self.assertIsNone(estimate(before,self.shipment,self.quote)['amount'])
    def test_form_and_exports_keep_quote(self):
        data={'cargo_csv':DEMO_CSV,**self.shipment,**self.quote}
        page=self.client.post(reverse('upload'),data)
        self.assertEqual(page.status_code,200);self.assertContains(page,'INR 1000.00')
        self.assertContains(page,'name="rate_source" value="Synthetic test quote"')
        export=self.client.post(reverse('export-json'),data)
        self.assertEqual(export.json()['pricing']['amount'],'1000.00')
        self.assertEqual(export.json()['pricing']['quote']['rate_source'],'Synthetic test quote')
        self.assertIn('mass_distribution',export.json())
        self.assertContains(page, 'formaction="/export/quotes/"')
        self.assertContains(page, 'Export freight CSV')
        self.assertContains(self.client.post(reverse('export-csv'),data),'whole_load_cost_estimate')

    def test_trip_quote_exported_once_and_never_on_item_or_held_rows(self):
        manifest = ('item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation,is_dg\n'
                    'A,One,100,100,100,1,1,false,fixed,false\n'
                    'B,Two,100,100,100,1,1,false,fixed,false\n'
                    'C,Held,100,100,100,1,1,false,fixed,true\n')
        data = {'cargo_csv': manifest, **self.shipment, **self.quote}
        items = self.client.post(reverse('export-csv'), data)
        self.assertEqual(items.status_code, 200)
        rows = list(csv.DictReader(io.StringIO(items.content.decode())))
        self.assertEqual([r['status'] for r in rows], ['placed', 'placed', 'unplaced'])
        self.assertEqual(rows[-1]['reason'], 'manual_compliance_hold')
        self.assertTrue(all(row[field] == '' for row in rows for field in
                            ('whole_load_cost_estimate', 'cost_currency', 'cost_status')))
        summary = self.client.post(reverse('export-quotes'), data)
        self.assertEqual(summary.status_code, 200)
        self.assertIn('cargo-freight-summary.csv', summary['Content-Disposition'])
        self.assertIn('no-store', summary['Cache-Control'])
        (price,) = list(csv.DictReader(io.StringIO(summary.content.decode())))
        self.assertEqual((price['whole_load_cost_estimate'], price['cost_currency'], price['cost_status']),
                         ('1000.00', 'INR', 'estimate'))
        self.assertEqual(price['placed_count'], '2')
        self.assertNotIn('item_id', price)
        self.assertIn('placed cargo only', price['pricing_notice'])
        result = self.client.post(reverse('export-json'), data).json()
        self.assertEqual(json.loads(price['quote_json']), result['pricing']['quote'])
        self.assertEqual(price['pricing_reason'], result['pricing']['reason'])

    def test_freight_export_uses_protected_snapshot_entrypoint(self):
        url = reverse('export-quotes')
        self.assertIn(url, ComputeRateLimitMiddleware.PATHS)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.client.head(url).status_code, 405)
        self.assertEqual(Client(enforce_csrf_checks=True).post(url, {}).status_code, 403)
        data = {'cargo_csv': DEMO_CSV, **self.shipment, **self.quote}
        with _COMPUTE_SLOT:
            busy = self.client.post(url, data)
        self.assertEqual(busy.status_code, 503)
        self.assertEqual(busy['Retry-After'], '2')
        self.assertEqual(self.client.post(url, {**data, 'manual_layout_json': '[]'}).status_code, 400)
        self.assertEqual(self.client.post(url, {**data, 'rate_amount': 'NaN'}).status_code, 400)
    def test_generic_custom_box_quote_remains_unpriced_in_exports(self):
        data = {'cargo_csv': DEMO_CSV, **self.shipment, **self.quote,
                'container_id': 'custom_dry', 'rate_container_id': 'custom_dry', 'max_containers': '2'}
        for name, length, height, payload in (('Box A', 5900, 2300, 28000), ('Box B', 12000, 2600, 32000)):
            with self.subTest(equipment=name):
                data['custom_profile_json'] = json.dumps({
                    'name': name, 'inside_mm': {'length': length, 'width': 2300, 'height': height},
                    'door_mm': {'width': 2200, 'height': 2100}, 'max_payload_kg': payload,
                    'dimensions_source': {'kind': 'equipment_plate', 'reference': name},
                })
                single = self.client.post('/export/json/', data)
                self.assertEqual(single.status_code, 200, single.content)
                self.assertGreater(len(single.json()['placed']), 0)
                self.assertIsNone(single.json()['pricing']['amount'])
                self.assertIn('specific measured box', single.json()['pricing']['reason'])

                multi = self.client.post('/multi/export/json/', data)
                self.assertEqual(multi.status_code, 200, multi.content)
                plan = multi.json()
                self.assertTrue(plan['loads'])
                self.assertIsNone(plan['pricing']['amount'])
                self.assertTrue(all(load['pricing']['status'] == 'unpriced' and
                                    load['pricing']['amount'] is None for load in plan['loads']))

                for url, amount_key in (('/export/quotes/', 'whole_load_cost_estimate'),
                                        ('/multi/export/quotes/', 'whole_container_estimate')):
                    export = self.client.post(url, data)
                    self.assertEqual(export.status_code, 200, export.content)
                    rows = list(csv.DictReader(io.StringIO(export.content.decode())))
                    self.assertTrue(rows)
                    self.assertTrue(all(row['cost_status'] == 'unpriced' and not row[amount_key] for row in rows))

    def test_invalid_quote_is_error_and_never_exported(self):
        data={'cargo_csv':DEMO_CSV,**self.shipment,**self.quote,'rate_amount':'NaN'}
        self.assertContains(self.client.post(reverse('upload'),data),'Quoted amount must')
        self.assertEqual(self.client.post(reverse('export-json'),data).status_code,400)
