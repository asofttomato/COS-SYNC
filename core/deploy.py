"""Install a verified immutable release. Never issue a sync or write to COS."""
import argparse
import configparser
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import control_service  # Verify imports before switching the active version.
import time
import uuid
if os.name == "nt":
    import winreg

import app_config as cfg
import app_scheduler as scheduler
from safety import baseline, MARKER, OWNER
from sync_runtime import local_lock, save

LINKS = ('COS-SYNC.lnk','COSserver.lnk','立即同步.lnk')
OLD_CMDS = ('Update-Windows.cmd','Uninstall-Windows.cmd')
UNINSTALL_KEY = 'Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\COS-SYNC'
UNINSTALLER = 'COS-Uninstall.exe'
INSTALL_FILES = (*LINKS, *OLD_CMDS, UNINSTALLER, 'Config/desktop.json', 'Config/uninstalled.json')
RUN_KEY = 'Software\\Microsoft\\Windows\\CurrentVersion\\Run'
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def version(s):
    if not re.fullmatch(r'\d+\.\d+\.\d+',s):
        raise ValueError('无法识别版本号。')
    return tuple(map(int,s.split('.')))


def plan(root):
    current = root/'Config/desktop.json'
    legacy = root/'Config/device.json'
    settings = dict(release=cfg.VERSION, home=str(root), machine=cfg.machine(), demo=False, local='',
                    sync_local='', cloud=cfg.DEFAULT_CLOUD, interval_minutes=240, schedule_enabled=False,
                    sync_on_login=False, app_autostart=False, recovery_days=7, recovery_mib=512,
                    bandwidth_mib=0, paused=True, scheduler='windows')
    if current.exists():
        old = read(current)
        if old.get('demo') or old.get('machine') != cfg.machine() or Path(old['home']) != root:
            raise ValueError('此安装来自其他位置或机器，拒绝复用历史。')
        removed = root/'Config/uninstalled.json'
        reinstall = removed.is_file() and read(removed) == {'release':old['release'], 'home':str(root), 'machine':cfg.machine()}
        if version(old['release']) > version(cfg.VERSION) or (version(old['release']) == version(cfg.VERSION) and not reinstall):
            raise ValueError('已安装相同或更高版本。')
        return {**old,'release':cfg.VERSION, **({'paused':True} if reinstall else {})}, None, old['release']
    if not legacy.exists():
        if any((root/p).exists() for p in ['Config/rclone.conf','Config/Profiles']) or any((root/'Cache').glob('Bisync-*')):
            raise ValueError('检测到无主配置或同步清单，请恢复原配置后升级。')
        return settings, None, ''
    old=read(legacy)
    if old.get('release')!='2.1.0' or old.get('engine')!='official-bisync' or old.get('scheduler')!='windows':
        raise ValueError('仅支持从 Windows 2.1.0 升级。')
    if not Path(old['script']).resolve().is_relative_to(root/'Apps'):
        raise ValueError('安装路径与配置不一致，请在原机的实际安装目录升级。')
    for key in ('local','cloud','interval_minutes','schedule_enabled','sync_on_login','app_autostart',
                'recovery_days','recovery_mib','bandwidth_mib'):
        if key in old:
            settings[key] = old[key]
    local=Path(settings['local'])
    if not local.is_absolute() or local.resolve()!=local or not local.is_dir() or local.is_relative_to(root) or root.is_relative_to(local):
        raise ValueError('原同步目录不可用，先检查盘符和磁盘。')
    settings['sync_local']=str(local)
    scope=cfg.binding(settings)
    profile=root/'Config/Profiles'/(scope+'.json')
    state=root/'Cache'/('Bisync-'+scope)
    if not profile.exists():
        if state.exists() or (root/'Config/bisync-engine.json').exists() or any((root/'Config/Profiles').glob('*.json')):
            raise ValueError('当前同步历史无法确认，拒绝自动重建。')
        return settings,None,'2.1.0'
    cfg.validate_cloud(settings['cloud'])
    info=read(profile)
    if info.get('binding')!=scope or not info.get('initialized') or info.get('engine')!='official-bisync':
        raise ValueError('原同步档案不完整。')
    if not (local/MARKER).is_file() or (local/OWNER).exists() or (state/'identity.json').exists():
        raise ValueError('本地标记异常或已归属其他客户端。')
    ini=configparser.ConfigParser(interpolation=None)
    ini.read(root/'Config/rclone.conf', encoding='utf-8-sig')
    if not all(ini.get('cos',k,fallback='') for k in ('access_key_id','secret_access_key')):
        raise ValueError('旧版凭据不完整。')
    for side in [1,2]:
        baseline(state,side)
    if list(state.glob('*.lck')) or list(state.glob('*.lst-new')):
        raise ValueError('存在未结束的 Rclone 工作清单。')
    identity=dict(root=str(root).casefold(),folder=str(local.stat().st_ino),disk=str(local.stat().st_dev),
                  binding=scope,adopt=True)
    return settings, (state/'identity.json',identity), '2.1.0'


