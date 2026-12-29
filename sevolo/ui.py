"""Sevolo 终端界面。Rich 负责滚动区，prompt_toolkit 负责可重绘的输入区。"""
import io
import json
import sys
import threading
import time

from rich.console import Console, Group
from rich.markdown import Heading, Markdown
from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from rich.cells import cell_len
from rich.theme import Theme

TEXT = "#e4edea"
MUTED = "#92a3ac"
PRIMARY = "#78eac3"
SECONDARY = "#9cbaff"
RED = "#ff898f"
ORANGE = "#ffc582"
GREEN = "#a8edab"
CYAN = "#92caff"
BG_PANEL = "#15202a"
BG_ELEMENT = "#19272f"
BG_TOOL = "#121d2a"
BORDER = "#657986"
BORDER_SUBTLE = "#435863"

THEME = Theme({
    "markdown.code": GREEN,
    "markdown.h1": f"bold {TEXT}",
    "markdown.h2": f"bold {TEXT}",
    "markdown.h3": f"bold {TEXT}",
    "markdown.strong": f"bold {TEXT}",
    "markdown.em": f"italic {ORANGE}",
    "markdown.link": SECONDARY,
    "markdown.link_url": SECONDARY,
    "markdown.item.bullet": PRIMARY,
    "markdown.item.number": PRIMARY,
    "markdown.block_quote": MUTED,
    "markdown.hr": BORDER,
    "markdown.code_block": "none",
})
console = Console(theme=THEME)
MAX_LINES = 6  # 命令输出在屏幕上只显示前几行，发给模型的仍是完整输出（截断由 output_limit 扩展决定）
MAX_COMMAND_LINES = 3
INDENT = 3     # 回答、工具调用统一缩进 3 格，和用户消息的竖条对齐


class LeftHeading(Heading):
    """rich 默认把一级标题居中并加框，在终端里很突兀；统一改成左对齐。"""

    def __rich_console__(self, console, options):
        yield self.text.copy()


class AnswerMarkdown(Markdown):
    elements = {**Markdown.elements, "heading_open": LeftHeading}

    def __init__(self, text):
        # 代码块用 one-dark 高亮，monokai 的深灰底块在终端上很突兀
        super().__init__(text, code_theme="one-dark")


class Gutter:
    """左边留一条"沟"、右边是内容：先按"总宽度 - 沟宽"渲染内容，再给每一行拼上左边的部分。
    first / rest 是第一行和其余行左边显示的文字；bg 不为空时整行铺底色（用户消息用）。
    不用 Table：Table 的列遇到中文长句会截成省略号，而不是换行。"""

    def __init__(self, body, first, rest=None, mark_style="", bg=None):
        self.body, self.first, self.rest = body, first, first if rest is None else rest
        self.mark_style, self.bg = mark_style, bg

    def __rich_console__(self, console, options):
        width = len(self.first)
        bg = Style(bgcolor=self.bg) if self.bg else None
        lines = console.render_lines(self.body, options.update_width(max(1, options.max_width - width)), style=bg, pad=bool(bg))
        # 去掉末尾的空行（Markdown 代码块会在后面多补一行）
        while lines and not "".join(seg.text for seg in lines[-1]).strip():
            lines.pop()
        mark_style = Style.parse(self.mark_style) + bg if bg else Style.parse(self.mark_style)
        for i, line in enumerate(lines):
            yield Segment(self.first if i == 0 else self.rest, mark_style)
            yield from line
            yield Segment.line()


def folded(item, detail):
    if isinstance(console, Console):
        console.print(item)
    else:
        console.print(item, detail=detail)


def user(text, content=None):
    console.print()
    if isinstance(content, list):
        content = "".join(b["text"] if b["type"] == "text" else "[图片]" for b in content)
    def block(value):
        return Gutter(Text(value, TEXT), " ❯ ", "   ", mark_style=f"bold {PRIMARY}", bg=BG_PANEL)
    folded(block(text), block(content) if content and content != text else None)


def _tag(label):
    """子 Agent（swarm 的 worker / verifier）并行打印时，前面加个名字，分得清是谁。"""
    return Text(f"[{label}] ", CYAN) if label else Text()


