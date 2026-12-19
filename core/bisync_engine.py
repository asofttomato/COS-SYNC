"""Thin scheduling/locking layer around the official rclone bisync command."""
import collections
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path, PurePosixPath

from cos_lock import CONTROL
from safety import Risk, guard, check_identity, make_client, lock_key, OWNER, MARKER, SHARED
from sync_runtime import save, local_lock
from shared_history import SharedHistory, ENCODING, RCLONE_VERSION
import app_config
import usage_store


def ntfs_windows_names(path):
    """Use the effective mount, including nested mounts and bind mounts."""
    if not app_config.LINUX:
        return False
    result = subprocess.run(['findmnt', '--json', '--first-only', '--target', str(path),
                             '--output', 'FSTYPE,OPTIONS'], capture_output=True, text=True, check=True)
    mount = json.loads(result.stdout)['filesystems'][0]
    return mount['fstype'] in ('ntfs3', 'ntfs', 'fuseblk') and 'windows_names' in mount['options'].split(',')


GATE = {"engine": "official-bisync", "release": "2.0.1", "message": "Update the COSserver client."}


def trim_recovery(root, days=7, mib=512):
    recovery = root / "Recovery"
    if not recovery.exists():
        return
    files = []
    for file in recovery.rglob("*"):
        if file.is_symlink() or (hasattr(file, "is_junction") and file.is_junction()):
            raise RuntimeError("Recovery contains a link. Inspect before cleanup.")
        if file.is_file():
            batch = file.relative_to(recovery).parts[0]
            timestamp = re.match(r"^(?:migration-)?(\d{8}-\d{6})(?:-|$)", batch)
            if timestamp:
                retained_at = datetime.strptime(timestamp[1], "%Y%m%d-%H%M%S").timestamp()
                files.append((retained_at, file.stat().st_size, file))
    total = sum(size for _, size, _ in files)
    cutoff = time.time() - days * 86400
    for modified, size, file in sorted(files):
        if modified < cutoff or total > mib * 1024 * 1024:
            file.unlink()
            total -= size


