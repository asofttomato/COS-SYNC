#!/usr/bin/env python3
"""Build the Linux amd64 DEB using the shared core and the Linux Qt client."""
import argparse
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
QT = 'PySide6-Essentials==6.8.3'
RCLONE_VERSION = 'v1.76.0'


def write(path, content, executable=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')
    if executable:
        path.chmod(0o755)


def package_integration(stage):
    source = ROOT/'setup/linux'
    units = stage/'usr/lib/systemd/user'
    units.mkdir(parents=True)
    for name in ('cos-sync.service','cos-sync.timer'):
        shutil.copy2(source/name, units/name)
    common = (source/'lifecycle.sh').read_text()
    scripts = {
        'preinst': 'case "$1" in install|upgrade) begin_transition ;; esac',
        'prerm': 'case "$1" in remove|upgrade|deconfigure) begin_transition ;; failed-upgrade) finish_transition yes ;; esac',
        'postinst': 'case "$1" in configure|abort-upgrade|abort-remove|abort-deconfigure) finish_transition yes ;; esac',
        'postrm': 'case "$1" in remove|purge|abort-install) finish_transition no ;; abort-upgrade|failed-upgrade) finish_transition yes ;; esac',
    }
    for name, action in scripts.items():
        write(stage/'DEBIAN'/name,'#!/bin/sh\n'+common+'\n'+action+'\n',True)


def build(output):
    version = (ROOT/'release.txt').read_text().strip()
    if platform.system() != 'Linux' or platform.machine() != 'x86_64':
        raise SystemExit('请在 Linux x86_64 上构建 amd64 软件包。')
    rclone = ROOT/'runtime/linux/rclone'
    if not rclone.is_file() or subprocess.check_output([rclone, 'version'], text=True).splitlines()[0] != 'rclone '+RCLONE_VERSION:
        raise SystemExit('请先将经过校验的 Linux amd64 Rclone 1.76.0 放在 runtime/linux/rclone。')
    rclone_notice = rclone.with_name('README.txt')
    if not rclone_notice.is_file():
        raise SystemExit('请将官方 Rclone 压缩包内的 README.txt 一同放入 runtime/linux。')
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='cos-sync-deb-') as directory:
        stage = Path(directory)
        app = stage/'usr/lib/cos-sync'
        for folder, pattern in [('core','*.py'), ('desktop/linux','*.py')]:
            target = app/folder
            target.mkdir(parents=True)
            for source in (ROOT/folder).glob(pattern):
                # Windows installer and migration are distributed only on Windows.
                if source.name != 'deploy.py':
                    shutil.copy2(source, target/source.name)
        shutil.copy2(ROOT/'desktop/app.ico', app/'desktop/app.ico')
        shutil.copy2(ROOT/'release.txt', app/'release.txt')
        (app/'runtime/linux').mkdir(parents=True)
        shutil.copy2(rclone, app/'runtime/linux/rclone')
        docs = stage/'usr/share/doc/cos-sync'
        docs.mkdir(parents=True)
        shutil.copy2(rclone_notice, docs/'rclone-README.txt')
        subprocess.run([sys.executable, '-m', 'pip', 'install', '--no-compile', '--target', str(app/'vendor'), QT], check=True)
        write(stage/'usr/bin/cos-sync', '#!/bin/sh\nexec /usr/bin/python3 /usr/lib/cos-sync/desktop/linux/client.py "$@"\n', True)
        write(stage/'usr/share/applications/cos-sync.desktop', '[Desktop Entry]\nType=Application\nName=COS-SYNC\nExec=cos-sync\nIcon=/usr/lib/cos-sync/desktop/app.ico\nTerminal=false\nCategories=Utility;Network;\n')
        package_integration(stage)
        write(stage/'DEBIAN/control', f'''Package: cos-sync
Version: {version}
Section: utils
Priority: optional
Architecture: amd64
Maintainer: COS-SYNC Release <release@cos-sync.invalid>
Pre-Depends: python3 (>= 3.11), util-linux
Depends: systemd, xdg-utils, libegl1, libgl1, libglib2.0-0, libdbus-1-3, libfontconfig1, libfreetype6, libxkbcommon0, libxkbcommon-x11-0, libxcb-cursor0, libxcb-icccm4, libxcb-image0, libxcb-keysyms1, libxcb-render-util0, libxcb-xinerama0, libxcb-xkb1
Description: Tencent COS desktop bidirectional synchronization client
 Qt desktop control panel and shared Python/Rclone synchronization engine.
''')
        destination = output/f'COS-SYNC-{version}-Linux-amd64.deb'
        subprocess.run(['dpkg-deb', '--root-owner-group', '--build', str(stage), str(destination)], check=True)
        print(destination)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=ROOT/'work/dist')
    build(parser.parse_args().output.resolve())
