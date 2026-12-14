import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from tools.configure import configure


class DeploymentConfig(unittest.TestCase):
    def test_existing_runtime_directory_is_not_reassigned_on_redeployment(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);runtime=root/'runtime'/'app';runtime.mkdir(parents=True)
            old=b'APP_UID=54321\nAPP_GID=54322\nMIKAN_SETUP_TOKEN=synthetic-existing-value\n'
            (root/'.env').write_bytes(old)
            with patch('tools.configure.os.geteuid',create=True,return_value=0), patch('tools.configure.os.chown',create=True) as chown:
                configure(root)
            chown.assert_called_once_with(runtime/'library',54321,54322)
            self.assertEqual((root/'.env').read_bytes(),old)

    def test_missing_runtime_uses_existing_deployment_uid(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);(root/'.env').write_text('APP_UID="54321"\nAPP_GID=54322\n')
            with patch('tools.configure.os.geteuid',create=True,return_value=0), patch('tools.configure.os.chown',create=True) as chown:
                configure(root)
            runtime=root/'runtime'/'app'
            self.assertEqual([entry.args for entry in chown.call_args_list],[(runtime,54321,54322),(runtime/'library',54321,54322)])
