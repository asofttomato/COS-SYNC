"""Linux mount and Rclone filename-encoding regression tests."""
import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app_config as cfg
from bisync_engine import Bisync, ntfs_windows_names
from safety import Risk
from sync_runtime import save


@unittest.skipUnless(cfg.LINUX, 'Linux only')
class Linux(unittest.TestCase):
    def test_mount_options(self):
        for fs, options, expected in [('ntfs3','rw,windows_names',True), ('ntfs3','rw',False),
                                      ('ext4','rw,windows_names',False), ('fuseblk','rw,windows_names',True)]:
            with self.subTest(fs=fs, options=options):
                output=json.dumps({'filesystems':[{'fstype':fs,'options':options}]})
                with patch('bisync_engine.subprocess.run', return_value=subprocess.CompletedProcess([],0,output,'')) as findmnt:
                    self.assertEqual(ntfs_windows_names(Path('/mnt/data/nested folder')),expected)
                    self.assertIn('/mnt/data/nested folder',findmnt.call_args.args[0])

    def test_colon_round_trip_and_conflict_backup(self):
        for preference in ('local','cloud'):
            with self.subTest(preference=preference), tempfile.TemporaryDirectory(dir=cfg.APP/'work') as directory:
                root=Path(directory)/'data'; demo=Path(directory)/'mock'
                with patch.object(cfg,'DEMO',demo), patch('bisync_engine.ntfs_windows_names',return_value=True):
                    cfg.bootstrap(root)
                    local=demo/'Local'; cloud=demo/'Cloud'
                    (cloud/'.cosserver-control').mkdir()
                    (local/'dir：x').mkdir(); (cloud/'dir:x').mkdir()
                    (local/'dir：x'/'same：file').write_text('local')
                    (cloud/'dir:x'/'same:file').write_text('cloud')
                    (cloud/'remote:file').write_text('new')
                    def engine():
                        value=Bisync(root,cfg.load(root))
                        # Simulated COS must expose the unencoded names, even though the
                        # global local-backend flag is active for the sync folder.
                        value.remote=":local,encoding='Slash,Dot':"+str(cloud)
                        return value
                    with self.assertRaises(Risk) as caught:
                        engine().run()
                    self.assertTrue(caught.exception.choice)
                    engine().run(caught.exception.plan,preference)
                    self.assertEqual((local/'remote：file').read_text(),'new')
                    for file in (local/'dir：x'/'same：file',cloud/'dir:x'/'same:file'):
                        self.assertEqual(file.read_text(),preference)
                    backup=next((root/'Recovery').rglob('same：file'))
                    self.assertEqual(backup.read_text(),'cloud' if preference=='local' else 'local')
                    (local/'up：load').write_text('second')
                    (cloud/'down:load').write_text('third')
                    engine().run()
                    self.assertEqual((cloud/'up:load').read_text(),'second')
                    self.assertEqual((local/'down：load').read_text(),'third')
                    paths=engine().inventory(local,True)
                    self.assertIn('dir:x/same:file',paths)
                    self.assertEqual(paths['up:load']['Hashes']['md5'],hashlib.md5(b'second').hexdigest())
                # Losing the encoding option invalidates existing Rclone history.
                with patch.object(cfg,'DEMO',demo), patch('bisync_engine.ntfs_windows_names',return_value=False):
                    with self.assertRaises(Risk):
                        Bisync(root,cfg.load(root)).run()

    def test_package_owned_schedule_migrates_legacy_units(self):
        import app_scheduler as scheduler
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)/'cos-sync'
            units=Path(directory)/'config/systemd/user'
            units.mkdir(parents=True)
            service=units/'cos-sync.service'
            timer=units/'cos-sync.timer'
            service.write_text('[Unit]\nDescription=COS-SYNC cloud synchronization\n[Service]\nExecStart=/usr/bin/python3 /usr/lib/cos-sync/core/worker.py --scheduled\n')
            timer.write_text('[Unit]\nDescription=COS-SYNC periodic synchronization\n[Timer]\nUnit=cos-sync.service\n')
            settings={'interval_minutes':30,'schedule_enabled':True,'sync_on_login':True}
            with patch.object(scheduler,'APP',Path('/usr/lib/cos-sync')),patch.object(scheduler,'xdg_config',return_value=units.parents[1]),patch.object(scheduler,'systemctl') as ctl:
                scheduler.configure_linux(root,settings,root/'worker.py')
            self.assertFalse(service.exists())
            self.assertFalse(timer.exists())
            self.assertIn('OnActiveSec=30min',(units/'cos-sync.timer.d/cos-sync.conf').read_text())
            self.assertIn('XDG_DATA_HOME=',(units/'cos-sync.service.d/cos-sync.conf').read_text())
            ctl.assert_any_call('enable','cos-sync.service')
            ctl.assert_any_call('restart','cos-sync.timer')

    def test_310_upgrade_preserves_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)/'cos-sync'
            with patch.object(cfg,'ROOT',root):
                cfg.bootstrap(root)
                old={**cfg.load(root),'release':'3.0.0','shared_ntfs':True,'paused':False,'interval_minutes':30}
                save(root/'Config/desktop.json',old)
                credentials=root/'Config/rclone.conf'
                credentials.write_text('existing credentials')
                history=root/'Cache'/'retained-history'
                history.write_text('existing history')
                cfg.bootstrap(root)
                self.assertEqual(cfg.load(root),{**old,'release':'3.1.0'})
                self.assertEqual(credentials.read_text(),'existing credentials')
                self.assertEqual(history.read_text(),'existing history')
                self.assertTrue((root/'Config/desktop-3.0.0.json').is_file())

    def test_private_first_install(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)/'cos-sync'
            with patch.object(cfg,'ROOT',root):
                cfg.bootstrap(root)
                settings=cfg.load(root)
                self.assertTrue(settings['paused'])
                self.assertFalse(settings['demo'])
                self.assertEqual(settings['release'],'3.1.0')
                self.assertEqual(root.stat().st_mode & 0o777,0o700)
                self.assertEqual((root/'Config').stat().st_mode & 0o777,0o700)
                save(root/'Config/desktop.json',{**settings,'interval_minutes':30})
                cfg.bootstrap(root)
                self.assertEqual(cfg.load(root)['interval_minutes'],30)
