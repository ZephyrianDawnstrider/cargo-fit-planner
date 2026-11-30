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