class Bisync:
    def __init__(self, root, settings):
        self.root, self.settings = root, settings
        self.shared = settings.get('shared_ntfs', False)
        self.shared_handoff = False
        self.handoff_max_delete = 0
        self.shared_generation = None
        self.encoding_migration = False
        self.local, self.executable = Path(settings['local']), str(app_config.RCLONE)
        self.exclude_shared = self.shared or (self.local/SHARED/'Cache/journal.lock').is_file()
        cloud = settings['cloud']
        self.demo = settings['demo']
        self.prefix = '' if self.demo else cloud['prefix']
        self.remote = str(app_config.DEMO/'Cloud') if self.demo else 'cos:' + cloud['bucket'] + ('/' + self.prefix if self.prefix else '')
        self.control_prefix = (self.prefix + '/' if self.prefix else '') + CONTROL
        self.cloud_lock = lock_key(settings)
        self.old_locks = (self.control_prefix + '/sync.lock', self.control_prefix + '/journal-v2.lock')
        self.cos = make_client(root, settings)
        self.owner = (uuid.uuid4().hex + "\n").encode()
        self.scope = app_config.binding(settings)
        self.state = root/'Cache'/('Bisync-'+self.scope)
        self.status_file = self.state/'identity.json'
        self.log = root / "Logs/bisync.log"
        self.common = [
            "--config", os.devnull if self.demo else str(root / "Config/rclone.conf"),
            "--use-server-modtime", "--fast-list", "--s3-no-check-bucket",
            "--contimeout", "8s", "--timeout", "30s",
            "--retries", "2", "--low-level-retries", "2",
        ]
        self.ntfs_encoding = ntfs_windows_names(self.local) if self.local.is_dir() else False
        if self.ntfs_encoding:
            # Rclone applies encoding to command-line roots as well as file names.
            if any(char in str(base) for base in (self.local, self.root) for char in (':', '：', '‛')):
                raise Risk('NTFS 编码模式下同步根目录和配置目录路径不能包含冒号或编码转义符。')
            self.common += ['--local-encoding', ENCODING if self.shared else 'Slash,Dot,Colon']
        elif self.shared:
            self.common += ['--local-encoding', ENCODING]
        self.requests = collections.Counter()
        self.outcome = "synchronized"
        self.metrics = {"bytes": 0, "checks": 0, "transfers": 0, "speed": 0}
        self.started = time.time()
        limit = self.settings.get("bandwidth_mib", 0)
        if limit:
            self.common += ["--bwlimit", f"{limit}M"]

    def report(self, stats=None):
        usage_store.progress(self.root, {"running": True, "started": self.started,
            "bytes": self.metrics["bytes"] + (stats or {}).get("bytes", 0),
            "checks": self.metrics["checks"] + (stats or {}).get("checks", 0),
            "transfers": self.metrics["transfers"] + (stats or {}).get("transfers", 0),
            "speed": (stats or {}).get("speed", 0),
            "requests": sum(self.requests.values()) + self.cos.requests})

    def command(self, *args):
        options = self.common.copy()
        if args[0] not in ('copyto', 'md5sum', 'rc'):
            options.extend(["--exclude", "/" + OWNER, "--exclude", f"/{CONTROL}/**"])
            if self.exclude_shared and not (self.shared and args[0] == 'lsjson' and args[1] == self.remote):
                options.extend(["--exclude", "/" + SHARED, "--exclude", f"/{SHARED}/**"])
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        latest = {}
        errors = []
        with tempfile.TemporaryFile(mode="w+b") as output:
            process = subprocess.Popen([self.executable, *args, *options, "-vv", "--dump", "headers",
                                       "--use-json-log", "--stats", "1s"],
                                      stdout=output, stderr=subprocess.PIPE, text=True,
                                      encoding="utf-8", errors="replace", creationflags=flags, env={k:v for k,v in os.environ.items() if not k.upper().startswith("RCLONE_")})
            if self.log.exists() and self.log.stat().st_size > 5 * 1024 * 1024:
                self.log.replace(self.log.with_suffix(".previous.log"))
            with self.log.open("a", encoding="utf-8") as stream:
                for line in process.stderr:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    message = entry.get("msg", "")
                    if entry.get('level') in ('error','critical','fatal'):
                        errors.append(message[:500])
                    self.requests.update(re.findall(r"\b(GET|HEAD|POST|PUT|DELETE) [^\n]*HTTP/", message))
                    if "stats" in entry:
                        latest = entry["stats"]
                        self.report(latest)
                    if entry.get("level") in ("info", "error", "warning", "notice", "critical"):
                        # Only operational messages are retained. HTTP headers stay in memory.
                        stream.write(f"{entry.get('time','')} {entry.get('level','')} {message}\n")
                process.stderr.close()
            code = process.wait()
            for key in ("bytes", "checks", "transfers"):
                self.metrics[key] += latest.get(key, 0)
            self.report()
            output.seek(0)
            stdout = output.read().decode("utf-8", errors="replace")
        if code:
            detail = " / ".join(dict.fromkeys(errors[-4:])) or "请查看运行日志。"
            if re.search(r"too many deletes|access test failed|empty current|prior .*listing|check file check failed", detail,re.I):
                raise Risk(detail)
            raise RuntimeError(f"Rclone {code} · {detail}")
        return stdout

    def retire_old_clients(self):
        expected = json.dumps(GATE, separators=(",", ":")).encode()
        for key in self.old_locks:
            status, data = self.cos.checked("GET", key, allowed=(200, 404))
            if data == expected:
                continue
            # The previous normal gate at sync.lock already blocked version 1 clients.
            if key == self.old_locks[0] and status == 200:
                try:
                    if json.loads(data).get("protocol") == 2:
                        self.cos.put_json(key, GATE)
                        continue
                except (ValueError, AttributeError):
                    pass
            if not self.cos.acquire(self.owner, key):
                raise RuntimeError("An older client may still be syncing. Wait for it to finish.")
            self.cos.put_json(key, GATE)

    def inventory(self, path, hashes):
        fields = ("--hash-type", "md5") if hashes else ()
        data = self.command("lsjson", str(path), "--recursive", "--files-only",
                            "--no-modtime", "--no-mimetype", *fields)
        return {entry["Path"]: entry for entry in json.loads(data)}

    def initialize(self, conflicts, preference, losing):
        marker = self.local / MARKER
        marker_key = (self.prefix + "/" if self.prefix else "") + MARKER
        status, data = self.cos.checked("GET", marker_key, allowed=(200, 404))
        if status == 404:
            data = b"COSserver sync access marker. Keep this file.\n"
            self.cos.checked("PUT", marker_key, data=data)
        if not marker.exists():
            marker.write_bytes(data)
        recovery = self.root / "Recovery" / ("migration-" + time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8])
        for name in conflicts:
            relative = PurePosixPath(name)
            if relative.is_absolute() or ".." in relative.parts or "\\" in name:
                raise ValueError("Unsafe migration filename.")
            # Use Rclone's logical name for encoded paths, including Windows.
            # String concatenation avoids treating a filename like a:b as a drive.
            source = f"{self.local}/{name}" if preference == 'cloud' else f"{self.remote}/{name}"
            if self.shared or self.ntfs_encoding or os.name == 'nt':
                target = f"{recovery}/{name}"
                self.command('copyto', source, target)
                checksum = self.command('md5sum', target).split()[0]
            else:
                target = recovery.joinpath(*relative.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                self.command('copyto', source, str(target))
                import hashlib
                with target.open('rb') as backup:
                    checksum = hashlib.file_digest(backup, 'md5').hexdigest()
            if checksum != losing[name]['Hashes']['md5']:
                raise Risk('备份校验失败或源文件已变化，取消覆盖。')
        self.execute(initial=True, preference=preference)
        self.command("check", str(self.local), self.remote)

    def execute(self, initial=False, preference=""):
        recovery = self.root / "Recovery" / (time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8])
        args = ["bisync", str(self.local), self.remote, "--compare", "size,checksum",
                "--workdir", str(self.state), "--backup-dir1", str(recovery),
                "--check-access", "--check-filename", MARKER,
                "--resilient", "--recover", "--max-lock", "2m"]
        if self.shared_handoff and not initial:
            args += ['--max-delete', str(self.handoff_max_delete)]
        if initial:
            # Both directions were backed up explicitly; don't create a second copy.
            del args[args.index('--backup-dir1'):args.index('--backup-dir1')+2]
            args += ["--resync", "--resync-mode", "path2" if preference == "cloud" else "path1"]
        self.command(*args)

    def review(self, approval, preference):
        # Avoid reading every local file twice for low-risk incremental runs.
        hashes = not self.status_file.exists() or bool(approval)
        left = self.inventory(self.local, hashes)
        right = self.inventory(self.remote, hashes)
        try:
            conflicts = guard(self, left, right, approval, preference)
        except Risk as risk:
            if not risk.plan or hashes:
                raise
            # Only plans requiring consent need content fingerprints.
            guard(self, self.inventory(self.local, True), self.inventory(self.remote, True), approval)
            raise Risk('检查期间清单发生变化，请等待文件稳定后重试。')
        return conflicts, left if preference == 'cloud' else right

    def run_shared(self, approval, preference):
        if not self.local.is_dir() or self.local.resolve() != self.local:
            raise Risk('共享 NTFS 同步目录缺失或被重定向。')
        cfg_version = subprocess.check_output([self.executable, 'version'], text=True).splitlines()[0]
        if cfg_version != 'rclone v'+RCLONE_VERSION:
            raise Risk('共享历史需要与现有格式匹配的 Rclone 1.76.0。')
        # Rclone adds encoding to root paths too, so require roots that can be
        # passed unchanged to either platform's local backend.
        for base in (self.local, self.root):
            for part in base.parts[1:]:
                if (part.endswith((' ', '.', '．')) or
                        any(char in '<>:"?*|\\／＜＞＂：？＊｜＼‛' or ord(char)<32 or 0x2400<=ord(char)<=0x2421 or 0xd800<=ord(char)<=0xdfff for char in part)):
                    raise Risk('共享模式要求同步根目录和程序数据目录路径使用普通 Windows 兼容名称。')
        history = SharedHistory(self)
        history.validate_location()
        history.directory.mkdir(exist_ok=True)
        with local_lock(history.directory):
            self.report()
            if not self.cos.acquire(self.owner, self.cloud_lock):
                self.outcome = 'busy'
                return
            try:
                history.load()
                work = Path(tempfile.mkdtemp(prefix='shared-bisync-', dir=self.root/'Cache'))
                begun = committed = False
                try:
                    history.stage(work)
                    conflicts, losing = self.review(approval, preference)
                    history.validate_location()
                    # From this point onward, an interruption must freeze the previous
                    # history. Never run a later system against a stale successful pair.
                    begun = True
                    history.begin()
                    if not self.status_file.exists():
                        if not self.demo:
                            self.retire_old_clients()
                        self.initialize(conflicts, preference, losing)
                    else:
                        self.execute()
                    history.commit()
                    committed = True
                finally:
                    if not begun or committed:
                        shutil.rmtree(work)
                trim_recovery(self.root, self.settings['recovery_days'], self.settings['recovery_mib'])
            finally:
                self.cos.release(self.owner, self.cloud_lock)

    def run(self, approval='', preference=''):
        if self.shared:
            return self.run_shared(approval, preference)
        identity, owner_id = check_identity(self)
        self.report()
        if not self.cos.acquire(self.owner, self.cloud_lock):
            self.outcome = 'busy'
            return
        try:
            conflicts, losing = self.review(approval, preference)
            if check_identity(self)[0] != identity:
                raise Risk('检查期间目录发生变化。')
            owner = self.local/OWNER
            if not owner.exists():
                with owner.open('x') as stream:
                    stream.write(owner_id)
            if not self.status_file.exists():
                if not self.demo:
                    self.retire_old_clients()
                self.initialize(conflicts, preference, losing)
                save(self.status_file, identity)
            else:
                self.execute()
                save(self.status_file, identity)
            trim_recovery(self.root, self.settings['recovery_days'], self.settings['recovery_mib'])
        finally:
            self.cos.release(self.owner, self.cloud_lock)
