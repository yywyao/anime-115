"""Existing-folder selection uses account IDs, never claims private media."""
import copy
from dataclasses import replace
import json
import unittest
from unittest.mock import patch

from mikan115.errors import AppError
from mikan115.openlist import OpenList
from mikan115.pan115 import Pan115,Pan115RateLimit
from tests.mock_services import COOKIE,HASH
from tests.test_workflow import Harness


class DirectoryProtocol(unittest.TestCase):
    def pan(self,payload):
        class Response:
            def json(self,*args,**kwargs):return payload
        return Pan115(COOKIE,Response())

    def test_complete_breadcrumb_and_numeric_root(self):
        payload={'state':True,'cid':'12','path':[{'cid':0,'name':'root'},{'cid':11,'name':'私有'},{'cid':12,'name':'动画'}]}
        self.assertEqual(self.pan(payload).directory_info('12'),{'id':'12','name':'动画','parent_id':'11',
                         'ancestors':[{'id':'0','name':'root'},{'id':'11','name':'私有'},{'id':'12','name':'动画'}]})
        self.assertEqual(self.pan({'state':True,'cid':0}).directory_info('0')['id'],'0')

    def test_incomplete_wrong_or_unsafe_breadcrumb_is_rejected(self):
        for crumbs in ([{'cid':'12','name':'动画'}],['bad'],[{'cid':0},{'cid':'12','name':'../bad'}],
                       [{'cid':0},{'cid':'12','name':'动画'},{'cid':'12','name':'动画'}],
                       [{'cid':0},{'cid':'13','name':'动画'}]):
            with self.subTest(crumbs=crumbs),self.assertRaises(AppError):
                self.pan({'state':True,'cid':'12','path':crumbs}).directory_info('12')

    def test_invalid_identifiers_are_rejected(self):
        for cid in ('../1','1/2','0',0,True,None,'1'*25):
            with self.subTest(cid=cid),self.assertRaises(AppError):Pan115.folder_id(cid)


