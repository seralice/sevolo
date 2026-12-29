"""Runtime contracts use disposable sessions and offline providers only."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from sevolo import cli, providers, session, ui
from sevolo.agent import Agent
from sevolo.runtime import Runtime
from sevolo.runtime_store import query


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cwd = self.root / "中文 project"
        self.cwd.mkdir()
        self.folder = self.root / ".sevolo/sessions"
        for stub in (
            patch.object(session, "SESSIONS_DIR", self.folder),
            patch("sevolo.agent.make_provider", return_value=Mock()),
            patch("sevolo.agent.ui.output"),
            patch("sevolo.agent.ui.command"),
        ):
            stub.start()
            self.addCleanup(stub.stop)
        self.agent = Agent(dict(api="chat", model="test", api_key="private-secret"), self.cwd)
        self.agent.session = session.create(self.cwd)
        self.addCleanup(self.agent.kernel.close)
        self.stream = []
        self.agent.runtime.subscribe(self.stream.append)

    def read(self, action="tasks", **options):
        return query(self.agent.session.folder, action, **options)

    def reply(self, text, calls=None):
        return providers.assistant(text, calls or [], providers.make_usage(10, 3))

    def test_order_usage_privacy_and_pagination(self):
        a = self.agent

        def broken(event):
            event.kind = "overwrite"

        unsubscribe = a.runtime.subscribe(broken)
        a.provider.complete.side_effect = [
            self.reply("", [dict(id="first", name="bash", args=dict(command="private-command"))]),
            self.reply("private-output"),
        ]
        with patch.object(ui, "confirm", return_value=True), patch.object(a, "shell", return_value="exit=1\nprivate-output"):
            self.assertEqual(a.run_task("private-task"), "private-output")
        unsubscribe()
        self.assertEqual(self.stream[0].kind, "task.queued")
        self.assertEqual(self.stream[-1].kind, "task.finished")
        self.assertEqual(self.stream[-1].status, "succeeded")
        self.assertEqual(a.runtime.observer_errors, len(self.stream))
        events = self.read("events", limit=3)
        tail = self.read("events", after=events["next_after"])
        combined = events["events"] + tail["events"]
        self.assertEqual([e["seq"] for e in combined], list(range(1, len(self.stream) + 1)))
        self.assertNotIn("private-", json.dumps(combined))
        self.assertNotIn(b"private-", (a.session.folder / "runtime.sqlite3").read_bytes())
        row = self.read()["tasks"][0]
        self.assertEqual(
            (row["steps"], row["model_calls"], row["tool_calls"], row["tool_errors"]), (2, 2, 1, 1)
        )
        self.assertEqual((row["input"], row["output"]), (20, 6))
        self.assertEqual(row["status"], "succeeded")
        self.assertTrue(events["has_more"])
        self.assertFalse(tail["has_more"])

    def test_cancel_error_limit_and_guard(self):
        a = self.agent
        a.provider.complete.side_effect = [KeyboardInterrupt(), RuntimeError("private-error")]
        for exception in (KeyboardInterrupt, RuntimeError):
            with self.assertRaises(exception):
                a.run_task("test")
        a.provider.complete.side_effect = None
        a.provider.complete.return_value = self.reply("summary")
        a.max_steps = 0
        a.run_task("task")
        a.max_steps = 2
        with patch.object(cli, "GUARD") as guard:
            guard.task_finished.return_value = False
            self.assertFalse(cli.run_one(a, "test"))
        self.assertEqual(
            [r["status"] for r in self.read()["tasks"]], ["failed", "limited", "failed", "cancelled"]
        )
        self.assertIn("guard.finished", [e.kind for e in self.stream])
        self.assertEqual(sum(e.kind == "task.finished" for e in self.stream), 4)

    def test_swarm_accounting(self):
        a = self.agent
        a.swarm_mode = True

        def respond(system, messages, *args):
            if "Swarm explorer" in system:
                return self.reply("private-report")
            if len(messages) == 1:
                return self.reply("", [dict(id="c", name="spawn_agent", args={"task": "private-work"})])
            return self.reply("done")

        a.provider.complete.side_effect = respond
        self.assertEqual(a.run_task("test"), "done")
        rows = self.read()["tasks"]
        self.assertEqual(len(rows), 2)
        child, root = rows
        self.assertEqual(child["parent_id"], root["task_id"])
        self.assertEqual(child["role"], "explorer")
        stats = self.read("stats", task=root["task_id"])
        self.assertEqual((stats["dispatches"], stats["reports"]), (1, 1))
        self.assertEqual(stats["input"], a.usage["input"] + 10)
        self.assertEqual(stats["child_tokens"], 13)
        self.assertEqual(stats["main_tokens"], a.usage["input"] + a.usage["output"])
        self.assertEqual(stats["tool_calls"], 1)
        self.assertNotIn("private-", json.dumps(self.read("events")))

    def spawn(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith("SEVOLO_") or k == "SEVOLO_BASH"}
        env.update(
            HOME=str(self.root),
            USERPROFILE=str(self.root),
            PYTHONUTF8="1",
            PYTHONPATH=str(Path(__file__).resolve().parents[1]),
        )
        return subprocess.run(
            [sys.executable, *args],
            env=env,
            cwd=self.cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            timeout=40,
        )

    def test_active_and_abandoned_runs_in_different_processes(self):
        a = self.agent
        live = a.runtime.queue(a.session)
        live.start()
        self.addCleanup(live.finish, "cancelled")
        proc = self.spawn(
            "-c",
            """
