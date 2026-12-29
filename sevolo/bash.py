"""The bash tool keeps a stable wire name across Windows shell backends."""

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

TIMEOUT = 60  # 单条命令超时秒数

BASH_TOOL = {
    "name": "bash",
    "description": "Run Bash for search, builds, tests and git. Returns exit code and output. "
    "Use read for source context, edit for replacements and write for new files.",
    "parameters": {
        "type": "object",
        "properties": {"command": {"type": "string", "description": "要执行的 bash 命令"}},
        "required": ["command"],
    },
}


def windows_shell(override, git, executable, pwsh, roots=()):
    """Prefer the Git for Windows launcher. Do not enter the System32 WSL shim."""
    if override:
        # Accept Git Bash's /c/... spelling even when MSYS path conversion is off.
        return re.sub(r"^/([a-zA-Z])/", r"\1:/", override)
    for binary in (git, executable):
        if not binary:
            continue
        for root in Path(binary).resolve().parents:
            launch = root / "bin/bash.exe"
            if launch.is_file() and (root / "usr/bin/msys-2.0.dll").is_file():
                return str(launch)
    for root in roots:
        launch = root / "Git/bin/bash.exe"
        if launch.is_file() and (root / "Git/usr/bin/msys-2.0.dll").is_file():
            return str(launch)
    if pwsh:
        return pwsh
    for root in roots:
        launch = root / "PowerShell/7/pwsh.exe"
        if launch.is_file():
            return str(launch)
    sys.exit("未找到 Git Bash 或 PowerShell 7，请安装 Git for Windows 或 pwsh")


def shell_roots():
    for key in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if os.environ.get(key):
            root = Path(os.environ[key])
            yield root / "Programs" if key == "LOCALAPPDATA" else root


def find_bash():
    override = os.getenv("SEVOLO_BASH")
    if os.name == "nt":
        return windows_shell(
            override,
            shutil.which("git.exe"),
            shutil.which("bash.exe"),
            shutil.which("pwsh.exe"),
            tuple(shell_roots()),
        )
    return override or "bash"


BASH = find_bash()
POWERSHELL = Path(BASH).name.lower() in ("pwsh", "pwsh.exe")
SHELL_NAME = "PowerShell 7 (pwsh)" if POWERSHELL else ("Git Bash" if os.name == "nt" else "Bash")
if POWERSHELL:
    BASH_TOOL["description"] = (
        "Run PowerShell 7 commands, using PowerShell syntax. Returns exit code and output. "
        "Use read for source context, edit for replacements and write for new files."
    )
    BASH_TOOL["parameters"]["properties"]["command"]["description"] = "要执行的 PowerShell 7 命令"


def argv(command):
    if not POWERSHELL:
        return [BASH, "-c", command]
    # Send one script argument. Preserve the final native program's exit code and UTF-8 output.
    script = (
        "$ErrorActionPreference = 'Stop'\n"
        "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)\n"
        "$OutputEncoding = [Console]::OutputEncoding\n"
        + command
        + "\nif (!$?) { if ($LASTEXITCODE) { exit $LASTEXITCODE }; exit 1 }"
    )
    return [BASH, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script]


def kill_tree(p):
    """Windows 上 kill 只杀当前 shell，它启动的子进程（如 sleep、python）会留在后台，要连进程树一起杀。"""
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
    else:
        p.kill()


def run_bash(command, cwd):
    p = subprocess.Popen(
        argv(command),
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    # The full source check has a 30 s probe and up to 300 s of regression tests.
    timeout = 360 if command.rstrip().endswith(" -m sevolo --verify-self") else TIMEOUT
    deadline = time.monotonic() + timeout
    try:
        # 每 0.1 秒回到 Python 一次，Ctrl+C 塞进来的 KeyboardInterrupt 才能马上生效（一直阻塞在 C 里会等到命令结束）
        while True:
            try:
                out, err = p.communicate(timeout=0.1)
                return f"exit={p.returncode}\n{out}{err}"
            except subprocess.TimeoutExpired:
                if time.monotonic() > deadline:
                    kill_tree(p)
                    p.communicate()
                    return f"命令超过 {timeout} 秒未结束，已终止"
    except BaseException:
        kill_tree(p)  # 被中断时把命令也杀掉，不留在后台继续跑
        raise
