# Common code embedded in the Debian maintainer scripts.
set -e
umask 022
transition=/run/cos-sync-package-transition

userctl() {
    uid="$1"; shift
    name=$(getent passwd "$uid" | cut -d: -f1)
    [ -n "$name" ] || return 1
    runuser -u "$name" -- env "XDG_RUNTIME_DIR=/run/user/$uid" \
        "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$uid/bus" systemctl --user "$@"
}

reload_users() {
    for bus in /run/user/[0-9]*/bus; do
        [ -S "$bus" ] || continue
        uid=$(basename "$(dirname "$bus")")
        userctl "$uid" daemon-reload >/dev/null 2>&1 || true
    done
}

finish_transition() {
    restart="$1"
    reload_users
    if [ -f "$transition" ]; then
        if [ "$restart" = yes ]; then
            # Remove the inhibitor before restarting the timers.
            users=$(cat "$transition")
            unlink "$transition"
            for uid in $users; do
                userctl "$uid" start cos-sync.timer >/dev/null 2>&1 || true
            done
        else
            unlink "$transition"
        fi
    fi
}

check_processes() {
    /usr/bin/python3 - <<'PYTHON'
from pathlib import Path
import sys
paths = {
    b'/usr/lib/cos-sync/core/worker.py',
    b'/usr/lib/cos-sync/core/bridge.py',
    b'/usr/lib/cos-sync/desktop/linux/client.py',
    b'/usr/lib/cos-sync/runtime/linux/rclone',
}
for proc in Path('/proc').glob('[0-9]*/cmdline'):
    try:
        args = proc.read_bytes().split(b'\0')
    except OSError:
        continue
    if paths.intersection(args):
        print('COS-SYNC is running. Wait for synchronization to finish and exit the tray before retrying.', file=sys.stderr)
        raise SystemExit(1)
PYTHON
}

begin_transition() {
    if [ ! -f "$transition" ]; then
        : > "$transition"
        for bus in /run/user/[0-9]*/bus; do
            [ -S "$bus" ] || continue
            uid=$(basename "$(dirname "$bus")")
            if userctl "$uid" is-active --quiet cos-sync.timer; then
                printf '%s\n' "$uid" >> "$transition"
                if ! userctl "$uid" stop cos-sync.timer; then
                    finish_transition yes
                    return 1
                fi
            fi
        done
    fi
    if ! check_processes; then
        finish_transition yes
        return 1
    fi
}