import os,sys
from sevolo import session
from sevolo.runtime import Runtime
r=Runtime()
t=r.queue(session.load(sys.argv[1]))
t.start()
t.emit("model.started")
os._exit(17)
""",
            a.session.id,
        )
        self.assertEqual(proc.returncode, 17, proc.stderr)
        for _ in range(2):
            report = self.spawn("-m", "sevolo", "tasks", "--json")
            self.assertEqual(report.returncode, 0, report.stderr + report.stdout)
            items = json.loads(report.stdout)["result"]["tasks"]
            self.assertEqual([i["status"] for i in items], ["interrupted", "running"])
        live.finish("cancelled")
        live.finish("succeeded")
        self.assertEqual(self.read("stats")["statuses"], {"interrupted": 1, "cancelled": 1})
        self.assertEqual(sum(e["kind"] == "task.finished" for e in self.read("events")["events"]), 2)

    def test_cli_current_directory_and_explicit_session(self):
        a = self.agent
        a.provider.complete.return_value = self.reply("answer")
        a.run_task("private-task")
        old = a.session
        a.session = session.create(self.root / "other")
        a.run_task("private-other")
        proc = self.spawn("-m", "sevolo", "stats", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["result"]["session_id"], old.id)
        proc = self.spawn("-m", "sevolo", "events", "--session", a.session.id, "--limit", "2", "--json")
        self.assertNotIn("private-", proc.stdout)
        self.assertEqual(len(json.loads(proc.stdout)["result"]["events"]), 2)
        self.assertEqual(self.spawn("-m", "sevolo", "events", "--limit", "0", "--json").returncode, 2)
        self.assertNotEqual(
            self.spawn("-m", "sevolo", "tasks", "--session", "../x", "--json").returncode, 0
        )

    def test_resume_repairs_only_missing_matches_without_execution(self):
        a = self.agent
        calls = [{"name": "bash", "args": {"command": "private-cmd"}, "id": i} for i in ("x", "y")]
        a.session.save(
            [
                self.reply("", calls[:1]),
                dict(role="tool", tool_call_id="x", content="first"),
                self.reply("", calls),
                dict(role="tool", tool_call_id="y", content="done"),
            ]
        )
        with patch.object(a, "dispatch") as tool:
            for _ in range(2):
                a.resume_session(session.load(a.session.id))
                self.assertEqual(len(a.messages), 5)
                self.assertEqual(a.messages[-1]["tool_call_id"], "x")
                self.assertIn("结果未知", a.messages[-1]["content"])
            tool.assert_not_called()

    def test_unavailable_storage_keeps_task_and_history(self):
        a = self.agent
        a.provider.complete.return_value = self.reply("once")
        (a.session.folder / "runtime.sqlite3").write_bytes(b"broken" * 60)
        with patch("sevolo.ui.error") as warn:
            self.assertEqual(a.run_task("go"), "once")
            warn.assert_called_once()
        self.assertEqual(a.provider.complete.call_count, 1)
        self.assertEqual(session.load(a.session.id).messages[-1]["text"], "once")
        self.assertEqual(self.stream[-1].status, "succeeded")
        self.assertEqual(a.runtime.storage_errors, 1)

    def test_concurrent_children_have_one_order_and_distinct_terminal_states(self):
        from concurrent.futures import ThreadPoolExecutor

        parent = self.agent.runtime.queue(self.agent.session)
        parent.start()

        def finish(index):
            task = self.agent.runtime.queue(self.agent.session, "worker", parent)
            task.start()
            task.emit("usage", input=index + 1)
            task.finish("failed" if index % 2 else "succeeded")

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(finish, range(6)))
        parent.finish("succeeded")
        stats = self.read("stats", task=parent.id[:12])
        self.assertEqual(stats["dispatches"], 6)
        self.assertEqual(stats["input"], 21)
        self.assertEqual(stats["statuses"], {"failed": 3, "succeeded": 4})
        self.assertEqual([e.seq for e in self.stream], list(range(1, len(self.stream) + 1)))

    def test_unattended_continuation_and_denied_tool(self):
        a = self.agent
        a.plan_mode = True
        a.provider.complete.side_effect = [
            self.reply("", [dict(id="xyz", name="write", args={})]),
            self.reply("done"),
        ]
        a.run_task(None)
        self.assertEqual(self.read()["tasks"][0]["role"], "continuation")
        self.assertEqual(self.read("stats")["denied"], 1)
        self.assertEqual(self.read("stats")["tool_errors"], 0)

    def test_memory_only_delivery_is_bounded(self):
        runtime = Runtime()
        task = runtime.queue(None)
        task.start()
        for _ in range(270):
            task.emit("turn.started")
        task.finish("succeeded")
        self.assertEqual(len(runtime.recent), 256)
        self.assertEqual(runtime.recent[-1].kind, "task.finished")
