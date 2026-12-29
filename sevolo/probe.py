"""在一次性用户目录中运行真正的 CLI 单任务入口。仅由 snapshot.self_check 启动。"""
import json
import runpy
import secrets
import sys
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sevolo import bash, cli, handbook, repl, snapshot, ui  # 导入交互入口，捕捉其依赖加载失败
from sevolo.agent import Agent

COMMAND = "[Console]::Write((Get-Content -LiteralPath 'probe.txt' -Raw))" if bash.POWERSHELL else "cat probe.txt"
TASK = f"只调用一次 bash，命令逐字使用 {COMMAND}，然后只回复文件中的字符串，不带退出码或格式。"


def offline_reply(**request):
    """只替代 SDK 的网络调用，仍测试工具声明、请求构造、响应解析和结果回填。"""
    messages = request["messages"]
    if messages[-1]["role"] == "user":
        if not messages[0].get("content") or messages[0]["role"] != "system":
            raise ValueError("缺少系统提示词")
        if not any(t["function"]["name"] == "bash" for t in request["tools"]):
            raise ValueError("请求未声明 bash")
        fn = SimpleNamespace(name="bash", arguments=json.dumps({"command": COMMAND}))
        msg = SimpleNamespace(content=None, tool_calls=[SimpleNamespace(id="probe", function=fn)])
    else:
        result = messages[-1]
        if result["role"] != "tool" or result["tool_call_id"] != "probe":
            raise ValueError("工具结果未正确回填")
        msg = SimpleNamespace(content=result["content"].removeprefix("exit=0\n").strip(), tool_calls=[])
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)], usage=None)


def run():
    # Check even modules that are imported only on an uncommon branch.
    for source in snapshot.PKG_DIR.rglob("*.py"):
        compile(source.read_bytes(), str(source), "exec")
    for name in handbook.GUIDES:
        handbook.read(name)
    config = json.load(sys.stdin)
    live = config is not None
    if live:
        # 仅在本进程注入模型配置，不复制用户的 MCP、工具、扩展或会话。
        cli.load_config = lambda: config
    else:
        from sevolo import config as settings
        settings.DEFAULTS.update(api_key="offline", base_url="http://127.0.0.1:1/v1")

    token = secrets.token_hex(12)
    Path("probe.txt").write_text(token, encoding="ascii")
    dispatch, answer = Agent.dispatch, ui.answer
    results, answers = [], []

    def checked_dispatch(agent, call):
        if results or call["name"] != "bash" or call["args"] != {"command": COMMAND}:
            raise SystemExit("自检仅允许一次固定的只读 Bash 命令")
        output = dispatch(agent, call)
        results.append(output)
        return output

    def capture(text, **kwargs):
        answers.append(text.strip())
        return answer(text, **kwargs)

    with ExitStack() as stack:
        # 子进程本身就是自检，禁止启动器再次派生探针。
        stack.enter_context(patch.object(snapshot, "self_check", return_value=(True, "")))
        stack.enter_context(patch.object(Agent, "dispatch", checked_dispatch))
        stack.enter_context(patch.object(ui, "answer", capture))
        stack.enter_context(patch.object(cli, "MAX_STEPS", 2))
        if not live:
            from openai.resources.chat.completions import Completions
            stack.enter_context(patch.object(Completions, "create", side_effect=offline_reply))
        sys.argv = ["sevolo", TASK]
        runpy.run_module("sevolo", run_name="__main__")
    if results != ["exit=0\n" + token] or answers != [token]:
        raise SystemExit("未完成 Bash 调用、工具结果回填或最终回答校验")
    print("SEVOLO_SHELL=" + bash.SHELL_NAME)
    print("SEVOLO_PROBE_OK")
