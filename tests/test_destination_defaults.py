from mikan115.errors import AppError
from mikan115.library_paths import register_root
from mikan115.pan115 import Pan115
from mikan115.workflow import Workflow
from tests.mock_services import COOKIE, HASH
from tests.test_workflow import Harness


class DestinationDefaults(Harness):
    def setUp(self):
        super().setUp()
        original_factory=self.app.workflow.pan_factory
        state=self.state
        def factory(cookie):
            pan=original_factory(cookie)
            def directory_info(cid):
                cid=Pan115.folder_id(cid,allow_root=True)
                if cid not in state.folders:raise AppError('FOLDER_SCOPE_MISMATCH','missing',409)
                chain=[];current=cid
                while current is not None:
                    row=state.folders[current];chain.append({'id':current,'name':row['name']});current=row['parent']
                return {'id':cid,'name':state.folders[cid]['name'],'parent_id':state.folders[cid]['parent'],
                        'ancestors':list(reversed(chain))}
            pan.directory_info=directory_info
            return pan
        self.app.workflow.pan_factory=factory
        self.bind()
        self.binding=self.store.binding()
        self.cloud_a=self.state.mkdir(self.binding['root_cid'],'媒体甲')
        self.cloud_b=self.state.mkdir(self.binding['root_cid'],'媒体乙')
        self.app.layout.approve_directory(self.cloud_a)
        self.app.layout.approve_directory(self.cloud_b)
        self.vps_a=register_root(self.app.library,'媒体甲',create=True,default=True)
        self.vps_b=register_root(self.app.library,'媒体乙',create=True,default=False)

    def create_direct(self,letter,*,work=True,naming=None):
        return self.app.workflow.create(self.user,'magnet:?xt=urn:btih:'+letter*40,
            title='测试资源',work_id='236' if work else '',naming=naming)

    def test_approved_cloud_default_can_switch_and_reset_to_binding_root(self):
        self.assertEqual(self.app.workflow.get_default_directory(),
                         {'id':self.binding['root_cid'],'name':self.binding['root_name'],'is_root':True})
        self.assertEqual(self.app.workflow.set_default_directory(self.cloud_a),
                         {'id':self.cloud_a,'name':'媒体甲','is_root':False})
        self.assertEqual(self.app.workflow.get_default_directory()['id'],self.cloud_a)
        with self.assertRaises(AppError):self.app.workflow.set_default_directory(self.state.mkdir('0','外部目录'))
        self.assertEqual(self.app.workflow.set_default_directory(None)['id'],self.binding['root_cid'])

    def test_transfer_without_naming_snapshots_both_targets_and_new_defaults(self):
        self.app.workflow.set_default_directory(self.cloud_a)
        first=self.create_direct('a',work=False)
        first_snapshot=self.store.one('SELECT * FROM transfer_destination_defaults WHERE transfer_id=?',(first['id'],))
        self.assertEqual(first_snapshot['cloud_directory_id'],self.cloud_a)
        self.assertEqual(first_snapshot['vps_root_id'],self.vps_a['id'])

        self.app.workflow.set_default_directory(self.cloud_b)
        register_root(self.app.library,'媒体乙',create=False,default=True)
        second=self.create_direct('b',work=False)
        second_snapshot=self.store.one('SELECT * FROM transfer_destination_defaults WHERE transfer_id=?',(second['id'],))
        self.assertEqual(second_snapshot['cloud_directory_id'],self.cloud_b)
        self.assertEqual(second_snapshot['vps_root_id'],self.vps_b['id'])
        self.assertEqual(first_snapshot['cloud_directory_id'],self.cloud_a)
        self.assertEqual(first_snapshot['vps_root_id'],self.vps_a['id'])

    def test_explicit_rule_targets_override_defaults_and_invalid_targets_fail_closed(self):
        self.app.workflow.set_default_directory(self.cloud_a)
        result=self.create_direct('c',naming={'work_id':'236','rules':{},
            'cloud_directory_id':self.cloud_b,'vps_root_id':self.vps_b['id']})
        snapshot=self.store.one('SELECT * FROM transfer_destination_defaults WHERE transfer_id=?',(result['id'],))
        self.assertEqual(snapshot['cloud_directory_id'],self.cloud_b)
        self.assertEqual(snapshot['vps_root_id'],self.vps_b['id'])
        with self.assertRaises(AppError):
            self.create_direct('d',naming={'work_id':'236','rules':{},'cloud_directory_id':'999999'})
        with self.assertRaises(AppError):
            self.create_direct('e',naming={'work_id':'236','rules':{},'vps_root_id':'f'*32})

    def test_same_series_publishes_to_each_selected_root_without_retargeting_old_layout(self):
        self.app.catalog.work=lambda *args,**kwargs:{'title':'测试系列','series_title':'测试系列','mikan_id':'236',
            'tmdb_id':77,'tmdb_season':1,'tmdb_mapping':{'status':'linked','type':'tv','id':77,'season':1},'episodes':[]}
        self.app.workflow.set_default_directory(self.cloud_a)
        first=self.create_direct('f',naming={'work_id':'236','rules':{}})
        pan=self.app.workflow.pan_factory(COOKIE)
        binding,_=self.app.workflow.scope()
        first_row=self.app.layout.prepare(self.store.one('SELECT * FROM transfers WHERE id=?',(first['id'],)),pan,binding)
        self.app.workflow.set_default_directory(self.cloud_b)
        second=self.create_direct('1',naming={'work_id':'236','rules':{}})
        binding,_=self.app.workflow.scope()
        second_row=self.app.layout.prepare(self.store.one('SELECT * FROM transfers WHERE id=?',(second['id'],)),pan,binding)
        self.assertEqual(first_row['parent_cid'],self.cloud_a)
        self.assertEqual(second_row['parent_cid'],self.cloud_b)
        self.assertNotEqual(first_row['series_key'],second_row['series_key'])
        self.assertEqual(self.app.layout.row(first['id'])['parent_cid'],self.cloud_a)

    def test_staging_and_scope_are_pinned_across_switch(self):
        for cid,letter in [(self.cloud_a,'d'),(self.cloud_b,'e')]:
            self.app.workflow.set_default_directory(cid)
            task=self.create_direct(letter,work=False)
            stored=self.store.one('SELECT * FROM transfers WHERE id=?',(task['id'],))
            self.assertEqual(self.state.folders[stored['task_cid']]['parent'],cid)
            self.assertEqual(stored['task_path'],self.binding['mount_path']+'/'+self.state.folders[cid]['name']+'/'+letter*40)
            self.app.workflow.set_default_directory(None)
            self.app.workflow.scope(stored)

    def test_upgrade_freezes_legacy_transfer_at_the_old_default(self):
        self.app.workflow.set_default_directory(self.cloud_a)
        register_root(self.app.library,'媒体甲',create=False,default=True)
        result=self.create_direct('2',work=False)
        with self.store.transaction() as db:
            db.execute('DELETE FROM transfer_destination_defaults WHERE transfer_id=?',(result['id'],))
            db.execute("DELETE FROM settings WHERE key='destination_defaults_migrated'")
            db.execute("DELETE FROM settings WHERE key='destination_defaults_migration_pending'")
        Workflow(self.store,self.config,self.alist,pan_factory=self.app.workflow.pan_factory)
        self.app.workflow.set_default_directory(self.cloud_b)
        register_root(self.app.library,'媒体乙',create=False,default=True)
        frozen=self.store.one('SELECT * FROM transfer_destination_defaults WHERE transfer_id=?',(result['id'],))
        self.assertEqual(frozen['cloud_directory_id'],self.cloud_a)
        self.assertEqual(frozen['vps_root_id'],self.vps_a['id'])


if __name__=='__main__':
    import unittest
    unittest.main()
