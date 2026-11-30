from pathlib import Path
import re
from urllib.parse import urljoin

from django.test import SimpleTestCase

from .packing import DEMO_CSV


def luminance(value):
    channels = [int(value[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    rgb = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return sum(c * w for c, w in zip(rgb, (0.2126, 0.7152, 0.0722)))


class ThemeTests(SimpleTestCase):
    def test_shared_system_theme_and_skip_target_on_all_entrypoints(self):
        for route in ('/', '/multi/', '/benchmark/'):
            with self.subTest(route=route):
                response = self.client.get(route)
                self.assertContains(response, 'prefers-color-scheme: dark')
                self.assertContains(response, 'color-scheme: light dark')
                self.assertContains(response, 'href="#main-content" class="skip-link"')
                self.assertContains(response, 'id="main-content" tabindex="-1"')

    def test_key_palette_pairs_meet_text_and_focus_contrast(self):
        file = Path(__file__).parent / 'templates/optimization/theme.css'
        light, dark = file.read_text().split('@media (prefers-color-scheme: dark)')
        for css in (light, dark):
            palette = dict(re.findall(r'--([a-z-]+):#([0-9a-f]+)', css))
            palette = {name: value if len(value) == 6 else ''.join(c * 2 for c in value)
                       for name, value in palette.items()}
            for front, back, required in (
                ('text', 'page', 4.5), ('text', 'panel', 4.5), ('muted', 'surface', 4.5),
                ('link', 'panel', 4.5), ('soft-text', 'soft', 4.5), ('text', 'field', 4.5),
                ('warn-text', 'warn', 4.5), ('error-text', 'error', 4.5),
                ('action-text', 'action', 4.5), ('action-text', 'action-hover', 4.5),
                ('header-muted', 'header', 4.5), ('axis', 'scene', 4.5),
                ('focus', 'page', 3), ('focus', 'panel', 3), ('focus', 'soft', 3),
                ('control-border', 'field', 3), ('door', 'floor', 3), ('frame', 'stage', 3),
            ):
                hi, lo = sorted((luminance(palette[front]), luminance(palette[back])), reverse=True)
                self.assertGreaterEqual((hi + .05) / (lo + .05), required, (front, back))

    def test_first_time_and_results_focus_targets(self):
        home = self.client.get('/')
        self.assertContains(home, 'id="load-demo"', count=1)
        self.assertContains(home, 'id="pack-cargo"')
        self.assertContains(home, 'target="_blank" rel="noopener noreferrer">Load sample cargo (new tab)</a>')
        self.assertContains(self.client.get('/?sample=rows'), 'id="sample-workspace"')
        self.assertContains(self.client.post('/', {'cargo_csv': DEMO_CSV}), 'id="result-title" class="plan-result" tabindex="-1" autofocus')
        self.assertContains(self.client.get('/multi/?demo=loading'), '<button type="submit" autofocus>Plan the demo</button>')
        self.assertContains(self.client.post('/multi/', {'cargo_csv': DEMO_CSV}),
                            'id="submitted-plan" class="plan-result" tabindex="-1" autofocus')

    def test_skip_link_does_not_carry_fragment_into_packing_submission(self):
        home = self.client.get('/').content.decode()
        form = re.search(r'<form[^>]+id="cargo-form"[^>]+action="([^"]+)"', home)
        self.assertIsNotNone(form, 'Use an explicit action so Chrome drops the current skip-link fragment.')
        action = urljoin('/#main-content', form.group(1))
        self.assertEqual(action, '/')
        self.assertContains(self.client.post(action, {'cargo_csv': DEMO_CSV}),
                            'id="result-title" class="plan-result" tabindex="-1" autofocus')
