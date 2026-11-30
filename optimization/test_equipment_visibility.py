from django.test import SimpleTestCase

from .packing import DEMO_CSV


class EquipmentVisibilityTests(SimpleTestCase):
    def assert_inline_equipment(self, response, value):
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        selector = html.index('<select id="container-selector"')
        self.assertEqual(html.count('<select id="container-selector"'), 1)
        self.assertLess(html.index('<legend>Equipment for this pack</legend>'), selector)
        self.assertLess(selector, html.index('id="profile-summary"'))
        self.assertLess(html.index('id="profile-summary"'), html.index('id="pack-cargo"'))
        self.assertIn('aria-describedby="profile-summary" name="container_id" form="cargo-form"', html)
        self.assertRegex(html[selector:html.index('</select>', selector)], rf'<option value="{value}"[^>]* selected>')
        return html

    def test_default_profile_precedes_pack(self):
        html = self.assert_inline_equipment(self.client.get('/'), '20std')
        self.assertIn('inside 5896 × 2350 × 2393 mm', html)

    def test_submitted_profile_stays_selected_before_pack(self):
        html = self.assert_inline_equipment(
            self.client.post('/', {'cargo_csv': DEMO_CSV, 'container_id': '40hc'}),
            '40hc',
        )
        self.assertIn('inside 12032 × 2350 × 2697 mm', html)
        self.assertIn('id="custom-profile"', html)
        self.assertLess(html.index('id="custom-profile"'), html.index('id="pack-cargo"'))

    def test_cargo_template_tab_order_puts_remove_after_editable_fields(self):
        html = self.client.get('/').content.decode()
        row = html.split('<template id="cargo-row-template">', 1)[1].split('</template>', 1)[0]
        self.assertLess(row.index('data-field="item_id"'), row.index('data-field="quantity"'))
        self.assertLess(row.rindex('data-field='), row.index('class="secondary remove-row"'))
        self.assertEqual(row.count('class="secondary remove-row"'), 1)
        self.assertIn('rowTemplate.content.firstElementChild.cloneNode(true)', html)
