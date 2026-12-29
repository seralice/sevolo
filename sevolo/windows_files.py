"""Windows broker I/O. Pin the directory chain, reject reparse points and device aliases."""

import ctypes as c
import msvcrt
import os
from contextlib import ExitStack, contextmanager
from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR
from pathlib import Path

from sevolo.windows_worker import PTR, _api, _close, kernel


class _Info(c.Structure):
    _fields_ = [
        ("attrs", DWORD),
        ("times", DWORD * 6),
        ("volume", DWORD),
        ("size", DWORD * 2),
        ("links", DWORD),
        ("index", DWORD * 2),
    ]


_open = _api(kernel, "CreateFileW", HANDLE, LPCWSTR, DWORD, DWORD, PTR, DWORD, DWORD, HANDLE)
_info = _api(kernel, "GetFileInformationByHandle", BOOL, HANDLE, PTR)
_type = _api(kernel, "GetFileType", DWORD, HANDLE)


@contextmanager
def project_file(cwd, target, create):
    # Only validated relative names, no drive/UNC paths, ADS, traversal or DOS devices.
    from sevolo.plugin_access import validate

    validate("create:" + target if create else "read:" + target)
    root = Path(cwd).absolute()
    parts = target.split("/")
    if not root.drive.endswith(":") or any(
        p.endswith(".")
        or p.split(".")[0].upper()
        in {"CON", "NUL", "PRN", "AUX", *(f"{d}{n}" for d in ("COM", "LPT") for n in range(10))}
        for p in parts
    ):
        raise PermissionError("需要本地普通文件")
    with ExitStack() as stack:
        path = root
        for part in [None, *parts[:-1], parts[-1]]:
            if part:
                path /= part
            leaf = path == root.joinpath(*parts)
            # OPEN_REPARSE_POINT, BACKUP_SEMANTICS for directories. No share-write or share-delete.
            access = (0x40000000 if create else 0x80000000) if leaf else 0x80
            handle = _open(
                str(path),
                access,
                1,
                None,
                1 if leaf and create else 3,
                0x00200000 if leaf else 0x02200000,
                None,
            )
            if handle == HANDLE(-1).value:
                raise c.WinError(c.get_last_error())
            owner = stack.enter_context(ExitStack())
            owner.callback(_close, handle)
            info = _Info()
            if not _info(handle, c.byref(info)):
                raise c.WinError(c.get_last_error())
            if _type(handle) != 1 or info.attrs & 0x400 or bool(info.attrs & 0x10) == leaf:
                raise PermissionError("禁止重解析点及非常规文件")
            if leaf:
                if info.links != 1:
                    raise PermissionError("禁止硬链接")
                fd = msvcrt.open_osfhandle(handle, os.O_BINARY | (os.O_WRONLY if create else os.O_RDONLY))
                owner.pop_all()  # fd owns this handle now.
                with os.fdopen(fd, "wb" if create else "rb") as stream:
                    yield stream
