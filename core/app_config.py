import configparser
import hashlib
import io
import json
import os
import re
from pathlib import Path

from sync_runtime import save

APP = Path(__file__).resolve().parents[1]
VERSION = "3.0.0"
INSTALLED = APP.parent.name.casefold() == 'releases'
ROOT = APP.parents[1] if INSTALLED else APP/'data'
DEMO = APP / 'Sandbox'
SCRIPT = APP / 'core/worker.py'
RCLONE = APP / 'runtime/rclone.exe'
DEFAULT_CLOUD = {"bucket": "", "region": "ap-guangzhou", "prefix": "rclone"}


def machine():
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


def load(root):
    settings = json.loads((root/'Config/desktop.json').read_text(encoding='utf-8'))
    if INSTALLED and root == ROOT:
        if (root/'Config/updating.json').exists():
            raise RuntimeError('升级尚未完成，请重新运行安装助手修复。')
        if settings.get('release') != VERSION or APP.name != VERSION:
            raise RuntimeError('该版本已停用，请通过安装目录的 COS-SYNC 快捷方式启动。')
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
               "app_autostart", "recovery_days", "recovery_mib", "bandwidth_mib", "release")
    result = {key: settings.get(key) for key in allowed}
    result['binding'] = binding(settings)
    ini = configparser.ConfigParser(interpolation=None)
    ini.read(root / "Config/rclone.conf", encoding="utf-8-sig")
    identifier = ini.get("cos", "access_key_id", fallback="")
    result["credential_hint"] = "已保存" if identifier else "未保存"
    result["has_credentials"] = bool(ini.get("cos", "secret_access_key", fallback=""))

    return result
