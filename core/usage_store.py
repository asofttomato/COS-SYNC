import ctypes
import contextlib
import json
import os
import sqlite3
import time
import uuid
from datetime import date, timedelta

from sync_runtime import save


@contextlib.contextmanager
def database(root):
    file = root / "Logs/usage.sqlite"
    file.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(file, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("""CREATE TABLE IF NOT EXISTS runs (
        id TEXT PRIMARY KEY, started REAL, finished REAL, outcome TEXT, requests INTEGER,
        bytes INTEGER, checks INTEGER, transfers INTEGER, duration REAL, error TEXT)""")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def start(root):
    identifier = uuid.uuid4().hex
    with database(root) as db:
        db.execute("INSERT INTO runs(id,started,outcome) VALUES(?,?,?)", (identifier, time.time(), "running"))
        db.execute("DELETE FROM runs WHERE started < ?", (time.time() - 90 * 86400,))
        db.execute("DELETE FROM runs WHERE id NOT IN (SELECT id FROM runs ORDER BY started DESC LIMIT 5000)")
    return identifier


def finish(root, identifier, status):
    with database(root) as db:
        db.execute("""UPDATE runs SET finished=?,outcome=?,requests=?,bytes=?,checks=?,transfers=?,
            duration=?,error=? WHERE id=?""", (
            time.time(), status["outcome"], status.get("requests", 0), status.get("bytes", 0),
            status.get("checks", 0), status.get("transfers", 0), status["duration"],
            status.get("error", ""), identifier))


def progress(root, value):
    save(root / "Logs/progress.json", {**value, "updated": time.time(), "pid": os.getpid()})


def memory_bytes():
    if os.name == "nt":
        class Counters(ctypes.Structure):
            _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong)] + [
                (name, ctypes.c_size_t) for name in ("PeakWorkingSetSize", "WorkingSetSize",
                "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]
        value = Counters()
        value.cb = ctypes.sizeof(value)
        kernel = ctypes.WinDLL('kernel32')
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        handle = kernel.GetCurrentProcess()
        get_info = ctypes.WinDLL('psapi').GetProcessMemoryInfo
        get_info.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
        get_info(handle, ctypes.byref(value), value.cb)
        return value.WorkingSetSize
    try:
        with open("/proc/self/statm") as stream:
            return int(stream.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except OSError:
        return None


def summary(root):
    with database(root) as db:
        rows = [dict(row) for row in db.execute("SELECT * FROM runs ORDER BY started DESC LIMIT 30")]
        totals = dict(db.execute("""SELECT COALESCE(SUM(bytes),0) AS bytes,
            COALESCE(SUM(requests),0) AS requests, COUNT(*) AS runs FROM runs WHERE finished IS NOT NULL""").fetchone())
        today = time.mktime(date.today().timetuple())
        today_totals = dict(db.execute('SELECT COUNT(*) AS runs FROM runs WHERE started >= ?', (today,)).fetchone())
        daily = [dict(row) for row in db.execute("""SELECT date(started,'unixepoch','localtime') AS day,
            SUM(COALESCE(bytes,0)) AS bytes,SUM(COALESCE(requests,0)) AS requests FROM runs
            WHERE started >= ? GROUP BY day""", (today - 6 * 86400,))]
    series = {item["day"]: item for item in daily}
    days = [(date.today() - timedelta(days=n)).isoformat() for n in range(6, -1, -1)]
    return {"history": rows, "totals": totals, "today": today_totals,
            "daily": [series.get(day, {"day": day, "bytes": 0, "requests": 0}) for day in days]}
