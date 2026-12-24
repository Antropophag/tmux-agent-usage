#!/usr/bin/env python3
"""Select a pane's Pi profile without exposing its process environment."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys


UNKNOWN_ENV = 'AGENT_USAGE_PROFILE_UNKNOWN'
_READ_AUTH = object()


def profile_path(value):
    """Accept absolute paths, including spaces, but not control characters."""
    if not isinstance(value, str) or not value.startswith('/') or len(value) > 4096:
        return None
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        return None
    try:
        return Path(value).resolve()
    except (OSError, ValueError, RuntimeError):
        return None


def cache_directory(home, agent_dir, auth_contents=_READ_AUTH):
    """Hash the profile and exact auth bytes; explicit None denotes missing auth.

    Callers can supply a frozen auth snapshot to avoid rereading a changed file.
    """
    base = Path(home) / '.cache/claude-usage/subscriptions'
    profile = profile_path(str(agent_dir)) if agent_dir is not None else None
    if profile is None:
        return base / 'unknown'
    digest = hashlib.sha256(os.fsencode(str(profile)) + b'\0')
    if auth_contents is _READ_AUTH:
        try:
            auth_contents = (profile / 'auth.json').read_bytes()
        except FileNotFoundError:
            auth_contents = None
        except OSError:
            return base / 'unknown'
    digest.update(b'missing' if auth_contents is None else b'auth\0' + auth_contents)
    return base / digest.hexdigest()


def _ps(arguments):
    try:
        result = subprocess.run(['ps'] + arguments, capture_output=True, text=True,
                                errors='replace', timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


def process_table():
    output = _ps(['-axo', 'pid=,ppid=,tty=,comm='])
    if output is None:
        return None
    processes = {}
    for line in output.splitlines():
        fields = line.split(None, 3)
        if len(fields) != 4:
            if line.strip():
                return None
            continue
        try:
            pid, parent = int(fields[0]), int(fields[1])
        except ValueError:
            return None
        processes[pid] = (parent, fields[2], fields[3])
    return processes


def _macos_process_arguments(pid):
    """KERN_PROCARGS2 retains the environment when Node's process.title hides it from ps."""
    import ctypes

    try:
        sysctl = ctypes.CDLL(None).sysctl
        sysctl.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_uint, ctypes.c_void_p,
                           ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p, ctypes.c_size_t]
        sysctl.restype = ctypes.c_int
        mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2, pid
        size = ctypes.c_size_t()
        if sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0:
            return None
        if not 4 < size.value <= 16 * 1024 * 1024:
            return None
        buffer = ctypes.create_string_buffer(size.value)
        if sysctl(mib, 3, buffer, ctypes.byref(size), None, 0) != 0:
            return None
        return buffer.raw[:size.value]
    except (AttributeError, OSError, OverflowError):
        return None


def _macos_native_environment(pid):
    data = _macos_process_arguments(pid)
    if not data or len(data) < 4 or not data.endswith(b'\0'):
        return None
    argc = int.from_bytes(data[:4], sys.byteorder, signed=True)
    if argc < 1 or argc > len(data):
        return None
    # Native layout: argc, executable NUL, padding NULs, argc argv strings,
    # then NUL-delimited environment. Empty argv slots survive process.title.
    offset = data.find(b'\0', 4)
    if offset == -1:
        return None
    while offset < len(data) and data[offset] == 0:
        offset += 1
    for _ in range(argc):
        end = data.find(b'\0', offset)
        if end == -1:
            return None
        offset = end + 1
    environment = {}
    for entry in data[offset:].split(b'\0'):
        if not entry:
            continue
        if b'=' not in entry:
            return None
        name, value = entry.decode(errors='surrogateescape').split('=', 1)
        if name in environment:
            return None
        environment[name] = value
    return environment or None


def process_environment(pid):
    """Read NUL-delimited process environments privately, failing closed."""
    if sys.platform.startswith('linux'):
        try:
            contents = Path('/proc/{}/environ'.format(pid)).read_bytes()
        except OSError:
            return None
        return dict(entry.decode(errors='surrogateescape').split('=', 1)
                    for entry in contents.split(b'\0') if b'=' in entry)
    if sys.platform == 'darwin':
        # ps's space-delimited output cannot distinguish assignments in path values.
        return _macos_native_environment(pid)
    return None