def protect(folder):
    sid=re.search(rb'S-1-(?:[0-9]+-)+[0-9]+',subprocess.check_output(['whoami.exe','/user','/fo','csv','/nh'],creationflags=NO_WINDOW)).group().decode()
    subprocess.run(['icacls.exe',str(folder),'/inheritance:r','/grant:r',
                    *[f'*{value}:(OI)(CI)F' for value in (sid,'S-1-5-18','S-1-5-32-544')]],
                    check=True,capture_output=True,creationflags=NO_WINDOW)


def stop_old(root):
    from urllib.request import Request, build_opener, ProxyHandler
    from sync_runtime import process_alive
    path=root/'Cache/ui-session.json'
    if not path.exists():
        return
    session=read(path)
    if not process_alive(session['pid']):
        return
    request=Request('http://127.0.0.1:%d/api/exit'%int(session['port']),data=b'{}',
                    headers={'Authorization':'Bearer '+session['token'],'Content-Type':'application/json'})
    with build_opener(ProxyHandler({})).open(request,timeout=5) as response:
        response.read()
    for _ in range(60):
        if not path.exists():
            return
        time.sleep(.1)
    raise RuntimeError('旧版面板尚未退出。')


def quote(v):
    return "'"+str(v).replace("'","''")+"'"


