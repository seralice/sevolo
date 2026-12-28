"""从系统剪贴板取图片，存成临时 PNG，返回路径（拿不到返回 None）。

图片读入编辑器后用独立的图片块发送。只支持"剪贴板里是图片"的情况，
复制的是文件时 Windows 上会拿到文件名列表，也顺手支持。
"""
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

_temp = None


def _target():
    global _temp
    if _temp is None:
        _temp = tempfile.TemporaryDirectory(prefix="sevolo-paste-")
    return Path(_temp.name) / f"paste-{uuid.uuid4().hex}.png"


def _from_pillow():
    """Windows / macOS：Pillow 的 ImageGrab 直接读剪贴板。没装 Pillow 就跳过。"""
    try:
        from PIL import ImageGrab
    except ImportError:
        return None
    try:
        data = ImageGrab.grabclipboard()
    except Exception:
        return None
    if data is None:
        return None
    if isinstance(data, list):  # 复制的是文件
        for name in data:
            p = Path(name)
            if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"} and p.is_file():
                return str(p)
        return None
    path = _target()
    try:
        data.save(path, "PNG")
    except Exception:
        return None
    return str(path)


def _from_powershell():
    """没有 Pillow 时的 Windows 兜底。PowerShell 的 Clipboard 需要 STA 线程。"""
    path = _target()
    escaped = str(path).replace("'", "''")
    script = ("Add-Type -AssemblyName System.Windows.Forms;"
              "$img=[System.Windows.Forms.Clipboard]::GetImage();"
              f"if($img){{$img.Save('{escaped}',[System.Drawing.Imaging.ImageFormat]::Png)}}")
    ps = shutil.which("powershell") or shutil.which("pwsh")
    if not ps:
        return None
    try:
        subprocess.run([ps, "-NoProfile", "-STA", "-Command", script], capture_output=True, timeout=10)
    except Exception:
        return None
    return str(path) if path.is_file() else None


def _from_linux():
    """Linux：优先 wl-paste（Wayland），退回 xclip。两者都可能没装。"""
    for cmd in (["wl-paste", "--type", "image/png"], ["xclip", "-selection", "clipboard", "-t", "image/png", "-o"]):
        if not shutil.which(cmd[0]):
            continue
        path = _target()
        try:
            with open(path, "wb") as f:
                subprocess.run(cmd, stdout=f, stderr=subprocess.DEVNULL, timeout=3, check=True)
        except Exception:
            path.unlink(missing_ok=True)
            continue
        return str(path) if path.stat().st_size else None
    return None


def image_from_clipboard():
    """按平台取图，取不到返回 None。"""
    import sys

    if sys.platform.startswith("win"):
        return _from_pillow() or _from_powershell()
    if sys.platform == "darwin":
        return _from_pillow()
    return _from_linux()


def text_from_clipboard():
    """只有终端把按键直接传给程序时才需要主动读系统剪贴板。"""
    import sys
    if sys.platform == "darwin":
        commands = [["pbpaste"]]
    elif sys.platform.startswith("win"):
        commands = [[ps, "-NoProfile", "-STA", "-Command",
                     "[Console]::OutputEncoding=[Text.UTF8Encoding]::new();"
                     "[Console]::Write((Get-Clipboard -Raw))"] for ps in ("powershell", "pwsh")]
    else:
        commands = [["wl-paste", "--no-newline", "--type", "text"],
                    ["xclip", "-selection", "clipboard", "-o"], ["xsel", "--clipboard", "--output"]]
    for cmd in commands:
        if not shutil.which(cmd[0]):
            continue
        try:
            data = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=3)
            if data and b"\0" not in data:
                return data.decode("utf-8")
        except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
            continue
    return None


def copy_text(text):
    """选区只通过标准输入传给剪贴板工具。"""
    import sys
    if sys.platform == "win32":
        script = ("$ErrorActionPreference='Stop';"
                  "[Console]::InputEncoding=[Text.UTF8Encoding]::new($false);"
                  "Set-Clipboard -Value ([Console]::In.ReadToEnd())")
        commands = [[ps, "-NoProfile", "-NonInteractive", "-STA", "-Command", script]
                    for ps in ("powershell", "pwsh")]
    elif sys.platform == "darwin":
        commands = [["pbcopy"]]
    else:
        commands = [["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]]
    for cmd in commands:
        if not shutil.which(cmd[0]):
            continue
        try:
            subprocess.run(cmd, input=text.encode("utf-8"), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, check=True, timeout=3,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False