def command(cmd, label="", tool="bash"):
    lines = cmd.splitlines() or [""]
    shown = "\n".join(lines[:MAX_COMMAND_LINES]) + (" …" if len(lines) > MAX_COMMAND_LINES else "")
    console.print()
    kind = "Bash" if tool == "bash" else "Tool"
    body = _tag(label) + Text(kind + "  ", f"bold {CYAN}") + Text(shown, TEXT)
    console.print(Gutter(body, " ◇ ", "   ", mark_style=CYAN))


def output(text, label=""):
    # run_bash 的结果第一行是 exit=N；成功时不显示，失败时标红
    first, _, rest = text.partition("\n")
    head = Text()
    if first.startswith("exit="):
        if first != "exit=0":
            head.append(f"✗ {first}\n", RED)
        text = rest
    blocked = text.startswith(("已拦截", "已被拦截"))
    color = ORANGE if blocked else MUTED
    if "执行出错:" in text:
        color = RED
    lines = text.rstrip("\n").splitlines() or ["（无输出）"]
    body = head + _tag(label) + Text("\n".join(lines[:MAX_LINES]), color)
    if len(lines) > MAX_LINES:
        body.append(f"\n… 还有 {len(lines) - MAX_LINES} 行", f"italic {MUTED}")
    mark = RED if head or color == RED else ORANGE if blocked else BORDER
    console.print(Gutter(body, "   └ ", "     ", mark_style=mark))


LIVE_LINES = 18           # 活动区域最多显示多少行（只看最新的部分，完整内容结束后打印到滚动区）
last_thinking = ""        # 上一次的完整思考内容，Ctrl+O 或 /think 查看


def to_ansi(renderable, width):
    """离屏渲染成带颜色的字符串，交给输入框上方的活动区域显示。"""
    c = Console(file=io.StringIO(), force_terminal=True, legacy_windows=False, color_system="truecolor", width=width, theme=THEME)
    with c.capture() as cap:
        c.print(renderable, width=width, overflow="fold")
    return cap.get()


def thinking_line(seconds, chars, done):
    verb = "思考了" if done else "思考中"
    return Text(f"∴ {verb} {seconds:.0f}s · {chars} 字", f"italic {MUTED}")


def answer_block(text):
    """一段回答：第一行前面一个圆点，其余行缩进对齐，正文按 Markdown 渲染。"""
    return Gutter(AnswerMarkdown(text), " ● ", " " * INDENT, mark_style=PRIMARY)


