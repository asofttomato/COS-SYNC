import configparser
import hashlib
import io
import json
import os
import re
import shutil
import sys
from pathlib import Path

from sync_runtime import save

APP = Path(__file__).resolve().parents[1]
VERSION = "3.1.0"
LINUX = sys.platform.startswith('linux')
INSTALLED = LINUX or APP.parent.name.casefold() == 'releases'
if LINUX:
    data_home = Path(os.environ.get('XDG_DATA_HOME') or Path.home()/'.local/share')
    if not data_home.is_absolute():
        data_home = Path.home()/'.local/share'
    ROOT = data_home/'cos-sync'
else:
    ROOT = APP.parents[1] if INSTALLED else APP/'data'
DEMO = APP / 'Sandbox'
SCRIPT = APP / 'core/worker.py'
RCLONE = APP / 'runtime/rclone.exe'
if LINUX:
    RCLONE = APP / 'runtime/linux/rclone'
    if not RCLONE.is_file():
        RCLONE = Path(shutil.which('rclone') or RCLONE)
DEFAULT_CLOUD = {"bucket": "", "region": "ap-guangzhou", "prefix": "rclone"}


def machine():
    if LINUX:
        return hashlib.sha256(Path('/etc/machine-id').read_text().strip().encode()).hexdigest()
    import winreg
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,r'SOFTWARE\Microsoft\Cryptography') as key:
        return hashlib.sha256(winreg.QueryValueEx(key,'MachineGuid')[0].encode()).hexdigest()


def validate_cloud(cloud):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,55}-[0-9]{5,20}", cloud['bucket']):
        raise ValueError('桶名必须完整，包含 -APPID。')
    if not re.fullmatch(r"[a-z][a-z0-9-]{2,50}", cloud['region']):
        raise ValueError('地域格式无效。')


def validate_local(path, demo):
    path = path.resolve()
    if demo:
        if path != DEMO / 'Local':
            raise ValueError('沙盒只能使用 Sandbox/Local。')
        return
    for other in [ROOT, APP]:
        other = other.resolve()
        if path.is_relative_to(other) or other.is_relative_to(path) or path == path.parent:
            raise ValueError('请选择单独的数据目录，不能选择盘符根目录或与安装目录重叠。')


def bootstrap(root):
    import subprocess
    if LINUX and root == ROOT:
        from package_linux import ensure_ready
        ensure_ready(APP)
        from sync_runtime import local_lock
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if root.resolve() != root or root.stat().st_uid != os.getuid():
            raise RuntimeError('配置目录不属于当前用户。')
        root.chmod(0o700)
        for name in ('Config','Cache','Logs','Recovery'):
            folder = root/name
            if folder.resolve() != folder:
                raise RuntimeError('不允许重定向配置或状态目录。')
            folder.mkdir(exist_ok=True, mode=0o700)
            folder.chmod(0o700)
        if not (root/'Config/desktop.json').exists():
            with local_lock(root):
                if not (root/'Config/desktop.json').exists():
                    if any((root/p).exists() for p in ('Config/rclone.conf','Config/device.json','Config/Profiles')) or any((root/'Cache').glob('Bisync-*')):
                        raise RuntimeError('检测到已有配置或历史清单，请恢复原配置。')
                    save(root/'Config/desktop.json', dict(release=VERSION, home=str(root), machine=machine(),
                        demo=False, local='', sync_local='', cloud=DEFAULT_CLOUD, interval_minutes=240,
                        schedule_enabled=False, sync_on_login=False, app_autostart=False, recovery_days=7,
                        recovery_mib=512, bandwidth_mib=0, paused=True, scheduler='linux'))
        upgrade_linux(root)
        load(root)
        return
    if INSTALLED and root == ROOT:
        load(root)
        return
    for name in ['Config','Cache','Logs','Recovery']:
        (root / name).mkdir(parents=True, exist_ok=True)
    if (root / 'Config/desktop.json').exists():
        return
    if os.name == 'nt':
        user = subprocess.check_output(['whoami.exe','/user','/fo','csv','/nh'], creationflags=subprocess.CREATE_NO_WINDOW)
        sid = re.search(rb'S-1-(?:[0-9]+-)+[0-9]+', user).group().decode()
        grants = [f'*{value}:(OI)(CI)F' for value in (sid, 'S-1-5-18', 'S-1-5-32-544')]
        subprocess.run(['icacls.exe',str(root),'/inheritance:r','/grant:r',*grants,'/T'],
                       creationflags=subprocess.CREATE_NO_WINDOW, capture_output=True,check=True)
    for name in ('Local','Cloud'):
        (DEMO / name).mkdir(parents=True, exist_ok=True)
    save(root / 'Config/desktop.json', dict(local=str(DEMO/'Local'), demo=True, cloud=DEFAULT_CLOUD,
         release=VERSION, interval_minutes=240, schedule_enabled=False, sync_on_login=False,
         app_autostart=False, recovery_days=7, recovery_mib=512, bandwidth_mib=0, paused=False))


