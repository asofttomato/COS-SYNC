"""Platform scheduling and GUI startup; neither operation performs a cloud request."""
import base64
import os
import subprocess
import sys
from pathlib import Path

from app_config import APP
from package_linux import installed, legacy_unit

TASK = 'COSserver Sync'
AUTOSTART_NAME = 'COSserver'


def ps(script):
    script = "$ProgressPreference='SilentlyContinue'; [Console]::OutputEncoding=[Text.UTF8Encoding]::new();\n" + script
    exe = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    code = base64.b64encode(script.encode('utf-16-le')).decode()
    result = subprocess.run(creationflags=subprocess.CREATE_NO_WINDOW, args=[str(exe), '-NoProfile', '-NonInteractive', '-EncodedCommand', code],
                          capture_output=True, text=True, encoding='utf-8', errors='replace')
    if result.returncode:
        raise RuntimeError('Windows 设置失败：' + result.stderr[-1200:])


def python_windowless():
    path = Path(sys.executable)
    candidate = path.with_name('pythonw.exe')
    return candidate if os.name == "nt" and candidate.exists() else path


def set_app_autostart(enabled):
    if os.name == "nt":
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, 'Software\\Microsoft\\Windows\\CurrentVersion\\Run') as key:
            if enabled:
                value = subprocess.list2cmdline([str(APP/'COS-SYNC.exe'), '--tray'])
                winreg.SetValueEx(key, AUTOSTART_NAME, 0, winreg.REG_SZ, value)
            else:
                try:
                    winreg.DeleteValue(key, AUTOSTART_NAME)
                except FileNotFoundError:
                    pass
    elif os.name == 'posix':
        linux_autostart(enabled)


def configure(root, settings, script):
    interval = int(settings['interval_minutes'])
    periodic, login = settings['schedule_enabled'], settings['sync_on_login']
    if os.name == "nt":
        args = subprocess.list2cmdline([str(script), '--scheduled'])
        def q(v): return "'" + str(v).replace("'", "''") + "'"
        body = f"""
$ErrorActionPreference='Stop'
$name={q(TASK)}
$existing=Get-ScheduledTask -TaskName $name -TaskPath '\\' -ErrorAction SilentlyContinue
if ($existing -and $existing.Actions.WorkingDirectory -ne {q(root)}) {{ throw 'Another installation owns COSserver Sync.' }}
$account=[Security.Principal.WindowsIdentity]::GetCurrent().Name
$action=New-ScheduledTaskAction -Execute {q(python_windowless())} -Argument {q(args)} -WorkingDirectory {q(root)}
$triggers=@()
"""
        if periodic:
            body += f"$triggers+=New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes({interval}) -RepetitionInterval (New-TimeSpan -Minutes {interval})\n"
        if login:
            body += "$triggers+=New-ScheduledTaskTrigger -AtLogOn -User $account\n"
        if periodic or login:
            body += """
if ($existing) {
    Set-ScheduledTask -TaskName $name -TaskPath '\\' -Action $action -Trigger $triggers | Out-Null
    Enable-ScheduledTask -TaskName $name | Out-Null
} else {
    $principal=New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
    $options=New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $name -TaskPath '\\' -Action $action -Trigger $triggers -Principal $principal -Settings $options | Out-Null
}
"""
        else:
            body += 'if ($existing) { Disable-ScheduledTask -TaskName $name | Out-Null }\n'
        ps(body)
    elif os.name == 'posix':
        configure_linux(root, settings, script)


def xdg_config():
    return Path(os.environ.get('XDG_CONFIG_HOME') or Path.home()/'.config')


def systemd_quote(value, expand_dollar=True):
    value = str(value)
    if expand_dollar:
        value = value.replace('$', '$$')
    return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%') + '"'


