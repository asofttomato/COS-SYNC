"""Release checks. All Windows mutations are replaced with in-memory doubles."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import app_config as cfg
import deploy
from safety import MARKER
from sync_runtime import save
import test_sync


class FirstRun(test_sync.Offline):
    def test_cloud_wins_and_unique_files_are_kept(self):
        for path, name in [(self.a,'local'),(self.b,'cloud')]:
            (path/('unique-'+name)).write_text(name)
            (path/'冲突.txt').write_text(name)
        alert=self.sync('blocked')
        self.assertTrue(alert['choice'])
        self.assertTrue(alert['plan'])
        self.sync('blocked',alert['plan'])
        self.assertEqual((self.a/'冲突.txt').read_text(),'local')
        self.sync(plan=alert['plan'],preference='cloud')
        for path in [self.a,self.b]:
            self.assertTrue((path/'unique-local').exists() and (path/'unique-cloud').exists())
            self.assertEqual((path/'冲突.txt').read_text(),'cloud')
        self.assertEqual(next((self.root/'Recovery').rglob('冲突.txt')).read_text(),'local')

    def test_first_choice_invalidated(self):
        (self.a/'a').write_text('x')
        (self.b/'a').write_text('y')
        alert=self.sync('blocked')
        (self.a/'a').write_text('z')
        nxt=self.sync('blocked',alert['plan'],preference='cloud')
        self.assertNotEqual(alert['plan'],nxt['plan'])
        self.assertEqual((self.a/'a').read_text(),'z')

    def test_different_case_blocks(self):
        (self.a/'a.TXT').write_text('xx')
        (self.b/'a.txt').write_text('yy')
        self.assertFalse(self.sync('blocked')['plan'])


class Migration(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory(dir=cfg.APP/'work')
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)/'install'
        self.local=self.root.parent/'local'
        self.local.mkdir()
        self.local.joinpath(MARKER).write_text('marker')
        self.old=dict(local=str(self.local),cloud=dict(bucket='example-123456',region='ap-guangzhou',prefix='sync'),
            script=str(self.root/'Apps/v2/run.py'),scheduler='windows',engine='official-bisync',release='2.1.0',
            schedule_enabled=True,app_autostart=True,sync_on_login=True,interval_minutes=240)
        self.config=self.root/'Config'
        self.scope=cfg.binding(dict(self.old,demo=False))
        self.state=self.root/'Cache'/('Bisync-'+self.scope)
        self.state.mkdir(parents=True)
        self.conf=self.config/'rclone.conf'
        save(self.config/'device.json',self.old)
        self.conf.write_text('[cos]\naccess_key_id = fake\nsecret_access_key = sample\n')
        save(self.config/'Profiles'/(self.scope+'.json'),dict(engine='official-bisync',initialized=True,binding=self.scope))
        for side in [1,2]:
            (self.state/f'test.path{side}.lst').write_text('# bisync listing v1 from test\n- 6 md5:abc - t ".rclone-sync-marker"\n')
        self.windows=Mock()

    def test_migrate_and_update(self):
        before=self.conf.read_bytes()
        self.assertEqual(deploy.activate(self.root,self.windows),'2.1.0')
        new=cfg.load(self.root)
        self.assertTrue(new['paused'])
        self.assertTrue(new['schedule_enabled'] and new['sync_on_login'] and new['app_autostart'])
        self.assertEqual(new['interval_minutes'],240)
        self.assertEqual(cfg.binding(new),self.scope)
        self.assertEqual(new['cloud'],self.old['cloud'])
        self.assertTrue((self.state/'identity.json').is_file())
        self.assertEqual(before,self.conf.read_bytes())
        with patch.object(cfg,'VERSION','3.1.1'):
            self.assertEqual(deploy.activate(self.root,self.windows),'3.1.0')
            self.assertEqual(cfg.load(self.root),{**new,'release':'3.1.1'})
        with self.assertRaises(ValueError):
            deploy.activate(self.root,self.windows)
        self.assertEqual(before,self.conf.read_bytes())

    def test_failed_activation_rolls_back(self):
        self.windows.apply.side_effect=RuntimeError('simulate registration failure')
        (self.root/'Update-Windows.cmd').write_text('original')
        with self.assertRaises(RuntimeError):
            deploy.activate(self.root,self.windows)
        self.windows.restore.assert_called_once()
        self.assertFalse((self.config/'desktop.json').exists())
        self.assertFalse((self.state/'identity.json').exists())
        self.assertFalse((self.config/'updating.json').exists())
        self.assertEqual((self.root/'Update-Windows.cmd').read_text(),'original')
        self.assertEqual(deploy.read(self.config/'device.json'),self.old)

    def test_missing_history_refused(self):
        (self.state/'test.path1.lst').unlink()
        with self.assertRaises(RuntimeError):
            deploy.activate(self.root,self.windows)
        self.windows.apply.assert_not_called()

    def test_first_install(self):
        other=self.root.parent/'clean'
        deploy.activate(other,self.windows)
        c=cfg.load(other)
        self.assertFalse(c['demo'])
        self.assertTrue(c['paused'])
        self.assertFalse(c['cloud']['bucket'])

    def test_310_upgrade_preserves_existing_shared_profile(self):
        deploy.activate(self.root,self.windows)
        old=cfg.load(self.root)
        old.update(release='3.0.0',paused=False,shared_ntfs=True)
        save(self.config/'desktop.json',old)
        before={p.name:p.read_bytes() for p in self.state.iterdir()}
        credentials=self.conf.read_bytes()
        self.assertEqual(deploy.activate(self.root,self.windows),'3.0.0')
        self.assertEqual(cfg.load(self.root),{**old,'release':'3.1.0'})
        self.assertEqual(before,{p.name:p.read_bytes() for p in self.state.iterdir()})
        self.assertEqual(credentials,self.conf.read_bytes())

    def test_uninstall_and_reinstall_keep_configuration_and_history(self):
        deploy.activate(self.root,self.windows)
        data=self.local/'important.txt'
        data.write_text('keep')
        old=cfg.load(self.root)
        save(self.config/'desktop.json',{**old,'paused':False})
        with patch.object(cfg,'ROOT',self.root),patch.object(cfg,'INSTALLED',True):
            deploy.uninstall(self.root,self.windows)
            self.windows.uninstall.assert_called_once()
        self.assertTrue((self.config/'uninstalled.json').is_file())
        self.assertEqual(data.read_text(),'keep')
        self.assertTrue((self.state/'identity.json').is_file())
        self.assertEqual(deploy.activate(self.root,self.windows),'3.1.0')
        self.assertFalse((self.config/'uninstalled.json').exists())
        self.assertEqual(cfg.load(self.root),{**old,'paused':True})
        self.assertEqual(data.read_text(),'keep')

    def test_standard_uninstall_registration(self):
        app=self.root/'test-version'
        app.mkdir()
        (app/'COS-Setup.exe').write_bytes(b'fixture')
        registry=MagicMock()
        registry.REG_SZ=1
        registry.REG_DWORD=4
        with patch.object(cfg,'APP',app),patch.object(deploy,'winreg',registry,create=True):
            deploy.Windows(self.root).register()
        self.assertEqual((self.root/deploy.UNINSTALLER).read_bytes(),b'fixture')
        values={call.args[1]:call.args[4] for call in registry.SetValueEx.call_args_list}
        self.assertEqual(values['DisplayVersion'],'3.1.0')
        self.assertEqual(values['InstallLocation'],str(self.root))
        self.assertIn('COS-Uninstall.exe',values['UninstallString'])
        self.assertIn('--uninstall',values['UninstallString'])

    def test_task_script_retargets(self):
        with patch('app_scheduler.ps') as ps,patch('app_scheduler.set_app_autostart'),patch('deploy.Windows.register'):
            deploy.Windows(self.root).apply(self.old)
            text=ps.call_args.args[0]
            self.assertIn('Set-ScheduledTask',text)
            self.assertIn('worker.py',text)
            self.assertNotIn('-Trigger ',text)
            self.assertIn('COS-SYNC.exe',text)


if __name__=='__main__':
    unittest.main(verbosity=2)


