"""交互时由同一窗口绘制历史、流式回复和展开预览。"""
from collections import deque
from threading import Lock

from prompt_toolkit.application import get_app
from prompt_toolkit.formatted_text import ANSI, to_formatted_text
from prompt_toolkit.formatted_text.utils import split_lines
from prompt_toolkit.layout.controls import UIControl, UIContent
from prompt_toolkit.mouse_events import MouseEventType
from rich.text import Text

from sevolo import ui


def lines(ansi):
    return list(split_lines(to_formatted_text(ANSI(ansi.rstrip("\n")))))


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

    def is_focusable(self):
        return self.expanded

    def print(self, item=None, *, detail=None):
        with self.lock:
            self.blocks.append((Text("") if item is None else item, detail, {}))

    def clear(self):
        with self.lock:
            self.blocks.clear()
        self.top = None

    def scroll(self, delta):
        start = self.limit if self.top is None else self.top
        self.top = max(0, start + delta)
        if self.top >= self.limit:
            self.top = None

    def mouse_handler(self, mouse_event):
        if mouse_event.event_type == MouseEventType.SCROLL_UP:
            self.scroll(-3)
        elif mouse_event.event_type == MouseEventType.SCROLL_DOWN:
            self.scroll(3)
        else:
            return NotImplemented

    def create_content(self, width, height):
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
        return UIContent(get_line=visible.__getitem__, line_count=len(visible), show_cursor=False)
