"""Host-side checks for sandbox requests. No grants are stored in the checkout."""

import http.client
import ipaddress
import json
import os
import re
import socket
import stat
import sys
import threading
import time
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, getproxies, proxy_bypass

from sevolo import config, ui

LIMIT = 64 * 1024
MAX_REQUESTS = 8
MODEL = re.compile(r"model:(chat|responses|anthropic):([A-Za-z0-9_./+@:\[\]-]{1,128})")


def validate(rule):
    if not isinstance(rule, str) or len(rule) > 512:
        raise ValueError("权限格式无效")
    if rule == "agent-tools" or MODEL.fullmatch(rule):
        return
    kind, _, target = rule.partition(":")
    if kind in ("read", "create") and all(
        re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._-]{0,127}", part) for part in target.split("/")
    ):
        return
    if kind in ("get", "post") and re.fullmatch(
        r"https://[a-z0-9][a-z0-9.-]+[a-z0-9]/[A-Za-z0-9_./~-]*", target
    ):
        host = urlsplit(target).hostname
        if "." in host and ".." not in target and not host.endswith((".local", ".localhost", ".internal")):
            return
    raise ValueError("权限须指定项目文件、完整 HTTPS 地址、内置协议与模型或 agent-tools")


def declarations(data):
    rules = data.get("permissions", [])
    if not isinstance(rules, list) or len(rules) > 32 or rules and data["api"] != 2:
        raise ValueError("仅沙箱包可声明权限，最多 32 项")
    for rule in rules:
        validate(rule)
    if len(set(rules)) != len(rules):
        raise ValueError("权限重复")
    return tuple(rules)


def _path(cwd, name):
    from sevolo.kernel import NAME
    from sevolo.plugin_store import _scope

    if not NAME.fullmatch(name):
        raise ValueError("插件名无效")
    return config.HOME_DIR / "permissions" / _scope(cwd) / (name + ".json")


def granted(cwd, pkg):
    from sevolo.plugin_store import matches

    try:
        record = json.loads(_path(cwd, pkg.name).read_bytes())
        if matches(pkg, record) and isinstance(record.get("allow"), list):
            return set(pkg.permissions).intersection(record["allow"])
    except (OSError, TypeError, ValueError):
        pass
    return set()


def grant(cwd, pkg, rule):
    from sevolo.plugin_store import write_record

    if rule not in pkg.permissions:
        raise ValueError("插件没有声明该权限")
    allowed = granted(cwd, pkg) | {rule}
    write_record(
        _path(cwd, pkg.name), dict(path=str(pkg.path.absolute()), digest=pkg.digest, allow=sorted(allowed))
    )


def revoke(cwd, name, rule=None):
    from sevolo.plugin_store import write_record

    target = _path(cwd, name)
    if rule is None:
        target.unlink(missing_ok=True)
        return
    record = json.loads(target.read_bytes())
    if rule not in record["allow"]:
        raise ValueError("尚未授权该项")
    record["allow"].remove(rule)
    write_record(target, record)


