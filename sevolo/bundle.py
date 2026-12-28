"""Read only manifest-listed bytes, with identical limits for disk and GitHub."""

import hashlib
import json
import re
from pathlib import PurePosixPath

MAX_FILE = 1024 * 1024
MAX_PACKAGE = 8 * MAX_FILE
MAX_FILES = 64
_RESERVED = {"origin.json", "sevolo.json"}
_DEVICE = re.compile(r"(con|prn|aux|nul|com[1-9]|lpt[1-9])", re.I)


def manifest(raw):
    def unique(pairs):
        data = dict(pairs)
        if len(data) != len(pairs):
            raise ValueError("清单字段重复")
        return data

    data = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(data, dict):
        raise ValueError("插件清单须为 JSON 对象")
    return data


def layout(data):
    api = data.get("api")
    if type(api) is not int or api not in (1, 2):
        raise ValueError("插件 api 须为 1 或 2")
    if api == 1:
        if any(k in data for k in ("entry", "files", "dependencies", "sandbox")):
            raise ValueError("多文件和沙箱插件须使用 api 2")
        return ("plugin.py",)
    entry = data.get("entry", "plugin.py")
    files = data.get("files", [])
    if not isinstance(files, list) or len(files) >= MAX_FILES or data.get("sandbox", True) is not True:
        raise ValueError("沙箱包最多 64 个文件，不能关闭隔离")
    paths = (entry, *files)
    seen = set(_RESERVED)
    dirs = set()
    for name in paths:
        if not isinstance(name, str) or len(name) > 200:
            raise ValueError("包内路径无效")
        parts = name.split("/")
        if len(parts) > 12 or any(
            not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}", part)
            or part.endswith(".")
            or _DEVICE.fullmatch(part.split(".")[0])
            or part.lower() == "__pycache__"
            for part in parts
        ):
            raise ValueError("包内路径无效")
        key = name.lower()
        parents = {str(p) for p in PurePosixPath(key).parents}
        if key in dirs or key in seen or seen & parents or key.endswith((".pyc", ".pyo")):
            raise ValueError("文件名冲突或为保留名")
        seen.add(key)
        dirs.update(parents)
    if not re.fullmatch(r"(?:[A-Za-z_]\w*/)*[A-Za-z_]\w*\.py", entry):
        raise ValueError("入口须为可导入的 Python 模块")
    return paths


def read_file(root, name):
    path = root
    if root.is_symlink():
        raise ValueError("不接受符号链接")
    for part in name.split("/"):
        path = path / part
        if path.is_symlink():
            raise ValueError("不接受符号链接")
    if not path.is_file():
        raise ValueError("缺少包文件 " + name)
    with path.open("rb") as file:
        raw = file.read(MAX_FILE + 1)
    if len(raw) > MAX_FILE:
        raise ValueError("插件文件过大")
    return raw


def collect(data, manifest, fetch):
    total = len(manifest)
    files = []
    for name in layout(data):
        raw = fetch(name)
        total += len(raw)
        if len(raw) > MAX_FILE or total > MAX_PACKAGE:
            raise ValueError("插件包过大")
        files.append((name, raw))
    return tuple(files)


def fingerprint(manifest, files, api):
    if api == 1:
        return hashlib.sha256(manifest + b"\0" + files[0][1]).hexdigest()
    digest = hashlib.sha256(b"sevolo-v2\0")
    for path, raw in (("sevolo.json", manifest), *sorted(files)):
        digest.update(path.encode("ascii") + b"\0" + hashlib.sha256(raw).digest())
    return digest.hexdigest()
