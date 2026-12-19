"""Safety checks run under journal.lock for both scheduled and interactive workers."""
import ast
import hashlib
import json
import math
import re
import time
from email.utils import parsedate_to_datetime

import app_config as cfg
from cos_lock import Cos, CONTROL

MARKER = '.rclone-sync-marker'
OWNER = '.cos-sync-owner'
SHARED = '.cos-sync-state'
MIN_LOCK_SECONDS = 2 * 3600


class Risk(RuntimeError):
    def __init__(self, message, plan='', details='', choice=False):
        self.choice = choice
        super().__init__(message)
        self.plan, self.details = plan, details


def digest(obj):
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class Sandbox:
    """Local equivalent of COS metadata operations. Never constructs a network client."""
    requests = 0

    def __init__(self):
        self.cloud = cfg.DEMO / 'Cloud'

    def checked(self, method, key, allowed=(), data=None):
        if key != MARKER and not re.fullmatch(re.escape(CONTROL)+r'/shared-[a-f0-9]{32}\.json', key):
            raise ValueError('无效的沙盒控制文件')
        path = self.cloud / key
        if method == 'GET':
            return (200, path.read_bytes()) if path.exists() else (404, b'')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return 200, b''

    def acquire(self, owner, key):
        path = self.cloud / key
        path.parent.mkdir(exist_ok=True)
        try:
            with path.open('xb') as stream:
                stream.write(owner)
            return True
        except FileExistsError:
            return False

    def release(self, owner, key):
        path = self.cloud / key
        if path.read_bytes() != owner:
            raise Risk('锁持有者已变化，已保留当前锁。')
        path.unlink()


def make_client(root, settings):
    if settings['demo']:
        if (cfg.DEMO/'Cloud').resolve() != cfg.DEMO/'Cloud' or not (cfg.DEMO/'Cloud').is_dir():
            raise Risk('模拟云端目录丢失或被重定向。')
        return Sandbox()
    cloud = settings['cloud']
    cfg.validate_cloud(cloud)
    return Cos(root/'Config/rclone.conf', cloud['bucket'], cloud['region'])


def lock_key(settings):
    prefix = '' if settings['demo'] else settings['cloud']['prefix']
    return (prefix + '/' if prefix else '') + CONTROL + '/bisync.lock'


def snapshot(client, key):
    if isinstance(client, Sandbox):
        file = client.cloud / key
        if not file.exists():
            return None, 0
        return file.read_bytes(), time.time() - file.stat().st_mtime
    code, body = client.checked('GET', key, allowed=(200,404))
    if code == 404:
        return None, 0
    try:
        age = (parsedate_to_datetime(client.server_date) - parsedate_to_datetime(client.modified)).total_seconds()
    except (ValueError, TypeError, OverflowError):
        age = -1
    return body, age


def lock_status(root, settings, ticket=None):
    client, key = make_client(root, settings), lock_key(settings)
    body, age = snapshot(client, key)
    if body is None:
        return {'message':'当前没有云端同步锁。', 'ticket':''}
    fingerprint = digest([cfg.binding(settings), key, body.hex()])
    valid = bool(re.fullmatch(rb'[0-9a-f]{32}\n',body)) and age >= MIN_LOCK_SECONDS
    if ticket is not None:
        if not valid or not ticket or ticket != fingerprint:
            raise ValueError('锁已变化、格式未知或未满 2 小时，拒绝解锁。请重新检查。')
        # The legacy COS lock has no heartbeat. Never take over automatically.
        client.release(body, key)
        return {'message':'已人工解除旧锁，未自动启动同步。', 'ticket':''}
    elapsed = f'已存在 {int(age//60)} 分钟' if age >= 0 else '无法确定锁龄'
    return {'message':f'云端锁 {fingerprint[:10]} · {elapsed}。' +
            ('可能仍在工作，先检查所有设备。' if valid else '保护中，仅允许解除已满 2 小时且格式可识别的锁。'),
            'ticket':fingerprint if valid else ''}


def check_identity(engine):
    local = engine.local
    try:
        cfg.validate_local(local, engine.demo)
    except ValueError as exc:
        raise Risk(str(exc)) from exc
    if not local.is_dir() or local.resolve() != local:
        raise Risk('本地目录缺失或被重定向。请检查硬盘和盘符，不要新建空目录。')
    root_name = str(engine.root.resolve())
    if not cfg.LINUX:
        root_name = root_name.casefold()
    identity = dict(root=root_name, folder=str(local.stat().st_ino),
                    disk=str(local.stat().st_dev), binding=engine.scope)
    if engine.ntfs_encoding:
        identity['local_encoding'] = 'Slash,Dot,Colon'
    owner = local / OWNER
    if not engine.shared and (local/SHARED/'history.json').exists():
        raise Risk('此目录已有共享历史，请启用双系统共享模式。')
    owner_id = digest(root_name)
    if owner.exists() and (owner.is_symlink() or owner.read_text() != owner_id):
        raise Risk('此目录已由另一份客户端管理，请先核实各客户端的安装位置。')
    if engine.status_file.exists():
        stored = json.loads(engine.status_file.read_text(encoding='utf-8'))
        adopting = stored.pop('adopt',False)
        if (not owner.exists() and not adopting) or stored != identity:
            raise Risk('同步目录标识、硬盘或程序位置发生变化，已阻止同步。')
    elif any(engine.state.glob('*.lst*')):
        raise Risk('已存在历史清单但缺少初始化记录，拒绝自动重新合并。')
    return identity, owner_id


