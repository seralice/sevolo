"""全局和项目之间迁移单个工具。绝不自动执行或覆盖脚本。"""
import shutil
import stat

from devagent.config import search_dirs


def directories(cwd):
    return dict(zip(("global", "project"), search_dirs(cwd, "tools")))


def scripts(directory):
    return sorted(p for p in directory.glob("*") if not p.name.startswith(".")
                  and not p.is_symlink() and p.is_file())


def move(cwd, target, name):
    dirs = directories(cwd)
    if target not in dirs or not name or name.startswith(".") or any(c in name for c in "/\\:\r\n"):
        raise ValueError("用法：/tools global 文件名 或 /tools project 文件名")
    source = "project" if target == "global" else "global"
    src, dst = dirs[source] / name, dirs[target] / name
    for folder in dirs.values():
        if folder.is_symlink() or folder.parent.is_symlink():
            raise ValueError("请先检查目录软链接，工具未移动")
    if src.is_symlink() or not src.is_file():
        raise ValueError(f"找不到普通文件 {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    with src.open("rb") as reader:
        writer = dst.open("xb")
        try:
            with writer:
                shutil.copyfileobj(reader, writer)
            dst.chmod(stat.S_IMODE(src.stat().st_mode) & 0o777)
        except BaseException:
            dst.unlink(missing_ok=True)
            raise
    src.unlink()
    return dst
