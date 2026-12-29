"""交互配置与离线诊断。不会连接模型或打印 API key。"""
import getpass
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import warnings
from urllib.parse import urlsplit
from pathlib import Path

from sevolo import config

APIS = ("chat", "responses", "anthropic")


def protocols():
    from sevolo.plugin_store import provider_names
    return (*APIS, *sorted(set(provider_names(Path.cwd())) - set(APIS)))


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _url_ok(value):
    if value is None:
        return True
    if not _text(value) or any(c.isspace() for c in value):
        return False
    try:
        url = urlsplit(value)
        return (url.scheme in ("http", "https") and bool(url.hostname)
                and url.username is None and url.password is None and not url.fragment)
    except ValueError:
        return False


def _env(name):
    return bool(os.getenv(f"SEVOLO_{name.upper()}"))


def _ask(prompt):
    return input(prompt).strip()


def _yes(prompt, default=False):
    return (_ask(prompt + (" [Y/n] " if default else " [y/N] ")).lower()
            or ("y" if default else "n")) in ("y", "yes")


def _save(saved):
    """原子写入；保留旧配置直到新文件完整写好。mkstemp 在 POSIX 上使用 0600。"""
    path = config.HOME_DIR / "config.json"
    if path.is_symlink():
        raise config.ConfigError("不自动覆盖 config.json 符号链接，请手动编辑")
    config.HOME_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temp = tempfile.mkstemp(dir=config.HOME_DIR, prefix=".config-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(saved, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _hidden_key():
    # 无法关闭终端回显时不使用 getpass 的明文回退。
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass("API key（隐藏输入，留空跳过）：").strip()


def wizard():
    """返回本次启动的有效配置；取消或输入错误时返回 None，不修改配置。"""
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        print("配置向导需要交互终端；请手动设置 SEVOLO_API_KEY 或编辑 config.json。", file=sys.stderr)
        return None
    try:
        saved = config.read_config()
        old = config.resolve_config(saved)
        updated = dict(saved)
        choices = protocols()
        print("Sevolo 配置向导（离线，Ctrl+C 取消）")
        print("协议：chat (OpenAI 兼容) / responses (OpenAI Responses) / anthropic")
        if choices[len(APIS):]:
            print("已启用插件协议 " + " / ".join(choices[len(APIS):]))
        if _env("api"):
            api = old["api"]
            print("协议由 SEVOLO_API 指定，不写入配置文件。")
            if api not in choices:
                raise config.ConfigError("SEVOLO_API 必须是内置或已启用的插件协议")
        else:
            default = old["api"] if old["api"] in choices else "chat"
            while True:
                api = _ask(f"协议 [{default}]：") or default
                if api in choices:
                    break
                print("请选择列出的协议。")
            updated["api"] = api

        if _env("model"):
            print("模型由 SEVOLO_MODEL 指定，不写入配置文件。")
            if not _text(old["model"]):
                raise config.ConfigError("SEVOLO_MODEL 不能为空")
        else:
            default = saved.get("model") if api == old["api"] else None
            if not _text(default):
                default = config.DEFAULTS["model"] if api != "anthropic" else None
            while True:
                model = _ask(f"模型 [{default}]：" if default else "模型名称：") or default
                if _text(model):
                    break
                print("请输入模型名称。")
            updated["model"] = model

        if _env("base_url"):
            print("接口地址由 SEVOLO_BASE_URL 指定，不写入配置文件。")
            if not _url_ok(old["base_url"]):
                raise config.ConfigError("SEVOLO_BASE_URL 必须是有效的 HTTP(S) 地址，不含账号密码")
        else:
            default = old["base_url"] if api == old["api"] and _url_ok(old["base_url"]) else None
            while True:
                value = _ask("接口地址（留空" + ("保留当前地址" if default else "使用 SDK 默认值") + "，- 恢复默认）：")
                base = None if value == "-" else value or default
                if _url_ok(base):
                    break
                print("请输入有效的 HTTP(S) 地址，不含账号密码。")
            updated["base_url"] = base

        effective = config.resolve_config(updated)
        key = None
        if _env("api_key"):
            print("密钥由 SEVOLO_API_KEY 指定，不会复制到配置文件。")
        else:
            existing = saved.get("api_key")
            same_endpoint = (effective["api"], effective["base_url"]) == (old["api"], old["base_url"])
            keep = _text(existing) and _yes("保留已有密钥" + ("（接口已变化，请确认该密钥适用于新接口）" if not same_endpoint else "") + "？", default=same_endpoint)
            if not keep:
                key = _hidden_key()
                updated.pop("api_key", None)
                if key and _yes("将新密钥以明文保存到 config.json？（推荐使用环境变量）"):
                    updated["api_key"] = key
        if not _yes("保存以上配置？"):
            print("已取消，配置未修改。")
            return None
        _save(updated)
        print(f"配置已保存：{config.HOME_DIR / 'config.json'}")
        effective = config.resolve_config(updated)
        if key and not effective["api_key"]:
            effective["api_key"] = key  # 只在本次交互启动内使用，不修改环境变量。
            print("密钥仅供本次进程使用；下次请设置 SEVOLO_API_KEY 或重新运行 sevolo init。")
        elif api in APIS and not _text(effective["api_key"]):
            print("尚未配置密钥，请设置 SEVOLO_API_KEY 或重新运行 sevolo init。")
        return effective
    except (EOFError, KeyboardInterrupt):
        print("\n已取消，配置未修改。", file=sys.stderr)
    except getpass.GetPassWarning:
        print("无法安全隐藏输入，请改用 SEVOLO_API_KEY；配置未修改。", file=sys.stderr)
    except config.ConfigError as exc:
        print(str(exc), file=sys.stderr)
    except OSError:
        print("无法写入配置文件，请检查目录权限；配置未修改。", file=sys.stderr)
    return None


def doctor():
    """离线检查实际配置、依赖及 Bash，返回 0/1；不启动 Agent 或 MCP。"""
    print("Sevolo doctor（离线，不调用模型）")
    ok = True

    def check(label, passed):
        nonlocal ok
        print(f"{'✓' if passed else '✗'} {label}")
        ok = ok and bool(passed)

    check("Python 3.10+", sys.version_info >= (3, 10))
    for name in ("openai", "anthropic", "prompt_toolkit", "rich", "packaging", "filelock"):
        check(f"依赖 {name}", importlib.util.find_spec(name) is not None)
    try:
        from sevolo import bash
        command = "[Console]::Write('sevolo')" if bash.POWERSHELL else "printf sevolo"
        result = subprocess.run(bash.argv(command), capture_output=True, timeout=10)
        bash_ok = result.returncode == 0 and result.stdout == b"sevolo"
    except (SystemExit, OSError, ValueError, subprocess.TimeoutExpired):
        bash_ok = False
    check(f"命令执行器 {bash.SHELL_NAME} · {bash.BASH}" if bash_ok else "命令执行器不可用（Windows 需 Git Bash 或 pwsh）", bash_ok)
    try:
        effective = config.load_config()
    except config.ConfigError as exc:
        check(str(exc), False)
    else:
        choices = protocols()
        check("协议有效（" + " / ".join(choices) + "）", effective["api"] in choices)
        from sevolo.plugin_store import registrations
        frontends = ("terminal", *registrations(Path.cwd(), "frontends"))
        check("界面有效（" + " / ".join(frontends) + "）", effective.get("ui", "terminal") in frontends)
        check("模型已配置", _text(effective["model"]))
        check("接口地址格式有效（或使用 SDK 默认值）", _url_ok(effective["base_url"]))
        key_ok = _text(effective["api_key"])
        source = "环境变量" if _env("api_key") else "配置文件"
        if effective["api"] in APIS:
            check("API key 已配置（" + source + "，已隐藏）" if key_ok
                  else "缺少 API key，请运行 sevolo init 或设置 SEVOLO_API_KEY", key_ok)
        else:
            print("插件自行验证凭证，离线检查不执行插件。")
    print("离线检查通过；尚未验证模型连接。" if ok else "存在配置或环境问题，请按提示修复。")
    return 0 if ok else 1
