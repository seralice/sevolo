"""Launch a staged interpreter with a fresh Windows AppContainer and a one-process job."""

import ctypes as c
import io
import msvcrt
import os
import shutil
import socket
import subprocess
import sys
import sysconfig
import uuid
import zipfile
from contextlib import ExitStack, contextmanager, suppress
from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR, LPWSTR
from functools import lru_cache
from pathlib import Path

from sevolo.docker_worker import _connect

PTR = c.c_void_p
SIZE = c.c_size_t
kernel = c.WinDLL("kernel32", use_last_error=True)
userenv = c.WinDLL("userenv", use_last_error=True)
security = c.WinDLL("advapi32", use_last_error=True)


def _api(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.restype, fn.argtypes = result, args
    return fn


def _check(value, operation="Windows API"):
    if not value:
        raise ValueError(f"{operation} 失败 (Win32 {c.get_last_error()})")
    return value


_close = _api(kernel, "CloseHandle", BOOL, HANDLE)
_create_profile = _api(
    userenv, "CreateAppContainerProfile", c.c_long, LPCWSTR, LPCWSTR, LPCWSTR, PTR, DWORD, PTR
)
_delete_profile = _api(userenv, "DeleteAppContainerProfile", c.c_long, LPCWSTR)
_sid_text = _api(security, "ConvertSidToStringSidW", BOOL, PTR, PTR)
_free_sid = _api(security, "FreeSid", PTR, PTR)
_free = _api(kernel, "LocalFree", PTR, PTR)
_create_job = _api(kernel, "CreateJobObjectW", HANDLE, PTR, LPCWSTR)
_set_job = _api(kernel, "SetInformationJobObject", BOOL, HANDLE, DWORD, PTR, DWORD)
_assign = _api(kernel, "AssignProcessToJobObject", BOOL, HANDLE, HANDLE)
_init = _api(kernel, "InitializeProcThreadAttributeList", BOOL, PTR, DWORD, DWORD, PTR)
_update = _api(kernel, "UpdateProcThreadAttribute", BOOL, PTR, DWORD, SIZE, PTR, SIZE, PTR, PTR)
_delete = _api(kernel, "DeleteProcThreadAttributeList", None, PTR)
_create = _api(kernel, "CreateProcessW", BOOL, LPCWSTR, LPWSTR, PTR, PTR, BOOL, DWORD, PTR, LPCWSTR, PTR, PTR)
_resume = _api(kernel, "ResumeThread", DWORD, HANDLE)
_kill = _api(kernel, "TerminateProcess", BOOL, HANDLE, DWORD)
_wait = _api(kernel, "WaitForSingleObject", DWORD, HANDLE, DWORD)
_exit = _api(kernel, "GetExitCodeProcess", BOOL, HANDLE, PTR)


class _Startup(c.Structure):
    _fields_ = [
        ("cb", DWORD),
        ("reserved", PTR),
        ("desktop", PTR),
        ("title", PTR),
        ("dimensions", DWORD * 7),
        ("flags", DWORD),
        ("show", c.c_ushort),
        ("reserved_size", c.c_ushort),
        ("reserved_bytes", PTR),
        ("stdin", HANDLE),
        ("stdout", HANDLE),
        ("stderr", HANDLE),
        ("attributes", PTR),
    ]


class _Capabilities(c.Structure):
    _fields_ = [("sid", PTR), ("capabilities", PTR), ("count", DWORD), ("reserved", DWORD)]


class _Process(c.Structure):
    _fields_ = [("process", HANDLE), ("thread", HANDLE), ("pid", DWORD), ("tid", DWORD)]

    def wait(self, timeout):
        status = _wait(self.process, max(0, int(timeout * 1000)))
        if status == 258:
            raise subprocess.TimeoutExpired("AppContainer", timeout)
        _check(status == 0)
        code = DWORD()
        _check(_exit(self.process, c.byref(code)))
        return code.value


class _Limits(c.Structure):
    _fields_ = [
        ("cpu", c.c_int64),
        ("job_cpu", c.c_int64),
        ("flags", DWORD),
        ("min", SIZE),
        ("max", SIZE),
        ("active", DWORD),
        ("affinity", SIZE),
        ("priority", DWORD),
        ("scheduling", DWORD),
        ("io", c.c_uint64 * 6),
        ("memory", SIZE),
        ("other", SIZE * 3),
    ]


@lru_cache(maxsize=1)
def _stdlib():
    root = Path(sysconfig.get_path("stdlib"))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for base, dirs, files in os.walk(root):
            dirs[:] = [
                d
                for d in dirs
                if d not in {"site-packages", "test", "tests", "__pycache__", "idlelib", "ensurepip", "venv"}
            ]
            for filename in files:
                if filename.endswith(".py"):
                    path = Path(base, filename)
                    archive.write(path, path.relative_to(root))
    return buffer.getvalue()


def _stage(stage):
    # Never change ACLs on the project, the user's Python installation or their venv.
    root = Path(sys.base_prefix)
    exe = stage / "python.exe"
    shutil.copyfile(root / exe.name, exe)
    dlls = stage / "DLLs"
    dlls.mkdir()
    for source, dest, pattern in (
        (root, stage, "python3*.dll"),
        (root, stage, "vcruntime*.dll"),
        (root / "DLLs", dlls, "*.dll"),
        (root / "DLLs", dlls, "*.pyd"),
    ):
        for path in source.glob(pattern):
            shutil.copyfile(path, dest / path.name)
    (stage / "stdlib.zip").write_bytes(_stdlib())
    (stage / "python._pth").write_text("stdlib.zip\n.\nDLLs\n", encoding="ascii")
    shutil.copyfile(Path(__file__).with_name("plugin_worker.py"), stage / "worker.py")
    return exe


@contextmanager
def _profile(stage):
    name = "Sevolo.Plugin." + uuid.uuid4().hex
    sid = PTR()
    hr = _create_profile(name, name, name, None, 0, c.byref(sid))
    if hr:
        raise ValueError(f"创建 AppContainer 失败 (0x{hr & 0xFFFFFFFF:08x})")
    try:
        text = LPWSTR()
        _check(_sid_text(sid, c.byref(text)))
        try:
            acl = Path(os.environ["SystemRoot"], "System32", "icacls.exe")
            subprocess.run(
                [str(acl), str(stage), "/grant", f"*{text.value}:(OI)(CI)(RX)"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        finally:
            _free(text)
        yield sid
    finally:
        _free_sid(sid)
        if _delete_profile(name):
            raise ValueError("清理 AppContainer 失败")


def _launch(stack, exe, sid, job):
    proc = _Process()
    with ExitStack() as temporary:
        reader, writer = os.pipe()
        temporary.callback(os.close, reader)
        proc.stdin = stack.enter_context(os.fdopen(writer, "wb"))
        output, sender = os.pipe()
        temporary.callback(os.close, sender)
        proc.stdout = stack.enter_context(os.fdopen(output, "rb"))
        errors = temporary.enter_context(open(os.devnull, "wb"))
        handles = (HANDLE * 3)(*(msvcrt.get_osfhandle(fd) for fd in (reader, sender, errors.fileno())))
        size = SIZE()
        _init(None, 2, 0, c.byref(size))
        storage = c.create_string_buffer(size.value)
        _check(_init(storage, 2, 0, c.byref(size)))
        temporary.callback(_delete, storage)
        caps = _Capabilities(sid, None, 0, 0)
        # PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES and HANDLE_LIST.
        for key, value in ((0x20009, caps), (0x20002, handles)):
            _check(_update(storage, 0, key, c.byref(value), c.sizeof(value), None, None))
        startup = _Startup(cb=c.sizeof(_Startup), flags=0x100, attributes=c.addressof(storage))
        startup.stdin, startup.stdout, startup.stderr = handles
        args = c.create_unicode_buffer(
            subprocess.list2cmdline([str(exe), "-ISB", "-X", "utf8", str(exe.parent / "worker.py")])
        )
        # Windows derives AppContainer storage from LOCALAPPDATA when creating the token.
        # Whitelist OS paths only. Never inherit the host's PATH, Python settings or credentials.
        system = os.environ["SystemRoot"]
        paths = {
            "APPDATA": os.environ["APPDATA"],
            "LOCALAPPDATA": os.environ["LOCALAPPDATA"],
            "PATH": str(Path(system, "System32")),
            "SystemRoot": system,
            "TEMP": str(exe.parent),
            "TMP": str(exe.parent),
            "USERPROFILE": os.environ["USERPROFILE"],
            "WINDIR": system,
        }
        env = c.create_unicode_buffer("".join(f"{key}={value}\0" for key, value in paths.items()))
        # CREATE_SUSPENDED | EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT
        flags = 4 | 0x80000 | 0x400 | subprocess.CREATE_NO_WINDOW
        for handle in handles:
            os.set_handle_inheritable(handle, True)
        _check(
            _create(
                str(exe), args, None, None, True, flags, env, str(exe.parent), c.byref(startup), c.byref(proc)
            ),
            "CreateProcessW",
        )
        stack.callback(_close, proc.process)
        temporary.callback(_close, proc.thread)
        try:
            _check(_assign(job, proc.process), "AssignProcessToJobObject")
            _check(_resume(proc.thread) == 1, "ResumeThread")
        except BaseException:
            _kill(proc.process, 1)
            _wait(proc.process, 3000)
            raise
    return proc


@contextmanager
def worker(stage, sock):
    try:
        exe = _stage(stage)
        with _profile(stage) as sid, ExitStack() as stack:
            job = _check(_create_job(None, None))
            stack.callback(_close, job)
            # Limit CPU, active processes and committed memory, kill on last job handle close.
            limits = _Limits(cpu=30_000_000, flags=2 | 8 | 0x100 | 0x2000, active=1, memory=256 * 1024**2)
            _check(_set_job(job, 9, c.byref(limits), c.sizeof(limits)))
            proc = _launch(stack, exe, sid, job)
            threads = _connect(sock, proc)
            try:
                yield proc
            finally:
                with suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)
                if _wait(proc.process, 0) == 258:
                    _kill(proc.process, 1)
                    _wait(proc.process, 3000)
                for thread in threads:
                    thread.join(timeout=1)
    except (OSError, subprocess.CalledProcessError) as exc:
        if isinstance(exc, (PermissionError, TimeoutError)):
            raise
        code = getattr(exc, "winerror", None) or getattr(exc, "returncode", None)
        raise ValueError(f"Windows 沙箱失败 (Win32 {code})") from None