def _is_pi(pid, command):
    name = Path(command).name
    if name == 'pi':
        return True
    if name not in ('node', 'nodejs'):
        return False
    if sys.platform.startswith('linux'):
        try:
            arguments = [os.fsdecode(arg) for arg in Path('/proc/{}/cmdline'.format(pid)).read_bytes().split(b'\0') if arg]
        except OSError:
            return None
    else:
        output = _ps(['-p', str(pid), '-o', 'command='])
        if not output:
            return None
        try:
            arguments = shlex.split(output)
        except ValueError:
            return None
    return any(arg == 'pi' or arg.endswith('/bin/pi') or
               re.search(r'(?:^|/)pi-coding-agent/(?:dist|src)/cli\.(?:js|ts)$', arg)
               for arg in arguments[1:])


def _tty(value):
    return value.removeprefix('/dev/') if value else ''


def _ancestors(pid, processes):
    seen = set()
    while pid in processes and pid not in seen:
        seen.add(pid)
        yield pid
        pid = processes[pid][0]


def discover_profile(home, pane_pid=None, pane_tty=None):
    """Return the rootmost pane Pi profile, or None when detection is unsafe.

    Without pane context this is a standalone invocation and honors the caller's
    PI_CODING_AGENT_DIR. Pane invocations never use that inherited server value.
    """
    home = Path(home)
    if pane_pid is None and not pane_tty:
        if os.environ.get(UNKNOWN_ENV) == '1':
            return None
        return profile_path(os.environ.get('PI_CODING_AGENT_DIR') or str(home / '.pi/agent'))
    processes = process_table()
    if not processes:
        return None
    tty = _tty(pane_tty)
    tree = {pid for pid in processes if pane_pid in _ancestors(pid, processes)} if pane_pid else set()
    matching = {pid for pid, row in processes.items() if tty and tty not in ('?', '??', '-') and _tty(row[1]) == tty}
    if not tree and not matching:
        return None
    candidates = set()
    uncertain = set()
    for pid in tree | matching:
        result = _is_pi(pid, processes[pid][2])
        if result is None:
            uncertain.add(pid)
        elif result:
            candidates.add(pid)
    # Prefer the pane's process tree; tty is a fallback for reparented Pi.
    scope = tree if candidates & tree else tree | matching
    candidates &= scope
    rootmost = {pid for pid in candidates if not (set(_ancestors(processes[pid][0], processes)) & candidates)}
    if uncertain & scope or len(rootmost) > 1:
        return None
    if not rootmost:
        return home / '.pi/agent'
    environment = process_environment(rootmost.pop())
    if environment is None:
        return None
    if environment.get('PI_CODING_AGENT_DIR'):
        return profile_path(environment['PI_CODING_AGENT_DIR'])
    process_home = profile_path(environment.get('HOME', str(home)))
    return process_home / '.pi/agent' if process_home is not None else None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pane-pid', type=int)
    parser.add_argument('--pane-tty')
    parser.add_argument('--cache-dir', action='store_true')
    args = parser.parse_args(argv)
    home = Path.home()
    profile = discover_profile(home, args.pane_pid, args.pane_tty)
    cache = cache_directory(home, profile)
    if args.cache_dir:
        print(cache)
        return 0
    environment = os.environ.copy()
    environment['PI_CODING_AGENT_DIR'] = str(profile) if profile is not None else ''
    environment['AGENT_USAGE_CACHE_DIR'] = str(cache)
    if profile is None:
        environment[UNKNOWN_ENV] = '1'
    else:
        environment.pop(UNKNOWN_ENV, None)
    segment = Path(__file__).resolve().with_name('segment.sh')
    try:
        os.execve(str(segment), [str(segment)], environment)
    except OSError:
        return 1


if __name__ == '__main__':
    sys.exit(main())
