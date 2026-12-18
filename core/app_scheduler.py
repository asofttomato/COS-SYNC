"""Platform scheduling and GUI startup; neither operation performs a cloud request."""
import base64
import os
import subprocess
import sys
from pathlib import Path

from app_config import APP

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
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Run') as key:
            if enabled:
                value = subprocess.list2cmdline([str(APP/'COS-SYNC.exe'), '--tray'])
                winreg.SetValueEx(key, AUTOSTART_NAME, 0, winreg.REG_SZ, value)
            else:
                try:
                    winreg.DeleteValue(key, AUTOSTART_NAME)
                except FileNotFoundError:
                    pass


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
