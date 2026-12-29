"""One disposable isolated worker per operation. No host code imports the bundle."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import time
import subprocess
import sys
import sysconfig
import tempfile

from sevolo import ui

TIMEOUT = 5
MAX_IO = 256 * 1024
BWRAP = Path("/usr/bin/bwrap")


def command(stage):
    if sys.platform != "linux" or not BWRAP.is_file():
        raise ValueError("沙箱需要 Linux、Bubblewrap 和 libseccomp，已拒绝加载")
    args = [
        str(BWRAP),
        "--unshare-all",
        "--unshare-user",
        "--disable-userns",
        "--as-pid-1",
        "--die-with-parent",
        "--new-session",
        "--cap-drop",
        "ALL",
    ]

    def mount(source, dest):
        args.extend(["--ro-bind", str(source), dest])

    # Supply Python and its libraries, without the user's interpreter environment.
    libdir = sysconfig.get_config_var("MULTIARCH")
    if libdir and Path("/usr/lib", libdir).is_dir():
        mount(Path("/usr/lib", libdir), "/usr/lib/" + libdir)
    for name in ("lib", "lib64"):
        if Path("/usr", name).is_dir():
            if name == "lib64":
                mount("/usr/lib64", "/usr/lib64")
            args.extend(["--symlink", "usr/" + name, "/" + name])
    python = Path(sys.executable).resolve()
    mount(python, "/runtime/bin/python")
    stdlib = Path(sysconfig.get_path("stdlib")).resolve()
    root = "/runtime/lib/" + stdlib.name
    mount(stdlib, root)
    for name in ("site-packages", "dist-packages"):
        if (stdlib / name).is_dir():
            mount(stage / "empty", root + "/" + name)
    for lib in stdlib.parent.glob("libpython*.so*"):
        if lib.is_file():
            mount(lib, "/runtime/lib/" + lib.name)
    mount(stage / "app", "/app")
    mount(stage / "wheels", "/wheels")
    mount(Path(__file__).with_name("plugin_worker.py").resolve(), "/worker.py")
    return args + [
        "--setenv",
        "LD_LIBRARY_PATH",
        "/runtime/lib",
        "--remount-ro",
        "/",
        "--chdir",
        "/app",
        "--",
        "/runtime/bin/python",
        "-ISB",
        "/worker.py",
    ]


def _frame(value, limit=MAX_IO):
    data = json.dumps(value, allow_nan=False).encode() + b"\n"
    if len(data) > limit:
        raise ValueError("沙箱请求过大")
    return data


def _exchange(sock, proc, request, broker, *, startup=0):
    from sevolo.plugin_access import MAX_REQUESTS

    deadline = time.monotonic() + TIMEOUT + startup

    def remaining():
        budget = deadline - time.monotonic()
        if budget <= 0:
            raise TimeoutError
        return budget

    index = chunks = size = 0
    while True:
        sock.settimeout(remaining())
        sock.sendall(request)
        raw = bytearray()
        while not raw.endswith(b"\n"):
            sock.settimeout(remaining())
            chunk = sock.recv(65536)
            if not chunk or len(raw) + len(chunk) > MAX_IO:
                raise ValueError("沙箱进程异常退出或响应过大，请检查运行环境与资源限制")
            raw.extend(chunk)
        try:
            packet = json.loads(raw)
        except (ValueError, RecursionError):
            raise ValueError("沙箱协议错误") from None
        if not isinstance(packet, dict):
            break
        if packet.keys() == {"result"}:
            if proc.wait(timeout=remaining()) == 0:
                return packet["result"]
            break
        if packet.keys() == {"delta"} and broker and broker.op == "provider":
            chunks += 1
            size += len(raw)
            if chunks > 4096 or size > MAX_IO:
                raise ValueError("沙箱流式输出过大")
            broker.agent.check_cancel()
            delta = text(packet["delta"])
            if broker.sink is not None:
                broker.sink.text(delta)
            broker.parts.append(delta)
            request = _frame({"ack": True})
            continue
        if not broker or packet.keys() != {"request", "value"} or index == MAX_REQUESTS:
            break
        index += 1
        # Only the host chooses the plugin identity, project, role and operation.
        start = time.monotonic()
        value = broker.request(packet["request"], packet["value"])
        deadline += time.monotonic() - start
        request = _frame({"result": value})
    raise ValueError("沙箱插件执行失败或请求格式无效")


def invoke(pkg, wheels, op="describe", name=None, args=None, *, broker=None):
    entry = ("bundle." + pkg.files[0][0][:-3].replace("/", ".")).removesuffix(".__init__")
    data = _frame(
        dict(entry=entry, op=op, name=name, args=args), 8 * 1024**2 if op == "provider" else MAX_IO
    )
    with tempfile.TemporaryDirectory(prefix="sevolo-box-") as tmp:
        stage = Path(tmp)
        (stage / "empty").mkdir()
        (stage / "wheels").mkdir()
        for path, content in pkg.files:
            target = stage / "app" / "bundle" / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        for filename, content in wheels:
            (stage / "wheels" / filename).write_bytes(content)
        parent, child = socket.socketpair()
        backend = _backend()
        with parent, child:
            try:
                if backend == "docker":
                    from sevolo.docker_worker import worker
                elif backend == "appcontainer":
                    from sevolo.windows_worker import worker
                else:
                    worker = _bubblewrap
                with worker(stage, child) as proc:
                    return _exchange(parent, proc, data, broker, startup=5 if backend == "docker" else 0)
            except (TimeoutError, subprocess.TimeoutExpired):
                raise ValueError("沙箱调用超时") from None
            except PermissionError:
                raise
            except OSError:
                raise ValueError("沙箱启动或通信失败") from None


@contextmanager
def _bubblewrap(stage, child):
    proc = subprocess.Popen(
        command(stage),
        stdin=child,
        stdout=child,
        stderr=subprocess.DEVNULL,
        env={"LC_ALL": "C.UTF-8"},
        cwd="/",
    )
    child.close()
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()


def _backend():
    value = os.getenv("SEVOLO_SANDBOX", "appcontainer" if sys.platform == "win32" else "bubblewrap")
    if value == "appcontainer":
        if sys.platform != "win32":
            raise ValueError("AppContainer 沙箱需要 Windows")
        return value
    if value not in ("bubblewrap", "docker"):
        raise ValueError("SEVOLO_SANDBOX 仅支持 appcontainer、bubblewrap 或 docker")
    return value


def probe():
    from types import SimpleNamespace

    result = {
        "backend": _backend(),
        "project_files": sys.platform == "win32" or (hasattr(os, "O_NOFOLLOW") and os.open in os.supports_dir_fd),
    }
    if result["backend"] == "docker":
        from sevolo.docker_worker import IMAGE

        result["image"] = IMAGE
    pkg = SimpleNamespace(files=(("plugin.py", b"def setup(ctx): pass"),))
    try:
        if invoke(pkg, ()) != [[], [], [], [], []]:
            raise ValueError("自检返回异常")
    except ValueError as exc:
        if "image" in result:
            raise ValueError(
                f"请检查本地 Docker 引擎和镜像，准备命令 docker pull {result['image']}"
            ) from exc
        raise
    return result


def text(value):
    if not isinstance(value, str):
        raise ValueError("沙箱返回值必须是文本")
    return "".join(c for c in value if c.isprintable() or c in "\n\t")


def register(pkg, ctx):
    from sevolo.plugin_access import Broker
    from sevolo.plugin_adapters import ProviderFactory, frontend
    from sevolo.plugin_deps import load

    wheels = load(pkg)

    tools, commands, widgets, protocols, interfaces = invoke(pkg, wheels)

    def call(op, name, args):
        return invoke(pkg, wheels, op, name, args, broker=Broker(ctx.agent, pkg, op))

    if len(tools) + len(commands) + len(widgets) + len(protocols) + len(interfaces) > 64:
        raise ValueError("沙箱插件注册项过多")
    for spec in tools:
        name = spec["name"]
        spec["description"] = text(spec["description"])
        ctx.tool(spec, lambda args, n=name: text(call("tool", n, args)))
    for name, description in commands:

        def run(agent, arg, n=name):
            ui.plain(text(call("command", n, arg)))

        ctx.command(name, run, text(description))
    for slot, label in widgets:
        if slot not in ("panel", "badge", "status"):
            raise ValueError("沙箱 UI 项无效")
        value = text(label)
        getattr(ctx.ui, slot)(lambda v=value: v)
    for name in protocols:
        ctx.provider(name, ProviderFactory(ctx.agent, pkg, wheels, name))
    for name in interfaces:
        ctx.ui.frontend(name, frontend(call, name))