def upgrade_linux(root):
    """Migrate the private 3.0 settings in place before either entry point runs."""
    file = root/'Config/desktop.json'
    settings = json.loads(file.read_text(encoding='utf-8'))
    if settings.get('release') == VERSION:
        return
    from sync_runtime import local_lock
    with local_lock(root):
        settings = json.loads(file.read_text(encoding='utf-8'))
        if settings.get('release') == VERSION:
            return
        if (settings.get('release') != '3.0.0' or settings.get('demo') or
                settings.get('machine') != machine() or Path(settings.get('home','')) != root):
            raise RuntimeError('无法自动升级此 Linux 配置，请核对原安装位置和版本。')
        if (root/'Config/updating.json').exists():
            raise RuntimeError('上一次升级尚未完成。')
        # Preserve the binding, credentials, per-platform schedules and shared history.
        backup = root/'Config/desktop-3.0.0.json'
        if not backup.exists():
            save(backup, settings)
        # Convert old per-user units to the package-owned units while preserving
        # schedule/autostart settings. Source checkouts have no DEB lifecycle.
        from app_scheduler import migrate_linux
        migrate_linux(root, settings)
        save(file, {**settings, 'release':VERSION})


def load(root):
    settings = json.loads((root/'Config/desktop.json').read_text(encoding='utf-8'))
    if INSTALLED and root == ROOT:
        if (root/'Config/updating.json').exists():
            raise RuntimeError('升级尚未完成，请重新运行安装助手修复。')
        if (root/'Config/uninstalled.json').exists():
            raise RuntimeError('程序已卸载，请重新安装后启动。')
        if settings.get('release') != VERSION or (not LINUX and APP.name != VERSION):
            raise RuntimeError('配置与当前程序版本不一致。' if LINUX else '该版本已停用，请通过安装目录的 COS-SYNC 快捷方式启动。')
        if settings.get('machine') != machine() or Path(settings['home']) != root:
            raise RuntimeError('检测到程序被复制到另一位置或电脑，请重新安装到独立空目录后首次合并。')
    return settings


def binding(settings):
    value = [os.path.normcase(str(Path(settings["local"]).resolve())), "demo" if settings["demo"] else settings["cloud"]]
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]


def cloud_config(root, data):
    current = load(root)
    cloud = {key: str(data.get(key, current["cloud"][key])).strip() for key in DEFAULT_CLOUD}
    cloud["prefix"] = cloud["prefix"].strip("/")
    if any(part in (".", "..", ".cosserver-control") for part in cloud["prefix"].split("/")) or any(
            c in cloud["prefix"] for c in "\\\r\n"):
        raise ValueError("云端子目录格式无效。")
    validate_cloud(cloud)
    ini = configparser.ConfigParser(interpolation=None)
    ini.read(root / "Config/rclone.conf", encoding="utf-8-sig")
    prior = dict(ini["cos"]) if ini.has_section("cos") else {}
    access_id = str(data.get("access_id", "")).strip() or prior.get("access_key_id", "")
    secret = str(data.get("secret", "")).strip() or prior.get("secret_access_key", "")
    if not all(re.fullmatch(r"[a-zA-Z0-9_+\-/=]+", item) for item in (access_id, secret)):
        raise ValueError("请填写有效的 SecretId 和 SecretKey。")
    ini["cos"] = {
        "type": "s3", "provider": "TencentCOS", "env_auth": "false",
        "access_key_id": access_id, "secret_access_key": secret,
        "endpoint": f"cos.{cloud['region']}.myqcloud.com",
    }
    output = io.StringIO()
    ini.write(output)
    return cloud, output.getvalue()


def public(root):
    settings = load(root)
    allowed = ("local", "cloud", "paused", "demo", "sync_local", "interval_minutes", "schedule_enabled", "sync_on_login",
               "app_autostart", "recovery_days", "recovery_mib", "bandwidth_mib", "release", "shared_ntfs")
    result = {key: settings.get(key) for key in allowed}
    result['shared_ntfs'] = settings.get('shared_ntfs', False)
    result['binding'] = binding(settings)
    ini = configparser.ConfigParser(interpolation=None)
    ini.read(root / "Config/rclone.conf", encoding="utf-8-sig")
    identifier = ini.get("cos", "access_key_id", fallback="")
    result["credential_hint"] = "已保存" if identifier else "未保存"
    result["has_credentials"] = bool(ini.get("cos", "secret_access_key", fallback=""))

    return result
