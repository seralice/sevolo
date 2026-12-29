import asyncio
import base64
import tempfile
import threading
import unittest
from contextlib import AsyncExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.keys import Keys
from prompt_toolkit.output import DummyOutput

from sevolo import cli, session, ui
from sevolo.agent import Agent
from sevolo.editor import Editor, EditorHistory
from sevolo.repl import Repl


class EditorTests(unittest.TestCase):
    def test_thresholds_and_literal_labels(self):
        editor = Editor(Path.cwd())
        for text in ["a" * 1000, "a\n" * 9 + "a", "[Image #1]"]:
            self.assertEqual(editor.paste(text), text)
        for text, size in [("中" * 1001, "1001 字符"), ("a\r\n" * 10 + "b", "11 行")]:
            key = editor.paste(text)
            self.assertEqual(len(key), 1)
            msg = editor.message("前" + key + "后")
            self.assertIn(size, msg.preview)
            self.assertEqual(msg.content, "前" + text.replace("\r\n", "\n") + "后")
            self.assertEqual(editor.message(msg.preview).content, msg.preview)

    def test_image_snapshot_and_history(self):
        with tempfile.TemporaryDirectory() as root:
            editor = Editor(Path(root))
            path = Path(root) / "截 图.png"
            path.write_bytes(b"snapshot")
            keys = [editor.paste(s) for s in [path.as_uri(), '"截 图.png"', r"截\ 图.png"]]
            path.unlink()
            raw = "a" + keys[0] + editor.paste("b" * 1100) + keys[1] + keys[2] + "c"
            msg = editor.message(raw)
            self.assertEqual([x["type"] for x in msg.content], ["text", "image", "text", "image", "image", "text"])
            self.assertEqual(base64.b64decode(msg.content[1]["data"]), b"snapshot")
            self.assertEqual(msg.content[2]["text"], "b" * 1100)
            history = EditorHistory(str(Path(root) / "history"), editor)
            history.append_string("plain")
            history.append_string(raw)
            self.assertEqual(history.get_strings(), ["plain", raw])
            self.assertEqual(list(history.load_history_strings()), ["plain"])


class InputTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Python 3.10 runs synchronous cleanup outside the prompt_toolkit session context.
        stack = AsyncExitStack()
        self.addAsyncCleanup(stack.aclose)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch("sevolo.repl.HOME_DIR", root))
        stack.enter_context(patch("sevolo.agent.make_provider"))
        stack.enter_context(patch.object(cli, "GUARD", None))
        for attr in ("user", "info", "command", "output", "status", "error", "answer", "confirm", "thinking"):
            stack.enter_context(patch.object(ui, attr))
        self.pipe = stack.enter_context(create_pipe_input())
        stack.enter_context(create_app_session(input=self.pipe, output=DummyOutput()))
        self.agent = Agent({"api": "chat", "model": "offline"}, root)
        self.agent.interactive = True
        self.agent.build_system = lambda task=None: ""
        self.agent.load_extensions = lambda: None
        self.repl = Repl(self.agent, cli.run_one)
        self.task = asyncio.create_task(self.repl.app.run_async())
        self.release = threading.Event()
        await self.until(lambda: self.repl.app.is_running)

    async def asyncTearDown(self):
        self.release.set()
        if self.repl.worker:
            self.repl.worker.join(2)
        if self.repl.app.is_running:
            self.repl.app.exit()
        await self.task

    async def until(self, check):
        for _ in range(200):
            if check():
                return
            await asyncio.sleep(.01)
        self.fail("input or worker timed out")

    async def send(self, keys, expected):
        self.pipe.send_text(keys)
        await self.until(lambda: self.repl.buffer.text == expected)

    async def test_atomic_edit_and_restore(self):
        text = "日志\n" * 20
        self.pipe.send_text("a\x1b[200~" + text + "\x1b[201~b")
        await self.until(lambda: self.repl.buffer.text.endswith("b"))
        raw = self.repl.buffer.text
        self.assertEqual(len(raw), 3)
        await self.send("\x1b[D\x7f", "ab")
        await self.send("\x1a", raw)
        await self.send("\x1b[D\x1b[3~", "ab")
        await self.send("\x1a", raw)
        await self.send("\x03", "")
        await self.send("\x1b[A", raw)
        self.assertEqual(self.repl.editor.message(raw).content, "a" + text + "b")

    async def test_plan_menu_save_revise_cancel_and_execute_with_context(self):
        a = self.agent
        requests = []

        def model(system):
            requests.append(list(a.messages))
            actions = [("enter_plan_mode", {}), ("submit_plan", {"plan": "# 提案\n检查入口"})]
            calls = []
            if len(requests) <= len(actions):
                name, args = actions[len(requests)-1]
                calls.append(dict(id=name, name=name, args=args))
            return dict(role="assistant", text="done", tool_calls=calls)

        a.call_model = model
        with patch.object(ui, "plain") as display:
            self.pipe.send_text("research\r")
            await self.until(lambda: self.repl.pending_ask)
            self.assertIn("检查入口", display.call_args.args[0])
            self.assertIn("新会话执行", "".join(t for _, t in self.repl.approval_text()))
            fake_view = SimpleNamespace(limit=200, page=50, anchor=None, top=100,
                                        scroll=lambda d: None)
            self.repl.transcript.top = 100
            with patch.object(self.repl, "transcript", fake_view):
                all_bindings = self.repl.approval_keys().bindings
                for key, expected in ((Keys.Home, 0), (Keys.End, None), (Keys.PageUp, 50)):
                    binding = next(b for b in all_bindings if b.keys == (key,))
                    fake_view.top = 100
                    if key == Keys.PageUp:
                        fake_view.scroll = lambda d: setattr(fake_view, "top", 100 + d)
                    binding.handler(SimpleNamespace(key_sequence=[SimpleNamespace(key=key)]))
                    self.assertEqual(fake_view.top, expected)
            self.pipe.send_text("\r")
            await self.until(lambda: not self.repl.busy())
            for keys in ("\x1b[A\r", "\x1b", "\x1b[A\x1b[A\r"):
                self.assertTrue(a.plan_mode)
                self.assertEqual(len(requests), 2)
                self.pipe.send_text("/plan review\r")
                await self.until(lambda: self.repl.pending_ask)
                self.pipe.send_text(keys)
                await self.until(lambda: not self.repl.busy())
        self.assertFalse(a.plan_mode)
        self.assertEqual(len(requests), 3)
        self.assertEqual(requests[-1][0]["content"], "research")
        self.assertEqual(requests[-1][-1]["source"], "plan")
        self.assertEqual(session.previous_input(a.messages, a.cwd)[1], "research")

    async def test_plan_handoff_new_session_preserves_original_and_draft(self):
        a = self.agent
        with (patch.object(session, "SESSIONS_DIR", a.cwd / "sessions"),
              patch.object(session.Session, "suggest_title"), patch.object(ui, "plain")):
            old = a.session = session.create(a.cwd, "chat", "offline")
            a.planning.switch(True)
            requests = []

            def model(system):
                requests.append(list(a.messages))
                if len(requests) == 1:
                    self.release.wait(5)
                    calls = [dict(id="draft", name="submit_plan", args={"plan": "验证入口"})]
                else:
                    calls = []
                return dict(role="assistant", text="done", tool_calls=calls)

            a.call_model = model
            self.pipe.send_text("old context\r")
            await self.until(lambda: requests)
            await self.send("draft\x1b[D", "draft")
            await self.until(lambda: self.repl.buffer.cursor_position == 4)
            self.release.set()
            await self.until(lambda: self.repl.pending_ask)
            self.pipe.send_text("\x1b[B\r")
            await self.until(lambda: not self.repl.busy())
            self.assertEqual(len(requests), 2)
            self.assertFalse(a.plan_mode)
            self.assertNotEqual(a.session.id, old.id)
            self.assertEqual(len(requests[1]), 1)
            self.assertIn("验证入口", requests[1][0]["content"])
            self.assertNotIn("old context", requests[1][0]["content"])
            self.assertEqual(session.load(old.id).messages[0]["content"], "old context")
            self.assertTrue(session.load(old.id).meta["planning"]["active"])
            self.assertEqual(self.repl.buffer.text, "draft")
            self.assertEqual(self.repl.buffer.cursor_position, 4)

    async def test_image_and_text_shortcuts(self):
        path = self.agent.cwd / "shot.png"
        path.write_bytes(b"image")
        with patch("sevolo.clipboard.image_from_clipboard", side_effect=[str(path), None]), \
             patch("sevolo.clipboard.text_from_clipboard", return_value="caption"):
            self.pipe.send_text("\x16\x1bv")
            await self.until(lambda: self.repl.buffer.text.endswith("caption"))
        msg = self.repl.editor.message(self.repl.buffer.text)
        self.assertEqual(msg.preview, "[Image #1]caption")
        self.assertEqual(msg.content[0]["type"], "image")

    async def test_steer_after_batch_then_queue(self):
        requests = []
        def model(system):
            requests.append(self.agent.messages.copy())
            calls = []
            if len(requests) == 1:
                self.release.wait(5)
                calls = [dict(id=str(i), name="bash", args=dict(command="echo")) for i in range(2)]
            return dict(role="assistant", text="done", tool_calls=calls)

        self.agent.call_model = model
        self.agent.dispatch = lambda call: call["id"]
        self.pipe.send_text("start\r")
        await self.until(lambda: len(requests) == 1)
        self.pipe.send_text("later\x1b\rnow\rlast\x11draft\x03")
        await self.until(lambda: len(self.repl.pending) == 3 and self.repl.drafts)
        self.assertFalse(self.repl.interrupted)
        await self.send("\x1bq", "last")
        await self.send("\x1b\r", "")
        self.release.set()
        await self.until(lambda: not self.repl.busy())
        self.assertEqual([x["role"] for x in requests[1]], ["user", "assistant", "tool", "tool", "user"])
        self.assertEqual([r[-1]["content"] for r in requests], ["start", "now", "later", "last"])

    async def test_failure_pauses_and_recall_keeps_draft(self):
        self.repl.run_one = lambda agent, msg: self.release.wait(5) and False
        self.pipe.send_text("start\rnext\x1b\r")
        await self.until(lambda: self.repl.pending)
        self.release.set()
        await self.until(lambda: self.repl.paused)
        await self.send("draft\x1b\x1b[A", "next")
        self.assertEqual(self.repl.drafts[-1], "draft")
        self.assertFalse(self.repl.paused)

    async def test_paste_history_delivers_literal_content(self):
        (self.agent.cwd / "test.png").write_bytes(b"private")
        text = "log\n" * 15 + "[image: test.png]"
        self.agent.call_model = lambda system: dict(role="assistant", text="done", tool_calls=[])
        self.pipe.send_text("\x1b[200~" + text + "\x1b[201~\r")
        await self.until(lambda: self.agent.messages and not self.repl.busy())
        self.assertEqual(self.agent.messages[0]["content"], text)
        self.pipe.send_text("\x1b[A")
        await self.until(lambda: self.repl.buffer.text)
        self.assertEqual(self.repl.editor.message(self.repl.buffer.text).content, text)

    async def test_approval_preserves_document_and_handles_cr_and_lf(self):
        await self.send("draft\x1b[D\x1b[D", "draft")
        await self.until(lambda: self.repl.buffer.cursor_position == 3)
        document = self.repl.buffer.document
        for keys, expected in [("\r", False), ("\x1b[B\n", True), ("\x1b[B\x1b[B\r", "session"),
                               ("\x03", False), ("\x1b", False), ("\x1b[200~y\x1b[201~\r", False)]:
            prompt = asyncio.create_task(asyncio.to_thread(self.repl.ask, "执行？", rule="git status *"))
            await self.until(lambda: self.repl.pending_ask)
            self.assertIn("git status *", "".join(t for _, t in self.repl.approval_text()))
            self.pipe.send_text(keys)
            self.assertEqual(await asyncio.wait_for(prompt, 2), expected)
            self.assertEqual(self.repl.buffer.document, document)
        self.assertFalse(self.agent.messages)

    async def test_once_only_has_no_session_option(self):
        await self.send("y", "y")
        prompt = asyncio.create_task(asyncio.to_thread(self.repl.ask, "执行？"))
        await self.until(lambda: self.repl.pending_ask)
        self.assertNotIn("Don't ask", "".join(t for _, t in self.repl.approval_text()))
        self.pipe.send_text("\r")
        self.assertFalse(await asyncio.wait_for(prompt, 2))
        self.assertEqual(self.repl.buffer.text, "y")

    async def test_ctrl_c_rejects_then_clears_then_interrupts(self):
        done, box = threading.Event(), {}
        self.repl.pending_ask = (done, box)
        await self.send("draft", "draft")
        self.pipe.send_text("\x03")
        await self.until(done.is_set)
        self.assertFalse(box["answer"])
        self.assertEqual(self.repl.buffer.text, "draft")
        self.repl.worker_done = threading.Event()
        with patch.object(self.repl, "interrupt") as interrupt:
            await self.send("\x03", "")
            interrupt.assert_not_called()
            self.pipe.send_text("\x03")
            await self.until(lambda: interrupt.called)
            interrupt.assert_called_once()

    async def test_global_preview_preserves_draft(self):
        view = self.repl.tools
        log = self.repl.transcript
        with patch.object(ui, "console", log):
            first = view.begin("bash", {}, "", "echo hello")
            view.end(first, "exit=0\nhello")
            second = view.begin("bash", {}, "", "seq 50")
            view.end(second, "exit=1\n" + "\n".join(map(str, range(50))))
        await self.send("draft", "draft")
        self.pipe.send_text("\x0f")
        await self.until(lambda: log.expanded and log.limit > 0)
        self.pipe.send_text("ignored\r\x1b[5~")
        await self.until(lambda: log.top is not None)
        self.assertTrue(self.repl.app.layout.has_focus(self.repl.history_window))
        self.pipe.send_text("\x1b[6~")
        await self.until(lambda: log.top is None)
        self.pipe.send_text("\x0f")
        await self.until(lambda: not log.expanded)
        self.assertEqual(self.repl.buffer.text, "draft")
        self.assertTrue(self.repl.app.layout.has_focus(self.repl.input_row))

    async def test_scroll_hides_input_until_bottom_or_typing(self):
        from prompt_toolkit.mouse_events import MouseEventType
        from types import SimpleNamespace

        log = self.repl.transcript
        self.repl.show_welcome = False
        for i in range(70):
            log.print(ui.Text(f"line {i}"))
        await self.send("draft", "draft")
        await self.until(lambda: log.limit > 0)

        def visible():
            return self.repl.input_row in self.repl.app.renderer.last_rendered_screen.visible_windows

        async def wheel(kind):
            log.mouse_handler(SimpleNamespace(event_type=kind))
            self.repl.app.invalidate()
            await self.until(lambda: visible() == (kind == MouseEventType.SCROLL_DOWN))

        await wheel(MouseEventType.SCROLL_UP)
        await wheel(MouseEventType.SCROLL_DOWN)
        await wheel(MouseEventType.SCROLL_UP)
        await self.send("x", "draftx")
        await self.until(visible)
        self.assertIsNone(log.top)

    async def test_continuous_input_rail(self):
        self.repl.show_welcome = False
        await self.send("\x1b[200~第一行\n第二行\n第三行\x1b[201~", "第一行\n第二行\n第三行")
        for asking in (False, True):
            self.repl.pending_ask = (threading.Event(), {}) if asking else None
            renderer = self.repl.app.renderer
            previous = renderer.last_rendered_screen
            self.repl.app.invalidate()
            await self.until(lambda: renderer.last_rendered_screen is not previous)
            screen = renderer.last_rendered_screen
            rail = [y for y in range(screen.height) if "class:rail" in screen.data_buffer[y][0].style]
            self.assertEqual(len(rail), 6)
            self.assertEqual(rail, list(range(rail[0], rail[-1] + 1)))
            for y in rail:
                self.assertEqual("class:rail.ask" in screen.data_buffer[y][0].style, asking)
            self.assertEqual(screen.data_buffer[rail[1]][2].char, "❯")
            self.assertIn("class:box", screen.data_buffer[rail[2]][2].style)

    async def test_status_width(self):
        from prompt_toolkit.data_structures import Size
        from prompt_toolkit.formatted_text import fragment_list_width

        self.repl.branch = "feat/" + "长分支" * 20
        self.agent.cwd = self.agent.cwd / ("超长目录" * 20)
        for width in (28, 40, 46, 56, 74, 80, 110):
            with patch.object(self.repl.app.output, "get_size", return_value=Size(22, width)):
                self.assertLessEqual(fragment_list_width(self.repl.status_text()), width)

    async def test_resume_picker(self):
        from sevolo import session
        with patch.object(session, "SESSIONS_DIR", self.agent.cwd / "sessions"):
            for name in ["第一个问题", "第二个问题"]:
                item = session.create(self.agent.cwd)
                item.save([{"role": "user", "content": name},
                           {"role": "assistant", "text": "旧回复", "tool_calls": []}])
            self.agent.session = session.create(self.agent.cwd)
            await self.send("/resume", "/resume")
            self.pipe.send_text("\r")
            await self.until(lambda: len(self.repl.choices) == 2)
            self.assertNotIn(item.id, str(self.repl.choice_text()))
            for key, i in [("s", 1), ("w", 0), ("\x1b[B", 1), ("\x1b[A", 0)]:
                self.pipe.send_text(key)
                await self.until(lambda: self.repl.choice == i)
            chosen = self.repl.choices[0]
            self.pipe.send_text("\r")
            await self.until(lambda: self.agent.session.id == chosen["id"])
            self.assertEqual(self.agent.messages[-1]["text"], "旧回复")
            ui.answer.assert_called_once_with("旧回复")
            self.assertEqual(self.repl.buffer.text, "")
            await self.until(lambda: self.repl.window_title == "sevolo: " + chosen["title"])
            await self.send("/new", "/new")
            self.pipe.send_text("\r")
            await self.until(lambda: self.repl.window_title == "sevolo")
            self.assertTrue(self.repl.show_welcome)
            self.assertEqual(self.agent.messages, [])
            self.assertEqual(session.load(chosen["id"]).messages[-1]["text"], "旧回复")
            sid = self.agent.session.id
            self.pipe.send_text("/clear\r")
            await self.until(lambda: self.agent.session.id != sid)
            self.assertTrue(self.repl.show_welcome)

    async def test_double_escape_human_only(self):
        from sevolo import session
        with patch.object(session, "SESSIONS_DIR", self.agent.cwd / "sessions"):
            original = self.agent.session = session.create(self.agent.cwd)
            path = self.agent.cwd / "work.py"
            path.write_bytes(b"changed")
            history = [
                {"role": "user", "content": "第一次"},
                {"role": "assistant", "text": "回答", "tool_calls": []},
                {"role": "user", "source": "human", "content": "第二次\n多行"},
                {"role": "user", "source": "summary", "content": "自动总结"},
                {"role": "user", "source": "subagent", "content": "汇报"},
                {"role": "user", "source": "tool", "content": "转换结果"}]
            self.agent.messages = history
            self.agent.save_session()
            await self.send("\x1b\x1b", "第二次\n多行")
            self.assertEqual(self.agent.messages, history[:2])
            await self.send("\x1b\x1b", "第一次")
            self.assertEqual(self.agent.messages, [])
            self.assertEqual(session.load(original.id).messages, history)
            self.assertEqual(path.read_bytes(), b"changed")

    async def test_rewind_image(self):
        msg = [{"type":"image", "data":"YQ==", "media_type":"image/png"},
               {"type":"text", "text":"看看"}]
        self.agent.messages = [{"role":"user", "source":"human", "content":msg}]
        self.pipe.send_text("\x1b\x1b")
        await self.until(lambda: self.repl.buffer.text.endswith("看看"))
        self.assertEqual(self.repl.editor.message(self.repl.buffer.text).content, msg)

    async def test_inspect_while_busy_keeps_other_commands_queued(self):
        def wait(system):
            self.release.wait(5)
            return dict(role="assistant", text="done", tool_calls=[])

        self.agent.call_model = wait
        self.pipe.send_text("处理中\r")
        await self.until(lambda: self.agent.messages and self.repl.busy())
        with patch("sevolo.runtime_cli.inspect") as inspect:
            self.pipe.send_text("/tasks\r/events\r/stats\r/new\r")
            await self.until(lambda: self.repl.buffer.text == "/new")
            self.assertEqual([call.args[0] for call in inspect.call_args_list], ["tasks","events","stats"])
            self.assertTrue(self.repl.busy())
            self.assertFalse(self.repl.pending)
        self.release.set()
        await self.until(lambda: not self.repl.busy())

    async def test_rewind_busy(self):
        def wait(system):
            while not self.release.wait(.03):
                pass
        self.agent.call_model = wait
        self.pipe.send_text("处理中\r")
        await self.until(lambda: self.agent.messages and self.repl.busy())
        await self.send("\x1b\x1b", "处理中")
        self.assertFalse(self.repl.busy())
        self.assertEqual(self.agent.messages, [])

    async def test_rewind_archive(self):
        from sevolo.extensions.compact import archive
        path = archive(self.agent, [{"role": "user", "source": "human", "content": "压缩前"}])
        self.agent.messages = [{"role": "user", "source": "summary", "archive": path, "content": "摘要"}]
        await self.send("\x1b\x1b", "压缩前")
        self.assertEqual(self.agent.messages, [])
