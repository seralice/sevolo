"""Immutable package copies and user-owned activation records. Never import downloaded code here."""

import base64
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

from sevolo import bundle, config
from sevolo.kernel import LocalPackage, NAME

SHA = re.compile(r"[0-9a-f]{40}")
GITHUB = re.compile(
    r"(?:github:|https://github\.com/)([A-Za-z0-9-]+/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*)(?:@([A-Za-z0-9_./-]+))?"
)
MAX_FILE = bundle.MAX_FILE


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _get(url):
    request = Request(
        url, headers={"Accept": "application/vnd.github+json", "User-Agent": "Sevolo-plugins"}
    )
    try:
        with build_opener(_NoRedirect()).open(request, timeout=20) as response:
            body = response.read(2 * MAX_FILE + 1)
    except OSError as exc:
        raise ValueError(
            f"GitHub 下载失败，请检查网络、仓库、版本与公开访问权限（{getattr(exc, 'code', type(exc).__name__)}）"
        ) from None
    if len(body) > 2 * MAX_FILE:
        raise ValueError("GitHub 响应过大")
    return json.loads(body)


def _fetch_file(base, sha, name):
    data = _get(f"{base}/contents/{name}?ref={sha}")
    if data.get("type") != "file" or data.get("encoding") != "base64" or data.get("path") != name:
        raise ValueError(f"GitHub 文件无效 {name}")
    raw = base64.b64decode("".join(data["content"].split()), validate=True)
    if len(raw) > MAX_FILE or len(raw) != data["size"]:
        raise ValueError(f"文件过大或不完整 {name}")
    return raw


def installed():
    root = config.HOME_DIR / "installed"
    for meta in sorted(root.glob("*/*/origin.json")):
        try:
            folder = meta.parent
            info = json.loads(meta.read_bytes())
            pkg = LocalPackage.read(folder)
            if info.get("local"):
                valid = Path(info["repo"]).is_absolute() and info["commit"] == pkg.digest
            else:
                valid = SHA.fullmatch(info["commit"]) and GITHUB.fullmatch("github:" + info["repo"])
            if (
                folder.parent.name != info["commit"]
                or not valid
                or pkg.digest != info["digest"]
                or folder.parent.is_symlink()
            ):
                raise ValueError("来源或内容不匹配")
            yield pkg, info
        except (ValueError, TypeError, KeyError, OSError, AttributeError):
            from sevolo import ui

            ui.error(f"忽略损坏的插件版本 {meta.parent}")


def install(source, *, expected=None):
    """Resolve a public ref once. No checkout, dependency installation or setup execution."""
    match = GITHUB.fullmatch(source)
    if not match and Path(source).expanduser().is_dir():
        root = Path(source).expanduser().resolve()
        if root.parent in (p.resolve() for p in config.search_dirs(Path.cwd(), "packages")):
            raise ValueError("该目录已自动发现，请用 sevolo list 查看指纹")
        manifest = bundle.read_file(root, "sevolo.json")
        data = bundle.manifest(manifest)
        if data["name"] != root.name:
            raise ValueError("包名须匹配目录")
        return _publish(
            data, manifest, lambda item: bundle.read_file(root, item), str(root), None, None, expected
        )
    if not match:
        raise ValueError("用法：github:作者/仓库[@标签、分支或提交]")
    repo, ref = match.groups()
    owner, project, *parts = repo.split("/")
    project = project.removesuffix(".git")
    repo = "/".join([owner, project, *parts])
    ref = ref or "HEAD"
    if any(part in ("", ".", "..") for part in (repo + "/" + ref).split("/")):
        raise ValueError("GitHub 路径无效")
    base = f"https://api.github.com/repos/{owner}/{project}"
    prefix = "/".join(parts) + "/" if parts else ""
    sha = _get(f"{base}/commits/{quote(ref, safe='')}")["sha"]
    if not SHA.fullmatch(sha) or (SHA.fullmatch(ref) and ref != sha):
        raise ValueError("GitHub 提交不匹配")
    manifest = _fetch_file(base, sha, prefix + "sevolo.json")
    data = bundle.manifest(manifest)
    return _publish(
        data, manifest, lambda item: _fetch_file(base, sha, prefix + item), repo, ref, sha, expected
    )


def _publish(data, manifest, read, repo, ref, sha, expected):
    from sevolo.packages import BUILTINS

    name = data["name"]
    if not NAME.fullmatch(name) or name in BUILTINS or (expected and expected != name):
        raise ValueError("包名无效、已保留或与原版本不同")
    files = bundle.collect(data, manifest, read)
    if data["api"] == 1:
        compile(files[0][1], "plugin.py", "exec")
    root = config.HOME_DIR / "installed"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        path = Path(tmp) / name
        path.mkdir(mode=0o700)
        (path / "sevolo.json").write_bytes(manifest)
        for item, content in files:
            target = path / item
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        pkg = LocalPackage.read(path)
        local = sha is None
        for existing, info in installed():
            if existing.name != name:
                continue
            same = info["repo"] == repo if local else info["repo"].lower() == repo.lower()
            if not same or info.get("local", False) != local:
                raise ValueError("同名包已绑定其他来源")
            if existing.digest == pkg.digest:
                return existing
        sha = sha or pkg.digest
        info = dict(repo=repo, ref=ref, commit=sha, digest=pkg.digest)
        if local:
            info["local"] = True
        destination = root / sha
        if destination.is_symlink() or (destination / name).exists():
            raise ValueError("本地提交目录已存在且内容不匹配")
        (path / "origin.json").write_text(json.dumps(info), encoding="utf-8")
        destination.mkdir(exist_ok=True, mode=0o700)
        path.rename(destination / name)
        return LocalPackage.read(destination / name)


