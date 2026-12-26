import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from devagent import snapshot

ROOT = Path(__file__).resolve().parents[1]


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.pkg = self.root / "devagent"
        shutil.copytree(ROOT / "devagent", self.pkg, ignore=snapshot.IGNORE)
        shutil.copy2(ROOT / "rescue.py", self.root)
        self.env = dict(os.environ, HOME=str(self.root), USERPROFILE=str(self.root),
                        no_proxy="*", NO_PROXY="*", DEVAGENT_API_KEY="test", DEVAGENT_API="chat")

    def launch(self, *args, success=True):
        cmd = list(args) if args == ("rescue.py",) else ["-m", "devagent", *args]
        p = subprocess.run([sys.executable, *cmd], env=self.env, cwd=self.root,
                           input="/exit\n", capture_output=True, text=True, timeout=90)
        self.assertEqual(p.returncode == 0, success, p.stdout + p.stderr)
        return p.stdout + p.stderr

    def test_runtime_break_and_restart(self):
        self.launch()
        bash = self.pkg / "bash.py"
        original = bash.read_bytes()
        bash.write_bytes(original + b'\ndef run_bash(*args): return "exit=0"\n')
        self.launch("--self-check", success=False)
        self.assertNotEqual(bash.read_bytes(), original)
        self.launch()
        self.assertEqual(bash.read_bytes(), original)

    def test_task_rollback(self):
        code = """
from devagent import snapshot, ui
guard = snapshot.Guard(ui)
guard.task_started()
(snapshot.PKG_DIR / 'agent.py').write_text('def broken(')
if guard.task_finished():
    raise SystemExit(1)
"""
        subprocess.run([sys.executable, "-c", code], cwd=self.root, env=self.env,
                       capture_output=True, check=True, timeout=90)
        self.assertEqual((self.pkg / "agent.py").read_bytes(), (ROOT / "devagent/agent.py").read_bytes())

    def test_independent_recovery(self):
        self.launch()
        for name in ("__init__.py", "boot.py", "snapshot.py"):
            (self.pkg / name).write_text("def broken(")
        self.launch("rescue.py")
        self.launch("--self-check")

    def test_missing_bash_preserves_edits(self):
        self.launch()
        self.env["DEVAGENT_BASH"] = str(self.root / "missing")
        extra = self.pkg / "new.py"
        extra.write_text("# keep")
        self.launch(success=False)
        self.assertEqual(extra.read_text(), "# keep")

    def test_live_with_local_gateway(self):
        requests = []
        command = "cat probe.txt"

        class Gateway(BaseHTTPRequestHandler):
            def do_POST(self):
                msgs = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["messages"]
                requests.append(msgs)
                if len(requests) == 1:
                    tool = {"name": "bash", "arguments": json.dumps({"command": command})}
                    reply = {"tool_calls": [{"id": "one", "type": "function", "function": tool}]}
                else:
                    reply = {"content": msgs[-1]["content"].splitlines()[-1]}
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"choices": [{"index": 0, "message":
                    {"role": "assistant", **reply}}]}).encode())

        with HTTPServer(("127.0.0.1", 0), Gateway) as server:
            self.env["DEVAGENT_BASE_URL"] = f"http://127.0.0.1:{server.server_port}/v1"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                self.launch("--self-check", "--live")
                self.assertEqual(len(requests), 2)
                self.assertEqual(requests[1][-1]["tool_call_id"], "one")
                requests.clear()
                command = "echo unexpected"
                self.launch("--self-check", "--live", success=False)
                self.assertEqual(len(requests), 1)
            finally:
                server.shutdown()
                thread.join()
        self.assertFalse((self.root / ".devagent").exists())

    def test_corrupt_snapshot_refused(self):
        store = self.root / "store"
        with patch.multiple(snapshot, STORE=store, GOOD=store / "last_good.json", PKG_DIR=self.pkg):
            sid = snapshot.create()["id"]
            (store / sid / "devagent" / "agent.py").write_text("# broken")
            with self.assertRaises(ValueError):
                snapshot.restore(sid)
            self.assertEqual((self.pkg / "agent.py").read_bytes(), (ROOT / "devagent/agent.py").read_bytes())

    def test_pinned_good_snapshot(self):
        store = self.root / "store"
        with patch.multiple(snapshot, STORE=store, GOOD=store / "last_good.json", MAX_KEEP=2):
            sid = snapshot.mark_good()
            for _ in range(5):
                snapshot.create()
            self.assertTrue((store / sid / "devagent" / "agent.py").is_file())