class Windows:
    def __init__(self, root):
        self.root=root
        self.common=f"""
$ErrorActionPreference='Stop'
$name={quote(scheduler.TASK)}
$task=Get-ScheduledTask -TaskName $name -TaskPath '\\' -ErrorAction SilentlyContinue
if ($task -and ($task.Actions.WorkingDirectory -ne {quote(root)} -or $task.State -eq 'Running')) {{throw 'Other installation or running task'}}
"""

    def snapshot(self, backup):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,RUN_KEY) as reg:
                raw,kind=winreg.QueryValueEx(reg,scheduler.AUTOSTART_NAME)
                if str(self.root).casefold()+'\\' not in raw.casefold():
                    raise ValueError('其他安装占用了登录启动项。')
                save(backup/'startup.json',[raw,kind])
        except FileNotFoundError:
            pass
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,UNINSTALL_KEY) as key:
                location=winreg.QueryValueEx(key,'InstallLocation')[0]
                if Path(location).resolve()!=self.root:
                    raise ValueError('已有另一份已注册的 COS-SYNC 安装。')
                values=[winreg.EnumValue(key,i) for i in range(winreg.QueryInfoKey(key)[1])]
                save(backup/'registration.json',values)
        except FileNotFoundError:
            pass
        scheduler.ps(self.common+f"""
if ($task) {{Export-ScheduledTask -TaskName $name -TaskPath '\\' | Set-Content -LiteralPath {quote(backup/'task.xml')} -Encoding Unicode}}
$link=Join-Path ([Environment]::GetFolderPath('Programs')) 'COS-SYNC.lnk'
if (Test-Path -LiteralPath $link) {{Copy-Item -LiteralPath $link -Destination {quote(backup/'start-menu.lnk')} -Force}}
""")

    def register(self):
        root=self.root
        shutil.copy2(cfg.APP/'COS-Setup.exe', root/UNINSTALLER)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER,UNINSTALL_KEY) as key:
            values = {'DisplayName':'COS-SYNC', 'DisplayVersion':cfg.VERSION,
                      'Publisher':'COS-SYNC', 'InstallLocation':str(root),
                      'DisplayIcon':str(cfg.APP/'COS-SYNC.exe')+',0',
                      'UninstallString':subprocess.list2cmdline([str(root/UNINSTALLER),'--uninstall']),
                      'URLInfoAbout':'https://github.com/asofttomato/COS-SYNC'}
            for name,value in values.items():
                winreg.SetValueEx(key,name,0,winreg.REG_SZ,value)
            for name in ('NoModify','NoRepair'):
                winreg.SetValueEx(key,name,0,winreg.REG_DWORD,1)

    def apply(self, settings):
        root=self.root
        target=cfg.APP/'COS-SYNC.exe'
        worker=cfg.SCRIPT
        python=scheduler.python_windowless()
        args=subprocess.list2cmdline([str(worker),'--scheduled'])
        script=self.common+f"""
if ($task) {{
 $a=New-ScheduledTaskAction -Execute {quote(python)} -Argument {quote(args)} -WorkingDirectory {quote(root)}
 Set-ScheduledTask -TaskName $name -TaskPath '\\' -Action $a | Out-Null
}}
$w=New-Object -ComObject WScript.Shell
"""
        for name in LINKS:
            quick=name=='立即同步.lnk'
            app=python if quick else target
            param=subprocess.list2cmdline([str(worker)]) if quick else ''
            script+=f"""
$l=$w.CreateShortcut({quote(root/name)})
$l.TargetPath={quote(app)}
$l.Arguments={quote(param)}
$l.IconLocation={quote(str(target)+',0')}
$l.WorkingDirectory={quote(root)}
$l.Save()
"""
        script+=f"""
$l=$w.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Programs')) 'COS-SYNC.lnk'))
$l.TargetPath={quote(target)}
$l.WorkingDirectory={quote(root)}
$l.IconLocation={quote(str(target)+',0')}
$l.Save()
"""
        scheduler.ps(script)
        # Existing triggers are retained. A reinstall after uninstall must recreate
        # the absent task using the saved settings.
        if (root/'Config/uninstalled.json').exists():
            scheduler.configure(root,settings,worker)
        scheduler.set_app_autostart(settings['app_autostart'])
        self.register()

    def restore(self,backup):
        if (backup/'task.xml').exists():
            scheduler.ps(self.common+f"""
$xml=Get-Content -LiteralPath {quote(backup/'task.xml')} -Raw
Register-ScheduledTask -TaskName $name -TaskPath '\\' -Xml $xml -Force | Out-Null
""")
        if (backup/'startup.json').exists():
            raw,kind=read(backup/'startup.json')
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER,RUN_KEY) as reg:
                winreg.SetValueEx(reg,scheduler.AUTOSTART_NAME,0,kind,raw)
        else:
            scheduler.set_app_autostart(False)
        if not (backup/'task.xml').exists():
            scheduler.ps(self.common+"\nif ($task) {Unregister-ScheduledTask -TaskName $name -TaskPath '\\' -Confirm:$false}\n")
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER,UNINSTALL_KEY)
        except FileNotFoundError:
            pass
        if (backup/'registration.json').exists():
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER,UNINSTALL_KEY) as key:
                for name,value,kind in read(backup/'registration.json'):
                    winreg.SetValueEx(key,name,0,kind,value)
        scheduler.ps(f"""
$link=Join-Path ([Environment]::GetFolderPath('Programs')) 'COS-SYNC.lnk'
if (Test-Path -LiteralPath {quote(backup/'start-menu.lnk')}) {{
 Copy-Item -LiteralPath {quote(backup/'start-menu.lnk')} -Destination $link -Force
}} elseif (Test-Path -LiteralPath $link) {{ Remove-Item -LiteralPath $link -Force }}
""")

    def uninstall(self):
        # Check task and registry ownership before removing any integration.
        root=self.root
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,RUN_KEY) as key:
                raw,_=winreg.QueryValueEx(key,scheduler.AUTOSTART_NAME)
                if str(root).casefold()+'\\' not in raw.casefold():
                    raise ValueError('登录启动项属于其他安装。')
        except FileNotFoundError:
            pass
        prefix = str(root)+'\\'
        scheduler.ps(self.common+f"""
if ($task) {{ Unregister-ScheduledTask -TaskName $name -TaskPath '\\' -Confirm:$false }}
$link=Join-Path ([Environment]::GetFolderPath('Programs')) 'COS-SYNC.lnk'
if (Test-Path -LiteralPath $link) {{
 $w=New-Object -ComObject WScript.Shell
 $target=$w.CreateShortcut($link).TargetPath
 if ($target.StartsWith({quote(prefix)},[StringComparison]::OrdinalIgnoreCase)) {{
  Remove-Item -LiteralPath $link -Force
 }}
}}
""")
        scheduler.set_app_autostart(False)
        for name in (*LINKS,*OLD_CMDS):
            (root/name).unlink(missing_ok=True)


