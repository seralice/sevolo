"""交互终端。输出区占用剩余空间，输入区固定在底部。"""
import ctypes
import subprocess
import threading
import time
from collections import deque
from contextlib import contextmanager
from functools import lru_cache

from prompt_toolkit.application import Application
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import ANSI, fragment_list_width
from prompt_toolkit.keys import Keys
from prompt_toolkit.key_binding import KeyBindings, ConditionalKeyBindings, merge_key_bindings
from prompt_toolkit.key_binding.defaults import load_key_bindings
from prompt_toolkit.layout import ConditionalContainer, HSplit, Layout, VSplit, Window
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.menus import CompletionsMenu
from prompt_toolkit.layout.processors import AfterInput, AppendAutoSuggestion, ConditionalProcessor
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.styles import Style
from rich.text import Text

from sevolo import clipboard, ui, session as session_store
from sevolo.commands import available, run_command
from sevolo.config import HOME_DIR
from sevolo.tool_view import ToolView
from sevolo.transcript import Transcript
from sevolo.editor import Editor, EditorHistory, image_path

SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
EXIT_WINDOW = 2.0  # 两次 Ctrl+C 间隔在这个秒数内才退出，防止误触

STYLE = Style.from_dict({
    "attachment": f"bg:{ui.BG_PANEL} {ui.CYAN} bold",
    "box": f"bg:{ui.BG_ELEMENT} {ui.TEXT}",
    "rail": f"bg:{ui.PRIMARY}",
    "rail.ask": f"bg:{ui.ORANGE}",
    "details": f"bg:{ui.BG_TOOL} {ui.TEXT}",
    "bar": f"bg:{ui.BG_ELEMENT} {ui.PRIMARY}",
    "bar.ask": f"bg:{ui.BG_ELEMENT} {ui.ORANGE}",
    "meta": f"bg:{ui.BG_ELEMENT} {ui.MUTED}",
    "meta.mode": f"bg:{ui.BG_ELEMENT} {ui.PRIMARY} bold",
    "placeholder": f"bg:{ui.BG_ELEMENT} {ui.MUTED}",
    "auto-suggestion": ui.BORDER,
    "status": ui.MUTED,
    "status.key": f"{ui.TEXT} bold",
    "status.busy": ui.PRIMARY,
    "status.warn": f"{ui.ORANGE} bold",
    "panel": ui.MUTED,
    "panel.name": f"{ui.CYAN} bold",
    "panel.label": ui.BORDER,
    "focus.bar": f"bg:{ui.BG_ELEMENT} {ui.CYAN} bold",
    "completion-menu": f"bg:{ui.BG_PANEL} {ui.TEXT}",
    "completion-menu.completion.current": f"bg:{ui.BG_ELEMENT} {ui.PRIMARY} bold",
    "completion-menu.meta.completion": f"bg:{ui.BG_PANEL} {ui.MUTED}",
    "completion-menu.meta.completion.current": f"bg:{ui.BG_ELEMENT} {ui.TEXT}",
    "scrollbar.background": f"bg:{ui.BG_PANEL}",
    "scrollbar.button": f"bg:{ui.BORDER}",
})


@lru_cache(maxsize=4)
def welcome_text(width, height):
    return ANSI(ui.to_ansi(ui.welcome(width, height), width).rstrip("\n") + "\n")


def git_branch(cwd):
    """在观察线程中刷新。工作树、子目录和 detached HEAD 交给 Git 处理。"""
    try:
        result = subprocess.run(["git", "symbolic-ref", "--quiet", "--short", "HEAD"], cwd=cwd,
                                capture_output=True, timeout=1, encoding="utf-8", errors="replace")
        if result.returncode == 0:
            return result.stdout.strip()
        if result.returncode == 1:
            return "detached"
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def context_label(agent):
    tokens = agent.context_tokens
    limits = agent.config.get("context_windows")
    limit = limits.get(agent.config["model"]) if isinstance(limits, dict) else None
    label = f"上下文 {ui.k(tokens)}"
    if type(limit) is int and limit > 0:
        return f"{label} / {ui.k(limit)}  {tokens / limit:.0%}"
    return label


def joined(left, right, width):
    """按显示列分配两侧空间，优先保留左侧操作提示。"""
    gap = width - fragment_list_width(left) - fragment_list_width(right)
    if gap >= 1:
        return left + [("", " " * gap)] + right
    return left


class CommandCompleter(Completer):
    def __init__(self, cwd, agent=None):
        self.agent = agent
        self.cwd = cwd

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        if text.startswith("/tools "):
            from sevolo.toolbox import directories, scripts
            target, space, prefix = text[7:].partition(" ")
            if not space:
                for scope in ("global", "project"):
                    if scope.startswith(target):
                        yield Completion(scope + " ", start_position=-len(target))
            elif target in ("global", "project"):
                source = "project" if target == "global" else "global"
                for path in scripts(directories(self.cwd)[source]):
                    if path.name.startswith(prefix):
                        yield Completion(path.name, start_position=-len(prefix), display_meta=f"{source} → {target}")
        elif text.startswith("/") and " " not in text:
            for name, (_, desc) in available(self.agent).items():
                if name.startswith(text) or (not text.isascii() and text[1:] in desc):
                    yield Completion(name, start_position=-len(text), display_meta=desc)


