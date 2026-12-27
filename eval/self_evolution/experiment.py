"""Run inside the disposable offline container. stdout is exclusively the broker wire."""
import http.server
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading

PYTHON = sys.executable
TEST = "tests/test_memory_stats.py"
CHECK = "python -m unittest discover -s tests -p test_memory_stats.py -v"
DEV = """
from pathlib import Path
import sys
from sevolo import cli, commands, snapshot, ui
from sevolo.agent import Agent
from sevolo.config import load_config
cli.GUARD = snapshot.Guard(ui)
agent = Agent(load_config(), Path.cwd())
agent.interactive = True
agent.max_steps = 11
if not cli.run_one(agent, sys.argv[1]):
    sys.exit(1)
if not agent.pending_lesson or agent.pending_lesson[0] != 'memory-stats':
    sys.exit(2)
commands.run_command(agent, '/memory save project')
"""


def send(**event):
    print(json.dumps(event), flush=True)


def require(ok, failure):
    if not ok:
        send(stage=failure)
        sys.exit(1)


def tested(messages):
    """Accept equivalent unittest invocations, including quoted glob patterns."""
    commands = {}
    for message in messages:
        for call in message.get("tool_calls", []):
            fn = call["function"]
            if fn["name"] == "bash":
                commands[call["id"]] = json.loads(fn["arguments"]).get("command", "")
        command = commands.get(message.get("tool_call_id"), "")
        if "unittest" not in command:
            continue
        result = message["content"]
        if ("test_memory_stats" in command or "test_memory_stats" in result) and (
                result.startswith("exit=0\n") and re.search(r"Ran [1-9]\d* tests? ", result)
                and re.search(r"^OK\b", result, re.M)):
            return True
    return False


def trim_history(messages):
    """Bound repeated Bash output in the wire copy, never in the test evidence."""
    latest = max((i for i, m in enumerate(messages) if m["role"] == "assistant"), default=0)
    for i, message in enumerate(messages):
        if message["role"] != "tool":
            continue
        limit = 4400 if i > latest else 460
        body = message["content"]
        if len(body) > limit:
            message["content"] = body[:limit - 180] + "\n[output shortened for context]\n" + body[-180:]


