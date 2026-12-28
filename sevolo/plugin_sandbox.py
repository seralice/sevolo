"""One disposable Bubblewrap worker per operation. No host code imports the bundle."""

import json
from pathlib import Path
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


def invoke(pkg, wheels, op="describe", name=None, args=None):
    entry = "bundle." + pkg.files[0][0][:-3].replace("/", ".")
    entry = entry.removesuffix(".__init__")
    data = json.dumps(dict(entry=entry, op=op, name=name, args=args), allow_nan=False).encode()
    if len(data) > MAX_IO:
        raise ValueError("沙箱请求过大")
    with tempfile.TemporaryDirectory(prefix="sevolo-box-") as tmp, tempfile.TemporaryFile() as output:
        stage = Path(tmp)
        (stage / "empty").mkdir()
        (stage / "wheels").mkdir()
        for path, content in pkg.files:
            target = stage / "app" / "bundle" / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        for filename, content in wheels:
            (stage / "wheels" / filename).write_bytes(content)
        try:
            proc = subprocess.run(
                command(stage),
                input=data,
                stdout=output,
                stderr=subprocess.DEVNULL,
                env={"LC_ALL": "C.UTF-8"},
                cwd="/",
                timeout=TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            raise ValueError("沙箱调用超时") from None
        except OSError:
            raise ValueError("无法启动插件沙箱") from None
        if proc.returncode:
            raise ValueError(
                "插件沙箱启动或运行失败，请检查 Bubblewrap、用户命名空间、libseccomp 和资源限制"
            )
        output.seek(0)
        raw = output.read(MAX_IO + 1)
    try:
        if len(raw) <= MAX_IO:
            return json.loads(raw)["result"]
    except (ValueError, KeyError, TypeError, RecursionError):
        pass
    raise ValueError("沙箱插件执行失败或返回格式无效")


def text(value):
    if not isinstance(value, str):
        raise ValueError("沙箱返回值必须是文本")
    return "".join(c for c in value if c.isprintable() or c in "\n\t")


def register(pkg, ctx):
    from sevolo.plugin_deps import load

    wheels = load(pkg)
    tools, commands, widgets = invoke(pkg, wheels)
    if len(tools) + len(commands) + len(widgets) > 64:
        raise ValueError("沙箱插件注册项过多")
    for spec in tools:
        name = spec["name"]
        spec["description"] = text(spec["description"])
        ctx.tool(spec, lambda args, n=name: text(invoke(pkg, wheels, "tool", n, args)))
    for name, description in commands:

        def run(agent, arg, n=name):
            ui.plain(text(invoke(pkg, wheels, "command", n, arg)))

        ctx.command(name, run, text(description))
    for slot, label in widgets:
        if slot not in ("panel", "badge", "status"):
            raise ValueError("沙箱 UI 项无效")
        value = text(label)
        getattr(ctx.ui, slot)(lambda v=value: v)
