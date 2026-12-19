"""Small local control plane. Cloud operations happen only on explicit actions or sync jobs."""
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

import app_config
import app_scheduler
from app_config import DEMO, SCRIPT, validate_local
from safety import lock_status, SHARED
import usage_store
from cos_lock import Cos
from sync_runtime import local_lock, process_alive, save
from shared_history import physical_identity


def read_json(path, default=None):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


class Control:
    def __init__(self, root):
        self.root = root
        self.child = None
        self.started = time.time()

    def state(self):
        settings = app_config.load(self.root)
        progress = read_json(self.root / 'Logs/progress.json', {})
        progress['running'] = bool(progress.get('running') and process_alive(progress.get('pid')))
        if self.child and self.child.poll() is None:
            progress['running'] = True
        if progress.get('running') and progress.get('started'):
            progress['duration'] = max(0, time.time() - progress['started'])
        scheduler = read_json(self.root / 'Cache/schedule.json', {})
        anchor = scheduler.get('anchor', time.time())
        period = settings['interval_minutes'] * 60
        next_at = anchor + max(1, int((time.time() - anchor) // period) + 1) * period
        return {'alert': read_json(self.root/'Cache/alert.json',{}), 'config': app_config.public(self.root), 'progress': progress,
                'last': read_json(self.root / 'Logs/status.json', {}), 'usage': usage_store.summary(self.root),
                'service': {'memory': usage_store.memory_bytes(), 'uptime': time.time() - self.started,
                            'root': str(self.root), 'platform': 'Windows' if os.name == "nt" else 'Linux',
                            'scheduler': 'systemd' if app_config.LINUX else 'Windows', 'next': next_at if settings['schedule_enabled'] else None}}

    def sync(self, approval="", preference=""):
        if self.state()['progress'].get('running'):
            raise ValueError('同步正在运行，请等待本次完成。')
        with local_lock(self.root):
            if self.child and self.child.poll() is None:
                raise ValueError('同步正在运行，请等待本次完成。')
            settings = app_config.load(self.root)
            if settings['paused']:
                raise ValueError('已暂停，请先恢复同步。')
            if preference not in ('','local','cloud'):
                raise ValueError('无效的冲突方向。')
            if approval and (not isinstance(approval,str) or len(approval)!=64):
                raise ValueError('无效的确认。')
            if not settings['demo'] and not app_config.public(self.root)['has_credentials']:
                raise ValueError('请先在云端设置中保存 COS 连接。')
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        with (self.root / 'Logs/launcher.log').open('ab') as log:
            self.child = subprocess.Popen([str(app_scheduler.python_windowless()), str(SCRIPT),
                '--approve', approval or '-', '--prefer',preference or '-'], stdout=log, stderr=log, creationflags=flags)
        return {'message': '已开始同步。'}

    def schedule(self, data):
        interval = data.get('interval_minutes')
        if isinstance(interval, bool) or not isinstance(interval, int) or not 5 <= interval <= 10080:
            raise ValueError('同步间隔请填写 5～10080 的整数，单位为分钟。')
        if not all(isinstance(data.get(key), bool) for key in ('schedule_enabled', 'sync_on_login')):
            raise ValueError('定时设置格式无效。')
        with local_lock(self.root):
            old = app_config.load(self.root)
            new = {**old, **{k: data[k] for k in ('interval_minutes', 'schedule_enabled', 'sync_on_login')}}
            try:
                app_scheduler.configure(self.root, new, SCRIPT)
                save(self.root / 'Config/desktop.json', new)
                save(self.root / 'Cache/schedule.json', {'anchor': time.time()})
            except Exception:
                app_scheduler.configure(self.root, old, SCRIPT)
                raise
        return {'message': '定时设置已保存，从现在开始计时。'}

    def startup(self, data):
        enabled = data.get('enabled')
        if not isinstance(enabled, bool):
            raise ValueError('自启动设置格式无效。')
        with local_lock(self.root):
            settings = app_config.load(self.root)
            app_scheduler.set_app_autostart(enabled)
            settings['app_autostart'] = enabled
            save(self.root / 'Config/desktop.json', settings)
        return {'message': '控制面板开机启动设置已保存。'}

    def local(self, data):
        value = str(data.get('local', '')).strip()
        if not value or not Path(value).is_absolute():
            raise ValueError('请填写本机的绝对目录路径。')
        path = Path(value).expanduser().resolve()
        if path == path.parent or path == self.root or path in self.root.parents or self.root in path.parents:
            raise ValueError('同步目录不能是盘符根目录，或与软件安装目录互相包含。')
        # Existing files and cloud contents are retained. A new binding gets a separate baseline.
        with local_lock(self.root):
            settings = app_config.load(self.root)
            validate_local(path, False)
            shared = data.get('shared_ntfs', settings.get('shared_ntfs', False))
            if not isinstance(shared, bool):
                raise ValueError('共享 NTFS 设置无效。')
            if (path/SHARED/'history.json').exists() and not shared:
                raise ValueError('此目录已有双系统共享历史，请保持共享模式。')
            if (Path(settings['local']).resolve() != path or shared != settings.get('shared_ntfs', False)) and data.get('confirmed') is not True:
                raise ValueError('更换目录需要确认：首次同步合并两端文件，同名冲突需选择保留哪一端。')
            if Path(value).is_symlink() or (hasattr(Path(value), 'is_junction') and Path(value).is_junction()):
                raise ValueError('请选择实际文件夹，避免链接目录。')
            if shared:
                if not path.is_dir():
                    raise ValueError('请先挂载共享 NTFS 磁盘并选择已存在的目录。')
                physical_identity(path)
            else:
                path.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=path):
                pass
            settings['sync_local'] = str(path)
            settings['shared_ntfs'] = shared
            if not settings['demo']:
                settings.update(local=str(path), paused=True)
            save(self.root / 'Config/desktop.json', settings)
        return {'message': '本地目录已保存。'+('沙盒仍使用 Sandbox/Local。' if settings['demo'] else '同步已暂停，核对后再恢复。')}

    def check_cloud(self, data, commit=False):
        with local_lock(self.root):
            cloud, content = app_config.cloud_config(self.root, data)
            old = app_config.load(self.root)
            if commit and not old.get('sync_local'):
                raise ValueError('请先保存本地同步目录。')
            if commit and cloud != old['cloud'] and data.get('confirmed') is not True:
                raise ValueError('更换云端位置需要确认，首次同步将合并新位置与本地文件。')
            fd, filename = tempfile.mkstemp(prefix='connection-', suffix='.conf', dir=self.root / 'Config')
            test = Path(filename)
            client = None
            identifier = usage_store.start(self.root)
            started = time.time()
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                    stream.write(content)
                client = Cos(test, cloud['bucket'], cloud['region'])
                client.timeout = 15
                client.checked('GET', '', parameters={'list-type': '2', 'max-keys': '1',
                    'prefix': cloud['prefix'] + '/' if cloud['prefix'] else ''})
                if commit:
                    config = self.root / 'Config/rclone.conf'
                    prior = config.read_bytes() if config.exists() else None
                    test.replace(config)
                    try:
                        save(self.root / 'Config/desktop.json', {**old, 'cloud': cloud, 'demo': False, 'local':old['sync_local'], 'paused':True})
                    except Exception:
                        if prior is None:
                            config.unlink(missing_ok=True)
                        else:
                            config.write_bytes(prior)
                        raise RuntimeError('保存设备配置失败，原云端连接已保留。') from None
                outcome, error = 'connection', ''
            except Exception as exc:
                outcome, error = 'error', str(exc)
                raise
            finally:
                test.unlink(missing_ok=True)
                usage_store.finish(self.root, identifier, {'outcome': outcome, 'error': error,
                    'duration': time.time() - started, 'requests': client.requests if client else 0})
        return {'message': 'COS 读取与列目录连接正常。' + ('已保存云端连接，当前暂停，请核对后恢复。' if commit else '尚未修改配置。') +
                '写入与删除权限将在实际同步时验证。', 'requests': client.requests}

    def advanced(self, data):
        values = {}
        for key, low, high in (('recovery_days', 1, 90), ('recovery_mib', 16, 10240), ('bandwidth_mib', 0, 1024)):
            item = data.get(key)
            if isinstance(item, bool) or not isinstance(item, (int, float)) or not low <= item <= high or (key != 'bandwidth_mib' and int(item) != item):
                raise ValueError('资源设置超出允许范围。')
            values[key] = item
        with local_lock(self.root):
            settings = app_config.load(self.root)
            save(self.root / 'Config/desktop.json', {**settings, **values})
        return {'message': '资源设置已保存，将在下次同步时生效。'}

    def logs(self):
        parts = []
        for name in ('bisync.log','launcher.log','desktop.log'):
            path = self.root / 'Logs' / name
            if path.is_file() and path.stat().st_size:
                with path.open('rb') as stream:
                    stream.seek(max(0, path.stat().st_size - 48000))
                    parts.append(name+'\n'+stream.read().decode('utf-8', errors='replace'))
        return {'text': '\n'.join(parts) or '暂无运行日志。'}

    def open_folder(self, data):
        locations = {'local': Path(app_config.load(self.root)['local']), 'recovery': self.root / 'Recovery',
                     'logs': self.root / 'Logs', 'root': self.root}
        if app_config.load(self.root)['demo']:
            locations['mock'] = DEMO/'Cloud'
        if data.get('kind') == 'local' and not app_config.load(self.root)['local']:
            raise ValueError('请先配置本地目录。')
        folder = locations.get(data.get('kind'))
        if folder is None:
            raise ValueError('未知位置。')
        if not folder.is_dir():
            raise ValueError('目录已丢失，不会自动重建。')
        if app_config.LINUX:
            subprocess.Popen(['xdg-open', str(folder)], start_new_session=True)
        else:
            os.startfile(str(folder))
        return {'message': '已打开文件夹。'}

    def manage(self, action, data):
        if action == 'lock' and self.state()['progress']['running']:
            return {'message':'本机有运行中的任务，锁会在任务结束时释放。禁止强制解锁。', 'ticket':''}
        with local_lock(self.root):
            settings = app_config.load(self.root)
            if action in ('lock','unlock'):
                if action == 'unlock' and (data.get('confirmed') is not True or not data.get('ticket')):
                    raise ValueError('请先检查锁并确认所有设备的任务均已停止。')
                result = lock_status(self.root, settings, data['ticket'] if action == 'unlock' else None)
                if action == 'unlock':
                    with (self.root/'Logs/bisync.log').open('a', encoding='utf8') as log:
                        print(time.ctime(), '人工解锁', data['ticket'][:10], result['message'], file=log)
                return result
            if action == 'seen':
                path = self.root/'Cache/alert.json'
                item = read_json(path,{})
                if item.get('id') == data.get('id') and item:
                    save(path,{**item,'seen':True})
                return {}
            if action == 'pause':
                if not settings['demo'] and (not settings.get('sync_local') or not app_config.public(self.root)['has_credentials']):
                    raise ValueError('请先保存本地目录和云端连接。')
                settings['paused'] = not settings['paused']
            else:
                raise ValueError('未知操作。')
            save(self.root/'Config/desktop.json', settings)
            return {'message':'同步已暂停。' if settings['paused'] else '已恢复，等待下次同步。'}
