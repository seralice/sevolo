"""输入缓冲区里一个附件占一个码位，只有渲染时才展开成标签。"""
import base64
import mimetypes
import os
import secrets
from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

from prompt_toolkit.history import FileHistory
from prompt_toolkit.layout.processors import Processor, Transformation

IMAGE_TYPES = {".png", ".jpeg", ".jpg", ".webp", ".gif", ".bmp"}


def image_path(text, cwd):
    """终端拖入的单个本地图片路径，允许引号、转义空格和 file URI。"""
    value = text.strip().strip("\"'")
    if not value or len(value) > 4096 or "\n" in value or "\0" in value:
        return None
    if value.startswith("file://"):
        try:
            uri = urlsplit(value)
        except ValueError:
            return None
        if uri.netloc not in ("", "localhost"):
            return None
        value = unquote(uri.path)
        if os.name == "nt":
            value = value.lstrip("/")
    path = Path(value.replace("\\ ", " "))
    if path.suffix.lower() not in IMAGE_TYPES:
        return None
    if not path.is_absolute():
        path = cwd / path
    try:
        return path if path.is_file() else None
    except OSError:
        return None


@dataclass(frozen=True)
class Block:
    label: str
    value: str | dict


@dataclass(frozen=True)
class Message:
    raw: str                # 可取回编辑，保留附件引用
    preview: str            # 滚动区和队列只展示摘要
    content: str | list     # 交给模型


class Editor(Processor):
    def __init__(self, cwd):
        self.cwd = cwd
        self.blocks = {}

    def _store(self, label, value):
        # 私用区随机分配，显示出来的 [Image #1] 等普通字符串不会触发展开。
        if len(self.blocks) >= 0xFFFE:
            raise ValueError("本次会话附件数量已达上限")
        key = chr(0xF0000 + secrets.randbelow(0xFFFE))
        while key in self.blocks:
            key = chr(0xF0000 + (ord(key) - 0xF0000 + 1) % 0xFFFE)
        self.blocks[key] = Block(label, value)
        return key

    def image(self, path):
        path = Path(path)
        data = path.read_bytes()
        if not data:
            raise ValueError("图片为空")
        mime = mimetypes.guess_type(path.name)[0] or "image/png"
        return self._store(f"[Image #{len(self.blocks) + 1}]", {
            "type": "image", "media_type": mime, "data": base64.b64encode(data).decode("ascii")
        })

    def paste(self, text):
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        lines = text.count("\n") + 1
        if lines > 10 or len(text) > 1000:
            size = f"{lines} 行" if lines > 10 else f"{len(text)} 字符"
            return self._store(f"[Paste #{len(self.blocks) + 1} · {size}]", text)
        path = image_path(text, self.cwd)
        if path:
            return self.image(path)
        return "".join(ch if ch not in self.blocks else self._store("[文本]", ch) for ch in text)

    def restore(self, content):
        """从会话恢复输入，图片沿用已保存的内容，不重新打开路径。"""
        parts = [{"type": "text", "text": content}] if isinstance(content, str) else content
        raw = []
        for part in parts:
            if part["type"] == "image":
                raw.append(self._store(f"[Image #{len(self.blocks) + 1}]", part))
            else:
                raw.extend(self._store("[文本]", c) if c in self.blocks else c for c in part["text"])
        return "".join(raw)

    def message(self, raw):
        preview, parts, run = [], [], []
        for ch in raw:
            block = self.blocks.get(ch)
            preview.append(block.label if block else ch)
            value = block.value if block else ch
            if isinstance(value, str):
                run.append(value)
            else:
                if run:
                    parts.append({"type": "text", "text": "".join(run)})
                    run.clear()
                parts.append(value)
        tail = "".join(run)
        if parts and tail:
            parts.append({"type": "text", "text": tail})
        return Message(raw, "".join(preview), parts or tail)

    def apply_transformation(self, ti):
        # 光标坐标仍按源文本计数。保留高亮、选择、自动建议等现有样式。
        offsets, out = [0], []
        for style, text, *extra in ti.fragments:
            for ch in text:
                block = self.blocks.get(ch)
                shown = block.label if block else ch
                out.append((style + " class:attachment" if block else style, shown, *extra))
                offsets.append(offsets[-1] + len(shown))
        return Transformation(out, lambda i: offsets[min(i, len(offsets) - 1)],
                              lambda i: max(0, bisect_right(offsets, i) - 1))


class EditorHistory(FileHistory):
    """带附件的输入只在当前进程里回看，文件历史中不留下失效的占位符。"""
    def __init__(self, filename, editor):
        super().__init__(filename)
        self.editor = editor

    def store_string(self, string):
        if not any(ch in self.editor.blocks for ch in string):
            super().store_string(string)
