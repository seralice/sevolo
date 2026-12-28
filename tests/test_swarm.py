import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from sevolo import swarm
from sevolo.subagents import DONE, Manager


class VerifierTests(unittest.TestCase):
    def test_verifier_waits_only_for_workers(self):
        for interactive in (False, True):
            with self.subTest(interactive=interactive):
                self.check_reports(interactive)

    def check_reports(self, interactive):
        # Hold both workers until run() has appended the verifier to the batch.
        release = threading.Event()
        tasks = []
        agent = SimpleNamespace(max_steps=90, interactive=interactive)
        manager = agent.subagents = Manager(agent)
        wait = manager.wait

        def finish(batch):
            release.set()
            if not wait(batch, timeout=5):
                self.fail("subagents did not finish")

        def make_child(parent, label, extra_system, max_steps, sub):
            def run_task(task):
                if sub.depends_on:
                    tasks.append(task)
                    return "checked"
                if not release.wait(5):
                    raise AssertionError("worker gate timed out")
                return f"report-{label}"

            if sub.depends_on:
                # Fail immediately on self-wait, without leaking a blocked thread.
                original_wait = sub.done.wait

                def guarded_wait(timeout=None):
                    if threading.current_thread() is sub.thread:
                        raise AssertionError("verifier waited for itself")
                    return original_wait(timeout)

                sub.done.wait = guarded_wait
            return SimpleNamespace(run_task=run_task, note=sub.record)

        args = {"workers": [{"name": n, "brief": n} for n in ("one", "two")],
                "verifier": "compare"}
        with patch.object(swarm, "make_child", make_child), patch.object(swarm.ui, "info"), \
                patch.object(manager, "wait", side_effect=finish) as foreground:
            result = swarm.run(agent, args)
            if interactive:
                foreground.assert_not_called()
                finish(manager.items)
                result = "\n".join(manager.collect_reports())
            else:
                foreground.assert_called_once()

        one, two, verifier = manager.items
        self.assertEqual(verifier.depends_on, [one, two])
        for sub in manager.items:
            self.assertEqual(sub.status, DONE, sub.error)
        self.assertEqual(len(tasks), 1)
        for report in ("report-one", "report-two"):
            self.assertEqual(tasks[0].count(report), 1)
        self.assertNotIn("## verifier", tasks[0])
        self.assertIn("checked", result)
