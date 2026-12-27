"""交互终端的工具摘要与可翻页详情。滚动区只追加，展开时不重打历史。"""
import json
import re
import threading
import time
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
        body.append("  ·  Ctrl+O 展开", ui.CYAN)
        for line in preview:
            body.append("\n" + clipped(line, width - 5), ui.TEXT if self.color != ui.GREEN else ui.MUTED)
        return ui.Gutter(body, "     ")


class ToolView:
    """主任务和子任务共用编号，显示历史由 Transcript 保管。"""
    def __init__(self):
        self.lock = threading.Lock()
        self.number = 0

    def begin(self, name, args, label, shown):
        title = "Bash" if name == "bash" else name
        command = shown if name == "bash" else json.dumps(args, ensure_ascii=False, indent=2)
        with self.lock:
            self.number += 1
            entry = Entry(self.number, clean(title), clean(command), time.monotonic())
            if label:
                entry = replace(entry, command=f"[{clean(label)}]\n{entry.command}")
        short = ui.first_line(clean(shown), 200)
        prefix = Text(f" #{entry.number}  ", ui.MUTED)
        if label:
            prefix.append(f"[{clean(label)}] ", ui.SECONDARY)
        if name == "bash":
            prefix.append("Bash  ", f"bold {ui.CYAN}")
        prefix.append(short, ui.TEXT)
        prefix.truncate(max(1, ui.console.width - 1), overflow="ellipsis")
        ui.console.print()
        ui.folded(prefix, Text(f" #{entry.number}  {entry.title}  {entry.command}", ui.CYAN))
        return entry

    def end(self, entry, result):
        finished = entry.finish(result)
        ui.folded(finished.summary(ui.console.width), Text(f" #{entry.number}  {finished.heading()}\n{finished.output}", ui.TEXT))

    def clear(self):
        if not isinstance(ui.console, ui.Console):
            ui.console.clear()
        ui.last_thinking = ""
