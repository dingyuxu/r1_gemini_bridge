"""Exercise the actual browser entrypoints, including an upgrade with a stale child module."""
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from robot_view.summit import server


class StartupTest(unittest.TestCase):
    def test_browser_assets_and_no_cached_html(self):
        with TestClient(server.create_app(), base_url='http://localhost') as client:
            index = client.get('/')
            self.assertEqual(index.status_code, 200)
            self.assertEqual(index.headers['cache-control'], 'no-store')
            self.assertEqual(client.get('/index.html').text, index.text)
            self.assertNotIn('__UI_PATH__', index.text)
            prefix = re.search(r'href="(/ui/[a-f0-9]+)/main.js"', index.text)[1]
            self.assertIn(f"import('{prefix}/main.js')", index.text)
            for path in server.STATIC.iterdir():
                if path.suffix not in ('.js', '.css'):
                    continue
                with self.subTest(asset=path.name):
                    url = f'{prefix}/{path.name}'
                    if path.suffix == '.css':
                        self.assertIn(f'href="{url}"', index.text)
                    response = client.get(url)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.content, path.read_bytes())
                    self.assertIn('javascript' if path.suffix == '.js' else 'text/css', response.headers['content-type'])
            self.assertEqual(client.get(f'{prefix}/unknown.js').status_code, 404)

    def test_child_module_change_versions_entire_graph(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'summit/static'
            root.mkdir(parents=True)
            (Path(folder) / 'static/vendor').mkdir(parents=True)
            (root / 'index.html').write_text('__UI_PATH__/main.js')
            (root / 'main.js').write_text("import './game.js';")
            urls = []
            for code in ['old', 'new', 'new']:
                (root / 'game.js').write_text(code)
                with patch.object(server, 'STATIC', root), TestClient(server.create_app(), base_url='http://localhost') as c:
                    url = c.get('/').text
                    urls.append(url)
                    self.assertEqual(c.get(url.replace('main.js', 'game.js')).text, code)
            self.assertNotEqual(urls[0], urls[1])
            self.assertEqual(urls[1], urls[2])