class SelectedCloudRoot(Harness):
    def setUp(self):
        super().setUp()
        original_factory=self.pan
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
        self.workflow=self.app.workflow

    def verified(self):self.workflow.verify_cookie(COOKIE)

    def cloud_mutations(self):
        return [call for call in self.state.calls if call[0]=='POST' and call[1].startswith('/115-web/')]

    def select(self,cid):
        self.verified()
        return self.workflow.configure_directory(directory_id=cid)

    def test_browse_is_read_only_folders_only_and_requires_verified_account(self):
        with self.assertRaises(AppError):self.workflow.browse_directories()
        self.verified()
        self.state.files['0']=[{'name':'private.txt','fid':'17','size':12}]
        result=self.workflow.browse_directories()
        self.assertEqual(result,{'parent_id':'0','items':[{'id':'1','name':'DailyFiles'}]})
        self.assertNotIn('UID',json.dumps(result));self.assertFalse(self.cloud_mutations())
        self.state.expired=True
        with self.assertRaises(AppError):self.workflow.browse_directories()

    def test_browse_rejects_malformed_ambiguous_or_unsafe_folder_data(self):
        self.verified();pan=self.workflow.pan_factory(COOKIE)
        for rows in (['bad'],[{'cid':'1','n':'safe'},{'cid':'1','n':'duplicate'}],[{'cid':'1','n':'../private'}]):
            with self.subTest(rows=rows),patch.object(pan,'list_files',return_value=rows),patch.object(self.workflow,'_verified_pan',return_value=(pan,{'uid':'501'})):
                with self.assertRaises(AppError):self.workflow.browse_directories()

    def test_invalid_selection_does_not_mutate_cloud(self):
        self.verified()
        for kwargs in ({'directory_id':'0'},{'directory_id':True},{'directory_id':'../1'},
                       {'name':'../private','create':True},{'create':'yes'},{'directory_id':'1','create':True}):
            with self.subTest(kwargs=kwargs),self.assertRaises(AppError):self.workflow.configure_directory(**kwargs)
        self.assertFalse(self.cloud_mutations());self.assertFalse(self.state.storages)

    def test_select_existing_nested_root_preserves_contents_and_restart(self):
        selected=self.state.mkdir('1','动画');self.state.files[selected]=[{'name':'private.mp4','size':8,'fid':'777'}]
        before=copy.deepcopy((self.state.folders,self.state.files))
        result=self.select(selected)
        self.assertTrue(result['ready']);self.assertEqual(result['directory_id'],selected)
        self.assertEqual(result['directory_mode'],'existing')
        self.assertEqual((self.state.folders,self.state.files),before);self.assertFalse(self.cloud_mutations())
        self.workflow.scope()
        # Same durable selection and CID are retained when startup rebinds.
        self.workflow.bind()
        self.assertEqual(self.store.binding()['root_cid'],selected)
        self.assertEqual((self.state.folders,self.state.files),before)

    def test_target_directory_descendant_root_and_outside_root(self):
        selected=self.state.mkdir('1','动画');child=self.state.mkdir(selected,'系列');season=self.state.mkdir(child,'Season 02')
        self.select(selected);binding,pan=self.workflow.scope()
        self.assertEqual(self.workflow.target_directory(pan,binding,selected),{'id':selected,'path':''})
        self.assertEqual(self.workflow.target_directory(pan,binding,season),{'id':season,'path':'系列/Season 02'})
        with self.assertRaises(AppError) as caught:self.workflow.target_directory(pan,binding,'1')
        self.assertEqual(caught.exception.code,'TARGET_OUTSIDE_ROOT')
        self.state.folders[child]['parent']='1'
        with self.assertRaises(AppError):self.workflow.target_directory(pan,binding,season)

    def test_selected_root_reuses_created_task_folder_after_verification_is_throttled(self):
        self.select(self.state.mkdir('1','动画'))
        verify=Pan115.verify_child

        def throttle_task_folder(pan,parent,child,name):
            if name==HASH:
                raise Pan115RateLimit(120)
            return verify(pan,parent,child,name)

        with patch.object(Pan115,'verify_child',throttle_task_folder):
            task=self.create()
        self.assertEqual(task['state'],'NEW')
        saved=self.store.one('SELECT task_cid FROM transfers WHERE id=?',(task['id'],))['task_cid']
        self.assertTrue(saved)
        self.assertEqual(self.state.submit_count,0)
        self.workflow.update(task['id'],next_poll_at=0)
        self.workflow.tick()
        self.assertEqual(self.state.submit_count,1)
        self.assertEqual(self.store.one('SELECT task_cid FROM transfers WHERE id=?',(task['id'],))['task_cid'],saved)

    def test_external_rename_requires_explicit_reselection_and_never_renames(self):
        selected=self.state.mkdir('1','动画');self.select(selected)
        self.state.folders[selected]['name']='动画新名'
        with self.assertRaises(AppError):self.workflow.scope()
        self.assertTrue(self.workflow.configure_directory(directory_id=selected)['ready'])
        self.assertEqual(self.store.binding()['root_name'],'动画新名')
        with self.assertRaises(AppError) as caught:self.workflow.configure_directory('另一个名称')
        self.assertEqual(caught.exception.code,'EXISTING_FOLDER_RESELECT')
        self.assertEqual(self.state.folders[selected]['name'],'动画新名');self.assertFalse(self.cloud_mutations())

    def test_switch_without_tasks_keeps_prior_private_contents(self):
        first=self.state.mkdir('0','原目录');second=self.state.mkdir('1','新目录')
        self.state.files[first]=[{'name':'private.mp4','size':8,'fid':'777'}]
        self.select(first);before=copy.deepcopy((self.state.folders,self.state.files))
        self.workflow.configure_directory(directory_id=second)
        self.assertEqual(self.store.binding()['root_cid'],second)
        self.assertEqual((self.state.folders,self.state.files),before)

    def test_switch_preserves_verified_task_root_and_rejects_drift(self):
        selected=self.state.mkdir('0','动画');other=self.state.mkdir('0','其他');self.select(selected)
        with self.store.transaction() as db:
            db.execute("INSERT INTO transfers(id,account_uid,infohash,magnet,title,state,created_at,updated_at) VALUES('fixture','501',?,'','','FAILED',1,1)",(HASH,))
        task=self.store.one("SELECT * FROM transfers WHERE id='fixture'")
        self.workflow.configure_directory(directory_id=other)
        self.assertEqual(self.workflow.scope()[0]['root_cid'],other)
        self.assertEqual(self.workflow.scope(task)[0]['root_cid'],selected)
        self.state.folders[selected]['name']='changed'
        with self.assertRaises(AppError):self.workflow.scope(task)
        self.assertEqual(self.workflow.scope()[0]['root_cid'],other)

    def test_create_requires_explicit_selection_of_existing_root(self):
        selected=self.state.mkdir('0','已有');self.state.files[selected]=[{'name':'private.mp4','fid':'777','size':8}]
        self.verified()
        with self.assertRaises(AppError) as caught:self.workflow.configure_directory('已有',create=True)
        self.assertEqual(caught.exception.code,'DEDICATED_FOLDER_ALREADY_EXISTS')
        self.workflow.configure_directory(directory_id=selected)
        self.assertEqual(self.store.binding()['root_cid'],selected);self.assertFalse(self.cloud_mutations())
        self.workflow.configure_directory('新建',create=True)
        self.assertNotEqual(self.store.binding()['root_cid'],selected)
        self.assertEqual(self.state.folders[selected]['name'],'已有')
        self.assertEqual([c[1] for c in self.cloud_mutations()],['/115-web/files/add'])

    def test_failed_switch_keeps_old_binding_and_retry_reuses_staged_mount(self):
        first=self.state.mkdir('0','原目录');second=self.state.mkdir('1','其他目录')
        self.select(first);active=self.store.binding();self.assertTrue(active['ready'])
        read=self.workflow.alist.list_files
        def rejected(path):
            if path!=active['mount_path']:raise AppError('ALIST_UNAVAILABLE','test mount cannot read')
            return read(path)
        with patch.object(self.workflow.alist,'list_files',side_effect=rejected),self.assertRaises(AppError):
            self.workflow.configure_directory(directory_id=second)
        self.assertEqual(self.workflow.scope()[0]['root_cid'],first)
        staged=len(self.state.storages)
        self.workflow.configure_directory(directory_id=second)
        self.assertEqual(len(self.state.storages),staged)
        self.workflow.configure_directory(directory_id=first)
        self.assertEqual(len(self.state.storages),staged)
        self.assertEqual(self.store.binding()['storage_id'],active['storage_id'])

    def test_existing_hash_folder_is_not_adopted_as_task_staging(self):
        selected=self.state.mkdir('0','已有');private=self.state.mkdir(selected,HASH)
        self.state.files[private]=[{'name':'private.mp4','fid':'777','size':8}]
        self.select(selected);before=copy.deepcopy((self.state.folders,self.state.files))
        task=self.workflow.create(self.user,'magnet:?xt=urn:btih:'+HASH)
        self.assertEqual(task['error_code'],'TASK_FOLDER_CONFLICT')
        self.assertEqual((self.state.folders,self.state.files),before);self.assertEqual(self.state.submit_count,0)

    def test_openlist_reuses_same_existing_cloud_contract(self):
        self.workflow.alist=OpenList(replace(self.config,openlist_url=self.mock.base,
                  openlist_password='artificial-alist-password',openlist_managed=True),self.store,self.alist.http)
        selected=self.state.mkdir('1','动画');self.select(selected)
        self.workflow.scope()
        binding=self.store.binding();storage=self.state.storages[binding['storage_id']]
        self.assertEqual(json.loads(storage['addition'])['root_folder_id'],selected)
        self.assertTrue(storage['remark'].endswith(':openlist'))
        self.assertFalse(self.cloud_mutations())

    def test_legacy_name_only_still_creates_dedicated_root(self):
        self.verified();self.workflow.configure_directory('独立动画')
        binding=self.store.binding();self.assertEqual(self.state.folders[binding['root_cid']],{'name':'独立动画','parent':'0'})
        self.assertFalse(self.store.setting('cloud_root_selection'))


if __name__=='__main__':unittest.main()