def update(name, ref=None):
    versions = [(pkg, info) for pkg, info in installed() if pkg.name == name]
    if not versions:
        raise ValueError("没有已安装的版本")
    repo = versions[0][1]["repo"]
    if versions[0][1].get("local"):
        if ref:
            raise ValueError("本地目录更新不接受 GitHub ref")
        return install(repo, expected=name)
    return install(f"github:{repo}@{ref or 'HEAD'}", expected=name)


def _scope(cwd):
    return hashlib.sha256(os.fsencode(Path(cwd).resolve())).hexdigest()


def _state(scope, name):
    if not NAME.fullmatch(name):
        raise ValueError("包名无效")
    return config.HOME_DIR / "activations" / scope / (name + ".json")


def records(cwd):
    """Project approvals are scoped to this directory and kept outside the checkout."""
    result = {}
    for scope in ("global", _scope(cwd)):
        folder = config.HOME_DIR / "activations" / scope
        for path in sorted(folder.glob("*.json")):
            try:
                state = json.loads(path.read_bytes())
                if not NAME.fullmatch(path.stem) or not isinstance(state, dict):
                    raise ValueError
                if type(state["enabled"]) is not bool or not isinstance(state.get("current", {}), dict):
                    raise ValueError
                result[path.stem] = (scope, state)
            except (ValueError, KeyError, OSError, TypeError):
                from sevolo import ui

                ui.error(f"忽略损坏的启用记录 {path.name}")
    return result


def _save(scope, name, state):
    write_record(_state(scope, name), state)


def write_record(target, state):
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    finally:
        Path(tmp).unlink(missing_ok=True)


def package_scope(cwd, pkg):
    global_dirs = [config.HOME_DIR / "packages", config.HOME_DIR / "installed"]
    return (
        "global"
        if any(pkg.path.absolute().is_relative_to(p.absolute()) for p in global_dirs)
        else _scope(cwd)
    )


def pin(cwd, pkg, ctx):
    from sevolo.packages import BUILTINS

    scope = package_scope(cwd, pkg)
    active = records(cwd)
    old_scope, previous = active.get(pkg.name, (scope, {}))
    if old_scope != scope:
        raise ValueError("同名包已有不同作用域的启用记录")
    for dep in pkg.requires:
        if dep in BUILTINS and not active.get(dep, (None, {}))[1].get("enabled", True):
            raise ValueError("请先持久启用依赖包 " + dep)
        if dep not in BUILTINS:
            place, state = active.get(dep, (None, {}))
            if not state.get("enabled") or (scope == "global" and place != scope):
                raise ValueError("请先持久启用同一作用域或全局的依赖包")
    current = dict(
        path=str(pkg.path.absolute()),
        digest=pkg.digest,
        providers=sorted(ctx.providers),
        frontends=sorted(ctx.ui.frontends),
        requires=list(pkg.requires),
    )
    prior = previous.get("current")
    state = dict(enabled=True, current=current)
    prior = previous.get("previous") if current == prior else prior
    if prior:
        state["previous"] = prior
    _save(scope, pkg.name, state)


def set_enabled(cwd, name, enabled):
    active = records(cwd)
    if not enabled:
        for other, (_, record) in active.items():
            if record["enabled"] and name in record.get("current", {}).get("requires", []):
                raise ValueError(f"请先停用依赖它的 {other}")
    scope, state = active.get(name, ("global", {}))
    _save(scope, name, dict(state, enabled=enabled))


def matches(pkg, pin):
    return (
        isinstance(pin, dict)
        and pin.get("path") == str(pkg.path.absolute())
        and pin.get("digest") == pkg.digest
    )


def registrations(cwd, key):
    """Read pinned metadata for init/doctor without executing a plugin."""
    for _, state in records(cwd).values():
        current = state.get("current", {})
        if not state["enabled"] or not current:
            continue
        try:
            if matches(LocalPackage.read(Path(current["path"])), current):
                for api in current[key]:
                    if isinstance(api, str) and NAME.fullmatch(api):
                        yield api
        except (KeyError, ValueError, TypeError, OSError, AttributeError):
            continue


def provider_names(cwd):
    return registrations(cwd, "providers")


def remove(cwd, ref, active):
    """Only delete a selected, inactive download. Never remove a project package."""
    name, _, digest = ref.partition("@")
    candidates = [pkg for pkg, _ in installed() if pkg.name == name and pkg.digest[:16] == digest]
    if len(candidates) != 1:
        raise ValueError("请使用已安装的包名@指纹")
    pkg = candidates[0]
    _, state = records(cwd).get(name, (None, {}))
    if active.get(name) == pkg or (state.get("enabled") and matches(pkg, state.get("current"))):
        raise ValueError("不能移除当前版本，请先停用或切换版本")
    if matches(pkg, state.get("previous")):
        raise ValueError("此版本仍用于回滚，请先保留")
    expected = {pkg.path / "sevolo.json", pkg.path / "origin.json"}
    for item, _ in pkg.files:
        target = pkg.path / item
        expected.add(target)
        expected.update(parent for parent in target.parents if pkg.path in parent.parents)
    if set(pkg.path.rglob("*")) != expected or any(path.is_symlink() for path in expected):
        raise ValueError("目录包含其他文件，未移除")
    with tempfile.TemporaryDirectory(dir=config.HOME_DIR) as tmp:
        pkg.path.rename(Path(tmp) / name)
