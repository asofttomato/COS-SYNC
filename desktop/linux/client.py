#!/usr/bin/env python3
"""Native Qt control panel for the shared private JSON bridge."""
import json
import sys
from datetime import datetime
from pathlib import Path

APP = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(APP/'core'))
sys.path.insert(0, str(APP/'vendor'))

from PySide6 import QtCore, QtGui, QtNetwork, QtWidgets as W

import app_config as cfg


class Bridge(QtCore.QObject):
    def __init__(self, window):
        super().__init__(window)
        self.process = QtCore.QProcess(self)
        self.process.setProgram(sys.executable)
        self.process.setArguments(['-u', str(APP/'core/bridge.py')])
        self.process.readyReadStandardOutput.connect(self.read)
        self.process.readyReadStandardError.connect(self.read_error)
        self.process.errorOccurred.connect(lambda _: window.note(self.process.errorString(), True))
        self.process.finished.connect(lambda *_: window.note('后台控制服务已退出，请重新启动客户端。', True))
        self.pending = []
        self.callback = None
        self.buffer = b''
        self.process.started.connect(self.next)
        self.process.start()

    def read_error(self):
        error = bytes(self.process.readAllStandardError()).decode('utf-8', errors='replace').strip()
        if error:
            self.parent().note(error[-600:], True)

    def call(self, action, data, callback):
        self.pending.append((action, data, callback))
        self.next()

    def next(self):
        if self.callback is not None or not self.pending or self.process.state() != QtCore.QProcess.Running:
            return
        action, data, self.callback = self.pending.pop(0)
        self.process.write((json.dumps({'action': action, 'data': data})+'\n').encode())

    def read(self):
        self.buffer += bytes(self.process.readAllStandardOutput())
        while b'\n' in self.buffer:
            line, self.buffer = self.buffer.split(b'\n', 1)
            callback, self.callback = self.callback, None
            if callback:
                try:
                    response = json.loads(line)
                except ValueError:
                    response = {'error': '后台返回了无效响应。'}
                callback(response)
            self.next()

    def close(self):
        self.process.closeWriteChannel()
        if not self.process.waitForFinished(1000):
            self.process.terminate()
            self.process.waitForFinished(1000)


