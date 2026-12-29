"""Shared lightweight process evidence; no global client/config initialization."""
import subprocess
import time
import signal
import os
import shutil
import sys
from functools import lru_cache


def request_provider_exit(*, send, interrupt, delegated_antigravity=False,
                          shell_exit=False, pause=time.sleep):
    """The existing dashboard exit policy, with proven effects injected.

    Callers own admission and liveness. Submission never proves termination.
    A delegated stream runner must survive to publish its provider's outcome.
    """
    if delegated_antigravity:
        interrupt(signal.SIGINT)
        return 'interrupt-sent'
    if shell_exit:
        send('exit', 'Enter')
        return 'shell-exit-sent'
    send('-l', '/exit')
    pause(0.3)
    send('C-m')
    return 'exit-sent'


class ClientError(RuntimeError):
    pass



def integer(value, minimum=0):
    return type(value) is int and value >= minimum



def remaining(deadline, limit=5):
    if deadline is None:
        return limit
    budget = deadline - time.monotonic()
    if budget <= 0:
        raise ClientError('OBSERVATION_INCOMPLETE')
    return min(limit, budget)



@lru_cache(maxsize=1)
def _darwin_bsd_reader():
    import ctypes as c

    # Public macOS sys/proc_info.h: struct proc_bsdinfo (PROC_PIDTBSDINFO).
    class BSDInfo(c.Structure):
        _fields_ = [
            ('flags', c.c_uint32), ('status', c.c_uint32), ('exit_status', c.c_uint32),
            ('pid', c.c_uint32), ('ppid', c.c_uint32), ('uid', c.c_uint32),
            ('gid_through_reserved', c.c_uint32 * 6),
            ('comm', c.c_char * 16), ('name', c.c_char * 32),
            ('nfiles_through_nice', c.c_uint32 * 6),
            ('start_sec', c.c_uint64), ('start_usec', c.c_uint64),
        ]

    read = c.CDLL('/usr/lib/libproc.dylib').proc_pidinfo
    read.argtypes = (c.c_int, c.c_int, c.c_uint64, c.c_void_p, c.c_int)
    read.restype = c.c_int
    sandboxed = c.CDLL('/usr/lib/libsandbox.1.dylib').sandbox_check
    sandboxed.argtypes = (c.c_int, c.c_char_p, c.c_int)
    sandboxed.restype = c.c_int

    def read_info(pid):
        # A restricted caller can have different rights from a spawned ps.
        if sandboxed(os.getpid(), None, 0) != 0:
            return None
        info = BSDInfo()
        size = c.sizeof(info)
        return info if read(pid, 3, 0, c.byref(info), size) == size else None

    return read_info


def _darwin_start(pid):
    try:
        info = _darwin_bsd_reader()(pid)
        # Let ps decide about exiting, stopped, inaccessible or foreign processes.
        if (info is not None and info.pid == pid and info.uid == os.geteuid()
                and info.status in (2, 3) and not info.flags & 4  # SRUN/SSLEEP, !PROC_FLAG_INEXIT
                and info.start_sec and info.start_usec < 1_000_000):
            # Apple ps prints local time with the C locale's %c. asctime uses
            # English names and a space-padded day without changing the locale.
            return time.asctime(time.localtime(info.start_sec))
    except (ImportError, AttributeError, OSError, OverflowError, ValueError):
        pass
    return None


def process_start(pid, *, deadline=None):
    if not integer(pid,1):
        return None
    if sys.platform == 'darwin' and pid <= 2**31-1 and shutil.which('ps') == '/bin/ps':
        remaining(deadline, 3)
        birth = _darwin_start(pid)
        if birth is not None:
            return birth
    try:
        # procps -p visits the entire process table. Keep lstart formatting
        # and the original selector for custom ps and older implementations.
        def read(selector):
            return subprocess.run(['ps', selector, str(pid), '-o', 'lstart='], capture_output=True, text=True,
                                  env=dict(os.environ, LC_ALL='C'), timeout=remaining(deadline, 3))

        if sys.platform == 'linux' and shutil.which('ps') in ('/usr/bin/ps', '/bin/ps'):
            result = read('--quick-pid')
            if result.returncode and result.stderr:
                result = read('-p')
        else:
            result = read('-p')
        if result.returncode == 1 and not result.stderr:
            return 'absent'
        return result.stdout.strip() if result.returncode == 0 and result.stdout.strip() else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def process_snapshot(*, deadline=None, include_groups=False):
    """One ephemeral PID/parent/UID/birth observation; never cache it."""
    try:
        fields = 'pid=,ppid=,uid=,pgid=,lstart=' if include_groups else 'pid=,ppid=,uid=,lstart='
        result = subprocess.run(['ps', '-axo', fields],
                                capture_output=True, text=True, env=dict(os.environ, LC_ALL='C'),
                                timeout=remaining(deadline))
        if result.returncode:
            return None
        rows = {}
        for line in result.stdout.splitlines():
            count = 4 if include_groups else 3
            parts = line.split(maxsplit=count)
            if len(parts) != count + 1 or not all(value.isdigit() for value in parts[:count]) or not parts[count].strip():
                return None
            pid, parent, owner = map(int, parts[:3])
            if pid in rows:
                return None
            rows[pid] = (parent, owner, parts[count].strip())
            if include_groups:rows[pid] += (int(parts[3]),)
        return rows or None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def snapshot_belongs_to(rows, child, parent, uid):
    if not isinstance(rows, dict):
        return False
    seen = set()
    while child != parent:
        if child in seen or child not in rows or rows[child][1] != uid:
            return False
        seen.add(child)
        child = rows[child][0]
    return parent in rows and rows[parent][1] == uid


def belongs_to(provider, runner, uid, *, deadline=None):
    """An ephemeral same-UID parent chain, never a persisted second PID table."""
    try:
        result=subprocess.run(['ps','-axo','pid=,ppid=,uid='],capture_output=True,text=True,timeout=remaining(deadline))
        if result.returncode:return False
        rows={}
        for line in result.stdout.splitlines():
            parts=line.split()
            if len(parts)>=3 and all(x.isdigit() for x in parts[:3]):
                pid,parent,owner=map(int,parts[:3]);rows[pid]=(parent,owner)
        seen=set();current=provider
        while current!=runner:
            if current in seen or current not in rows or rows[current][1]!=uid:return False
            seen.add(current);current=rows[current][0]
        return runner in rows and rows[runner][1]==uid
    except (OSError,ValueError,subprocess.SubprocessError):return False
