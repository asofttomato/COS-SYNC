"""Portable, committed Rclone history for one physical NTFS directory."""
import base64
import hashlib
import json
import os
import re
import subprocess
import tempfile
import uuid
from pathlib import Path

import app_config as cfg
from safety import OWNER, SHARED, Risk, baseline, check_identity, digest
from sync_runtime import save

ENCODING = 'Slash,LtGt,DoubleQuote,Colon,Question,Asterisk,Pipe,BackSlash,Ctl,RightSpace,RightPeriod,InvalidUtf8,Dot'
RCLONE_VERSION = '1.76.0'
FORMAT = 1


def platform_member():
    return ('linux' if cfg.LINUX else 'windows'), cfg.machine()


def redirected(path):
    return path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction())


def physical_identity(path):
    """Windows reports the low 32 bits of the NTFS serial; NTFS file IDs
    have a 48-bit MFT record number. Linux exposes that record as the inode.
    """
    if cfg.LINUX:
        result = subprocess.run(['findmnt', '--json', '--first-only', '--target', str(path),
                                 '--output', 'FSTYPE,OPTIONS,UUID'], check=True,
                                capture_output=True, text=True)
        mount = json.loads(result.stdout)['filesystems'][0]
        serial = mount.get('uuid') or ''
        if (mount['fstype'] not in ('ntfs3', 'ntfs', 'fuseblk') or
                not re.fullmatch(r'[0-9a-fA-F]{16}', serial) or
                not {'windows_names','rw'}.issubset(mount['options'].split(','))):
            raise Risk('双系统共享要求 NTFS 挂载启用 windows_names，并能读取卷序列号。')
        serial = int(serial, 16) & 0xffffffff
    else:
        if path.drive.startswith('\\\\'):
            raise Risk('双系统共享需要本机 NTFS 卷。')
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        volume = ctypes.create_unicode_buffer(32768)
        get_path = kernel.GetVolumePathNameW
        get_path.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        get_path.restype = wintypes.BOOL
        if not get_path(str(path), volume, len(volume)):
            raise ctypes.WinError(ctypes.get_last_error())
        filesystem = ctypes.create_unicode_buffer(32)
        value = wintypes.DWORD()
        get_info = kernel.GetVolumeInformationW
        get_info.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
                             ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
                             ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR, wintypes.DWORD]
        get_info.restype = wintypes.BOOL
        if not get_info(volume.value, None, 0, ctypes.byref(value), None, None,
                        filesystem, len(filesystem)):
            raise ctypes.WinError(ctypes.get_last_error())
        if filesystem.value != 'NTFS':
            raise Risk('双系统共享只支持 NTFS 同步目录。')
        serial = value.value
    inode = path.stat().st_ino & ((1 << 48) - 1)
    if not inode:
        raise Risk('无法读取 NTFS 目录身份，已阻止同步。')
    return {'volume': f'{serial:08x}', 'folder': str(inode)}


