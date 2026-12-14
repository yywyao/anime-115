"""Exercise the deployment entrypoint without using a real service account."""
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest


@unittest.skipUnless(shutil.which('sh'), 'requires a POSIX shell')
class OpenListStart(unittest.TestCase):
    def test_cli_zero_without_admin_does_not_mark_initialized(self):
        script=(Path(__file__).resolve().parents[1]/'deploy/openlist-start.sh').read_text()
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            marker=root/'data'/'.mikan115-initialized'
            marker.parent.mkdir()
            (root/'start').write_bytes(script.replace('cd /opt/openlist','cd .').encode())
            binary=root/'openlist'
            binary.write_bytes(b"""#!/bin/sh
set -eu
case "$1" in
 admin)
   test "$#" -eq 1
   echo "$OPENLIST_ADMIN_PASSWORD"
   if [ "$READY" = 1 ]; then echo "Admin user's username: admin"; fi
   exit 0 ;;
 server)
   test -z "${OPENLIST_ADMIN_PASSWORD:-}"
   echo server ;;
esac
""")
            binary.chmod(0o700)
            def start(ready):
                env={**os.environ,'READY':str(ready),'OPENLIST_ADMIN_PASSWORD':'isolated-marker-test'}
                result=subprocess.run(['sh','start'],env=env,cwd=root,capture_output=True,timeout=10)
                self.assertNotIn(b'isolated-marker-test',result.stdout+result.stderr)
                return result
            self.assertNotEqual(start(0).returncode,0)
            self.assertFalse(marker.exists())
            self.assertEqual(start(1).stdout.strip(),b'server')
            self.assertTrue(marker.is_file())
            self.assertEqual(start(0).stdout.strip(),b'server')

