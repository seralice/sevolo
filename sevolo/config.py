"""配置与目录。

配置优先级：环境变量 SEVOLO_API / SEVOLO_MODEL / SEVOLO_BASE_URL / SEVOLO_API_KEY / SEVOLO_EFFORT / SEVOLO_UI
         > ~/.sevolo/config.json > 默认值。
claude_auto_memory 与 codex_auto_memory 各自仅在显式布尔值 true 时开启。
只能写在 config.json 里的：mcp_servers；anthropic_input_includes_cache（网关返回的 Anthropic input_tokens
已含缓存部分时设为 true，否则命中率会被算低，见 providers.py）。

工具和扩展分两级（和 Pi 一样）：~/.sevolo/ 下的全局生效，当前目录 .sevolo/ 下的只对这个项目生效。
"""
import json
import os
from pathlib import Path

HOME_DIR = Path.home() / ".sevolo"
BUILTIN_EXTENSIONS = Path(__file__).parent / "extensions"
DEFAULTS = {"api": "chat", "model": "gpt-4o-mini", "base_url": None, "api_key": None, "effort": None}


class ConfigError(ValueError):
    """配置无法读取；错误信息不包含配置文件内容。"""


def read_config():
    file = HOME_DIR / "config.json"
    try:
        saved = json.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, ValueError):
        raise ConfigError("无法读取 config.json，请检查文件权限和 JSON 格式") from None
    if not isinstance(saved, dict):
        raise ConfigError("config.json 必须是 JSON 对象")
    return saved


def resolve_config(saved):
    config = dict(DEFAULTS)
    config.update(saved)
    for key in DEFAULTS:
        if os.getenv(f"SEVOLO_{key.upper()}"):
            config[key] = os.getenv(f"SEVOLO_{key.upper()}")
    if os.getenv("SEVOLO_UI"):
        config["ui"] = os.environ["SEVOLO_UI"]
    if os.getenv("SEVOLO_SAFE_MODE"):
        flag = os.environ["SEVOLO_SAFE_MODE"].lower()
        if flag not in ("1", "0", "true", "false"):
            raise ConfigError("SEVOLO_SAFE_MODE 须为 1 或 0")
        config["safe_mode"] = flag in ("1", "true")
    if type(config.get("safe_mode", False)) is not bool:
        raise ConfigError("safe_mode 须为布尔值")
    return config


def load_config():
    return resolve_config(read_config())


def search_dirs(cwd, kind):
    """kind 是 "tools" 或 "extensions"，先全局后项目，同名时项目的排在后面。"""
    return [HOME_DIR / kind, cwd / ".sevolo" / kind]
