"""Keeps the Python environment that serves Qwen 4 on this machine and nowhere else.

Hark's set-up copies this file into that environment as hark_guard.py, with a .pth file that imports it, so it
runs at the start of EVERY Python process of that environment, before any of MTPLX's code. That matters
because MTPLX's "serve" command replaces itself with a fresh Python process: a guard installed by a launcher
script would be gone at that moment, this one is installed again.

What it does (a Python audit hook, which cannot be removed once installed):
  * any network use other than the loopback address raises an error;
  * only Apple's own tools and this Python can be started as programs;
  * with HARK_OWNERS=<file of process ids> set, the process ends once none of those processes has been
    alive for HARK_GRACE seconds (default 30), so the model (some 25 GB) never stays in memory on its own.

HARK_GUARD=off switches it off. Only Hark's set-up does that, for the one pip run that fetches packages.
"""
import os
import sys
import threading
import time

LOOPBACK = {"127.0.0.1", "::1", "localhost", "", None}
APPLE = ("/usr/bin/", "/usr/sbin/", "/bin/", "/sbin/", "/usr/libexec/", "/System/")
TOOLS = {"sysctl", "vm_stat", "ioreg", "sw_vers", "uname", "pmset", "system_profiler", "memory_pressure", "ps"}
NETWORK = {"socket.connect", "socket.bind", "socket.sendto", "socket.sendmsg"}
NAMES = {"socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyname_ex", "socket.gethostbyaddr"}
STARTS = {"subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn"}


def note(text):
    try:
        print(f"[hark-guard {time.strftime('%H:%M:%S')}] {text}", file=sys.stderr, flush=True)
    except Exception:
        pass


def text(value):
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else value


def local(address):
    """True for an address on this machine: a loopback host or a socket file."""
    if isinstance(address, (str, bytes)):               # a Unix socket path
        return True
    if isinstance(address, tuple) and address:
        return text(address[0]) in LOOPBACK
    return False


def program(event, args):
    """The program an audit event is about to start."""
    try:
        if event == "subprocess.Popen":
            executable, argv = (list(args) + [None, None])[:2]
            if executable:
                return os.fsdecode(executable)
            if isinstance(argv, (list, tuple)):
                return os.fsdecode(argv[0]) if argv else ""
            return os.fsdecode(argv).split()[0] if argv else ""
        if event == "os.system":
            return os.fsdecode(args[0]).split()[0] if args and args[0] else ""
        if event == "os.spawn":
            return os.fsdecode(args[1]) if len(args) > 1 else ""
        return os.fsdecode(args[0]) if args and args[0] else ""          # os.exec, os.posix_spawn
    except Exception:
        return "?"


def same_python(name):
    try:
        return bool(name) and os.path.realpath(name) == os.path.realpath(sys.executable)
    except Exception:
        return False


def guard(event, args):
    if event in NETWORK:
        address = args[1] if len(args) > 1 else None
        if not local(address):
            note(f"refused: {event} {address!r}")
            raise PermissionError(f"Hark keeps the language model offline: {event} {address!r}")
    elif event in NAMES:
        host = text(args[0]) if args else None
        if host not in LOOPBACK:
            note(f"refused: {event} {host!r}")
            raise PermissionError(f"Hark keeps the language model offline: {event} {host!r}")
    elif event in STARTS:
        name = program(event, args)
        if not (name.startswith(APPLE) or name in TOOLS or same_python(name)):
            note(f"refused: starting {name!r}")
            raise PermissionError(f"Hark does not let the language model server start {name!r}")


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def owners(path):
    try:
        with open(path) as file:
            return [int(word) for word in file.read().split() if word.isdigit() and int(word) > 1]
    except OSError:
        return []


def watch(path, grace):
    """Ends this process once no process named in the owners file has been alive for `grace` seconds."""
    def loop():
        seen = time.monotonic()
        while True:
            time.sleep(2.0)
            if any(alive(pid) for pid in owners(path)):
                seen = time.monotonic()
            elif time.monotonic() - seen > grace:
                note("no Hark process is left; stopping")
                os._exit(0)
    threading.Thread(target=loop, daemon=True, name="hark-owner-watch").start()


def install():
    if os.environ.get("HARK_GUARD", "").strip().lower() == "off":
        return
    sys.addaudithook(guard)
    path = os.environ.get("HARK_OWNERS", "")
    if path:
        try:
            grace = max(5.0, float(os.environ.get("HARK_GRACE", "") or 30.0))
        except ValueError:
            grace = 30.0
        watch(path, grace)


install()