def atomic_write(path, content, directory=None):
    """Persist the pending marker before any Rclone mutation."""
    with tempfile.NamedTemporaryFile(dir=directory or path.parent, prefix='.cos-sync-tmp-', delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        if os.name == 'nt':
            import ctypes
            from ctypes import wintypes
            move = ctypes.WinDLL('kernel32', use_last_error=True).MoveFileExW
            move.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
            move.restype = wintypes.BOOL
            if not move(str(temporary), str(path), 0x1 | 0x8):
                raise ctypes.WinError(ctypes.get_last_error())
        else:
            temporary.replace(path)
            descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    finally:
        temporary.unlink(missing_ok=True)


def canonical(info):
    """Rclone 1.76 bilib.SessionName component, using its own backend info."""
    name, root = info['Name'], info['Root']
    if name == 'local':
        if os.name == 'nt':
            root = root.replace('/', '\\').removeprefix('\\\\?\\')
    else:
        root = name + ':' + root
    result = re.sub(r'[\s\\/:?*]', '_', root.strip('\\/'), flags=re.ASCII)
    opening, closing = result.find('{'), result.find('}')
    return result[:opening]+result[closing+1:] if 0 <= opening < closing else result


def session_name(engine):
    parts = []
    for path in (engine.local, engine.remote):
        info = json.loads(engine.command('rc', '--loopback', 'operations/fsinfo', 'fs='+str(path)))
        parts.append(canonical(info))
    return '..'.join(parts)


def listing_pair(state):
    data = []
    for side in (1, 2):
        baseline(state, side)
        path, = state.glob(f'*.path{side}.lst')
        if redirected(path):
            raise Risk('共享历史清单被重定向。')
        raw = path.read_bytes()
        data.append({'data': base64.b64encode(raw).decode('ascii'),
                     'sha256': hashlib.sha256(raw).hexdigest()})
    return data


class SharedHistory:
    def __init__(self, engine):
        self.engine = engine
        self.local = engine.local
        self.directory = self.local/SHARED
        self.file = self.directory/'history.json'
        self.owner_path = self.local/OWNER
        self.physical = physical_identity(self.local)
        self.platform, self.machine = platform_member()
        self.cloud = digest('demo' if engine.demo else engine.settings['cloud'])
        self.record = None
        self.previous = None
        self.migrating = False
        self.original_owner = None
        self.original_history = None

    def check_paths(self):
        for path in (self.directory, self.directory/'Cache', self.directory/'Cache/journal.lock', self.file, self.owner_path):
            if redirected(path):
                raise Risk('共享同步目录的控制文件被重定向。')
        if self.directory.exists() and not self.directory.is_dir():
            raise Risk('共享同步历史目录与本地文件重名。')
        if self.directory.is_dir():
            allowed = {'Cache', 'history.json'}
            if any(p.name not in allowed for p in self.directory.iterdir()):
                raise Risk('共享同步历史目录存在未知文件或未完成写入，请先核实。')
            cache = self.directory/'Cache'
            if cache.exists() and (not cache.is_dir() or any(p.name != 'journal.lock' for p in cache.iterdir())):
                raise Risk('共享同步控制目录存在未知文件。')

    def validate_location(self):
        try:
            cfg.validate_local(self.local, self.engine.demo)
        except ValueError as exc:
            raise Risk(str(exc)) from exc
        if not self.local.is_dir() or self.local.resolve() != self.local:
            raise Risk('共享 NTFS 同步目录缺失或被重定向。')
        if physical_identity(self.local) != self.physical:
            raise Risk('共享 NTFS 磁盘或目录身份已变化。')
        self.check_paths()

    def load(self):
        self.validate_location()
        owner = self.owner_path.read_text(encoding='utf-8') if self.owner_path.is_file() else ''
        self.original_owner = owner
        if self.file.exists():
            try:
                self.original_history = self.file.read_bytes()
                record = json.loads(self.original_history)
                if (record['format'] != FORMAT or record['rclone'] != RCLONE_VERSION or
                        record['encoding'] != ENCODING or
                        not re.fullmatch(r'[a-f0-9]{32}', record['id']) or
                        record['physical'] != self.physical or record['cloud'] != self.cloud or
                        owner != 'shared:'+record['id'] or
                        type(record['generation']) is not int or record['generation'] < 0 or
                        record['last'] not in record['members'] or
                        set(record['members']) - {'windows','linux'}):
                    raise ValueError()
                if record['pending'] is not False:
                    working = record.get('working', {})
                    raise Risk('上次共享同步未完成，已冻结历史。请检查两端与恢复副本。' +
                               f" 原系统：{working.get('platform','未知')}，工作目录：{working.get('folder','未知')}。")
                if record['generation'] < 1:
                    raise ValueError()
                if self.platform in record['members'] and record['members'][self.platform] != self.machine:
                    raise Risk('此共享目录已绑定另一台同系统设备。')
                if len(record['listings']) != 2:
                    raise ValueError()
            except (ValueError, KeyError, TypeError) as exc:
                raise Risk('共享同步历史、云端绑定或 NTFS 归属校验失败。') from exc
            self.record = record
            self.check_anchor(self.original_history)
            self.previous = record['listings']
            self.engine.shared_handoff = record['last'] != self.platform or self.platform not in record['members']
            self.engine.shared_generation = [record['id'], record['generation']]
            return

        # Only the owner of an existing single-system baseline may migrate it.
        if owner.startswith('shared:'):
            raise Risk('共享同步历史已丢失，禁止自动重新合并。')
        check_identity(self.engine)
        if self.engine.status_file.exists():
            if any(self.engine.state.glob('*.lck')) or any(self.engine.state.glob('*.lst-new')) or any(self.engine.state.glob('*.lst-err')):
                raise Risk('原同步历史存在未完成任务，禁止迁移。')
            self.previous = listing_pair(self.engine.state)
            self.migrating = True
            self.engine.shared_handoff = True
            self.engine.encoding_migration = self.platform == 'linux'
        elif owner:
            raise Risk('原归属标记存在但缺少历史，禁止自动启用共享。')
        self.record = dict(format=FORMAT, rclone=RCLONE_VERSION, encoding=ENCODING,
                           id=uuid.uuid4().hex, physical=self.physical, cloud=self.cloud,
                           generation=0, pending=False, members={}, last=self.platform,
                           listings=self.previous or [])
        # A fresh first-run confirmation must remain stable across attempts.
        self.engine.shared_generation = ['migration', [item['sha256'] for item in self.previous]] if self.migrating else ['new', 0]

    def stage(self, state):
        self.engine.state = state
        self.engine.status_file = state/'identity.json'
        self.base = session_name(self.engine)
        if not self.previous:
            return
        try:
            for side, item in enumerate(self.previous, 1):
                raw = base64.b64decode(item['data'], validate=True)
                if hashlib.sha256(raw).hexdigest() != item['sha256']:
                    raise ValueError()
                (state/f'{self.base}.path{side}.lst').write_bytes(raw)
                names = baseline(state, side)
                if any(name.split('/')[0].casefold() == SHARED for name in names):
                    raise Risk('原历史包含保留的共享控制路径，先在原模式下整理该路径。')
        except (ValueError, KeyError, TypeError) as exc:
            raise Risk('共享同步历史校验失败。') from exc
        save(self.engine.status_file, {'shared': True})

    def begin(self):
        self.validate_location()
        owner = self.owner_path.read_text(encoding='utf-8') if self.owner_path.is_file() else ''
        current = self.file.read_bytes() if self.file.is_file() else None
        if owner != self.original_owner or current != self.original_history:
            raise Risk('共享归属或历史在检查期间发生变化。')
        record = self.record
        record['members'][self.platform] = self.machine
        record['pending'] = True
        record['working'] = {'platform':self.platform, 'folder':self.engine.state.name}
        self.write_record()
        if owner != 'shared:'+record['id']:
            atomic_write(self.owner_path, ('shared:'+record['id']).encode('ascii'), self.directory)

    def commit(self):
        self.validate_location()
        if self.owner_path.read_text(encoding='utf-8') != 'shared:'+self.record['id']:
            raise Risk('共享同步标记已变化，历史保持冻结。')
        for side in (1, 2):
            if not (self.engine.state/f'{self.base}.path{side}.lst').is_file():
                raise Risk('Rclone 没有写入预期的共享清单，历史保持冻结。')
        if any(self.engine.state.glob('*.lck')) or any(self.engine.state.glob('*.lst-new')) or any(self.engine.state.glob('*.lst-err')):
            raise Risk('Rclone 工作清单尚未完成，历史保持冻结。')
        self.record['listings'] = listing_pair(self.engine.state)
        self.record['generation'] += 1
        self.record['last'] = self.platform
        self.record['pending'] = False
        self.record.pop('working', None)
        self.write_record()

    def anchor_key(self):
        return self.engine.control_prefix+'/shared-'+self.record['id']+'.json'

    def anchor(self, content):
        return {'id': self.record['id'], 'generation': self.record['generation'],
                'pending': self.record['pending'], 'sha256': hashlib.sha256(content).hexdigest()}

    def check_anchor(self, content):
        status, body = self.engine.cos.checked('GET', self.anchor_key(), allowed=(200,404))
        try:
            matched = status == 200 and json.loads(body) == self.anchor(content)
        except (ValueError, TypeError):
            matched = False
        if not matched:
            raise Risk('本地共享历史与云端提交记录不一致，禁止使用可能过期的历史。')

    def write_record(self):
        content = json.dumps(self.record, ensure_ascii=False).encode('utf-8')
        atomic_write(self.file, content)
        # The cloud lock covers this commit record as well as the actual sync.
        # A crash between the two writes makes both operating systems fail closed.
        data = json.dumps(self.anchor(content), separators=(',', ':')).encode('utf-8')
        self.engine.cos.checked('PUT', self.anchor_key(), data=data)
