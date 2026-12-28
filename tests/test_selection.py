import unittest
from unittest.mock import patch

from prompt_toolkit.data_structures import Point
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from rich.text import Text

from sevolo.transcript import Transcript


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.log = Transcript(None)
        self.log.print(Text("中文abc\n第二行"))
        self.log.create_content(20, 2)

    def mouse(self, kind, x, y, button=MouseButton.LEFT):
        self.log.mouse_handler(MouseEvent(Point(x, y), MouseEventType[kind], button, frozenset()))
        self.log.after_key_press(None)

    @patch("sevolo.clipboard.copy_text")
    def test_reverse_drag_during_output(self, copy):
        self.mouse("MOUSE_DOWN", 1, 1)
        self.log.print(Text("新内容"))
        self.mouse("MOUSE_MOVE", 1, 0)
        screen = self.log.create_content(20, 2)
        self.assertIn("reverse", screen.get_line(0)[1][0])
        self.mouse("MOUSE_UP", 1, 0, MouseButton.NONE)
        copy.assert_called_once_with("文abc\n第二")
        self.assertEqual(self.log.create_content(20, 2).get_line(1)[0][1], "新")

    @patch("sevolo.clipboard.copy_text")
    def test_click_and_scroll_cancel(self, copy):
        self.mouse("MOUSE_DOWN", 0, 0)
        self.mouse("MOUSE_UP", 0, 0)
        self.mouse("MOUSE_DOWN", 0, 0)
        self.mouse("SCROLL_UP", 0, 0)
        self.mouse("MOUSE_UP", 2, 0)
        self.mouse("MOUSE_DOWN", 0, 0)
        self.log.after_key_press(None)  # 其他控件收到松手事件
        self.assertIsNone(self.log.anchor)
        copy.assert_not_called()
        self.mouse("MOUSE_DOWN", 0, 0)
        self.mouse("MOUSE_UP", 1, 0)
        copy.assert_called_once_with("中文")
