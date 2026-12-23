"""Exercise production HTML/script response paths through a real Flask client."""
import unittest

from jinja2 import TemplateSyntaxError
from gex_route_fixture import SOURCE, create_route_app


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.app = create_route_app()
        self.client = self.app.test_client()

    def test_html_aliases_preserve_css_without_jinja_parsing(self):
        for path in ['/gex/market-overview', '/gex/market-overview/']:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.mimetype, 'text/html')
                body = response.get_data(as_text=True)
                self.assertIn('@media(max-width:900px){#df-all{', body)
                for tab in ['gex-tab', 'flow-tab', 'next-flow-tab']:
                    self.assertIn('id='+tab, body)
                self.assertIn('/gex/market-overview.js', body)
                self.assertIn('/gex/delta-flow.js', body)

    def test_script_routes_return_executable_source_and_disable_caching(self):
        for path, marker in [('/gex/market-overview.js', 'const gexRefresh='),
                             ('/gex/delta-flow.js', 'async function fetchMode')]:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.mimetype, 'application/javascript')
                self.assertIn(marker, response.get_data(as_text=True))
                self.assertIn('no-store', response.headers['Cache-Control'])

    def test_invalid_expiry_still_returns_json_validation_error(self):
        response = self.client.get('/gex/market-overview?format=json&expiry=bad-date')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json(), {'error': 'Invalid expiry'})

    def test_overlay_rejects_invalid_expiry_before_queueing(self):
        response = self.client.get('/gex/overlay-levels?expiry=bad-date')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json(), {'error': 'Invalid expiry'})

    def test_previous_response_path_reproduces_reported_jinja_exception(self):
        previous = SOURCE.read_text().replace(
            'Response(_MARKET_OVERVIEW_TEMPLATE, mimetype="text/html")',
            'render_template_string(_MARKET_OVERVIEW_TEMPLATE)')
        with self.assertRaisesRegex(TemplateSyntaxError, 'Missing end of comment tag'):
            create_route_app(previous).test_client().get('/gex/market-overview')


if __name__ == '__main__':
    unittest.main(verbosity=2)