def restore(root, windows):
    marker=root/'Config/updating.json'
    name=read(marker)['backup']
    if not re.fullmatch('upgrade-[0-9a-f]{32}',name):
        raise ValueError('升级记录无效。')
    backup=root/'Config'/name
    meta=read(backup/'snapshot.json')
    for rel in INSTALL_FILES:
        if (backup/rel).is_file():
            shutil.copy2(backup/rel,root/rel)
        elif rel not in OLD_CMDS:
            (root/rel).unlink(missing_ok=True)
    if meta['adopt']:
        scope=meta['adopt']
        if not re.fullmatch('[0-9a-f]{24}',scope):
            raise ValueError('历史标识无效。')
        (root/'Cache'/('Bisync-'+scope)/'identity.json').unlink(missing_ok=True)
    windows.restore(backup)
    marker.unlink()


def activate(root,windows):
    marker=root/'Config/updating.json'
    if marker.exists():
        restore(root,windows)
    settings,adoption,prior=plan(root)
    backup=root/'Config'/('upgrade-'+uuid.uuid4().hex)
    (backup/'Config').mkdir(parents=True)
    for rel in (*INSTALL_FILES,'Config/device.json'):
        if (root/rel).is_file():
            shutil.copy2(root/rel,backup/rel)
    if adoption:
        for src in adoption[0].parent.glob('*.lst'):
            shutil.copy2(src,backup/src.name)
    save(backup/'snapshot.json',dict(previous=prior,adopt=adoption[1]['binding'] if adoption else ''))
    windows.snapshot(backup)
    save(marker,dict(backup=backup.name))
    try:
        if adoption:
            save(*adoption)
        save(root/'Config/desktop.json',settings)
        if prior=='2.1.0':
            for name in OLD_CMDS:
                (root/name).unlink(missing_ok=True)
        windows.apply(settings)
        if read(root/'Config/desktop.json') != settings:
            raise RuntimeError('升级配置校验失败。')
        if cfg.INSTALLED and root == cfg.ROOT:
            if not all((root/name).is_file() for name in LINKS):
                raise RuntimeError('快捷方式未能写入，取消此次升级。')
        (root/'Config/uninstalled.json').unlink(missing_ok=True)
        marker.unlink()
    except Exception:
        restore(root,windows)
        raise
    return prior


def uninstall(root, windows=None):
    if root != cfg.ROOT or not cfg.INSTALLED:
        raise ValueError('卸载目录与当前安装不一致。')
    config=root/'Config/desktop.json'
    with local_lock(root):
        settings=read(config)
        if (settings.get('release') != cfg.VERSION or settings.get('machine') != cfg.machine() or
                Path(settings.get('home','')) != root or (root/'Config/updating.json').exists()):
            raise ValueError('无法验证安装身份，拒绝卸载。')
        # Keep the data and history for a later installation. Stop scheduled
        # work before publishing a successful uninstallation marker.
        save(config,{**settings,'paused':True})
        (windows or Windows(root)).uninstall()
        save(root/'Config/uninstalled.json',{'release':cfg.VERSION,'home':str(root),'machine':cfg.machine()})


def install(root):
    if not cfg.INSTALLED or cfg.APP.name!=cfg.VERSION or root!=cfg.ROOT:
        raise ValueError('请通过安装助手安装。')
    for folder in ('Config','Cache','Logs','Recovery'):
        path=root/folder
        if path.resolve()!=path:
            raise ValueError('不允许将配置或状态目录重定向。')
        if not path.exists():
            path.mkdir()
            protect(path)
    if not (root/'Config/updating.json').exists():
        with local_lock(root):
            plan(root)
    if (root/'Config/device.json').exists() and not (root/'Config/desktop.json').exists():
        stop_old(root)
    with local_lock(root):
        return activate(root,Windows(root))


if __name__=='__main__':
    args=argparse.ArgumentParser()
    args.add_argument('--check',type=Path)
    args.add_argument('--uninstall',action='store_true')
    opt=args.parse_args()
    try:
        if opt.check:
            settings,adoption,prior=plan(opt.check.resolve())
            print('from',prior,'to',cfg.VERSION,'reuse_baseline',bool(adoption),'paused',settings['paused'])
        elif opt.uninstall:
            uninstall(cfg.ROOT)
        else:
            install(cfg.ROOT)
    except Exception as exc:
        sys.stderr.buffer.write((str(exc)+'\n').encode('utf8'))
        raise SystemExit(1)

