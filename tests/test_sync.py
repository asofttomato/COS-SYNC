"""Offline integration tests; always use new isolated folders."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import app_config as cfg
from bridge import dispatch
from control_service import Control, read_json
from safety import lock_key, OWNER, MARKER, lock_status
from sync_runtime import save, local_lock
from worker import run


class Offline(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=cfg.APP/'work')
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)/'data'
        self.demo=Path(folder.name)/'mock'
        p=patch.object(cfg,'DEMO',self.demo)
        p.start()
        self.addCleanup(p.stop)
        cfg.bootstrap(self.root)
        self.a,self.b=self.demo/'Local',self.demo/'Cloud'
        self.control=Control(self.root)
        self.settings=cfg.load(self.root)
        self.lock=self.b/lock_key(self.settings)
        self.lock.parent.mkdir()
        self.alert=self.root/'Cache/alert.json'

    def sync(self, expected='synchronized', plan='', scheduled=False, preference=''):
        outcome=run(self.root,plan,scheduled,preference)
        self.assertEqual(outcome,expected,read_json(self.root/'Logs/status.json'))
        return read_json(self.alert,{})

    def seed(self):
        for i in range(10):
            (self.a/f'文件 {i}.txt').write_text(str(i))
        self.sync()

    def drop(self,folder,count):
        for i in range(count):
            (folder/f'文件 {i}.txt').unlink()

    def test_merge_conflict_and_recovery(self):
        for folder,text in [(self.a,'local'),(self.b,'cloud')]:
            (folder/'same.txt').write_text(text)
            (folder/text).write_text(text)
        plan=self.sync('blocked')['plan']
        self.assertTrue(plan)
        self.assertEqual((self.b/'same.txt').read_text(),'cloud')
        self.sync('blocked',plan)
        self.sync(plan=plan,preference='local')
        self.assertTrue((self.b/'local').exists() and (self.a/'cloud').exists())
        self.assertEqual((self.b/'same.txt').read_text(),'local')
        self.assertEqual(next((self.root/'Recovery').rglob('same.txt')).read_text(),'cloud')
        self.assertFalse((self.b/OWNER).exists())

    def test_one_delete_and_upload(self):
        self.seed()
        self.drop(self.a,1)
        (self.b/'new.txt').write_text('new')
        self.sync()
        self.assertFalse((self.b/'文件 0.txt').exists())
        self.assertTrue((self.a/'new.txt').is_file())

    def test_delete_requires_fresh_plan(self):
        self.seed()
        self.drop(self.a,3)
        old=self.sync('blocked')['plan']
        self.assertTrue(old)
        (self.a/'文件 5.txt').write_text('changed')
        current=self.sync('blocked',old)['plan']
        self.assertNotEqual(current,old)
        self.assertEqual(len(list(self.b.glob('*.txt'))),10)
        self.sync(plan=current)
        self.assertEqual(len(list(self.b.glob('*.txt'))),7)

    def test_cloud_loss(self):
        self.seed()
        self.drop(self.b,6)
        self.assertFalse(self.sync('blocked')['plan'])
        self.assertEqual(len(list(self.a.glob('*.txt'))),10)

    def test_empty_and_marker(self):
        self.seed()
        self.drop(self.a,10)
        self.assertFalse(self.sync('blocked')['plan'])
        (self.a/MARKER).unlink()
        self.assertIn('marker',self.sync('blocked')['message'])
        self.assertEqual(len(list(self.b.glob('*.txt'))),10)

    def test_quiet_busy_and_safe_unlock(self):
        self.lock.write_bytes(b'0'*32+b'\n')
        self.assertFalse(self.sync('busy'))
        self.assertFalse(dispatch(self.control,'lock',{})['ticket'])
        old=time.time()-7400
        os.utime(self.lock,(old,old))
        ticket=dispatch(self.control,'lock',{})['ticket']
        self.assertTrue(ticket)
        with self.assertRaises(ValueError):
            dispatch(self.control,'unlock',dict(ticket=ticket))
        self.lock.write_bytes(b'1'*32+b'\n')
        os.utime(self.lock,(old,old))
        with self.assertRaises(ValueError):
            dispatch(self.control,'unlock',dict(ticket=ticket,confirmed=True))
        self.assertTrue(self.lock.exists())
        ticket=dispatch(self.control,'lock',{})['ticket']
        dispatch(self.control,'unlock',dict(ticket=ticket,confirmed=True))
        self.assertFalse(self.lock.exists())

    def test_duplicate_owner_and_seen(self):
        self.seed()
        (self.a/OWNER).write_text('another-client')
        first=self.sync('blocked')
        dispatch(self.control,'seen',{'id':first['id']})
        self.assertTrue(self.sync('blocked')['seen'])

    def test_pause_both_paths(self):
        dispatch(self.control,'pause',{})
        self.sync('paused')
        self.sync('paused',scheduled=True)
        with self.assertRaises(ValueError):
            dispatch(self.control,'sync',{})
        dispatch(self.control,'pause',{})
        self.sync('paused',scheduled=True)
        self.sync()

    def test_local_lock(self):
        with local_lock(self.root):
            with self.assertRaises(OSError):
                dispatch(self.control,'lock',{})

    def test_dev_task_and_settings(self):
        data=dict(interval_minutes=30,schedule_enabled=True,sync_on_login=True)
        if cfg.LINUX:
            config = self.root/'xdg-config'
            with patch('app_scheduler.xdg_config', return_value=config), patch('app_scheduler.systemctl') as ctl:
                dispatch(self.control,'schedule',data)
                units = config/'systemd/user'
                self.assertIn('--scheduled', (units/'cos-sync.service').read_text())
                self.assertIn('OnActiveSec=30min', (units/'cos-sync.timer').read_text())
                ctl.assert_any_call('enable', 'cos-sync.service')
                ctl.assert_any_call('restart', 'cos-sync.timer')
        else:
            with patch('app_scheduler.ps') as ps:
                dispatch(self.control,'schedule',data)
                script=ps.call_args.args[0]
                self.assertNotIn("COS-SYNC Dev",script)
                self.assertIn("COSserver Sync",script)
                self.assertIn("--scheduled",script)
        with patch('app_scheduler.set_app_autostart') as startup:
            dispatch(self.control,'startup',{'enabled':True})
            startup.assert_called_once_with(True)
        dispatch(self.control,'advanced',dict(recovery_mib=225,recovery_days=14,bandwidth_mib=1.5))
        self.assertEqual(cfg.load(self.root)['recovery_days'],14)
        self.sync(scheduled=True)

    def test_missing_baseline(self):
        self.seed()
        next((self.root/'Cache').rglob('*.path1.lst')).unlink()
        self.assertFalse(self.sync('blocked')['plan'])

    def test_formal_paths_forbidden(self):
        for folder in [str(cfg.ROOT),str(cfg.ROOT/'Config'),'D:/',str(cfg.APP)]:
            with self.assertRaises(ValueError):
                cfg.validate_local(Path(folder),False)

    def test_network_error_is_not_high_risk(self):
        with patch('bisync_engine.Bisync.inventory',side_effect=TimeoutError('network timeout')):
            self.assertFalse(self.sync('error'))
        self.assertFalse(self.lock.exists())
        self.assertIn('network timeout',dispatch(self.control,'logs',{})['text'])


    def test_scheduled_held_until_manual_review(self):
        self.seed()
        save(self.root/'Config/desktop.json',{**self.settings,'schedule_enabled':True})
        self.drop(self.a,3)
        self.sync('blocked',scheduled=True)
        for i in (0,1):
            (self.a/f'文件 {i}.txt').write_text(str(i))
        self.sync('blocked',scheduled=True)
        self.assertEqual(len(list(self.b.glob('*.txt'))),10)
        (self.a/'文件 2.txt').write_text('2')
        self.sync()
        self.sync(scheduled=True)

    def test_disjoint_first_sync(self):
        (self.a/'a.txt').write_text('a')
        (self.b/'b.txt').write_text('b')
        alert=self.sync('blocked')
        self.assertTrue(alert['plan'])
        self.assertFalse((self.b/'a.txt').exists())
        self.sync(plan=alert['plan'])
        self.assertTrue((self.b/'a.txt').exists() and (self.a/'b.txt').exists())

    def test_legacy_lock_unknown_format(self):
        self.lock.write_bytes(b'old-unknown-client')
        os.utime(self.lock,(1,1))
        self.assertFalse(dispatch(self.control,'lock',{})['ticket'])

    def test_cos_lock_dates_without_network(self):
        with patch('safety.make_client') as make:
            client=make.return_value
            client.checked.return_value=(200,b'0'*32+b'\n')
            client.server_date='Wed, 02 Dec 2026 13:00:00 GMT'
            client.modified='Wed, 02 Dec 2026 09:00:00 GMT'
            ticket=lock_status(self.root,self.settings)['ticket']
            self.assertTrue(ticket)
            client.checked.return_value=(200,b'1'*32+b'\n')
            with self.assertRaises(ValueError):
                lock_status(self.root,self.settings,ticket)
            client.release.assert_not_called()
            client.modified=None
            self.assertFalse(lock_status(self.root,self.settings)['ticket'])

    def test_dir_replaced(self):
        self.seed()
        self.a.rename(self.demo/'old')
        self.a.mkdir()
        for name in (MARKER,OWNER):
            (self.a/name).write_bytes((self.demo/'old'/name).read_bytes())
        self.assertIn('硬盘',self.sync('blocked')['message'])

    def test_invalid_credentials_redacted(self):
        import app_config
        with patch('control_service.Cos') as mock_cos:
            with self.assertRaises(ValueError):
                self.control.check_cloud(dict(bucket='wrong!',secret='sensitive'))
            mock_cos.assert_not_called()
        self.assertNotIn('secret',app_config.public(self.root))

if __name__=='__main__':
    unittest.main(verbosity=2)


