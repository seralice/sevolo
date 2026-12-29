"""Standalone sandbox entry point. Only standard library imports before confinement."""

from types import GeneratorType
import ctypes
import errno
import importlib
import json
import os
from pathlib import Path
import sys


def _windows():
    import msvcrt
    from ctypes.wintypes import HANDLE, DWORD

    # Refuse to import guest code if launched outside the expected Windows sandbox.
    kernel = ctypes.windll.kernel32
    token, size, isolated, job = HANDLE(), DWORD(), DWORD(), DWORD()
    process = HANDLE(-1)
    api = ctypes.windll.advapi32
    if not api.OpenProcessToken(process, 8, ctypes.byref(token)):
        raise RuntimeError
    try:
        if not api.GetTokenInformation(token, 29, ctypes.byref(isolated), 4, ctypes.byref(size)):
            raise RuntimeError
        if not isolated.value or not kernel.IsProcessInJob(process, None, ctypes.byref(job)) or not job.value:
            raise RuntimeError
    finally:
        kernel.CloseHandle(token)
    for fd in (0, 1):
        msvcrt.setmode(fd, os.O_BINARY)


def confine():
    if sys.platform == "win32":
        return _windows()
    import resource

    for key, limit in [
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_AS, 256 * 1024**2),
        (resource.RLIMIT_CPU, 3),
        (resource.RLIMIT_NOFILE, 32),
        (resource.RLIMIT_FSIZE, 256 * 1024),
    ]:
        resource.setrlimit(key, (limit, limit))
    # No exec, clone, networking, IPC, ptrace, mounts or system management.
    lib = ctypes.CDLL("libseccomp.so.2")
    lib.seccomp_init.restype = ctypes.c_void_p
    ctx = ctypes.c_void_p(lib.seccomp_init(0x50000 | errno.EPERM))
    if not ctx:
        raise RuntimeError
    allowed = """
        read write readv writev close lseek pread64 fstat newfstatat fstatat64 stat lstat statx
        open openat getdents64 readlink readlinkat getcwd access faccessat faccessat2
        brk mmap mprotect munmap mremap madvise futex getrandom
        rt_sigaction rt_sigprocmask rt_sigreturn sigaltstack
        getpid getppid gettid getuid geteuid getgid getegid uname
        clock_gettime gettimeofday time clock_nanosleep nanosleep select pselect6 sched_yield
        exit exit_group
    """
    for name in allowed.split():
        nr = lib.seccomp_syscall_resolve_name(name.encode("ascii"))
        if nr >= 0 and lib.seccomp_rule_add(ctx, 0x7FFF0000, nr, 0):
            raise RuntimeError
    if lib.seccomp_load(ctx):
        raise RuntimeError
    lib.seccomp_release(ctx)


class Widgets:
    def __init__(self, context):
        self.context = context
        self.items = []

    def frontend(self, name, render):
        self.context._register(("frontend", name), render)

    def badge(self, callback):
        self.items.append(["badge", callback()])

    def status(self, callback):
        self.items.append(["status", callback()])

    def panel(self, callback):
        self.items.append(["panel", callback()])


class Context:
    def __init__(self):
        self.ui = Widgets(self)
        self.tools = []
        self.commands = []
        self.handlers = {}

    def _register(self, key, fn):
        if key in self.handlers or not callable(fn):
            raise ValueError
        self.handlers[key] = fn

    def provider(self, name, complete):
        self._register(("provider", name), complete)

    def request(self, rule, value=None):
        send({"request": rule, "value": value})
        return json.loads(sys.stdin.buffer.readline())["result"]

    def tool(self, spec, fn):
        self._register(("tool", spec["name"]), fn)
        self.tools.append(spec)

    def command(self, name, fn, description):
        self._register(("command", name), fn)
        self.commands.append([name, description])


def send(packet):
    data = memoryview(json.dumps(packet, allow_nan=False).encode() + b"\n")
    while data:
        data = data[os.write(1, data) :]


def main():
    confine()
    base = Path(__file__).parent
    sys.path.append(str(base / "app"))
    sys.path.extend(str(path) for path in sorted((base / "wheels").glob("*.whl")))
    request = json.loads(sys.stdin.buffer.readline())
    sys.stdout = sys.stderr
    try:
        ctx = Context()
        importlib.import_module(request["entry"]).setup(ctx)
        if request["op"] == "describe":
            reply = [
                ctx.tools,
                ctx.commands,
                ctx.ui.items,
                [n for kind, n in ctx.handlers if kind == "provider"],
                [n for kind, n in ctx.handlers if kind == "frontend"],
            ]
        else:
            reply = ctx.handlers[request["op"], request["name"]](request["args"])
        if request["op"] == "provider" and isinstance(reply, GeneratorType):
            while True:
                try:
                    delta = next(reply)
                except StopIteration as done:
                    reply = {} if done.value is None else done.value
                    break
                send({"delta": delta})
                if json.loads(sys.stdin.buffer.readline()) != {"ack": True}:
                    raise ValueError
        send({"result": reply})
    except BaseException:
        send({"error": True})


if __name__ == "__main__":
    main()