class Window(W.QMainWindow):
    def __init__(self, app):
        super().__init__()
        self.app = app
        self.setWindowTitle('COS-SYNC · ' + cfg.VERSION)
        self.resize(930, 650)
        self.setMinimumSize(680, 520)
        self.state = {}
        self.ticket = ''
        self.quitting = False
        self.last_alert = ''
        central = W.QWidget()
        self.setCentralWidget(central)
        layout = W.QVBoxLayout(central)
        title = W.QLabel('COS-SYNC')
        title.setStyleSheet('font-size: 25px; font-weight: bold;')
        layout.addWidget(title)
        self.tabs = W.QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.feedback = W.QLabel('正在加载…')
        self.feedback.setWordWrap(True)
        layout.addWidget(self.feedback)
        self.overview()
        self.settings()
        self.risks()
        self.records()
        self.about()
        self.tray = W.QSystemTrayIcon(QtGui.QIcon(str(APP/'desktop/app.ico')), self)
        self.setWindowIcon(self.tray.icon())
        menu = W.QMenu(self)
        menu.addAction('打开控制面板', self.show_panel)
        menu.addAction('立即同步', lambda: self.act('sync'))
        menu.addAction('暂停 / 恢复', lambda: self.act('pause'))
        menu.addSeparator()
        menu.addAction('退出', self.quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda reason: self.show_panel() if reason in (W.QSystemTrayIcon.Trigger, W.QSystemTrayIcon.DoubleClick) else None)
        self.tray.setToolTip('COS-SYNC ' + cfg.VERSION)
        if W.QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()
        self.bridge = Bridge(self)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1500)
        self.refresh()

    def page(self, label):
        widget = W.QWidget()
        layout = W.QVBoxLayout(widget)
        self.tabs.addTab(widget, label)
        return layout

    @staticmethod
    def buttons(layout, *entries):
        row = W.QHBoxLayout()
        for label, callback in entries:
            button = W.QPushButton(label)
            button.clicked.connect(callback)
            row.addWidget(button)
        row.addStretch()
        layout.addLayout(row)

    @staticmethod
    def text_box():
        box = W.QPlainTextEdit()
        box.setReadOnly(True)
        return box

    def overview(self):
        layout = self.page('同步概览')
        self.status = W.QLabel('正在读取状态…')
        self.status.setWordWrap(True)
        self.status.setStyleSheet('font-size: 17px;')
        layout.addWidget(self.status)
        self.progress = W.QLabel()
        self.progress.setWordWrap(True)
        layout.addWidget(self.progress)
        self.buttons(layout, ('立即同步', lambda: self.act('sync')), ('暂停 / 恢复', lambda: self.act('pause')),
                     ('打开同步目录', lambda: self.act('open', {'kind':'local'})), ('查看风险', lambda: self.tabs.setCurrentIndex(2)))
        self.last = self.text_box()
        layout.addWidget(self.last, 1)

    def settings(self):
        layout = self.page('同步设置')
        form = W.QFormLayout()
        layout.addLayout(form)
        self.local = W.QLineEdit()
        row = W.QHBoxLayout()
        row.addWidget(self.local, 1)
        pick = W.QPushButton('选择…')
        pick.clicked.connect(self.choose)
        row.addWidget(pick)
        save = W.QPushButton('保存目录')
        save.clicked.connect(self.save_local)
        row.addWidget(save)
        form.addRow('本地同步目录', row)
        self.shared_ntfs = W.QCheckBox('Windows / Linux 双系统共用同一 NTFS 同步目录')
        form.addRow(self.shared_ntfs)
        self.bucket, self.region, self.prefix = (W.QLineEdit() for _ in range(3))
        self.access, self.secret = W.QLineEdit(), W.QLineEdit()
        for field in (self.access, self.secret):
            field.setEchoMode(W.QLineEdit.Password)
            field.setPlaceholderText('已有凭据时可留空')
        for label, field in [('COS 桶名', self.bucket), ('地域', self.region), ('远端子目录', self.prefix), ('SecretId', self.access), ('SecretKey', self.secret)]:
            form.addRow(label, field)
        self.buttons(layout, ('测试连接', lambda: self.save_cloud(False)), ('保存云端连接', lambda: self.save_cloud(True)))
        schedule = W.QFormLayout()
        layout.addLayout(schedule)
        self.periodic, self.login, self.startup = W.QCheckBox('定时同步'), W.QCheckBox('登录时同步'), W.QCheckBox('登录时启动托盘')
        self.interval = W.QSpinBox()
        self.interval.setRange(5, 10080)
        self.interval.setSuffix(' 分钟')
        schedule.addRow(self.periodic, self.interval)
        schedule.addRow(self.login, self.startup)
        self.buttons(layout, ('保存调度', self.save_schedule), ('保存自启动', lambda: self.act('startup', {'enabled': self.startup.isChecked()})))
        advanced = W.QFormLayout()
        layout.addLayout(advanced)
        self.days = W.QSpinBox()
        self.days.setRange(1, 90)
        self.capacity = W.QSpinBox()
        self.capacity.setRange(16, 10240)
        self.capacity.setSuffix(' MiB')
        self.bandwidth = W.QDoubleSpinBox()
        self.bandwidth.setRange(0, 1024)
        self.bandwidth.setSuffix(' MiB/s')
        advanced.addRow('恢复副本保留天数', self.days)
        advanced.addRow('恢复副本容量', self.capacity)
        advanced.addRow('带宽限制（0 为不限）', self.bandwidth)
        self.buttons(layout, ('保存高级设置', lambda: self.act('advanced', {'recovery_days': self.days.value(), 'recovery_mib': self.capacity.value(), 'bandwidth_mib': self.bandwidth.value()})))
        layout.addStretch()

    def risks(self):
        layout = self.page('风险与解锁')
        self.risk = self.text_box()
        layout.addWidget(self.risk)
        self.buttons(layout, ('确认本次变更', lambda: self.approve('')), ('以本地为最新', lambda: self.approve('local')), ('以云端为最新', lambda: self.approve('cloud')))
        self.lock = W.QLabel('请检查云端锁状态。')
        self.lock.setWordWrap(True)
        layout.addWidget(self.lock)
        self.buttons(layout, ('检查云端锁', lambda: self.act('lock')), ('人工解锁', self.unlock), ('恢复副本', lambda: self.act('open', {'kind':'recovery'})))

    def records(self):
        layout = self.page('用量与日志')
        self.usage = W.QLabel()
        self.usage.setWordWrap(True)
        layout.addWidget(self.usage)
        self.history = self.text_box()
        layout.addWidget(self.history, 1)
        self.logs = self.text_box()
        layout.addWidget(self.logs, 1)
        self.buttons(layout, ('刷新日志', lambda: self.act('logs')), ('日志目录', lambda: self.act('open', {'kind':'logs'})))

    def about(self):
        layout = self.page('版本与帮助')
        label = W.QLabel(f'COS-SYNC {cfg.VERSION} · Linux\n\n使用 Rclone Bisync 双向同步。首次合并前请核对两端目录。删除会双向传播。\n'
                         'Linux 由 systemd 用户任务执行定时同步，登录启动使用桌面自启动。\n'
                         '密钥保存在本机用户私有的配置目录。\n'
                         '更新请从项目发布页获取对应的 Linux 软件包。')
        label.setWordWrap(True)
        layout.addWidget(label)
        self.buttons(layout, ('配置目录', lambda: self.act('open', {'kind':'root'})), ('发布页', lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl('https://github.com/asofttomato/COS-SYNC/releases'))))
        layout.addStretch()

    def note(self, text, error=False):
        self.feedback.setText(text)
        self.feedback.setStyleSheet('color: #b3261e;' if error else '')

    def confirm(self, text):
        return W.QMessageBox.question(self, '确认操作', text, W.QMessageBox.Yes | W.QMessageBox.No, W.QMessageBox.No) == W.QMessageBox.Yes

    def choose(self):
        value = W.QFileDialog.getExistingDirectory(self, '选择本地同步目录', self.local.text())
        if value:
            self.local.setText(value)

    def save_local(self):
        shared = self.shared_ntfs.isChecked()
        message = '共享模式将使用 NTFS 目录内的共同历史，请确认两端使用同一目录和云端位置。' if shared else '新目录将建立独立同步历史。'
        if self.confirm('确认保存同步目录？\n'+message):
            self.act('local', {'local':self.local.text(), 'confirmed':True, 'shared_ntfs':shared})

    def save_cloud(self, commit):
        if commit and not self.confirm('确认保存云端连接？变更云端位置会重新合并文件。'):
            return
        self.act('cloud' if commit else 'test', {'bucket':self.bucket.text(), 'region':self.region.text(), 'prefix':self.prefix.text(), 'access_id':self.access.text(), 'secret':self.secret.text(), 'confirmed':True})

    def save_schedule(self):
        self.act('schedule', {'interval_minutes':self.interval.value(), 'schedule_enabled':self.periodic.isChecked(), 'sync_on_login':self.login.isChecked()})

    def approve(self, preference):
        alert = self.state.get('alert', {})
        plan = alert.get('plan')
        if not plan or bool(alert.get('choice')) != bool(preference):
            self.note('请先获取风险清单，并选择适当的确认方式。', True)
            return
        direction = {'local':'以本地为最新', 'cloud':'以云端为最新', '':'允许本次变更'}[preference]
        if self.confirm(direction+'？\n确认已核对风险清单。'):
            self.act('sync', {'plan':plan,'preference':preference})

    def unlock(self):
        if self.ticket and self.confirm('所有设备的同步任务和计划均已停止？'):
            self.act('unlock', {'ticket':self.ticket, 'confirmed':True})

    def act(self, action, data=None):
        self.note('正在处理…')
        def done(response):
            if 'error' in response:
                self.note(response['error'], True)
                return
            if action in ('lock','unlock'):
                self.ticket = response.get('ticket', '')
                self.lock.setText(response.get('message',''))
            elif action == 'logs':
                self.logs.setPlainText(response.get('text',''))
            elif action == 'cloud':
                self.access.clear()
                self.secret.clear()
            self.note(response.get('message','操作完成。'))
            self.refresh()
        self.bridge.call(action, data or {}, done)

    def refresh(self):
        if self.bridge.callback or self.bridge.pending:
            return
        self.bridge.call('state', {}, self.render)

    def render(self, state):
        if 'error' in state:
            self.note(state['error'], True)
            return
        config = state['config']
        if not self.state:
            self.local.setText(config.get('sync_local') or config.get('local') or '')
            self.shared_ntfs.setChecked(config.get('shared_ntfs',False))
            self.bucket.setText(config['cloud']['bucket'])
            self.region.setText(config['cloud']['region'])
            self.prefix.setText(config['cloud']['prefix'])
            self.interval.setValue(config['interval_minutes'])
            self.periodic.setChecked(config['schedule_enabled'])
            self.login.setChecked(config['sync_on_login'])
            self.startup.setChecked(config['app_autostart'])
            self.days.setValue(config['recovery_days'])
            self.capacity.setValue(config['recovery_mib'])
            self.bandwidth.setValue(config['bandwidth_mib'])
            self.note('已就绪。')
        self.state = state
        progress = state['progress']
        last = state['last']
        alert = state['alert']
        status = '同步中' if progress.get('running') else ('已暂停' if config['paused'] else '等待同步')
        self.status.setText(f'{status}  ·  {config.get("local") or "尚未配置目录"}')
        self.progress.setText(f'传输 {progress.get("bytes", 0)/1048576:.2f} MiB    检查 {progress.get("checks",0)}    请求 {progress.get("requests",0)}')
        self.last.setPlainText(f'最近任务 {last.get("completed", "—")}\n结果 {last.get("outcome", "—")}\n{last.get("error", "")}')
        self.risk.setPlainText('\n'.join(filter(None, [alert.get('message'), alert.get('details')])) or '暂无风险提醒。')
        if alert.get('id') and alert['id'] != self.last_alert:
            self.last_alert = alert['id']
            if not alert.get('seen'):
                self.tray.showMessage('COS-SYNC 同步需要处理', alert.get('message','')[:200])
                self.bridge.call('seen', {'id': alert['id']}, lambda _: None)
        usage = state['usage']
        totals = usage.get('totals', {})
        self.usage.setText(f'累计请求 {totals.get("requests",0)}  ·  流量 {totals.get("bytes",0)/1048576:.2f} MiB')
        history = []
        for row in usage['history']:
            date = datetime.fromtimestamp(row['started']).strftime('%m-%d %H:%M')
            requests = row.get('requests') or 0
            size = (row.get('bytes') or 0) / 1048576
            history.append(f'{date}  {row["outcome"]}  {requests} 次请求  {size:.2f} MiB  {row.get("error") or ""}')
        self.history.setPlainText('\n'.join(history))
        self.tray.setToolTip('COS-SYNC · '+status)

    def show_panel(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event):
        if not self.quitting and self.tray.isVisible():
            self.hide()
            event.ignore()
        else:
            event.accept()
            self.quit()

    def quit(self):
        if not self.quitting:
            self.quitting = True
            self.timer.stop()
            self.tray.hide()
            self.bridge.close()
            self.app.quit()


def main():
    app = W.QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    try:
        cfg.bootstrap(cfg.ROOT)
    except Exception as exc:
        W.QMessageBox.critical(None, 'COS-SYNC 启动失败', str(exc))
        return 1
    lock = QtCore.QLockFile(str(cfg.ROOT/'Cache/desktop.lock'))
    address = str(cfg.ROOT/'Cache/desktop.sock')
    if not lock.tryLock(0):
        if '--tray' not in sys.argv:
            socket = QtNetwork.QLocalSocket()
            socket.connectToServer(address)
            socket.waitForConnected(1000)
            socket.disconnectFromServer()
        return 0
    QtNetwork.QLocalServer.removeServer(address)
    server = QtNetwork.QLocalServer()
    window = Window(app)
    def activated():
        socket = server.nextPendingConnection()
        if socket:
            socket.deleteLater()
        window.show_panel()
    server.newConnection.connect(activated)
    server.listen(address)
    if '--tray' not in sys.argv or not window.tray.isVisible():
        window.show_panel()
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
