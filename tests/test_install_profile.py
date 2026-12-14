import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.configure import configure, selected_storage_backend


class InstallProfileTests(unittest.TestCase):
    def configure_with_profiles(self, profiles):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {'COMPOSE_PROFILES': profiles}, clear=False):
                configure(directory)
            values={}
            for line in (Path(directory)/'.env').read_text(encoding='utf-8').splitlines():
                if '=' in line and not line.startswith('#'):
                    key,value=line.split('=',1)
                    values[key]=value
            return values

    def test_default_install_manages_alist(self):
        values=self.configure_with_profiles('')
        self.assertEqual(values['MIKAN_STORAGE_BACKEND'],'alist')
        self.assertEqual(values['ALIST_MANAGED'],'1')
        self.assertEqual(values['OPENLIST_MANAGED'],'0')

    def test_openlist_profile_selects_managed_openlist(self):
        values=self.configure_with_profiles('openlist')
        self.assertEqual(values['MIKAN_STORAGE_BACKEND'],'openlist')
        self.assertEqual(values['OPENLIST_MANAGED'],'1')
        self.assertEqual(values['ALIST_MANAGED'],'0')

    def test_openlist_profile_is_recognized_in_comma_separated_list(self):
        self.assertEqual(selected_storage_backend('metrics, openlist'),'openlist')

    def test_existing_configuration_is_not_changed_by_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            env=root/'.env'
            original='MIKAN_STORAGE_BACKEND=custom\nOPENLIST_MANAGED=0\nALIST_MANAGED=0\n'
            env.write_text(original,encoding='utf-8')
            with patch.dict(os.environ, {'COMPOSE_PROFILES':'openlist'}, clear=False):
                configure(root)
            self.assertEqual(env.read_text(encoding='utf-8'),original)


if __name__=='__main__':
    unittest.main()
