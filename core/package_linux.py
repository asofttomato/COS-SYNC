"""Per-user integration for Debian installations; package removal keeps user data."""
import os
import subprocess
from pathlib import Path

APP_DIR = Path('/usr/lib/cos-sync')
TRANSITION = Path('/run/cos-sync-package-transition')


def installed(app):
    return app == APP_DIR


def ensure_ready(app):
    if installed(app) and TRANSITION.exists():
        raise RuntimeError('COS-SYNC 正在安装、升级或卸载，请稍后重新启动。')


def legacy_unit(path, name):
    if not path.exists():
        return False
    if path.is_symlink() or not path.is_file():
        raise ValueError('发现其他来源的 COS-SYNC 用户单元，请先核对。')
    content = path.read_text(encoding='utf-8')
    required = ('Description=COS-SYNC cloud synchronization','/usr/lib/cos-sync/core/worker.py') if name.endswith('.service') else (
        'Description=COS-SYNC periodic synchronization','Unit=cos-sync.service')
    if not all(item in content for item in required):
        raise ValueError('发现自定义 COS-SYNC 用户单元，请先核对。')
    return True