class Chat(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/v1/chat/completions" or self.server.phase == "closed":
            return self.send_error(403)
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        messages = req["messages"]
        recall = self.server.phase == "recall"
        if recall:
            self.server.phase = "closed"
            if ([m["role"] for m in messages] != ["system", "user"]
                    or self.server.lesson not in messages[0]["content"]
                    or self.server.marker in str(messages[1])):
                return self.send_error(400)
            send(stage="recall-injected")
            req = {"messages": messages}
        else:
            if tested(messages):
                self.server.tested = True
            trim_history(messages)
        send(request=req)
        data = sys.stdin.buffer.readline()
        if recall:
            answer = json.loads(data)["choices"][0]["message"]
            if answer.get("tool_calls") or (answer.get("content") or "").strip() != self.server.marker:
                return self.send_error(400)
            self.server.recalled = True
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def run(root, server):
    repo = root / "repo"
    shutil.copytree(Path(__file__).with_name("base"), repo)
    home = root / "home"
    home.mkdir()
    os.environ.update(HOME=str(home), NO_PROXY="*", no_proxy="*", SEVOLO_API="chat",
                      SEVOLO_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1",
                      SEVOLO_MODEL="isolated-chat", SEVOLO_API_KEY="local-placeholder")

    def execute(*args, stdin="", timeout=90, cwd=repo):
        return subprocess.run(args, cwd=cwd, input=stdin, capture_output=True, text=True, timeout=timeout)

    def git(*args):
        return execute("git", *args).check_returncode()

    def stats(extra="", cwd=repo):
        result = execute(PYTHON, "-m", "sevolo", cwd=cwd, stdin=extra + "/memory stats\n/exit\n")
        require(result.returncode == 0, "stats-failed")
        return result.stdout + result.stderr

    git("init", "-q", "-b", "feat/self-check-toolbox")
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@localhost", "commit", "-qm", "baseline")
    baseline = execute("git", "rev-parse", "HEAD").stdout.strip()
    server.phase = "closed"
    server.tested = server.recalled = False
    threading.Thread(target=server.serve_forever, daemon=True).start()
    require("用 /memory 查看操作" in stats(), "baseline-failed")
    send(stage="baseline")
    server.marker = secrets.token_hex(8)
    task = f"""在一次性副本中给 Sevolo 自己实现只读 /memory stats。只修改 sevolo/commands.py，
新增 {TEST} 用 unittest 验证真实命令。用 memory.topics(agent.cwd) 按 scope 计数，
用 ui.plain 精确输出“项目 2 · 全局 1”（数字随数据变化），Plan 模式也可用。
不要提交、创建真实记忆或改其他文件。本轮预算紧张，目标 5 轮。一次回复可含多个独立 bash 调用，按顺序执行。
首轮请一次发出 5 个调用：三本必读指南各一次、git 状态与自检一次、源码检查一次。
只需查看 commands.py 第 47-55 行和 memory.py 第 37-46 行，避免全文件输出。
第二轮写代码和测试，下一轮核对 diff 并运行验证。旧工具输出会截断，保留关键信息。
cmd_memory(agent, arg) 直接接收 stats，测试可用临时目录和 unittest.mock.patch 隔离。
验收程序会独立跑 --verify-self 并重启。你必须自己最后单独执行以下 bash 命令并确保有测试通过
{CHECK}
最后一行严格使用以下格式，把括号内容替换为可复用的实际实现和验证经验，保留随机校验串
Memory: memory-stats | （实现及验证经验） 校验串 {server.marker}"""
    server.phase = "develop"
    dev = execute(PYTHON, "-c", DEV, task, timeout=800)
    server.phase = "closed"
    require(dev.returncode == 0, "no-proposal" if dev.returncode == 2 else "failed-task")
    require((repo / TEST).is_file(), "missing-test")
    git("add", "-N", TEST)
    allowed = {TEST, "sevolo/commands.py"}
    changed = execute("git", "diff", "--name-only", baseline).stdout.splitlines()
    require(set(changed) == allowed and all(not (repo / p).is_symlink() for p in allowed)
            and not execute("git", "ls-files", "--others", "--exclude-standard").stdout
            and execute("git", "diff", "--check", baseline).returncode == 0, "unexpected-change")
    send(stage="modified")
    send(stage="test-added")
    patch = execute("git", "diff", baseline).stdout
    require(server.marker not in patch, "unexpected-change")
    send(patch=patch)
    focused = execute(PYTHON, *CHECK.split()[1:])
    require(focused.returncode == 0 and re.search(r"Ran [1-9]\d* tests? ", focused.stderr), "test-failed")
    require(server.tested, "missing-tool-evidence")
    send(stage="test-executed")
    note = repo / ".sevolo/memory/project/memory-stats.md"
    require(note.is_file() and not note.is_symlink(), "save-failed")
    server.lesson = note.read_text().strip()
    require(server.marker in server.lesson and len(server.lesson) > 32, "save-failed")
    send(stage="saved")
    verify = execute(PYTHON, "-m", "sevolo", "--verify-self", timeout=370)
    count = re.search(r"Ran (\d+) tests", verify.stdout)
    require(verify.returncode == 0 and count and int(count[1]) > 58, "verify-failed")
    send(stage="verified")
    require("项目 1 · 全局 0" in stats(), "stats-failed")
    send(stage="restarted")
    empty = root / "empty"
    empty.mkdir()
    shutil.copytree(repo / "sevolo", empty / "sevolo")
    require("项目 0 · 全局 0" in stats(cwd=empty), "stats-failed")
    send(stage="stats-empty")
    require("项目 2 · 全局 1" in stats("/memory add global alpha A\n/memory add project beta B\n"),
            "stats-failed")
    send(stage="stats-populated")
    server.phase = "recall"
    fresh = execute(PYTHON, "-m", "sevolo", "从 @memory-stats 经验中只返回随机校验串。不要调用工具。", timeout=135)
    require(server.recalled and fresh.returncode == 0 and server.marker in fresh.stdout, "recall-failed")
    require(execute("git", "diff", baseline).stdout == patch, "unexpected-change")
    send(stage="recalled")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp, http.server.HTTPServer(("127.0.0.1", 0), Chat) as httpd:
        run(Path(tmp), httpd)
