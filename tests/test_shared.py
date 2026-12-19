"""Exercise portable history with actual Rclone, simulated dual-boot mount names."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app_config as cfg
from bisync_engine import Bisync
from safety import OWNER, SHARED, Risk
from shared_history import physical_identity


@unittest.skipUnless(cfg.LINUX, 'simulated dual boot on Linux')
class Shared(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=cfg.APP/'work')
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.win_root, self.linux_root = self.base/'win-data', self.base/'linux-data'
        self.demo = self.base/'sandbox'
        self.windows_path = self.demo/'Local'
        self.linux_path = self.base/'linux mount'/'sync'
        self.linux_path.parent.mkdir()
        self.cloud = self.demo/'Cloud'
        for target, value in [('app_config.DEMO', self.demo), ('app_config.validate_local', lambda *_: None)]:
            mock = patch(target, value)
            mock.start()
            self.addCleanup(mock.stop)
        cfg.bootstrap(self.win_root)
        cfg.bootstrap(self.linux_root)
        (self.cloud/'.cosserver-control').mkdir()
        self.platform = 'windows'
        self.local = self.windows_path
        for target, callback in [
            ('shared_history.physical_identity', lambda path: {'volume':'12ab34cd', 'folder':str(path.stat().st_ino)}),
            ('shared_history.platform_member', lambda: (self.platform, self.platform+'-machine')),
            ('bisync_engine.ntfs_windows_names', lambda _: self.platform=='linux')
        ]:
            mock = patch(target, side_effect=callback)
            mock.start()
            self.addCleanup(mock.stop)

    def engine(self, shared=True):
        root = self.win_root if self.platform=='windows' else self.linux_root
        settings = {**cfg.load(root), 'local':str(self.local), 'shared_ntfs':shared}
        engine = Bisync(root,settings)
        engine.remote = ":local,encoding='Slash,Dot':"+str(self.cloud)
        return engine

    def switch(self):
        target = self.linux_path if self.platform=='windows' else self.windows_path
        self.local.rename(target)
        self.local = target
        self.platform = 'linux' if self.platform=='windows' else 'windows'

    def seed(self, shared=True):
        for n in range(8):
            (self.local/f'file{n}.txt').write_text(f'original-{n}')
        self.engine(shared).run()

    def record(self):
        return json.loads((self.local/SHARED/'history.json').read_text())

    def test_migrate_and_switch_incremental(self):
        self.seed(shared=False)
        legacy = self.engine(False).state
        self.assertTrue(list(legacy.glob('*.path1.lst')))
        with patch.object(Bisync,'initialize', side_effect=AssertionError('unexpected full resync')):
            self.engine().run()
            self.assertEqual(self.record()['generation'],1)
            self.assertTrue((self.local/OWNER).read_text().startswith('shared:'))
            self.switch()
            (self.local/'file0.txt').write_text('linux-edit')
            (self.cloud/'file1.txt').write_text('remote-edit')
            (self.cloud/'dir:with').mkdir()
            (self.cloud/'dir:with'/'cloud:file').write_text('colon')
            (self.local/'from-linux.txt').write_text('new')
            self.engine().run()
            self.assertEqual((self.cloud/'file0.txt').read_text(),'linux-edit')
            self.assertEqual((self.local/'file1.txt').read_text(),'remote-edit')
            self.assertEqual((self.local/'dir：with'/'cloud：file').read_text(),'colon')
            self.assertEqual((self.cloud/'from-linux.txt').read_text(),'new')
            self.assertEqual(self.record()['generation'],2)
            self.switch()
            (self.cloud/'file2.txt').unlink()
            with self.assertRaises(Risk) as denied:
                self.engine().run()
            self.assertTrue(denied.exception.plan)
            self.assertTrue((self.local/'file2.txt').exists())
            self.assertEqual(self.record()['generation'],2)
            self.engine().run(denied.exception.plan)
            self.assertFalse((self.local/'file2.txt').exists())
            self.assertEqual((self.local/'file0.txt').read_text(),'linux-edit')
            self.assertEqual(self.record()['generation'],3)
        self.assertEqual(set(self.record()['members']),{'windows','linux'})
        self.assertFalse((self.cloud/SHARED).exists())
        self.assertFalse((self.cloud/OWNER).exists())
        # Single-system clients cannot resume against their old Cache.
        with self.assertRaises(Risk):
            self.engine(False).run()

    def test_interrupted_handoff_freezes_history(self):
        self.seed()
        self.switch()
        (self.cloud/'new.txt').write_text('remote')
        original = Bisync.execute
        def interrupted(engine,*args,**kwargs):
            original(engine,*args,**kwargs)
            raise RuntimeError('simulated crash after changes')
        with patch.object(Bisync,'execute',interrupted):
            with self.assertRaises(RuntimeError):
                self.engine().run()
        self.assertTrue(self.record()['pending'])
        self.assertTrue((self.local/'new.txt').exists())
        self.switch()
        with self.assertRaises(Risk):
            self.engine().run()
        self.assertTrue((self.cloud/'new.txt').exists())
        self.assertEqual(self.record()['generation'],1)

    def test_directory_copy_and_corrupt_history_refused(self):
        self.seed()
        other = self.base/'copy'
        shutil.copytree(self.local, other)
        original = self.local
        self.local = other
        with self.assertRaises(Risk):
            self.engine().run()
        self.local = original
        state = self.local/SHARED/'history.json'
        data = self.record()
        data['listings'][0]['data'] = 'AAAA'
        state.write_text(json.dumps(data))
        with self.assertRaises(Risk):
            self.engine().run()
        self.assertTrue((self.cloud/'file0.txt').exists())

    def test_case_conflicts_refused_after_switch(self):
        self.seed()
        self.switch()
        (self.local/'Folder').mkdir()
        (self.local/'Folder'/'one').write_text('one')
        (self.cloud/'folder').mkdir()
        (self.cloud/'folder'/'two').write_text('two')
        with self.assertRaises(Risk):
            self.engine().run()
        self.assertFalse((self.cloud/'Folder'/'one').exists())
        self.assertFalse((self.local/'folder'/'two').exists())

    def test_rollback_history_detected_by_cloud_commit(self):
        self.seed()
        history = self.local/SHARED/'history.json'
        old = history.read_bytes()
        self.switch()
        (self.cloud/'later.txt').write_text('new')
        self.engine().run()
        self.assertEqual(self.record()['generation'],2)
        (self.local/SHARED/'history.json').write_bytes(old)
        self.switch()
        with self.assertRaisesRegex(Risk,'云端提交记录'):
            self.engine().run()
        self.assertTrue((self.cloud/'later.txt').is_file())
        self.assertTrue((self.local/'later.txt').is_file())

    def test_unapproved_deletion_during_handoff_is_not_propagated(self):
        self.seed()
        self.switch()
        review = Bisync.review
        def concurrent_delete(engine, *args):
            result = review(engine, *args)
            (self.local/'file0.txt').unlink()
            return result
        with patch.object(Bisync,'review',concurrent_delete):
            with self.assertRaises(Risk):
                self.engine().run()
        self.assertTrue((self.cloud/'file0.txt').exists())
        self.assertTrue(self.record()['pending'])

    def test_reserved_cloud_directory_is_not_silently_hidden(self):
        self.seed()
        self.switch()
        (self.cloud/SHARED).mkdir()
        (self.cloud/SHARED/'data').write_text('user file')
        with self.assertRaisesRegex(Risk,'保留目录'):
            self.engine().run()
        self.assertEqual((self.cloud/SHARED/'data').read_text(),'user file')

    def test_mount_identity(self):
        from subprocess import CompletedProcess
        result = {'filesystems':[{'fstype':'ntfs3','options':'rw,windows_names','uuid':'DEADBEEF12AB34CD'}]}
        with patch('shared_history.subprocess.run',return_value=CompletedProcess([],0,json.dumps(result),'')):
            info = physical_identity(self.local)
            self.assertEqual(info['volume'],'12ab34cd')
            self.assertEqual(info['folder'],str(self.local.stat().st_ino & ((1<<48)-1)))
            result['filesystems'][0]['options']='rw'
            with patch('shared_history.subprocess.run',return_value=CompletedProcess([],0,json.dumps(result),'')):
                with self.assertRaises(Risk):
                    physical_identity(self.local)