def _file(cwd, target, content):
    if sys.platform == "win32":
        from sevolo.windows_files import project_file

        with project_file(cwd, target, content is not None) as stream:
            if content is None:
                return _read(stream)
            stream.write(content)
            return target
    # Walk with directory descriptors so replacing a parent with a symlink cannot redirect I/O.
    parts = target.split("/")
    directory = os.open(cwd, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        if content is not None:
            fd = os.open(
                parts[-1], os.O_CREAT | os.O_WRONLY | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
            )
            with os.fdopen(fd, "wb") as out:
                out.write(content)
            return target
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise PermissionError("文件必须为无硬链接的普通文件")
            return _read(stream)
    finally:
        os.close(directory)


def _read(stream):
    data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("沙箱访问结果超过 64 KiB")
    return data.decode("utf-8")


def _https(target, body):
    # Pin the vetted address while retaining the original hostname for TLS and Host.
    url = urlsplit(target)
    addresses = socket.getaddrinfo(url.hostname, 443, type=socket.SOCK_STREAM)
    for item in addresses:
        ip = ipaddress.ip_address(item[4][0])
        if (
            not ip.is_global
            or ip.is_multicast
            or ip.is_reserved
            or isinstance(ip, ipaddress.IPv6Address)
            and (ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip in ipaddress.ip_network("64:ff9b::/96"))
        ):
            raise PermissionError("只允许公网 HTTPS 地址")
    # With a configured HTTPS proxy the trusted proxy owns the final DNS lookup.
    if getproxies().get("https") and not proxy_bypass(url.hostname):
        from sevolo.plugin_store import _NoRedirect

        req = Request(target, data=body, headers={"Content-Type": "application/json"})
        with build_opener(_NoRedirect()).open(req, timeout=8) as response:
            if not 200 <= response.status < 300:
                raise ValueError("HTTPS 代理请求失败")
            return _read(response)
    address = addresses[0][4][0]
    client = http.client.HTTPSConnection(url.hostname, timeout=8)
    client._create_connection = lambda *args, **kwargs: socket.create_connection((address, 443), timeout=8)
    try:
        client.request(
            "GET" if body is None else "POST", url.path, body, {"Content-Type": "application/json"}
        )
        response = client.getresponse()
        if not 200 <= response.status < 300:
            raise ValueError("HTTPS 请求失败，禁止重定向")
        return _read(response)
    finally:
        client.close()


def _bounded(agent, function, timeout):
    # The caller retains ownership of the sandbox even if an SDK or DNS blocks.
    result = []

    def work():
        try:
            result.append(function())
        except Exception:
            pass

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    deadline = time.monotonic() + timeout
    while thread.is_alive():
        agent.check_cancel()
        if time.monotonic() > deadline:
            raise TimeoutError
        thread.join(0.1)
    if not result:
        raise ValueError
    return result[0]


class Broker:
    """One broker per invocation. Resolve authority in the host on every operation."""

    def __init__(self, agent, pkg, op):
        self.agent = agent
        self.pkg = pkg
        self.op = op
        self.model_used = False
        self.model_usage = None
        self.turn = None

    def authorize(self, rule, *, full_turn=False):
        agent, pkg = self.agent, self.pkg
        agent.check_cancel()
        if rule not in pkg.permissions:
            raise PermissionError("插件请求了未声明的权限")
        kind = rule.partition(":")[0]
        if kind in ("create", "post") and (agent.is_worker or agent.plan_mode or agent.write_paths):
            raise PermissionError("当前模式不允许写入或提交数据")
        if kind == "read" and agent.is_worker:
            raise PermissionError("子 Agent 不能额外读取文件")
        if rule in granted(agent.cwd, pkg):
            return
        ref = f"{pkg.name}@{pkg.digest[:16]}"
        # A slash command runs on the terminal event loop. Never block that loop waiting for itself.
        if (
            agent.interactive
            and not agent.is_worker
            and sys.stdin.isatty()
            and self.op != "command"
            and rule != "agent-tools"
        ):
            notice = {
                "read": "插件将看到文件内容",
                "create": "将在项目内新建文件",
                "model": "可能计费，将发送本轮上下文" if full_turn else "可能计费，将发送插件提供的文本",
                "get": "将发起网络请求",
                "post": "将向此地址发送插件提供的数据",
            }[kind]
            if ui.confirm(f"沙箱插件 {ref} 申请 {rule}（{notice}）。仅允许这一次？"):
                return
        raise PermissionError(f"未授权，可审查后输入 /grant {ref} {rule}")

    def request(self, rule, value):
        if not isinstance(rule, str) or rule == "agent-tools":
            raise PermissionError("无效的沙箱请求")
        kind, _, target = rule.partition(":")
        if kind == "model" and self.model_used:
            raise PermissionError("每次调用最多请求一次模型")
        full_turn = kind == "model" and value is None and self.turn is not None
        if kind in ("create", "post", "model") and not full_turn:
            if not isinstance(value, str) or len(value.encode()) > LIMIT:
                raise ValueError("请求须为不超过 64 KiB 的文本")
        elif value is not None:
            raise ValueError("此请求不接受附加数据")
        self.authorize(rule, full_turn=full_turn)
        try:
            if kind in ("read", "create"):
                return _file(self.agent.cwd, target, None if value is None else value.encode())
            if kind in ("get", "post"):
                return _bounded(
                    self.agent, lambda: _https(target, None if value is None else value.encode()), 12
                )
            if kind == "model":
                self.model_used = True
                api, model = MODEL.fullmatch(rule).groups()
                settings = dict(self.agent.config, api=api, model=model)
                if not settings.get("api_key"):
                    raise ValueError
                provider = self.agent.builtin_provider(settings)
                if hasattr(provider, "client"):
                    provider.client = provider.client.with_options(timeout=45, max_retries=0)
                if value is None:
                    turn = self.turn
                else:
                    turn = dict(
                        system="",
                        messages=[{"role": "user", "content": value}],
                        tools=[],
                        allow_tools=False,
                    )
                reply = _bounded(self.agent, lambda: provider.complete(**turn), 60)
                self.model_usage = reply["usage"]
                if self.op != "provider":
                    self.agent.add_usage(self.model_usage)
                if value is None:
                    return {key: reply[key] for key in ("text", "tool_calls", "usage")}
                return reply["text"]
        except Exception:
            raise ValueError(f"沙箱 {kind} 请求失败，未返回宿主错误详情") from None
        raise PermissionError("无效的沙箱请求")
