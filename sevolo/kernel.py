"""Per-agent plugin registrations. API 2 packages use isolated workers."""

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from sevolo import bundle, config, ui
from sevolo.extensions import output_limit

NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}")


@dataclass(frozen=True)
class Tool:
    spec: dict
    run: Callable[[dict], str]
    enabled: Callable[[], bool] | None = None


class UI:
    """Plugins contribute plain text or register a complete interactive frontend."""

    def __init__(self, ctx):
        self._ctx = ctx
        self.widgets = defaultdict(list)
        self.frontends = {}

    def frontend(self, name, run):
        self._ctx._check(run)
        if not NAME.fullmatch(name) or name in self.frontends:
            raise ValueError(f"界面名称无效或重复 {name}")
        self.frontends[name] = run

    def _widget(self, slot, fn):
        self._ctx._check(fn)
        self.widgets[slot].append(fn)

    def status(self, fn):
        self._widget("status", fn)

    def panel(self, fn):
        self._widget("panel", fn)

    def badge(self, fn):
        self._widget("badge", fn)


class Context:
    """One registration transaction and its cleanup stack."""

    def __init__(self, agent, name, requires=()):
        self.agent = agent
        self.name = name
        self.requires = tuple(requires)
        self.hooks = defaultdict(list)
        self.tools = {}
        self.providers = {}
        self.ui = UI(self)
        self.commands = {}
        self._cleanup = []
        self._sealed = False

    def _check(self, fn):
        if self._sealed or not callable(fn):
            raise ValueError("请在 setup 期间注册可调用对象")

    def on(self, event, fn):
        self._check(fn)
        self.hooks[event].append(fn)

    def prompt(self, fn):
        self.on("before_agent_start", fn)

    def tool(self, spec, fn, *, enabled=None):
        self._check(fn)
        if enabled is not None:
            self._check(enabled)
        name = spec["name"]
        if not NAME.fullmatch(name) or name in self.tools:
            raise ValueError(f"工具名无效或重复 {name}")
        if not isinstance(spec.get("description"), str) or spec["parameters"].get("type") != "object":
            raise ValueError(f"工具描述或参数无效 {name}")
        json.dumps(spec, allow_nan=False)
        self.tools[name] = Tool(deepcopy(spec), fn, enabled)

    def provider(self, name, factory):
        self._check(factory)
        if not NAME.fullmatch(name) or name in self.providers:
            raise ValueError(f"协议名称无效或重复 {name}")
        self.providers[name] = factory

    def command(self, name, fn, description):
        self._check(fn)
        if not NAME.fullmatch(name) or "/" + name in self.commands or not isinstance(description, str):
            raise ValueError(f"命令名无效或重复 {name}")
        self.commands["/" + name] = (fn, description)

    def on_cleanup(self, fn):
        self._check(fn)
        self._cleanup.append(fn)

    def close(self):
        self._sealed = True
        while self._cleanup:
            try:
                self._cleanup.pop()()
            except (Exception, SystemExit) as exc:
                ui.error(f"插件 {self.name} 清理失败 {exc!r}")


@dataclass(frozen=True)
class LocalPackage:
    name: str
    path: Path
    requires: tuple
    files: tuple
    digest: str
    version: str
    api: int
    dependencies: tuple
    pins: tuple
    permissions: tuple

    @property
    def source(self):
        return self.files[0][1]

    @classmethod
    def read(cls, path):
        manifest = bundle.read_file(path, "sevolo.json")
        data = bundle.manifest(manifest)
        name = data["name"]
        if not NAME.fullmatch(name) or path.name != name:
            raise ValueError("包名须匹配目录")
        files = bundle.collect(data, manifest, lambda item: bundle.read_file(path, item))
        requires = data.get("requires", [])
        if not isinstance(requires, list):
            raise ValueError("requires 须为插件列表")
        pins = {}
        for item in requires:
            dep, sep, pin = item.partition("==")
            if (
                not NAME.fullmatch(dep)
                or dep == name
                or dep in pins
                or sep
                and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}", pin)
            ):
                raise ValueError("插件依赖无效或重复")
            pins[dep] = pin
        dependencies = ()
        if "dependencies" in data:
            from sevolo.plugin_deps import parse_lock

            dependencies = parse_lock(data["dependencies"])
        from sevolo.plugin_access import declarations

        digest = bundle.fingerprint(manifest, files, data["api"])
        version = data.get("version", "local")
        if not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}", version):
            raise ValueError("版本号无效")
        return cls(
            name,
            path,
            tuple(pins),
            files,
            digest,
            version,
            data["api"],
            dependencies,
            tuple(pins.items()),
            declarations(data),
        )

    def setup(self, ctx):
        for name, version in self.pins:
            installed = ctx.agent.kernel.sources.get(name)
            if version and (installed is None or installed.version != version):
                raise ValueError(f"需要插件 {name}=={version}")
        if self.api == 2:
            from sevolo.plugin_sandbox import register

            return register(self, ctx)
        # Execute exactly the entry bytes shown for approval, without stale .pyc files.
        module = _execute(self.path / "plugin.py", self.source)
        module.setup(ctx)


