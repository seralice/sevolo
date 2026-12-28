"""交互时由同一窗口绘制历史、流式回复和展开预览。"""
from collections import deque
from threading import Lock

from prompt_toolkit.application import get_app
from prompt_toolkit.formatted_text import ANSI, to_formatted_text
from prompt_toolkit.formatted_text.utils import split_lines
from prompt_toolkit.layout.controls import UIControl, UIContent
from prompt_toolkit.mouse_events import MouseButton, MouseEventType
from rich.text import Text

from sevolo import clipboard, ui


def lines(ansi):
    # 换行产生的空片段不占字符位置，不能计入鼠标列索引。
    return [[part for part in row if part[1]]
            for row in split_lines(to_formatted_text(ANSI(ansi.rstrip("\n"))))]


class Transcript(UIControl):
    def __init__(self, stream):
        self.stream = stream
        self.lock = Lock()
        self.blocks = deque(maxlen=2000)
        self.expanded = False
        self.width = 80
        self.controls_height = 0
        self.page = 1
        self.top = None
        self.limit = 0
        self.visible = []
        self.anchor = None
        self.viewport = None
        self.drag_event = False

    def is_focusable(self):
        return self.expanded

    def print(self, item=None, *, detail=None):
        with self.lock:
            self.blocks.append((Text("") if item is None else item, detail, {}))

    def clear(self):
        with self.lock:
            self.blocks.clear()
        self.top = None
        self.anchor = None

    def scroll(self, delta):
        self.anchor = None
        start = self.limit if self.top is None else self.top
        self.top = max(0, start + delta)
        if self.top >= self.limit:
            self.top = None

    def after_key_press(self, processor):
        # 松手落在其他控件时，输出区收不到 mouse up。离开输出区或打字即取消拖选。
        if not self.drag_event:
            self.anchor = None
        self.drag_event = False

    def selection(self):
        (first, left), (last, right) = sorted((self.anchor, self.end))
        for y in range(first, last + 1):
            yield y, slice(left if y == first else 0, right + 1 if y == last else None)

    def mouse_handler(self, mouse_event):
        self.drag_event = True
        event = mouse_event.event_type
        if event in (MouseEventType.SCROLL_UP, MouseEventType.SCROLL_DOWN):
            self.scroll(-3 if event == MouseEventType.SCROLL_UP else 3)
            return
        button = mouse_event.button
        point = mouse_event.position
        pos = point.y, point.x
        if event == MouseEventType.MOUSE_DOWN:
            self.anchor = None
            if button == MouseButton.LEFT and 0 <= point.y < len(self.visible):
                self.anchor = self.end = pos
        elif self.anchor is not None and 0 <= point.y < len(self.visible):
            self.end = pos
            if event == MouseEventType.MOUSE_MOVE and button == MouseButton.NONE:
                self.anchor = None
            elif event == MouseEventType.MOUSE_UP:
                copy = button in (MouseButton.LEFT, MouseButton.NONE, MouseButton.UNKNOWN) and pos != self.anchor
                spans = list(self.selection()) if copy else []
                self.anchor = None
                text = "\n".join("".join(c for _, c in self.visible[y][span]).rstrip() for y, span in spans)
                if text.strip() and not clipboard.copy_text(text):
                    ui.error("无法写入系统剪贴板，可尝试按住 Shift 拖选。")
        else:
            return NotImplemented

    def create_content(self, width, height):
        viewport = width, height, self.expanded, self.top
        # 拖选时固定可见行，避免流式输出把选区推走。
        if self.anchor is not None and self.viewport == viewport:
            rows = self.visible.copy()
            if self.anchor != self.end:
                for y, span in self.selection():
                    rows[y] = rows[y].copy()
                    rows[y][span] = [(style + " reverse", c) for style, c in rows[y][span]]
            return UIContent(get_line=rows.__getitem__, line_count=len(rows), show_cursor=False)
        self.anchor = None
        self.viewport = viewport
        self.width = max(1, width)
        self.page = max(1, height - 1)
        with self.lock:
            blocks = list(self.blocks)
        rows = []
        for normal, detail, cache in blocks:
            item = detail if self.expanded and detail is not None else normal
            key = (self.width, self.expanded)
            if key not in cache:
                cache.clear()
                cache[key] = lines(ui.to_ansi(item, self.width))
            rows.extend(cache[key])
        if self.stream and self.stream.active:
            rows.extend(lines(self.stream.live(self.width, self.expanded)))
        # 上滑后输入框让出空间，仍按原输入框高度计算到达底部的位置。
        if not self.expanded and self.top is None:
            self.controls_height = max(0, get_app().output.get_size().rows - height)
        hidden = self.controls_height if not self.expanded and self.top is not None else 0
        self.limit = max(0, len(rows) - max(1, height - hidden))
        if self.top is not None and self.top >= self.limit:
            self.top = None
        start = self.limit if self.top is None else self.top
        visible = rows[start:start + height]
        if not self.expanded and self.top is None:
            visible = [[]] * (height - len(visible)) + visible
        self.visible = visible
        return UIContent(get_line=visible.__getitem__, line_count=len(visible), show_cursor=False)