class Repl:
    def __init__(self, agent, run_one):
        self.agent, self.run_one = agent, run_one
        self.show_welcome = True
        self.branch = ""
        self.worker = None          # 正在跑任务的后台线程
        self.worker_done = None     # 上面那个线程结束时置位。判断忙不忙看它，不看 is_alive（原因见 start_task）
        self.busy_since = None      # 不为 None 时，状态行显示转圈和计时
        self.pending_ask = None
        self.approving = Condition(lambda: bool(self.pending_ask and "question" in self.pending_ask[1]))
        self.rewind_pending = False
        self.last_ctrl_c = 0.0      # 上一次在空闲时按 Ctrl+C 的时间，用来判断"连按两次退出"
        self.focus = None           # 不为 None 时，输入的文字发给这个后台子 Agent（/agent <名字> 进入）
        self.wake_rounds = 0        # 自动续轮次数，防止子 Agent 反复汇报把终端刷爆
        self.waking = False         # 观察线程正在唤醒主 Agent，防止同一份汇报唤醒两次
        self.start_lock = threading.Lock()  # 观察线程和用户可能同时发起新任务，串行化
        self.tools = agent.tool_view = ToolView()
        self.editor = Editor(agent.cwd)
        self.drafts = deque(maxlen=10)
        self.pending = []  # 按提交时间保存 (steer / queue, Message)，与 worker 的切换共用锁
        self.paused = False
        self.interrupted = False
        agent.take_steering = self.take_steering
        agent.repl = self           # 斜杠命令（/agents、/agent）要读焦点状态
        self.stream = agent.stream_sink  # ui.Stream：正在生成的回答显示在输入框上方

        # 历史文件写不进去时 append_to_history 会抛异常，输入框就不会清空；不依赖入口是否建过目录
        HOME_DIR.mkdir(parents=True, exist_ok=True)
        self.buffer = Buffer(multiline=True, history=EditorHistory(str(HOME_DIR / "history"), self.editor),
                             completer=CommandCompleter(agent.cwd, agent), complete_while_typing=True,
                             auto_suggest=AutoSuggestFromHistory(), accept_handler=self.on_accept)
        self.transcript = Transcript(self.stream)
        self.buffer.on_text_changed += self.follow_input
        self.choices = []
        self.choice = 0
        self.window_title = None
        self.picking = Condition(lambda: bool(self.choices))
        self.preview = Condition(lambda: self.transcript.expanded)
        normal = merge_key_bindings([load_key_bindings(), self.keys()])
        bindings = merge_key_bindings([
            ConditionalKeyBindings(normal, ~self.preview & ~self.picking & ~self.approving),
            ConditionalKeyBindings(self.approval_keys(), self.approving & ~self.preview),
            ConditionalKeyBindings(self.history_keys(), ~self.picking & (~self.approving | self.preview)),
            ConditionalKeyBindings(self.picker_keys(), self.picking),
        ])
        self.app = Application(layout=self.build_layout(), key_bindings=bindings,
                               style=STYLE, full_screen=True, mouse_support=True, refresh_interval=0.15, erase_when_done=True)

        self.app.before_render += self.sync_title
        self.app.key_processor.after_key_press += self.transcript.after_key_press
        self.app.ttimeoutlen = 0.05
        self.app.timeoutlen = 0.4  # 区分单独 Esc 和 Alt 组合键

        # 交互模式下，转圈和确认都改走输入框；rich 的 Live 和 input() 会和输入框抢终端
        ui.thinking = self.thinking
        self.previous_confirm = ui.confirm
        ui.confirm = self.ask

    def follow_input(self, buffer):
        if not self.transcript.expanded:
            self.transcript.top = None

    def busy(self):
        return self.worker_done is not None and not self.worker_done.is_set()

    # ---------- 布局 ----------

    def build_layout(self):
        # 没输入内容时，在光标后面显示灰色提示（和 PromptSession 的 placeholder 一样的做法）
        placeholder = ConditionalProcessor(AfterInput(lambda: self.placeholder_text(), style="class:placeholder"),
                                           filter=Condition(lambda: not self.buffer.text))
        input_row = Window(BufferControl(self.buffer, input_processors=[placeholder, AppendAutoSuggestion(), self.editor]),
                           height=Dimension(min=1, max=10), wrap_lines=True, dont_extend_height=True, style="class:box")
        # 单个窗口铺满整个输入区的背景色，不依赖字体行高或拼接线条字符。
        rail = Window(width=1, style=lambda: "class:rail.ask" if self.pending_ask else "class:rail")
        prompt = FormattedTextControl(lambda: [
            ("class:bar.ask" if self.pending_ask else "class:bar", " ❯ ")])
        box = VSplit([rail, HSplit([
            Window(height=1),
            VSplit([Window(prompt, width=3), input_row]),
            Window(height=1),
            Window(FormattedTextControl(self.meta_text), height=1, wrap_lines=False),
        ], style="class:box")])
        # 补全菜单排在输入框上方（而不是浮在光标下面），不会挡住状态行
        menu = ConditionalContainer(CompletionsMenu(max_height=8), filter=Condition(lambda: self.buffer.complete_state is not None))
        panel = ConditionalContainer(Window(FormattedTextControl(self.panel_text), height=Dimension(min=1, max=4)),
                                     filter=Condition(lambda: bool(self.agent.kernel.render("panel"))))
        status = Window(FormattedTextControl(self.status_text), height=1, wrap_lines=False)
        home = ConditionalContainer(
            Window(FormattedTextControl(self.home_text), dont_extend_height=True, wrap_lines=False),
            filter=Condition(lambda: self.show_welcome and not self.buffer.complete_state
                             and self.app.output.get_size().rows >= 10))
        queued = ConditionalContainer(
            Window(FormattedTextControl(self.pending_text), height=Dimension(min=1, max=4),
                   dont_extend_height=True, wrap_lines=False),
            filter=Condition(lambda: bool(self.pending)))
        self.input_row = input_row
        self.history_window = Window(self.transcript, height=Dimension(min=1, weight=1000),
                                     wrap_lines=False, always_hide_cursor=True)
        controls = ConditionalContainer(HSplit([panel, queued, menu, Window(height=1), box, status],
                                                padding=0), filter=~self.preview & Condition(lambda: self.transcript.top is None))
        footer = ConditionalContainer(Window(FormattedTextControl(self.preview_status), height=1,
                                             wrap_lines=False, style="class:details"), filter=self.preview)
        approval = Window(FormattedTextControl(self.approval_text), wrap_lines=True,
                          dont_extend_height=True, style="class:box")
        chat = HSplit([ConditionalContainer(home, filter=~self.preview & ~self.approving),
                       self.history_window, ConditionalContainer(controls, filter=~self.approving),
                       ConditionalContainer(approval, filter=self.approving & ~self.preview), footer])
        self.selector = Window(FormattedTextControl(self.choice_text, focusable=True),
                               wrap_lines=False, always_hide_cursor=True)
        return Layout(HSplit([ConditionalContainer(chat, filter=~self.picking),
                              ConditionalContainer(self.selector, filter=self.picking)]),
                      focused_element=input_row)

    def sync_title(self, app):
        session = self.agent.session
        title = "sevolo"
        if session and session.meta.get("count"):
            label = session_store.clean_title(session.meta.get("title"))
            if label:
                title += ": " + label
        if title != self.window_title:
            self.window_title = title
            app.output.set_title(title)

    def pick_session(self, items):
        self.choices = [m for m in items if m.get("count") and
                        (not self.agent.session or m["id"] != self.agent.session.id)]
        if not self.choices:
            ui.info("没有其他可恢复的会话")
            return
        self.choice = 0
        self.app.layout.focus(self.selector)

    def choice_text(self):
        size = self.app.output.get_size()
        height = max(1, size.rows - 3)
        start = max(0, min(self.choice - height // 2, len(self.choices) - height))
        rows = [("class:status.key", f" 恢复会话   {self.choice + 1}/{len(self.choices)}\n"),
                ("class:status", " ↑↓ / W S 选择    Enter 恢复    Esc 取消\n")]
        for i, meta in enumerate(self.choices[start:start + height], start):
            title = Text(session_store.clean_title(meta.get("title")) or "未命名会话")
            extra = f"  {meta.get('updated', '')[:16]}  {meta['count']} 条" if size.columns >= 50 else ""
            title.truncate(max(1, size.columns - 5 - Text(extra).cell_len), overflow="ellipsis")
            selected = i == self.choice
            rows.append(("class:completion-menu.completion.current" if selected else "class:status.key",
                         (" ❯ " if selected else "   ") + title.plain + extra + "\n"))
        return rows

    def picker_keys(self):
        kb = KeyBindings()

        @kb.add("up")
        @kb.add("w")
        @kb.add("W")
        @kb.add("down")
        @kb.add("s")
        @kb.add("S")
        def _(event):
            delta = -1 if event.key_sequence[0].key in (Keys.Up, "w", "W") else 1
            self.choice = (self.choice + delta) % len(self.choices)

        @kb.add("escape")
        @kb.add("c-c")
        @kb.add("enter")
        def _(event):
            sid = self.choices[self.choice]["id"]
            self.choices = []
            self.app.layout.focus(self.input_row)
            if event.key_sequence[0].key == Keys.ControlM:
                if self.busy() or self.pending or self.has_agents():
                    ui.info("请等当前任务结束后再恢复会话")
                    return
                try:
                    run_command(self.agent, "/resume " + sid)
                except Exception as exc:
                    ui.error(f"恢复会话失败：{exc}")

        @kb.add(Keys.Any)
        def _(event):
            pass

        return kb

    def replay(self, messages):
        """只重绘落盘内容，不派发工具，也不把历史再追加到会话里。"""
        self.show_welcome = False
        calls = {}
        for message in messages:
            role = message["role"]
            if role == "user":
                content = message["content"]
                text = content if isinstance(content, str) else "".join(
                    b["text"] if b["type"] == "text" else "[图片]" for b in content)
                ui.user(ui.first_line(text, 120) if len(text) > 1000 or text.count("\n") >= 10 else text, text)
            elif role == "assistant":
                reasoning = message.get("reasoning") or {}
                data = reasoning.get("data")
                thought = data if isinstance(data, str) else ""
                if isinstance(data, list):
                    thought = "\n".join(b["thinking"] for b in data if b.get("type") == "thinking")
                if thought:
                    ui.last_thinking = thought
                    ui.folded(Text(f"   ∴ 思考 · {len(thought)} 字", ui.MUTED), Text(thought, ui.MUTED))
                if message.get("text"):
                    ui.answer(message["text"])
                for call in message.get("tool_calls", []):
                    name, args = call["name"], call["args"]
                    shown = args.get("command", "") if name == "bash" else ui.tool_label(name, args)
                    calls[call["id"]] = self.tools.begin(name, args, "", shown)
            elif role == "tool":
                entry = calls.pop(message["tool_call_id"], None)
                if entry:
                    self.tools.end(entry, message["content"], replay=True)
                else:
                    ui.plain(message["content"])

    def preview_status(self):
        hint = "确认请求等待中，请先退出预览" if self.pending_ask else "↑↓ 滚动   PgUp/PgDn 翻页   Home/End 首尾"
        return f" 只读预览   Ctrl+O 返回   {hint}"

    def toggle_preview(self):
        view = self.transcript
        view.expanded = not view.expanded
        view.top = None
        self.app.layout.focus(self.history_window if view.expanded else self.input_row)
        self.app.invalidate()

    def history_keys(self):
        kb = KeyBindings()

        @kb.add("c-o", eager=True)
        @kb.add("escape", filter=self.preview)
        def _(event):
            self.toggle_preview()

        @kb.add("pageup")
        @kb.add("pagedown")
        @kb.add("up", filter=self.preview)
        @kb.add("down", filter=self.preview)
        @kb.add("home", filter=self.preview)
        @kb.add("end", filter=self.preview)
        def _(event):
            view = self.transcript
            view.scroll({Keys.PageUp: -view.page, Keys.PageDown: view.page, Keys.Up: -1,
                         Keys.Down: 1, Keys.Home: -view.limit, Keys.End: view.limit}[event.key_sequence[-1].key])

        @kb.add(Keys.Any, filter=self.preview)
        def _(event):
            pass  # 预览时不把输入送到草稿或确认框

        return kb

    def pending_text(self):
        with self.start_lock:
            items = self.pending.copy()
            paused = self.paused
        header = "已暂停" if paused else "待发送"
        rows = [("class:status.key", f" {header} {len(items)}   Alt+↑ 取回最后一条")]
        for mode, msg in items[-3:]:
            rows.append(("class:panel.name" if mode == "steer" else "class:meta.mode",
                         f"\n  {mode.title()}  "))
            rows.append(("class:panel", ui.first_line(msg.preview)))
        return rows

    def home_text(self):
        size = self.app.output.get_size()
        return welcome_text(max(1, size.columns - 1), size.rows)

    def has_agents(self):
        return bool(self.agent.subagents and self.agent.subagents.active())

    def panel_text(self):
        width = max(1, self.app.output.get_size().columns - 3)
        rows = []
        for line in self.agent.kernel.render("panel")[:4]:
            text = Text(line)
            text.truncate(width, overflow="ellipsis")
            rows.append(("class:panel", "  " + text.plain + "\n"))
        return rows

    def placeholder_text(self):
        if self.pending_ask:
            return "输入 y 确认，其他任意内容拒绝"
        if self.focus is not None:
            if self.focus.status in ("完成", "出错", "已终止"):
                return f"子 Agent {self.focus.name} 已{self.focus.status}，/back 返回主 Agent"
            return f"发给子 Agent {self.focus.name}（/back 返回主 Agent）"
        if self.busy():
            return "Enter 追加指令，Alt+Enter 排到任务结束后"
        if self.agent.plan_mode:
            return "描述调研目标，Bash 仅限只读命令"
        return "描述任务，或输入 / 查找命令"

    def meta_text(self):
        a = self.agent
        mode = "Plan" if a.plan_mode else "Build"
        if self.pending_ask:
            mode = "Confirm"
        rows = [("class:meta.mode", "   " + mode)]
        for badge in a.kernel.render("badge"):
            rows.append(("class:meta.mode", " " + badge))
        if self.focus is not None:
            rows.append(("class:focus.bar", f" ↳ {self.focus.name}"))
        rows.append(("class:box", f"   {a.config['model']}"))
        rows.append(("class:meta", f"  ·  {a.config['api']}"))
        if a.config.get("effort"):
            rows.append(("class:meta", f"  ·  {a.config['effort']}"))
        width = self.app.output.get_size().columns - 1
        label = context_label(a)
        if fragment_list_width(rows) + Text(label).cell_len + 3 > width:
            label = f"上下文 {ui.k(a.context_tokens)}"
        return joined(rows, [("class:meta", label + "  ")], width)

    def status_left(self):
        if self.pending_ask:
            return [("class:status.warn", " y 确认    Enter 拒绝")]
        if self.buffer.complete_state:
            return [("class:status.key", " ↑↓ 选择   Enter 补全")]
        if self.time_to_exit():
            return [("class:status.warn", " 再按一次 Ctrl+C 退出")]
        if self.busy():
            frame = SPINNER[int(time.monotonic() * 10) % len(SPINNER)]
            action = "执行中"
            if self.busy_since is not None:
                action = f"生成中 {time.monotonic() - self.busy_since:.0f}s"
            return [("class:status.busy", f" {frame} {action}"), ("class:status", "   Esc 中断")]
        if self.has_agents():
            n = len(self.agent.subagents.active())
            return [("class:status.busy", f" ● {n} 个子任务"), ("class:status.key", "   /agents 查看")]
        keys = [("class:status.key", " /"), ("class:status", " 命令")]
        width = self.app.output.get_size().columns
        if width >= 46:
            keys += [("class:status.key", "  Shift+Tab"), ("class:status", " 模式")]
        if width >= 74:
            keys += [("class:status.key", "  Ctrl+O"), ("class:status", " 预览")]
        return keys

    def status_text(self):
        width = self.app.output.get_size().columns
        left = self.status_left()
        if not self.pending_ask:
            for label in self.agent.kernel.render("status"):
                if fragment_list_width(left) + Text(label).cell_len + 10 <= width:
                    left.append(("class:panel.name", "  " + label))
        budget = width - fragment_list_width(left) - 3
        if budget < 6:
            return left
        folder = Text(self.agent.cwd.name or str(self.agent.cwd))
        folder.truncate(budget // 2 if self.branch and budget >= 18 else budget, overflow="ellipsis")
        right = [("class:status", folder.plain)]
        if self.branch and budget >= 18:
            branch = Text(self.branch)
            branch.truncate(budget - folder.cell_len - 5, overflow="ellipsis")
            right += [("class:status", "  ·  "), ("class:panel.name", branch.plain)]
        return joined(left, right + [("", " ")], width)

    def time_to_exit(self):
        return time.monotonic() - self.last_ctrl_c < EXIT_WINDOW

    # ---------- 按键 ----------

    def keys(self):
        kb = KeyBindings()

        @kb.add("s-tab", filter=Condition(lambda: not self.buffer.complete_state))
        def _(event):
            if not (self.pending_ask or self.busy() or self.focus or self.has_agents() or self.pending):
                self.agent.planning.switch(not self.agent.plan_mode)

        @kb.add(Keys.BracketedPaste)
        def _(event):
            if event.data:
                self.paste(event.data)

        @kb.add("c-v", eager=True)
        @kb.add("escape", "v")
        def _(event):
            self.paste()

        @kb.add("c-z", save_before=lambda event: False)
        def _(event):
            self.buffer.undo()

        @kb.add("escape", "up")
        @kb.add("escape", "q")
        def _(event):
            self.recall()

        @kb.add("up", filter=Condition(lambda: bool(self.drafts) and not self.buffer.text
                                      and not self.pending_ask))
        def _(event):
            self.buffer.insert_text(self.drafts.pop())

        @kb.add("escape", "enter")
        @kb.add("c-q", eager=True)
        def _(event):
            if not self.pending_ask and not self.on_accept(self.buffer, "queue"):
                self.buffer.append_to_history()
                self.buffer.reset()
                self.buffer.load_history_if_not_yet_loaded()

        @kb.add("escape", "escape", eager=True)
        def _(event):
            if self.pending_ask:
                self.answer_ask("n")
            elif self.buffer.complete_state:
                self.buffer.cancel_completion()
            elif self.busy():
                self.rewind_pending = True
                self.interrupt()
                if not self.busy() and self.rewind_pending:
                    self.rewind()
            else:
                self.rewind()

        @kb.add("escape")
        def _(event):
            if self.pending_ask:
                self.answer_ask("n")
            elif self.buffer.complete_state:
                self.buffer.cancel_completion()
            elif self.busy():
                self.interrupt()

        @kb.add("enter")
        def _(event):
            buffer = event.current_buffer
            # 补全菜单开着时，回车是"选中"（没用方向键挑过就选第一项），不是发送
            state = buffer.complete_state
            if state and state.completions and buffer.text.strip() not in ("/resume", "/new"):
                buffer.apply_completion(state.current_completion or state.completions[0])
            # 行尾的 \ 加回车表示换行，方便输入多行任务
            elif buffer.document.text_before_cursor.endswith("\\"):
                buffer.delete_before_cursor()
                buffer.insert_text("\n")
            else:
                buffer.validate_and_handle()
                # reset 后立即开始加载历史，不等下一帧重绘。
                buffer.load_history_if_not_yet_loaded()

        @kb.add("c-c")
        def _(event):
            # 忙时也优先保护草稿，避免清空输入时意外取消任务。
            if self.pending_ask:
                self.answer_ask("n")
            elif self.buffer.text:
                self.drafts.append(self.buffer.text)
                self.buffer.reset()
                self.last_ctrl_c = 0
            elif self.busy():
                self.interrupt()
            elif self.time_to_exit():
                event.app.exit()
            else:
                self.last_ctrl_c = time.monotonic()

        @kb.add("c-d")
        def _(event):
            if not self.buffer.text and not self.busy() and not self.pending:
                event.app.exit()

        return kb

    # ---------- 输入处理 ----------

    def paste(self, text=None):
        """终端已发来文本时不读取宿主剪贴板，避免把之前的截图误发出去。"""
        try:
            if text is None:
                path = clipboard.image_from_clipboard()
                if path:
                    token = self.editor.image(path)
                    self.buffer.insert_text(token)
                    return
                text = clipboard.text_from_clipboard()
            if text:
                self.buffer.insert_text(self.editor.paste(text))
            else:
                ui.error("没有可粘贴的图片或文字，请检查系统剪贴板工具")
        except (OSError, ValueError) as exc:
            ui.error(f"粘贴失败：{exc}")

    def recall(self):
        if self.pending_ask:
            return
        with self.start_lock:
            if not self.pending:
                return
            _, msg = self.pending.pop()
            if not self.pending:
                self.paused = False
        # 取回时不覆盖正在编辑的内容。
        if self.buffer.text:
            self.drafts.append(self.buffer.text)
            self.buffer.reset()
        self.buffer.insert_text(msg.raw)
        self.app.invalidate()

    def on_accept(self, buffer, mode="steer"):
        raw = buffer.text
        text = raw.strip()
        if self.pending_ask:
            self.answer_ask("n")
            return True
        if not text:
            return False
        self.last_ctrl_c = 0
        self.show_welcome = False
        self.transcript.top = None
        # 有些终端拖入文件只会逐字键入绝对路径，不带 bracketed paste 事件。
        path = image_path(text, self.agent.cwd)
        if path:
            try:
                buffer.text = self.editor.image(path)
                buffer.cursor_position = len(buffer.text)
            except (OSError, ValueError) as exc:
                ui.error(f"无法读取图片：{exc}")
            return True  # 显示附件供确认，再按一次 Enter 发送
        msg = self.editor.message(raw)
        if self.focus is not None and not text.startswith("/"):
            if not isinstance(msg.content, str):
                ui.error("子任务追加指令只支持文字，请先移除图片")
                return True
            sub = self.focus
            if sub.send(msg.content):
                ui.info(f"已发给 {sub.name}（下一步生效）")
            else:
                ui.error(f"{sub.name} 已经结束，请重新发送")
                self.focus = None
                return True
        elif text.startswith("/"):
            inspect = isinstance(msg.content, str) and msg.content.strip().partition(" ")[0] in (
                "/tasks", "/events", "/stats", "/todos"
            )
            if (self.busy() or self.pending) and not inspect:
                ui.info("任务进行中或队列未清空，保留命令草稿")
                return True
            if not isinstance(msg.content, str):
                ui.error("斜杠命令不接受图片")
                return True
            ui.user(msg.preview, msg.content)
            try:
                run_command(self.agent, msg.content.strip())
            except SystemExit:
                self.app.exit()
            except Exception as exc:
                ui.error(f"命令出错：{exc!r}")
        elif not self.start_task(msg, mode):
            ui.info("队列已暂停，请用 Alt+↑ 取回未发送的消息")
            return True
        self.app.invalidate()
        return False

    def take_steering(self):
        """仅由主 Agent 在工具结果全部回填之后调用。"""
        with self.start_lock:
            if self.paused or self.interrupted:
                return []
            ready = [msg for mode, msg in self.pending if mode == "steer"]
            self.pending[:] = [item for item in self.pending if item[0] != "steer"]
        for msg in ready:
            ui.user(msg.preview, msg.content)
        return [msg.content for msg in ready]

    def start_task(self, msg, mode="steer"):
        self.rewound_session = None
        """任务接力和接收输入共用同一把锁，最后一次模型响应期间送来的指令也不会丢。"""
        with self.start_lock:
            if self.paused or self.interrupted:
                return False
            if self.busy():
                if mode == "review":
                    return False
                if msg is not None:
                    self.pending.append((mode, msg))
                return True
            done = self.worker_done = threading.Event()
            self.worker = threading.Thread(target=self.work, args=(msg, done, mode == "review"), daemon=True)
            self.worker.start()
            return True

    def work(self, msg, done, review=False):
        try:
            while True:
                if review:
                    ok = True
                else:
                    if msg is not None:
                        ui.user(msg.preview, msg.content)
                    current_session = self.agent.session
                    first = msg is not None and current_session and not self.agent.messages
                    ok = self.run_rounds(msg.content if msg is not None else None)
                    if first and ok and not self.interrupted:
                        current_session.suggest_title(self.agent.provider, msg.content)
                flow = self.agent.planning
                while ok and not self.interrupted and (review or flow.submitted):
                    # The proposal task (including its snapshot guard) has fully finished.
                    review = False
                    try:
                        approved = flow.review(self)
                    except (OSError, ValueError) as exc:
                        ui.error(f"无法审阅计划：{exc}")
                        return
                    if not approved or self.interrupted:
                        break
                    self.focus = None
                    ui.info("开始执行已批准的计划")
                    ok = self.run_rounds(approved)
                if not ok or self.interrupted:
                    return
                with self.start_lock:
                    if self.rewind_pending or not ok or self.interrupted or not self.pending:
                        self.finish_worker(done)
                        return
                    # 如果上一轮已没有工具可调用，迟到的 Steer 优先于排队任务。
                    index = next((i for i, item in enumerate(self.pending) if item[0] == "steer"), 0)
                    _, msg = self.pending.pop(index)
        except KeyboardInterrupt:
            ui.info("已中断")
        finally:
            if not done.is_set():
                with self.start_lock:
                    self.finish_worker(done)
            self.app.invalidate()

    def rewind(self):
        self.rewind_pending = False
        agent = self.agent
        with self.start_lock:
            if self.busy() or self.pending or self.has_agents() or agent.pending_reports():
                ui.info("请先处理排队任务和后台子任务，再回退对话")
                return
            try:
                found = session_store.previous_input(agent.messages, agent.cwd)
                if not found:
                    ui.info("没有更早的用户输入")
                    return
                history, content = found
                raw = self.editor.restore(content)
                if agent.session:
                    # 原会话仍可通过 /resume 找回，连续回退只更新当前副本。
                    if agent.session is not getattr(self, "rewound_session", None):
                        agent.session = session_store.create(agent.cwd, agent.config["api"], agent.config["model"])
                        self.rewound_session = agent.session
            except (OSError, ValueError, KeyError, TypeError) as exc:
                ui.error(f"无法回退会话：{exc}")
                return
            agent.messages = history
            agent.context_tokens = 0
            agent.pending_lesson = None
            agent.planning.submitted = False
            agent.last_bash_ok = False
            agent.files.seen.clear()
            agent.save_session()
        self.tools.clear()
        self.replay(history)
        self.show_welcome = not history
        self.buffer.save_to_undo_stack()
        self.buffer.text = raw
        self.buffer.cursor_position = len(raw)
        self.transcript.top = None
        self.app.invalidate()

    def finish_worker(self, done):
        self.paused = bool(self.pending)
        self.interrupted = False
        done.set()
        if self.rewind_pending:
            self.app.loop.call_soon_threadsafe(lambda: self.rewind_pending and self.rewind())

    def run_rounds(self, text):
        self.wake_rounds = 0
        current = text
        while True:
            if self.run_one(self.agent, current) is False:
                return False
            if self.agent.max_steps is not None or not self.agent.pending_reports():
                return True
            if self.wake_rounds >= 8:
                ui.info("子 Agent 还有未送达的汇报，直接输入任意内容继续")
                return True
            self.wake_rounds += 1
            ui.info("收到后台子 Agent 汇报，自动继续本轮", label="")
            current = None

    def watch(self):
        """常驻观察线程：主 Agent 空闲时，后台子 Agent 的汇报一到就自动开一轮。

        没有它会出现"丢失唤醒"：主 Agent 的回合结束时 worker 还在跑，汇报落进收件箱，
        但没有任何人叫醒父会话，用户得随便说一句话才能看到结果。
        （Antigravity 用 Stop Hook 在休眠前复查黑板；我们这边没有休眠，改成空闲时轮询内存里的收件箱。）"""
        next_check = 0
        while True:
            if time.monotonic() >= next_check:
                self.branch = git_branch(self.agent.cwd)
                next_check = time.monotonic() + 4
            time.sleep(0.4)
            subs = self.agent.subagents
            if not subs or not subs.has_pending() or self.waking or self.busy() or self.paused:
                continue
            self.waking = True
            try:
                if not self.busy() and subs.has_pending():
                    ui.info("后台子 Agent 汇报到了，自动继续本轮", label="")
                    self.start_task(None)
            finally:
                self.waking = False
            time.sleep(0.4)  # 让刚启动的任务先占住 busy，别在同一份汇报上再唤醒一次

    def interrupt(self):
        """往后台线程里抛 KeyboardInterrupt。它要等线程回到 Python 代码时才生效，
        所以模型请求、bash 命令、MCP 调用都改成了每 0.1 秒醒一次的等法（见 agent.wait_interruptibly）。"""
        with self.start_lock:
            if not self.busy() or self.interrupted or not self.worker.ident:
                return
            self.interrupted = True
            ctypes.pythonapi.PyThreadState_SetAsyncExc(
                ctypes.c_ulong(self.worker.ident), ctypes.py_object(KeyboardInterrupt))
        ui.info("正在中断…" + ("（后台子 Agent 仍在运行，/kill all 可全部终止）" if self.has_agents() else ""))

    # ---------- 给 ui 用的两个钩子（在后台线程里被调用） ----------

    @contextmanager
    def thinking(self):
        self.busy_since = time.monotonic()
        try:
            yield
        finally:
            self.busy_since = None
            self.app.invalidate()

    def approval_text(self):
        if not self.pending_ask:
            return []
        box = self.pending_ask[1]
        rows = [("class:status.warn", f"  {box['question']}\n")]
        options = box["options"] or ["拒绝（默认）", "允许本次"]
        if box["rule"]:
            options.append(f"本会话不再询问 (Don't ask)：{box['rule']}")
        for i, label in enumerate(options):
            selected = box["choice"] == i
            rows.append(("class:completion-menu.completion.current" if selected else "class:status.key",
                         (" ❯ " if selected else "   ") + label + "\n"))
        hint = "Esc 仅保存   PgUp/PgDn 查看计划" if box["options"] else "Esc 拒绝"
        rows.append(("class:status", "  ↑↓ 选择   Enter 确认   " + hint))
        return rows

    def approval_keys(self):
        kb = KeyBindings()

        @kb.add("up")
        @kb.add("down")
        def move(event):
            box = self.pending_ask[1]
            delta = 1 if event.key_sequence[-1].key == Keys.Down else -1
            count = len(box["options"]) if box["options"] else (3 if box["rule"] else 2)
            box["choice"] = (box["choice"] + delta) % count

        @kb.add("pageup")
        @kb.add("pagedown")
        @kb.add("home")
        @kb.add("end")
        def scroll(event):
            if self.pending_ask[1]["options"]:
                view = self.transcript
                key = event.key_sequence[-1].key
                view.anchor = None
                if key == Keys.Home:
                    view.top = 0
                elif key == Keys.End:
                    view.top = None
                else:
                    view.scroll(-max(1, view.page) if key == Keys.PageUp else max(1, view.page))

        @kb.add("c-m", eager=True)
        @kb.add("c-j", eager=True)
        def accept(event):
            box = self.pending_ask[1]
            self.answer_ask((box["options"] or ("n", "y", "a"))[box["choice"]])

        @kb.add("escape")
        @kb.add("c-c")
        @kb.add("c-d")
        def refuse(event):
            self.answer_ask("n")

        @kb.add(Keys.Any)
        @kb.add(Keys.BracketedPaste)
        def ignore(event):
            pass

        return kb

    def ask(self, question, *, rule=None, options=None):
        # Keep the editor document, cursor, attachments and history untouched.
        with ui.CONFIRM_LOCK:
            if not self.app.is_running:
                return False
            done = threading.Event()
            box = dict(question=question, rule=rule, options=options, choice=len(options) - 1 if options else 0)
            pending = (done, box)
            self.transcript.top = None
            self.pending_ask = pending
            self.app.invalidate()
            try:
                while not done.wait(0.1):
                    if not self.app.is_running:
                        return False
            finally:
                if self.pending_ask is pending:
                    self.pending_ask = None
                    self.app.invalidate()
            return box.get("answer", False)

    def answer_ask(self, text):
        done, box = self.pending_ask
        self.pending_ask = None
        if box.get("options"):
            box["answer"] = text if text in box["options"] else False
            self.transcript.top = None
        else:
            box["answer"] = "session" if box.get("rule") and text == "a" else text == "y"
        done.set()
        self.app.invalidate()

    def run(self):
        threading.Thread(target=self.watch, daemon=True, name="subagent-watch").start()
        original = ui.console
        ui.console = self.transcript
        try:
            with patch_stdout(raw=True):
                self.app.run()
        finally:
            ui.console = original
            ui.confirm = self.previous_confirm
            self.app.output.clear_title()
            self.app.output.flush()
