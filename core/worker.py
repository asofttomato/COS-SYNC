"""Single sync entry point for the scheduler and the desktop client."""
import argparse
import json
import os
import sys
import subprocess
import time

import app_config as cfg
import usage_store
from bisync_engine import Bisync
from safety import Risk, digest
from sync_runtime import local_lock, save


def run(root, approval='', scheduled=False, preference=''):
    with local_lock(root):
        settings = cfg.load(root)
        if settings['paused'] or scheduled and not (settings['sync_on_login'] or settings['schedule_enabled']):
            return 'paused'
        binding = cfg.binding(settings)
        path = root/'Cache/alert.json'
        previous = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        if scheduled and previous.get('binding') == binding:
            # An unattended retry must never silently approve a smaller deletion.
            return 'blocked'
        started = time.time()
        record = usage_store.start(root)
        engine = None
        status = dict(binding=binding, outcome='error')
        try:
            if approval and (approval != previous.get('plan') or previous.get('binding') != binding):
                raise ValueError('确认已失效。请重新检查。')
            engine = Bisync(root, settings)
            engine.run(approval, preference)
            status['outcome'] = engine.outcome
            if engine.outcome == 'synchronized':
                save(path, {})
        except Risk as exc:
            fingerprint = digest([binding, str(exc), exc.details, exc.plan])
            seen = previous.get('id') == fingerprint and previous.get('seen', False)
            save(path, dict(id=fingerprint, binding=binding, message=str(exc), plan=exc.plan,
                            details=exc.details, choice=exc.choice, seen=seen))
            status.update(outcome='blocked', error=str(exc))
            if not seen and root == cfg.ROOT:
                if cfg.LINUX and (cfg.APP/'desktop/linux/client.py').is_file() and (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
                    try:
                        subprocess.Popen([sys.executable, str(cfg.APP/'desktop/linux/client.py'), '--tray'], start_new_session=True)
                    except OSError:
                        pass
                elif not cfg.LINUX and (cfg.APP/'COS-SYNC.exe').exists():
                    subprocess.Popen([str(cfg.APP/'COS-SYNC.exe'),'--tray'])
        except Exception as exc:
            status['error'] = str(exc)
        finally:
            if engine:
                status.update(engine.metrics, requests=sum(engine.requests.values())+engine.cos.requests)
            status.update(completed=time.strftime('%Y-%m-%d %H:%M:%S'), duration=time.time()-started)
            usage_store.finish(root, record, status)
            usage_store.progress(root, {**status, 'running':False, 'started':started})
            save(root/'Logs/status.json', status)
            with (root/'Logs/bisync.log').open('a', encoding='utf-8') as stream:
                print(json.dumps(status, ensure_ascii=False), file=stream)
        return status['outcome']


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--scheduled', action='store_true')
    parser.add_argument('--approve', default='-')
    parser.add_argument('--prefer',choices=['local','cloud','-'],default='-')
    args = parser.parse_args()
    if not cfg.INSTALLED:
        raise SystemExit('请通过安装助手部署正式版。')
    try:
        if cfg.LINUX:
            cfg.bootstrap(cfg.ROOT)
        result = run(cfg.ROOT, '' if args.approve == '-' else args.approve, args.scheduled, args.prefer if args.prefer != "-" else "")
    except Exception as exc:
        with (cfg.ROOT/'Logs/launcher.log').open('a', encoding='utf-8') as log:
            print(time.ctime(), str(exc), file=log)
        raise SystemExit(1)
    raise SystemExit(1 if result in ('error', 'blocked') else 0)
