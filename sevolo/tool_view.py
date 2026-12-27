"""交互终端的工具摘要与可翻页详情。滚动区只追加，展开时不重打历史。"""
import json
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, replace

from rich.text import Text

from sevolo import ui


def clean(value):
    # 工具输出只能作为文字显示，不把终端控制序列交给 prompt_toolkit。
    value = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", value)
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", value.replace("\r\n", "\n").replace("\r", "\n")).expandtabs(4)


def clipped(value, width):
    text = Text(value)
    text.truncate(max(1, width), overflow="ellipsis")
    return text.plain


@dataclass(frozen=True)
class Entry:
    number: int
    title: str
    command: str
    started: float
    status: str = "运行中"
    color: str = ui.CYAN
    output: str = ""
    elapsed: float | None = None

    def heading(self):
        seconds = self.elapsed if self.elapsed is not None else time.monotonic() - self.started
        return f"{self.status} · {seconds:.1f}s"

    def finish(self, result):
        status, color = "完成", ui.GREEN
        if result is None:
            status, color, result = "中断", ui.ORANGE, ""
        elif result.startswith(("已拦截", "已被拦截")):
            status, color = "拦截", ui.ORANGE
        elif result.startswith("命令超过"):
            status, color = "超时", ui.RED
        elif result.startswith(("工具:", "未知工具:")):
            status, color = "出错", ui.RED
        elif self.title == "Bash" and re.fullmatch(r"exit=-?\d+", result.partition("\n")[0]):
            code, _, result = result.partition("\n")
            if code != "exit=0":
                status, color = code, ui.RED
        return replace(self, status=status, color=color, output=clean(result).rstrip("\n"),
                       elapsed=time.monotonic() - self.started)

    def summary(self, width):
        symbol = "✓" if self.color == ui.GREEN else "!" if self.color == ui.ORANGE else "×"
        body = Text(f"{symbol} {self.heading()}", f"bold {self.color}")
        lines = self.output.splitlines()
        # 错误末行往往是异常类型或失败原因。
        count = min(len(lines), 3 if self.color != ui.GREEN else 2)
        preview = lines[-count:] if self.color == ui.RED else lines[:count]
        if len(lines) > count:
            body.append(f"  ·  另有 {len(lines) - count} 行", ui.MUTED)
        body.append("  ·  F2 详情", ui.CYAN)
        for line in preview:
            body.append("\n" + clipped(line, width - 5), ui.TEXT if self.color != ui.GREEN else ui.MUTED)
        return ui.Gutter(body, "     ")


class ToolView:
    """所有子任务共用编号，按开始顺序浏览。正在阅读的记录不会随新输出跳动。"""
    def __init__(self):
        self.lock = threading.Lock()
        self.entries = deque(maxlen=50)
        self.number = 0
        self.selected = None
        self.offset = 0
        self.page_size = 1
        self._cache = None

    def begin(self, name, args, label, shown):
        title = "Bash" if name == "bash" else name
        command = shown if name == "bash" else json.dumps(args, ensure_ascii=False, indent=2)
        with self.lock:
            self.number += 1
            entry = Entry(self.number, clean(title), clean(command), time.monotonic())
            if label:
                entry = replace(entry, command=f"[{clean(label)}]\n{entry.command}")
            self.entries.append(entry)
        short = ui.first_line(clean(shown), 200)
        prefix = Text(f" #{entry.number}  ", ui.MUTED)
        if label:
            prefix.append(f"[{clean(label)}] ", ui.SECONDARY)
        if name == "bash":
            prefix.append("Bash  ", f"bold {ui.CYAN}")
        prefix.append(short, ui.TEXT)
        prefix.truncate(max(1, ui.console.width - 1), overflow="ellipsis")
        ui.console.print()
        ui.console.print(prefix)
        return entry

    def end(self, entry, result):
        finished = entry.finish(result)
        with self.lock:
            for i, current in enumerate(self.entries):
                if current.number == entry.number:
                    self.entries[i] = finished
                    break
        ui.console.print(finished.summary(ui.console.width))

    def clear(self):
        with self.lock:
            self.entries.clear()
            self.selected = self._cache = None

    def toggle(self):
        with self.lock:
            if self.selected is not None:
                self.selected = None
            elif self.entries:
                self.selected = self.entries[-1].number
                self.offset = 0

    def move(self, delta):
        with self.lock:
            if self.entries and self.selected is not None:
                self.selected = min(self.entries[-1].number, max(self.entries[0].number, self.selected + delta))
                self.offset = 0

    def render(self, columns, rows):
        with self.lock:
            if self.selected is None or not self.entries:
                return []
            self.selected = max(self.selected, self.entries[0].number)
            entry = self.entries[self.selected - self.entries[0].number]
        width = max(1, columns - 3)
        self.page_size = max(1, min(12, rows // 2 - 2))
        if not self._cache or self._cache[:2] != (entry, width):
            output = entry.output or ("等待结果…" if entry.elapsed is None else "（无输出）")
            lines = []
            for style, value in [(ui.CYAN, entry.command), (ui.TEXT, output)]:
                for line in Text(value).wrap(ui.console, width, overflow="fold"):
                    lines.append((style, "\n  " + line.plain))
            self._cache = (entry, width, lines)
        lines = self._cache[2]
        self.offset = max(0, min(self.offset, len(lines) - self.page_size))
        end = min(self.offset + self.page_size, len(lines))
        heading = f"#{entry.number}  {entry.title}    {entry.heading()}"
        footer = f"{self.offset + 1}–{end}/{len(lines)}   F2 收起   PgUp/Dn 翻页   F3/F4 切换"
        return [(f"bold {entry.color}", "  " + clipped(heading, width)),
                *lines[self.offset:end], (ui.SECONDARY, "\n  " + clipped(footer, width))]
