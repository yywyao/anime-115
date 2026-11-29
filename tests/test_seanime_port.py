import re
from pathlib import Path
from shutil import copyfile

from mikan115.updater import managed_path
from tests.test_workflow import Harness


class SeanimeStaticPort(Harness):
    def test_python_serves_deep_links_and_the_rsbuild_assets(self):
        root = Path(__file__).resolve().parents[1]
        html = (root / 'templates/index.html').read_bytes()
        entries = re.findall(rb'(?:src|href)="(/static/seanime/[^"]+)"', html)
        self.assertTrue(entries)
        self.assertNotIn(b'window.Mikan115', html)
        self.assertNotIn(b'/assets/mikan115-app.js', html)
        template = self.config.root / 'templates/index.html'
        template.parent.mkdir(parents=True)
        template.write_bytes(html)
        for route in ('/home', '/discover', '/detail/236', '/settings'):
            status, body, headers = self.request('GET', route, binary=True)
            self.assertEqual((status, body), (200, html))
            self.assertIn("default-src 'self'", headers['Content-Security-Policy'])
        for entry in entries:
            route = entry.decode('ascii')
            path = route.lstrip('/')
            self.assertTrue(managed_path(path), path)
            target = self.config.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            copyfile(root / path, target)
            status, body, headers = self.request('GET', route, binary=True)
            self.assertEqual(status, 200)
            self.assertEqual(body, target.read_bytes())
            self.assertIn('text/css' if route.endswith('.css') else 'javascript', headers['Content-Type'])
        for asset in (root / 'static/seanime').rglob('*'):
            if asset.is_file():
                self.assertTrue(managed_path(asset.relative_to(root).as_posix()), asset)
