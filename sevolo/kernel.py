"""Per-agent plugin registrations. Trusted Python runs in-process, never in a sandbox."""

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from sevolo import config, ui
from sevolo.extensions import output_limit, permission_gate

NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}")
API = 1


@dataclass(frozen=True)
class Tool:
    spec: dict
    run: Callable[[dict], str]
    enabled: Callable[[], bool] | None = None


class Context:
    """One registration transaction and its cleanup stack."""

    def __init__(self, agent, name, requires=()):
        self.agent = agent
        self.name = name
        self.requires = tuple(requires)
        self.hooks = defaultdict(list)
        self.tools = {}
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
    source: bytes
    digest: str

    @classmethod
    def read(cls, path):
        for item in (path, path / "sevolo.json", path / "plugin.py"):
            if item.is_symlink() or (item != path and not item.is_file()):
                raise ValueError("包目录和入口须为普通目录与文件")
        manifest = (path / "sevolo.json").read_bytes()
        data = json.loads(manifest)
        name = data["name"]
        if (
            not NAME.fullmatch(name)
            or path.name != name
            or type(data["api"]) is not int
            or data["api"] != API
        ):
            raise ValueError("包名须匹配目录，api 须为 1")
        requires = data.get("requires", [])
        if not isinstance(requires, list) or not all(
            NAME.fullmatch(dep) and dep != name for dep in requires
        ):
            raise ValueError("requires 必须列出其他包名")
        source = (path / "plugin.py").read_bytes()
        digest = hashlib.sha256(manifest + b"\0" + source).hexdigest()
        return cls(name, path, tuple(requires), source, digest)

    def setup(self, ctx):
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
        from sevolo.packages import BUILTINS, REQUIRED

        self.agent = agent
        self.builtins = BUILTINS
        self.required = REQUIRED
        self._reserved_tools = set()
        self._reserved_commands = set()
        self.plugins = {}
        self.legacy = {}
        self.sources = {}
        for name, setup in BUILTINS.items():
            self.mount(name, setup)
            self._reserved_tools.update(self.plugins[name].tools)
            self._reserved_commands.update(self.plugins[name].commands)

    def mount(self, name, setup, requires=()):
        from sevolo.commands import COMMANDS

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
            if conflicts:
                raise ValueError("名称冲突 " + ", ".join(sorted(conflicts)))
        except BaseException:
            ctx.close()
            raise
        self.plugins[name] = ctx
        if old:
            old.close()

    def _check_removal(self, name):
        if self.agent.subagents and self.agent.subagents.active():
            raise ValueError("请等待后台子任务结束")
        for other in self.plugins.values():
            if name in other.requires:
                raise ValueError(f"请先停用依赖它的 {other.name}")

    def disable(self, name):
        if name not in self.plugins:
            raise ValueError("该包未启用")
        if name in self.required:
            raise ValueError(f"{name} 是基础包，须保持启用")
        self._check_removal(name)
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
        return found

    def enable(self, ref):
        if ref in self.builtins:
            if ref not in self.plugins:
                self.mount(ref, self.builtins[ref])
            return
        name, _, digest = ref.partition("@")
        packages = self.discover().get(name, [])
        if len(packages) != 1 or digest != packages[0].digest[:16]:
            raise ValueError("包不存在、重名或内容有变，请用 /packages 核对路径与指纹")
        pkg = packages[0]
        self.mount(name, pkg.setup, pkg.requires)
        self.sources[name] = pkg

    def reload(self):
        # Changed entries require explicit approval. The previous generation stays active.
        found = self.discover()
        for name, previous in list(self.sources.items()):
            matches = found.get(name, [])
            if matches != [previous]:
                ui.error(f"{name} 已变化，保留原版。请用 /packages 复核后重新启用")
                continue
            if not any(name in other.requires for other in self.plugins.values()):
                self.mount(name, previous.setup, previous.requires)
        self.agent.load_extensions()

    def load_legacy(self):
        """Stage register(agent) callbacks separately, including partial failures."""
        current = {}
        loaded = [("内置", Path(m.__file__)) for m in (permission_gate, output_limit)]
        for level, directory in self._directories("extensions"):
            for path in sorted(directory.glob("*.py")):
                handlers = self.agent.handlers
                self.agent.handlers = defaultdict(list)
                try:
                    _execute(path, path.read_bytes()).register(self.agent)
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
            reason = permission_gate.check(None, **deepcopy(kwargs))
            if reason:
                return reason
        elif event == "tool_result":
            shortened = output_limit.truncate(value, **kwargs)
            if shortened is not None:
                value = shortened
        groups = [(ctx.name, ctx.hooks) for ctx in self.plugins.values()]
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
            if agent.is_worker and ctx.name != "workspace":
                continue
            if agent.plan_mode and ctx.name not in self.builtins:
                continue
            for name, tool in ctx.tools.items():
                if agent.is_worker and agent.plan_mode and name not in ("read", "bash"):
                    continue
                try:
                    if tool.enabled is None or tool.enabled():
                        tools[name] = tool
                except (Exception, SystemExit) as exc:
                    if ctx.name in self.builtins:
                        raise
                    ui.error(f"插件 {ctx.name} 无法检查工具 {name}，已隐藏 {type(exc).__name__}")
        # Legacy unscoped workers may use MCP. Scoped workers can only use workspace tools.
        if not agent.write_paths and not (agent.is_worker and agent.plan_mode):
            for spec in agent.mcp.get_tool_specs():
                name = spec["name"]
                if name not in tools:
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
