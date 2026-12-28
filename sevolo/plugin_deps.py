"""Exact, hash-pinned pure Python wheels. No pip, builds, site hooks or host imports."""

from email.parser import BytesParser
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import urlsplit
from urllib.request import build_opener
import zipfile

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

from sevolo import config
from sevolo.plugin_store import _NoRedirect

MAX_WHEEL = 8 * 1024**2
MAX_TOTAL = 32 * 1024**2


def parse_lock(lock):
    if not isinstance(lock, dict) or len(lock) > 16:
        raise ValueError("dependencies 须为最多 16 个 wheel 文件名到 SHA256 的映射")
    seen = set()
    for filename, digest in lock.items():
        if (
            not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.+-]{1,190}\.whl", filename)
            or not isinstance(digest, str)
            or not re.fullmatch("[0-9a-f]{64}", digest)
        ):
            raise ValueError("依赖须锁定 wheel 文件名与 SHA256")
        name, _, _, tags = parse_wheel_filename(filename)
        if name in seen or not any(
            tag.interpreter == "py3" and tag.abi == "none" and tag.platform == "any" for tag in tags
        ):
            raise ValueError("仅支持不重复的 py3-none-any 纯 Python 依赖")
        seen.add(name)
    return tuple(sorted(lock.items()))


def _download(url):
    try:
        with build_opener(_NoRedirect()).open(url, timeout=20) as response:
            raw = response.read(MAX_WHEEL + 1)
    except OSError:
        raise ValueError("无法从 PyPI 获取锁定依赖") from None
    if len(raw) > MAX_WHEEL:
        raise ValueError("依赖响应过大")
    return raw


def _pypi(filename, digest):
    name, version, _, _ = parse_wheel_filename(filename)
    index = json.loads(_download(f"https://pypi.org/pypi/{name}/{version}/json"))
    for item in index["urls"]:
        if item["filename"] == filename and item["digests"]["sha256"] == digest:
            url = item["url"]
            parts = urlsplit(url)
            if (
                parts.scheme == "https"
                and parts.netloc == "files.pythonhosted.org"
                and parts.path.startswith("/packages/")
            ):
                return _download(url)
    raise ValueError("PyPI 没有匹配锁定摘要的版本 " + filename)


def _metadata(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = archive.infolist()
        if len(members) > 4096 or sum(entry.file_size for entry in members) > MAX_TOTAL:
            raise ValueError("wheel 展开后过大")
        entries = [info for info in members if re.fullmatch(r"[^/]+\.dist-info/METADATA", info.filename)]
        if len(entries) != 1 or entries[0].file_size > 512 * 1024:
            raise ValueError("wheel 元数据缺失或过大")
        return BytesParser().parsebytes(archive.read(entries[0]))


def check_graph(wheels):
    markers = {"extra": ""}
    python = ".".join(map(str, sys.version_info[:3]))
    if os.getenv("SEVOLO_SANDBOX") == "docker":
        from sevolo.docker_worker import PYTHON_VERSION

        python = PYTHON_VERSION
        markers.update(python_version=python.rsplit(".", 1)[0], python_full_version=python,
                       implementation_name="cpython", implementation_version=python,
                       platform_python_implementation="CPython", os_name="posix",
                       sys_platform="linux", platform_system="Linux")
    versions = {}
    pending = []
    for filename, raw in wheels:
        name, version, _, _ = parse_wheel_filename(filename)
        metadata = _metadata(raw)
        if canonicalize_name(metadata["Name"]) != name or Version(metadata["Version"]) != version:
            raise ValueError("wheel 与锁定名称或版本不匹配")
        if metadata["Requires-Python"] and not SpecifierSet(metadata["Requires-Python"]).contains(
            python
        ):
            raise ValueError("当前 Python 版本不满足 " + filename)
        versions[name] = version
        for dep in metadata.get_all("Requires-Dist", []):
            requirement = Requirement(dep)
            if not requirement.marker or requirement.marker.evaluate(markers):
                pending.append(requirement)
    for req in pending:
        version = versions.get(canonicalize_name(req.name))
        if (
            req.url
            or req.extras
            or version is None
            or not req.specifier.contains(version, prereleases=True)
        ):
            raise ValueError("传递依赖缺失、不兼容或包含 URL / extras " + req.name)


def _read(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("依赖缺失，请用 sevolo plugin deps 包名@指纹 准备")
    with path.open("rb") as file:
        return file.read(MAX_WHEEL + 1)


def load(pkg, *, prepare=False, directory=None):
    """Verify the whole graph before caching. Activation never fetches from the network."""
    cache = config.HOME_DIR / "wheels"
    wheels = []
    writes = []
    total = 0
    for filename, digest in pkg.dependencies:
        path = cache / (digest + ".whl")
        raw = _read(path) if path.exists() else b""
        if hashlib.sha256(raw).hexdigest() != digest:
            if not prepare:
                raise ValueError("依赖缺失或摘要变化，请运行 sevolo plugin deps 包名@指纹")
            raw = _read(Path(directory) / filename) if directory is not None else _pypi(filename, digest)
            writes.append((path, raw))
        total += len(raw)
        if (
            not raw
            or len(raw) > MAX_WHEEL
            or total > MAX_TOTAL
            or hashlib.sha256(raw).hexdigest() != digest
        ):
            raise ValueError("依赖文件过大或 SHA256 不匹配")
        wheels.append((filename, raw))
    try:
        check_graph(wheels)
    except (zipfile.BadZipFile, TypeError, KeyError, RuntimeError) as exc:
        raise ValueError("wheel 元数据无效") from exc
    if writes:
        cache.mkdir(mode=0o700, exist_ok=True, parents=True)
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            for path, raw in writes:
                stage = Path(tmp) / path.name
                stage.write_bytes(raw)
                os.replace(stage, path)
    return tuple(wheels)