def systemctl(*args):
    result = subprocess.run(['systemctl', '--user', *args], capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError('Linux 调度设置失败：' + result.stderr.strip())


def write_text(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.new')
    temporary.write_text(content, encoding='utf-8')
    temporary.replace(path)


def configure_linux(root, settings, script):
    units = xdg_config()/'systemd/user'
    service = units/'cos-sync.service'
    timer = units/'cos-sync.timer'
    # Check the user manager before making any changes.
    systemctl('show-environment')
    if installed(APP):
        configure_packaged(root, settings, service, timer)
        return
    command = ' '.join(systemd_quote(arg) for arg in (sys.executable, script, '--scheduled'))
    write_text(service, '[Unit]\nDescription=COS-SYNC cloud synchronization\n'
               '[Service]\nType=oneshot\nExecStart=' + command + '\n'
               'Environment=' + systemd_quote('XDG_DATA_HOME=' + str(root.parent), expand_dollar=False) + '\n'
               '[Install]\nWantedBy=default.target\n')
    interval = int(settings['interval_minutes'])
    write_text(timer, '[Unit]\nDescription=COS-SYNC periodic synchronization\n'
               f'[Timer]\nOnActiveSec={interval}min\nOnUnitInactiveSec={interval}min\n'
               'Unit=cos-sync.service\n[Install]\nWantedBy=timers.target\n')
    systemctl('daemon-reload')
    systemctl('enable' if settings['sync_on_login'] else 'disable', service.name)
    if settings['schedule_enabled']:
        systemctl('enable', timer.name)
        systemctl('restart', timer.name)
    else:
        systemctl('disable', '--now', timer.name)


def configure_packaged(root, settings, service, timer):
    """Use package-owned units and retain only per-user overrides/preferences."""
    old = {path: path.read_bytes() for path in (service,timer) if legacy_unit(path,path.name)}
    service_dropin = service.with_name(service.name+'.d')/'cos-sync.conf'
    timer_dropin = timer.with_name(timer.name+'.d')/'cos-sync.conf'
    previous = {path:path.read_bytes() if path.exists() else None for path in (service_dropin,timer_dropin)}
    try:
        if old:
            systemctl('disable','--now',timer.name)
            systemctl('disable',service.name)
            for path in old:
                path.unlink()
        write_text(service_dropin,'[Service]\nEnvironment='+systemd_quote('XDG_DATA_HOME='+str(root.parent),False)+'\n')
        interval = int(settings['interval_minutes'])
        write_text(timer_dropin,'[Timer]\nOnActiveSec=\nOnUnitInactiveSec=\n'
                   f'OnActiveSec={interval}min\nOnUnitInactiveSec={interval}min\n')
        systemctl('daemon-reload')
        systemctl('enable' if settings['sync_on_login'] else 'disable',service.name)
        if settings['schedule_enabled']:
            systemctl('enable',timer.name)
            systemctl('restart',timer.name)
        else:
            systemctl('disable','--now',timer.name)
    except Exception:
        for path, content in {**previous,**old}.items():
            if content is None:
                path.unlink(missing_ok=True)
            else:
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_bytes(content)
        if old:
            systemctl('daemon-reload')
            if settings['sync_on_login']:
                systemctl('enable','--force',service.name)
            if settings['schedule_enabled']:
                systemctl('enable','--force',timer.name)
                systemctl('restart',timer.name)
        raise


def migrate_linux(root, settings):
    if not installed(APP):
        return
    units = xdg_config()/'systemd/user'
    if ((units/'cos-sync.service').exists() or (units/'cos-sync.timer').exists() or
            settings['schedule_enabled'] or settings['sync_on_login']):
        configure_linux(root,settings,APP/'core/worker.py')
    linux_autostart(settings['app_autostart'])


def desktop_exec(value):
    # Desktop Entry Exec quoting (also escape percent field codes).
    return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"').replace('`', '\\`').replace('$', '\\$').replace('%', '%%') + '"'


def linux_autostart(enabled):
    path = xdg_config()/'autostart/cos-sync.desktop'
    if not enabled:
        path.unlink(missing_ok=True)
        return
    if installed(APP):
        write_text(path,'[Desktop Entry]\nType=Application\nName=COS-SYNC\nExec=cos-sync --tray\nTryExec=/usr/bin/cos-sync\nTerminal=false\n')
    else:
        command = ' '.join(desktop_exec(arg) for arg in (sys.executable, APP/'desktop/linux/client.py', '--tray'))
        write_text(path, '[Desktop Entry]\nType=Application\nName=COS-SYNC\nExec=' + command + '\nTerminal=false\n')