class Stream:
    """流式输出（只在交互模式用）：正在生成的回答不直接写 stdout，而是放在输入框上方的活动区域里，
    输入框每次刷新时整段重新渲染 Markdown；这一次模型调用结束（end）后，再整段打印到终端滚动区。

    以前边收边 sys.stdout.write 有两个问题：patch_stdout 要攒到换行才真正写出去，没写出去的半行
    会被下一次重绘的输入框盖掉（丢字）；原始文字也没法渲染 Markdown。思路来自 Pi / Claude Code：
    写完的消息进滚动区，只有正在写的那一条是"活"的。
    思考内容在屏幕上只显示一行（∴ 思考了 Ns），全文按 Ctrl+O 或 /think 查看。
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        self.active = False
        self.body = []        # 正文片段
        self.thought = []     # 思考片段
        self.think_start = None
        self.think_end = None
        self._cache = (None, None, "")

    def _begin(self):
        self.active = True

    def reasoning(self, delta):
        with self.lock:
            self._begin()
            if self.think_start is None:
                self.think_start = time.monotonic()
            self.thought.append(delta)

    def text(self, delta):
        with self.lock:
            self._begin()
            if self.think_start is not None and self.think_end is None:
                self.think_end = time.monotonic()
            self.body.append(delta)

    def _think_secs(self):
        return (self.think_end or time.monotonic()) - self.think_start

    def live(self, width, expanded=False):
        """活动区域的内容（输入框线程每 0.15 秒调一次）。正文没变就用缓存，不重复解析 Markdown。"""
        with self.lock:
            if not self.active:
                return ""
            parts = []
            if self.thought:
                thought = "".join(self.thought)
                if expanded:
                    parts.append(Text(thought, MUTED))
                elif self.think_end is None:
                    # 从末尾按终端列宽截取，保留最新内容，避免中文字符折行。
                    tail = []
                    available = max(0, width - 2)
                    for char in reversed(" ".join(thought[-width * 2:].split())):
                        available -= cell_len(char)
                        if available < 0:
                            break
                        tail.append(char)
                    parts.append(Text("∴ " + "".join(reversed(tail)), MUTED, no_wrap=True))
                else:
                    parts.append(thinking_line(self._think_secs(), len(thought), True))
            body = "".join(self.body)
            key = (len(body), width)
            if self._cache[:2] == key:
                rendered = self._cache[2]
            else:
                rendered = to_ansi(answer_block(body), width) if body.strip() else ""
                self._cache = (*key, rendered)
        head = to_ansi(Group(*parts), width) if parts else ""
        lines = rendered.rstrip(chr(10)).splitlines()
        if not expanded and len(lines) > LIVE_LINES:
            lines = [" " * INDENT + "…"] + lines[-LIVE_LINES:]
        return head + chr(10).join(lines)

    def end(self):
        """一次模型调用结束：先清掉活动区域，再把思考那一行和渲染好的回答打印到滚动区。被中断时也会走到这里，已收到的部分不丢。"""
        global last_thinking
        with self.lock:
            if not self.active:
                return
            body, thought = "".join(self.body).strip(), "".join(self.thought)
            secs = self._think_secs() if self.thought else 0
            self.reset()
        console.print()
        if thought:
            last_thinking = thought
            folded(Text(" " * INDENT) + thinking_line(secs, len(thought), True), Text(thought, MUTED))
        if body:
            if thought:
                console.print()
            console.print(answer_block(body))


def show_thinking():
    if not last_thinking.strip():
        info("还没有思考内容")
        return
    console.print()
    console.print(Gutter(Text(last_thinking.strip(), f"italic {MUTED}"), " " * INDENT + "∴ ", " " * INDENT + "  ", mark_style=MUTED))


def tool_label(name, args):
    """非 bash 工具在屏幕上的一行描述。swarm 的参数里有整段 brief，原样打出来会刷满一屏。"""
    from sevolo.file_tools import NAMES
    if name in ("submit_plan", "update_plan", "enter_plan_mode"):
        return {"submit_plan": "提交计划", "update_plan": "更新进度", "enter_plan_mode": "进入计划模式"}[name]
    if name in NAMES:
        label = f"{name}  {args.get('path', '')}"
        if name == "read" and ("offset" in args or "limit" in args):
            label += f"  从第 {args.get('offset', 1)} 行起"
            if "limit" in args:
                label += f"，最多 {args['limit']} 行"
        if name == "edit" and isinstance(args.get("edits"), list):
            label += f"  {len(args['edits'])} 处"
        return label
    if name == "swarm":
        names = [str(w.get("name")) for w in args.get("workers") or [] if isinstance(w, dict)]
        return f"swarm 派出 {'、'.join(names)}" + (" + verifier" if args.get("verifier") else "")
    text = json.dumps(args, ensure_ascii=False)
    return f"{name} {text[:120]}{'…' if len(text) > 120 else ''}"


def answer(text, streamed=False):
    if streamed and text:
        return  # Stream.end 已经把渲染好的回答打印到滚动区，再打一遍会重复
    console.print()
    console.print(answer_block(text or "（模型没有给出文字回答）"))


def info(text, label=""):
    console.print(_tag(label) + Text(" " * INDENT + text, CYAN))


def error(text):
    console.print(Text(" " * INDENT + text, f"bold {RED}"))


def first_line(text, n=60):
    """一条输出的第一行（跳过空行），给子 Agent 侧栏的"最近在做什么"用。"""
    line = next((l.strip() for l in (text or "").splitlines() if l.strip()), "")
    return line[:n] + ("…" if len(line) > n else "")


def plain(text):
    console.print(Gutter(Text(text, TEXT), " " * INDENT))


def clear():
    console.clear()


# 确认提示要独占终端：swarm 的多个 worker 可能同时命中危险命令，不加锁就会有两个提示抢同一行输入。
# 扩展调 ui.confirm 时不用自己加锁，这里已经加好了
CONFIRM_LOCK = threading.Lock()


def confirm(question, *, rule=None):
    if not sys.stdin.isatty():
        return False
    with CONFIRM_LOCK:
        options = "y 仅本次 / Enter 拒绝"
        if rule:
            options += f" / a 本会话不再询问 (Don't ask)：{rule}"
        try:
            answer = console.input(Text(f"\n{question}\n{options} ", f"bold {ORANGE}")).strip().lower()
            return "session" if rule and answer == "a" else answer == "y"
        except EOFError:
            return False


class Elapsed:
    """转圈动画旁边的文字。rich 每次刷新都会重新调用 __rich__，所以秒数会自己往上走。"""

    def __init__(self):
        self.start = time.monotonic()

    def __rich__(self):
        return Text(f"思考中 {time.monotonic() - self.start:.0f}s", PRIMARY) + Text(" · Ctrl+C 中断", MUTED)


def thinking():
    """单任务模式用 rich 自己转圈；交互模式下 repl.py 会把它替换成输入框里的转圈。"""
    return console.status(Elapsed(), spinner="dots", spinner_style=PRIMARY)


def k(n):
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def status(delta, seconds, model):
    """每个任务结束后，在回答下面打一行：模型、用时、本次的输入 / 输出 / 缓存命中。"""
    hit = f"{delta['cache_read'] / delta['input']:.0%}" if delta["input"] else "-"
    console.print()
    line = Text(f"   {seconds:.1f}s   ", MUTED)
    line.append(f"↑ {k(delta['input'])}  ↓ {k(delta['output'])}", CYAN)
    if delta["cache_read"]:
        line.append(f"   缓存命中 {hit}", MUTED)
    line.append(f"   {model}", MUTED)
    console.print(line)


# 六行等宽字标。按行着色，终端字体无需安装图标补丁。
WORDMARK = (
    " ▄████▄                                ██          ",
    " ██  ▀▀   ▄████▄   ██   ██   ▄████▄    ██   ▄████▄ ",
    " ▀████▄   ██▄▄██   ██   ██   ██  ██    ██   ██  ██ ",
    "     ██   ██▀▀▀▀   ▀█▄ ▄█▀   ██  ██    ██   ██  ██ ",
    " ██▄▄██   ██▄▄▄▄    ▀███▀    ██▄▄██    ██   ██▄▄██ ",
    "  ▀▀▀▀     ▀▀▀▀▀      ▀       ▀▀▀▀     ▀▀    ▀▀▀▀  ",
)
# 两个相向的折返箭头构成 S，标志与字标各自按终端宽度取舍。
EMBLEM = (
    "       ▄    ",
    "  ▄██████▄  ",
    " ██▀   █▀   ",
    "   ▄█   ▄██ ",
    "  ▀██████▀  ",
    "    ▀       ",
)
INK = ("#d5ffaf", "#baf9b8", "#92efc1", PRIMARY, "#55cfb7", "#39acaa")


def welcome(width, height):
    """仅在首条消息前显示，窄窗口保留文字标题和命令入口。"""
    def center(line):
        return Text(" " * max(0, (width - line.cell_len) // 2)) + line

    lines = []
    if width >= 56 and height >= 20:
        lines.append(Text())
        for mark, row, color in zip(EMBLEM, WORDMARK, INK):
            logo = Text(mark + "  ", color) if width >= 68 else Text()
            lines.append(center(logo + Text(row, TEXT if width >= 68 else color)))
    else:
        lines.append(center(Text("◆ Sevolo", f"bold {PRIMARY}")))
    if width >= 33 and height >= 14:
        lines.append(center(Text("Small core. Infinite evolution.", MUTED)))
    if width >= 43 and height >= 15:
        actions = Text()
        for key, action in (("/resume", "恢复会话"), ("/tools", "工具箱"), ("/check", "自检")):
            if actions:
                actions.append("    ")
            actions.append(key, f"bold {PRIMARY}")
            actions.append(" " + action, TEXT)
        lines.extend([Text(), center(actions)])
    return Group(*lines, Text())


def banner(agent):
    # 管道输出保持简单，可用普通文本搜索。
    console.print(Text("Sevolo", f"bold {PRIMARY}") + Text(f"  {agent.config['model']}  ·  {agent.cwd}", MUTED))