def _execute(path, source):
    module = ModuleType(f"sevolo_ext_{path.stem}")
    module.__file__ = str(path)
    exec(compile(source, str(path), "exec"), module.__dict__)
    return module


class Kernel:
    """Keep registration state local to an agent and publish only complete plugins."""

    def __init__(self, agent):
        from sevolo.packages import BUILTINS, POLICIES, REQUIRED

        self.agent = agent
        self.active_ui = None
        self.builtins = BUILTINS
        self.required = REQUIRED
        self._policies = POLICIES
        self._reserved_tools = set()
        self._reserved_commands = set()
        self.plugins = {}
        self.legacy = {}
        self.sources = {}
        for name, setup in BUILTINS.items():
            self.mount(name, setup)
            self._reserved_tools.update(self.plugins[name].tools)
            self._reserved_commands.update(self.plugins[name].commands)

        # Freeze the ordered callbacks independently of subsequent registry changes.
        self._checks = tuple(self.plugins[n].hooks["tool_call"][0] for n in POLICIES)
        self._filters = tuple(fn for n in POLICIES for fn in self.plugins[n].hooks.get("tool_visible", ()))

    def mount(self, name, setup, requires=(), *, commit=None):
        from sevolo.commands import COMMANDS

        if name in self._policies and (name in self.plugins or setup is not self.builtins[name]):
            raise ValueError("不可替换安全策略")
        missing = set(requires) - self.plugins.keys()
        if missing:
            raise ValueError("请先启用依赖 " + ", ".join(sorted(missing)))
        old = self.plugins.get(name)
        if old:
            self._check_removal(name)
        ctx = Context(self.agent, name, requires)
        try:
            # Route agent.on through the staging area too, for mixed legacy/API plugins.
            handlers = self.agent.handlers
            self.agent.handlers = ctx.hooks
            try:
                setup(ctx)
            finally:
                self.agent.handlers = handlers
            ctx._sealed = True
            tools = set(self.agent.mcp.tool_map)
            commands = set(COMMANDS) | {"/clear"}
            if name not in self.builtins:
                tools.update(self._reserved_tools)
                commands.update(self._reserved_commands)
            for other in self.plugins.values():
                if other is not old:
                    tools.update(other.tools)
                    commands.update(other.commands)
            conflicts = (tools & ctx.tools.keys()) | (commands & ctx.commands.keys())
            for other in self.plugins.values():
                if other is not old:
                    conflicts.update(other.providers.keys() & ctx.providers.keys())
                    conflicts.update(other.ui.frontends.keys() & ctx.ui.frontends.keys())
            if conflicts:
                raise ValueError("名称冲突 " + ", ".join(sorted(conflicts)))
            if commit:
                commit(ctx)
        except BaseException:
            ctx.close()
            raise
        self.plugins[name] = ctx
        if old:
            old.close()

    def providers(self):
        return {name: fn for ctx in self.plugins.values() for name, fn in ctx.providers.items()}

    def frontends(self):
        return {name: fn for ctx in self.plugins.values() for name, fn in ctx.ui.frontends.items()}

    def run_ui(self, name, run_one):
        run = self.frontends().get(name)
        if run is None:
            raise ValueError(f"未启用界面 {name}")
        self.active_ui = name
        try:
            return run(self.agent, run_one)
        finally:
            self.active_ui = None

    def render(self, slot):
        lines = []
        for ctx in tuple(self.plugins.values()):
            for fn in ctx.ui.widgets.get(slot, ()):
                try:
                    text = fn()
                    if text:
                        for line in text.splitlines()[:4]:
                            clean = "".join(c for c in line[:256] if c.isprintable()).strip()
                            if clean:
                                lines.append(clean)
                except (Exception, SystemExit):
                    # Avoid crashing the renderer or printing on every refresh.
                    continue
        return lines

    def _in_use(self, name):
        ctx = self.plugins[name]
        return (
            self.agent.provider is not None
            and self.agent.config.get("api") in ctx.providers
            or self.active_ui in ctx.ui.frontends
        )

    def _check_removal(self, name):
        if self._in_use(name):
            raise ValueError("请先切换正在使用的协议或界面")
        if self.agent.subagents and self.agent.subagents.active():
            raise ValueError("请等待后台子任务结束")
        for other in self.plugins.values():
            if name in other.requires:
                raise ValueError(f"请先停用依赖它的 {other.name}")

    def disable(self, name, *, persist=False):
        from sevolo import plugin_store as store

        if persist and name not in self.plugins and name in store.records(self.agent.cwd):
            store.set_enabled(self.agent.cwd, name, False)
            return
        if name not in self.plugins:
            raise ValueError("该包未启用")
        if name in self.required:
            raise ValueError(f"{name} 是基础包，须保持启用")
        self._check_removal(name)
        if persist:
            store.set_enabled(self.agent.cwd, name, False)
        ctx = self.plugins.pop(name)
        self.sources.pop(name, None)
        try:
            for fn in ctx.hooks.get("disable", ()):
                fn(None)
        finally:
            ctx.close()

    def _directories(self, kind):
        seen = set()
        for level, directory in zip(("全局", "项目"), config.search_dirs(self.agent.cwd, kind)):
            try:
                key = directory.resolve()
            except (OSError, RuntimeError) as exc:
                ui.error(f"无法解析插件目录 {directory} {exc!r}")
                continue
            if key not in seen:
                seen.add(key)
                yield level, directory

    def discover(self):
        found = defaultdict(list)
        for _, directory in self._directories("packages"):
            for path in sorted(directory.glob("*/sevolo.json")):
                try:
                    package = LocalPackage.read(path.parent)
                    if package.name in self.builtins:
                        raise ValueError("不能覆盖内置包")
                    found[package.name].append(package)
                except Exception as exc:
                    ui.error(f"无法读取 {path} {exc!r}")
        from sevolo.plugin_store import installed

        for pkg, _ in installed():
            if pkg.name not in self.builtins:
                found[pkg.name].append(pkg)
        return found

    def enable(self, ref, *, persist=False):
        from sevolo import plugin_store as store

        if ref in self.builtins:
            if ref not in self.plugins:
                self.mount(
                    ref,
                    self.builtins[ref],
                    commit=(lambda _: store.set_enabled(self.agent.cwd, ref, True)) if persist else None,
                )
            elif persist:
                store.set_enabled(self.agent.cwd, ref, True)
            return
        self._activate(self.resolve(ref), persist)

    def resolve(self, ref):
        name, _, digest = ref.partition("@")
        matches = [pkg for pkg in self.discover().get(name, ()) if pkg.digest[:16] == digest]
        if len(matches) != 1:
            raise ValueError("包不存在、重名或内容有变，请用 /packages 核对路径与指纹")
        return matches[0]

    def _activate(self, pkg, persist):
        from sevolo import plugin_store as store

        if pkg.api == 1 and self.agent.config.get("safe_mode"):
            raise PermissionError("安全模式禁止加载主进程插件")

        def pin(ctx):
            store.pin(self.agent.cwd, pkg, ctx)

        if self.sources.get(pkg.name) == pkg:
            if persist:
                pin(self.plugins[pkg.name])
            return
        self.mount(pkg.name, pkg.setup, pkg.requires, commit=pin if persist else None)
        self.sources[pkg.name] = pkg

    def rollback(self, name):
        from sevolo import plugin_store as store

        _, state = store.records(self.agent.cwd).get(name, (None, {}))
        for pkg in self.discover().get(name, ()):
            if store.matches(pkg, state.get("previous")):
                self._activate(pkg, True)
                return
        raise ValueError("找不到已核准的上一版本")

    def restore(self):
        """Only pinned versions from this user's approval store may run on startup."""
        from sevolo import plugin_store as store

        records = store.records(self.agent.cwd)
        pending = {}
        catalog = None
        for name, (_, state) in records.items():
            if not state["enabled"]:
                if name in self.builtins and name not in self.required:
                    self.disable(name)
                continue
            if name in self.builtins:
                continue
            if catalog is None:
                catalog = self.discover()
            choice = next(
                (pkg for pkg in catalog.get(name, ()) if store.matches(pkg, state.get("current"))), None
            )
            if choice:
                if choice.api == 1 and self.agent.config.get("safe_mode"):
                    continue
                pending[name] = choice
            else:
                ui.error(f"插件 {name} 缺失或指纹变化，已跳过，请重新审查")
        while pending:
            ready = [pkg for pkg in pending.values() if set(pkg.requires) <= self.plugins.keys()]
            if not ready:
                ui.error("依赖未满足，已跳过插件 " + ", ".join(pending))
                break
            for pkg in ready:
                pending.pop(pkg.name)
                try:
                    self._activate(pkg, False)
                except (Exception, SystemExit) as exc:
                    ui.error(f"恢复插件 {pkg.name} 失败，已跳过 {type(exc).__name__}")

    def reload(self):
        # Changed entries require explicit approval. The previous generation stays active.
        found = self.discover()
        for name, previous in list(self.sources.items()):
            matches = found.get(name, [])
            if previous not in matches:
                ui.error(f"{name} 已变化，保留原版。请用 /packages 复核后重新启用")
                continue
            if not self._in_use(name) and not any(
                name in other.requires for other in self.plugins.values()
            ):
                self.mount(name, previous.setup, previous.requires)
        self.agent.load_extensions()

    def load_legacy(self):
        """Stage register(agent) callbacks separately, including partial failures."""
        current = {}
        loaded = [("内置", Path(output_limit.__file__))]
        directories = () if self.agent.config.get("safe_mode") else self._directories("extensions")
        for level, directory in directories:
            for path in sorted(directory.glob("*.py")):
                handlers = self.agent.handlers
                self.agent.handlers = defaultdict(list)
                try:
                    source = path.read_bytes()
                    if level == "项目":
                        pins = self.agent.config.get("trusted_project_extensions", {})
                        if not isinstance(pins, dict) or pins.get(path.absolute().as_posix()) != hashlib.sha256(source).hexdigest():
                            ui.error(f"跳过未核准的项目扩展 {path.name}")
                            continue
                    _execute(path, source).register(self.agent)
                    current[path] = self.agent.handlers
                except (Exception, SystemExit) as exc:
                    if path in self.legacy:
                        current[path] = self.legacy[path]
                    state = "保留原版" if path in current else "已跳过"
                    ui.error(f"[扩展 {path.name} 加载失败，{state}] {exc!r}")
                finally:
                    self.agent.handlers = handlers
                if path in current:
                    loaded.append((level, path))
        self.legacy = current
        self.agent.loaded_extensions = loaded

    def emit(self, event, value=None, **kwargs):
        # Built-in checks have priority. Never hand mutable execution arguments to policy hooks.
        if event == "tool_call":
            for name, check in zip(self._policies, self._checks):
                ctx = self.plugins.get(name)
                if ctx is None or ctx.hooks.get(event) != [check]:
                    return "缺少必要安全策略"
                try:
                    reason = check(None, **deepcopy(kwargs))
                except (Exception, SystemExit):
                    return "权限检查失败"
                if reason:
                    return reason
        elif event == "tool_result":
            shortened = output_limit.truncate(value, **kwargs)
            if shortened is not None:
                value = shortened
        groups = [(ctx.name, ctx.hooks) for ctx in self.plugins.values() if ctx.name not in self._policies]
        groups.extend((path.name, hooks) for path, hooks in self.legacy.items())
        groups.append(("agent", self.agent.handlers))
        for owner, hooks in groups:
            for fn in tuple(hooks.get(event, ())):
                try:
                    args = deepcopy(kwargs) if event in ("tool_call", "tool_result") else kwargs
                    result = fn(value, **args)
                except (Exception, SystemExit) as exc:
                    if owner in self.builtins:
                        raise
                    ui.error(f"插件 {owner} 的 {event} 钩子失败 {type(exc).__name__}")
                    if event == "tool_call":
                        return "权限检查失败"
                    if event == "tool_result":
                        return "工具结果处理失败，已隐藏输出"
                    continue
                if event == "tool_call":
                    if result:
                        return result
                elif result is not None:
                    value = result
        return value

    def tools(self):
        agent = self.agent
        tools = {}
        for ctx in self.plugins.values():
            for name, tool in ctx.tools.items():
                if not all(visible(ctx.name, name) for visible in self._filters):
                    continue
                try:
                    if tool.enabled is None or tool.enabled():
                        tools[name] = tool
                except (Exception, SystemExit) as exc:
                    if ctx.name in self.builtins:
                        raise
                    ui.error(f"插件 {ctx.name} 无法检查工具 {name}，已隐藏 {type(exc).__name__}")
        for spec in agent.mcp.get_tool_specs():
            name = spec["name"]
            if name not in tools and name not in self._reserved_tools and all(
                visible(None, name) for visible in self._filters
            ):
                tools[name] = Tool(spec, lambda args, n=name: agent.mcp.call_tool(n, args))
        return tools

    def commands(self):
        return {name: cmd for ctx in self.plugins.values() for name, cmd in ctx.commands.items()}

    def close(self):
        for ctx in reversed(list(self.plugins.values())):
            ctx.close()
        self.plugins.clear()
        self.sources.clear()
        self.legacy.clear()