def baseline(state, side):
    paths = list(state.glob('*.path%d.lst' % side))
    if len(paths) != 1:
        raise Risk('历史清单缺失或重复。请恢复对应缓存，禁止自动重建。')
    result = {}
    try:
        with paths[0].open(encoding='utf-8') as stream:
            if not next(stream).startswith('# bisync listing v1'):
                raise ValueError()
            for row in stream:
                if row.startswith('d '):
                    continue
                _, size, _, _, _, name = row.split(maxsplit=5)
                result[ast.literal_eval(name)] = int(size)
        del result[MARKER]
    except (ValueError, SyntaxError, StopIteration, KeyError, TypeError) as exc:
        raise Risk('历史清单无法验证，已阻止变更。') from exc
    return result


def guard(engine, left, right, approval, preference=""):
    initial = not engine.status_file.exists()
    if not initial and (MARKER not in left or MARKER not in right):
        raise Risk('本地或云端缺少 .rclone-sync-marker，已阻止同步。请检查迁移或误删。')
    warnings, details, conflicts = [], [], []
    hard = False
    for files in (left, right):
        files.pop(MARKER, None)
    if engine.shared and any(name.split('/')[0].casefold() == SHARED for name in left.keys() | right.keys()):
        raise Risk('数据中存在与共享历史保留目录重名的路径，请先改名。')
    if initial or engine.shared:
        folded = {}
        for name in left.keys() | right.keys():
            if folded.setdefault(name.casefold(),name) != name:
                raise Risk('存在仅大小写不同的路径，Windows 无法安全合并。请先改名。')
        if engine.shared:
            components = {}
            reserved = re.compile(r'(?i)^(con|prn|aux|nul|conin\$|conout\$|com[1-9¹²³]|lpt[1-9¹²³])$')
            for name in left.keys() | right.keys():
                parts = name.split('/')
                if any(reserved.fullmatch(part.rstrip(' .').split('.')[0]) for part in parts):
                    raise Risk('共享目录存在 Windows 保留设备名称，请先改名。')
                for i in range(1, len(parts)+1):
                    prefix = '/'.join(parts[:i])
                    if components.setdefault(prefix.casefold(), prefix) != prefix:
                        raise Risk('共享目录存在大小写冲突，请先整理文件或目录名称。')
        for name in folded:
            parts = name.split('/')
            if any('/'.join(parts[:i]) in folded for i in range(1,len(parts))):
                raise Risk('同一路径在两端分别为文件和目录，请先改名。')
    if initial:
        for name in sorted(left.keys() & right.keys()):
            hashes = [items[name].get('Hashes', {}).get('md5') for items in (left, right)]
            if not all(hashes):
                raise Risk('同名文件无法校验，已停止首次覆盖。' + name)
            if hashes[0] != hashes[1]:
                conflicts.append(name)
        added = sorted(left.keys() - right.keys())
        downloads = sorted(right.keys() - left.keys())
        if conflicts or (added and (downloads or not engine.demo)):
            warnings.append(f'首次合并将上传 {len(added)} 个、下载 {len(downloads)} 个，同名冲突 {len(conflicts)} 个。')
            details.extend((('待选择',conflicts), ('上传',added), ('下载',downloads)))
            if conflicts:
                warnings.append('请选择以本地或云端为最新。仅覆盖冲突文件，被替换的内容先备份到 Recovery。')
    else:
        for side, files, title, dest in [(1,left,'本地','云端'),(2,right,'云端','本地')]:
            prior = baseline(engine.state, side)
            if engine.exclude_shared and any(name.split('/')[0].casefold() == SHARED for name in prior):
                raise Risk('历史中存在与共享控制路径重名的数据，请先在原模式下整理。')
            lost = sorted(prior.keys() - files.keys())
            if lost and engine.encoding_migration:
                raise Risk('切换共享文件名编码时发现旧清单有缺失项，请先在原模式下同步并核对名称。')
            count = len(lost)
            if count and engine.shared_handoff:
                engine.handoff_max_delete = max(engine.handoff_max_delete, math.ceil(100*count/len(prior)))
            size = sum(prior[name] for name in lost)
            if count and (engine.shared_handoff or count == len(prior) or count >= 20 or
                          (count >= 3 and count * 5 >= len(prior)) or size >= 512*1024**2):
                warnings.append(f'{title}缺少 {count}/{len(prior)} 个文件，可能删除{dest}副本（{size/1024**2:.1f} MiB）。')
                details.append((title+'缺失', lost))
                hard |= count == len(prior) or count*2 > len(prior)+1
    if warnings:
        plan = digest([engine.scope, initial, details, *([engine.shared_generation] if engine.shared else []),
                       *[{k:[v['Size'], v.get('Hashes')] for k,v in fs.items()} for fs in (left,right)]])
        if hard or approval != plan or (conflicts and preference not in ('local','cloud')):
            lines = [f'{label}  {name}' for label, names in details for name in names]
            if hard:
                warnings.append('禁止直接放行，请先恢复源文件或修正配置。')
            raise Risk('\n'.join(warnings), '' if hard else plan, '\n'.join(lines), bool(conflicts) and not hard)
    elif approval:
        raise Risk('文件清单已发生变化，原确认失效。请重新发起普通同步。')
    if conflicts:
        losing = left if preference == 'cloud' else right
        if sum(losing[name]['Size'] for name in conflicts) > engine.settings['recovery_mib'] * 1024**2:
            raise Risk('该方向待备份内容超过恢复容量，请先增加容量或另做备份。')
    return conflicts
