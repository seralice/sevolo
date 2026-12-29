"""Agent 核心：事件总线 + 扩展加载 + agent loop。

生命周期（每个事件上挂的函数按加载顺序执行）：
    session_start                         启动时一次
    before_agent_start(system) → system   每个任务开始，可改系统提示词
      turn_start(step)                    每次调用模型前
      tool_call(None, call) → 拒绝原因     执行工具前，返回字符串表示拦截
      tool_result(output, call) → output  执行工具后，可改结果
    agent_end(answer)                     任务结束
"""
import base64
import itertools
import mimetypes
import re
import threading
from collections import defaultdict
from contextlib import nullcontext
from pathlib import Path

from sevolo import file_tools, plan, runtime, ui
from sevolo.subagents import Manager
from sevolo.bash import run_bash
from sevolo.extensions.output_limit import truncate
from sevolo.kernel import Kernel
from sevolo.mcp import McpManager
from sevolo.prompt import build_system_prompt
from sevolo.providers import make_provider

def parse_user_content(task, cwd=None):
    if not isinstance(task, str):
        return task
    pattern = r'\[(?:image|图片)\s*:\s*([^\]]+)\]'
    matches = list(re.finditer(pattern, task))
    if not matches:
        return task

    image_blocks = []
    for m in matches:
        raw_path = m.group(1).strip().strip("\"'")
        p = Path(raw_path)
        if not p.is_absolute() and cwd:
            p = Path(cwd) / p
        if p.exists() and p.is_file():
            mime, _ = mimetypes.guess_type(str(p))
            if not mime or not mime.startswith("image/"):
                mime = "image/png"
            try:
                b64 = base64.b64encode(p.read_bytes()).decode("ascii")
                # 内部格式，三种协议各自翻译（见 providers.py 的 to_*_content）
                image_blocks.append({"type": "image", "media_type": mime, "data": b64})
            except Exception:
                pass

    if not image_blocks:
        return task

    clean_text = re.sub(r"[ \t]{2,}", " ", re.sub(pattern, "", task)).strip()
    blocks = [{"type": "text", "text": clean_text or "（用户发送了图片）"}]
    blocks.extend(image_blocks)
    return blocks


# 步数上限只用于无人值守（单任务、管道输入）：交互模式下用户就是监督者，跑偏了按 Ctrl+C，不限步数（和 Claude Code 一样）。
# 到了上限不直接停，让模型总结后交还给用户
MAX_STEPS = 90
SUMMARY_PROMPT = """# 已达到本次任务的最大步数 {max_steps}
不要再调用任何工具。用文字向用户汇报：
1. 已经完成了什么（改了哪些文件、验证结果如何）
2. 还没完成什么，卡在哪里
3. 你建议的下一步，并询问用户是否继续或换个做法"""


def wait_interruptibly(fn, *args):
    """在另一个线程里跑 fn，自己每 0.1 秒醒一次。
    模型请求会一直阻塞在网络读取上，Ctrl+C 发来的 KeyboardInterrupt 要等它返回才生效；
    换成这样等，中断马上就能生效。被丢下的请求线程是 daemon，结果直接丢弃。"""
    box = {}

    def target():
        try:
            box["value"] = fn(*args)
        except BaseException as e:
            box["error"] = e

    t = threading.Thread(target=target, daemon=True)
    t.start()
    while t.is_alive():
        t.join(0.1)
    if "error" in box:
        raise box["error"]
    return box["value"]


class Agent:
    def __init__(self, config, cwd, *, parent=None, restore_plugins=False, manage_only=False):
        self.config = config  # api / model / base_url / api_key
        self.cwd = cwd
        self.files = file_tools.Files(cwd)
        self.provider = None
        self.messages = []  # 内部格式的对话历史，见 providers.py
        self.handlers = defaultdict(list)
        self.usage = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}  # 整个会话累计
        self.context_tokens = 0  # 最近一次请求的输入 + 输出，约等于当前上下文大小
        self.mcp = McpManager()
        self.max_steps = None  # None 表示不限步数；无人值守的入口设成 MAX_STEPS（见 cli.py）
        # 运行时可开关的模式（/plan、/swarm），以及子 Agent（swarm 的 worker / verifier）用到的几项
        self.plan_mode = False    # 计划模式：bash 只放行只读命令
        self.swarm_mode = "auto"  # True/False 兼容原有强制开启和关闭
        self.is_worker = False    # 子 Agent：不能再调 swarm、不画转圈
        self.no_hooks = False     # 子 Agent 不触发 before_agent_start，系统提示词由 system_extra 决定
        self.label = ""           # 子 Agent 在自己打印的命令 / 输出前加的名字
        self.system_extra = ""    # 追加到系统提示词末尾（子 Agent 的角色和任务说明）
        self.cancel_event = None  # threading.Event，主 Agent 被中断时置位，子 Agent 看到就停
        # ---------- 后台子 Agent 与运行时观察 ----------
        self.subagents = Manager(self)  # 子 Agent 的这个字段会被置成 None（不能再套娃）
        self.inbox = []           # 追加指示 / 子 Agent 汇报，下一步开始时作为 user 消息插入
        self.interactive = False
        self.write_paths = frozenset()
        self.evidence_lock = threading.Lock()
        self.evidence = []
        self.limited = False
        self.current_step = 0     # 当前第几步，侧栏和 /agents 显示用
        self.trace_sink = None    # 子 Agent 的界面回调：(kind, text) -> None
        self.step_sink = None     # 子 Agent 每进入一步的回调：(step) -> None
        self.stream_sink = None   # 流式输出回调对象（见 ui.Stream），无人值守 / 子 Agent 时为 None
        self.runtime = runtime.Runtime()
        self.current_task = None
        self.session = None              # session.Session；None 表示不落盘（测试、子 Agent）
        self._session_error = False
        self.last_streamed = False       # 这一步调用模型时是否流式输出（决定最后要不要再渲染一遍回答）
        self.last_answer_streamed = False
        self.last_action = ""
        self.loaded_extensions = []
        self.last_bash_ok = False
        self.pending_lesson = None
        self.tool_view = None
        self.take_steering = None  # 交互主循环提供，子 Agent 仍使用自己的 inbox
        self.kernel = Kernel(self)
        try:
            if parent is not None:
                # Borrow only the selected protocol factory, never the parent's commands or UI.
                api = config.get("api")
                if api and api not in self.kernel.providers():
                    from sevolo.plugin_adapters import ProviderFactory
                    factory = parent.kernel.providers()[api]
                    if isinstance(factory, ProviderFactory):
                        factory = factory.bind(self)
                    self.kernel.mount("inherited", lambda ctx: ctx.provider(api, factory))
            elif restore_plugins:
                self.kernel.restore()
            if not manage_only:
                self.provider = self._provider(config)
        except BaseException:
            self.kernel.close()
            raise

    @staticmethod
    def builtin_provider(settings):
        return make_provider(settings)

    def _provider(self, settings):
        protocol = settings.get("api", "chat")
        factory = self.kernel.providers().get(protocol)
        if factory is None:
            raise ValueError(f"协议 {protocol!r} 不可用，请检查已启用的插件")
        try:
            provider = factory(dict(settings))
        except (Exception, SystemExit) as exc:
            raise ValueError(f"无法初始化协议 {protocol!r}，请检查模型配置（{type(exc).__name__}）") from None
        if not callable(getattr(provider, "complete", None)):
            raise ValueError(f"协议 {protocol!r} 缺少 complete 方法")
        return provider

    def switch_model(self, api=None, model=None, effort=None):
        """换协议、模型或思考强度：只重建 provider。对话历史是内部格式，不用改。协议名不对时抛 ValueError，原配置不变。"""
        new = dict(self.config)
        if api:
            new["api"] = api
        if model:
            new["model"] = model
        if effort:
            new["effort"] = None if effort == "default" else effort
        self.provider = self._provider(new)
        self.config = new

    # ---------- 观察：给侧栏和 /agent 用的轨迹 ----------

    def note(self, kind, text):
        """记一条轨迹（命令、输出、说明），子 Agent 由 subagents.Manager 收集。"""
        if self.trace_sink:
            self.trace_sink(kind, text)

    # ---------- 会话落盘 ----------

    def save_session(self):
        """把当前对话整份写盘。测试里没有 session 就什么都不做；写失败只提示一次，不影响任务。"""
        if self.session is None:
            return
        try:
            self.session.save(self.messages, self.usage, self.context_tokens,
                              self.config["api"], self.config["model"])
        except Exception as e:
            if self.current_task:
                self.current_task.emit("session.failed")
            if not self._session_error:
                self._session_error = True
                ui.error(f"[会话保存失败，后续不再提示] {e!r}")

    def resume_session(self, session):
        """把一个会话装回来：对话历史、用量、上下文大小，以及当时用的协议和模型。"""
        self.messages = list(session.messages)
        self.files.seen.clear()
        self.session = session
        meta = session.meta
        flow = getattr(self, "planning", None)
        if flow:
            flow.submitted = False
        self.plan_mode = bool(meta.get("planning", {}).get("active"))
        self.inbox.clear()
        self.evidence.clear()
        if not self.subagents.active():
            self.subagents = Manager(self)
        self.context_tokens = meta.get("context_tokens", 0) or 0
        usage = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
        usage.update(meta.get("usage") or {})
        self.usage = usage
        if meta.get("api") or meta.get("model"):
            try:
                self.switch_model(api=meta.get("api") or None, model=meta.get("model") or None)
            except ValueError:
                pass  # 会话里记的协议已经不支持了，保持当前配置

        # A process may have stopped between an assistant tool batch and a saved result.
        self.close_dangling_calls(only_if_missing=True)

    def collect_reports(self):
        """把后台子 Agent 的汇报作为 user 消息插进对话。只在步骤边界调用，避免打断工具批次。"""
        if not self.subagents:
            return
        for report in self.subagents.collect_reports():
            self.messages.append({"role": "user", "source": "subagent", "content": report})

    def pending_reports(self):
        return bool(self.subagents and self.subagents.has_pending())

    def check_inbox(self):
        """追加指示：主 Agent 由人类的 /agent 命令写入，子 Agent 由 agent_send 写入。"""
        if not self.inbox:
            return
        # 原地清空：inbox 可能和 subagents.Subagent 共用同一个 list（见 swarm.make_child），
        # 重新赋值会换掉对象，子 Agent 的收件箱就永远显示"还有没读的指示"
        pending = self.inbox[:]
        del self.inbox[:]
        text = chr(10).join(pending)
        self.messages.append({"role": "user", "source": "system", "content": "（用户/主 Agent 的追加指示）" + chr(10) + text})
        self.note("note", f"收到追加指示：{text[:80]}")

    def on(self, event, fn):
        if not callable(fn):
            raise ValueError("扩展钩子必须是可调用对象")
        self.handlers[event].append(fn)

    def emit(self, event, value=None, **ctx):
        return self.kernel.emit(event, value, **ctx)

    def load_extensions(self):
        self.kernel.load_legacy()

    def add_usage(self, usage):
        for k in usage:
            self.usage[k] += usage[k]
        if self.current_task:
            self.current_task.emit("usage", **{key: usage.get(key, 0) for key in runtime.TOKENS})

    def check_cancel(self):
        """主 Agent 按了 Ctrl+C 之后，子 Agent 在每个新步骤开始前看到就停，别再发请求、别再执行命令。"""
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise KeyboardInterrupt

    def shell(self, command):
        return run_bash(command, self.cwd)

    def tool_specs(self):
        """工具声明和执行使用同一份按角色过滤的注册表。"""
        return [tool.spec for tool in self.kernel.tools().values()]

    def build_system(self, task=None):
        """系统提示词 = 基础提示词 → before_agent_start 钩子 → 模式说明 → 子 Agent 的角色说明。
        模式说明在钩子之后拼，这样扩展改提示词不会把模式说明冲掉。"""
        system = build_system_prompt(self.cwd, self, task)
        if not self.no_hooks:
            system = self.emit("before_agent_start", system)
        sections = []
        if self.plan_mode and self.is_worker:
            sections.append(f"Read-only assignment. Use read or these Bash commands: {plan.allowed_summary()}. "
                            "Follow the task constraints even if a command is available.")
        sections = self.emit("mode_prompt", sections)
        if self.system_extra:
            sections.append(self.system_extra)
        return (chr(10) * 2).join([system, *sections]) if sections else system

    def call_model(self, system, allow_tools=True):
        with runtime.operation(self.current_task, "model"):
            return self._call_model(system, allow_tools)

    def _call_model(self, system, allow_tools):
        tools = self.tool_specs()
        messages = self.emit("request_history", self.messages)
        if allow_tools:
            system = self.emit("request_prompt", system, messages=messages)
        # 子 Agent 并行跑时共用同一个终端，转圈和流式输出会互相打架，所以只有主 Agent 用
        sink = self.stream_sink if not self.is_worker and callable(getattr(self.provider, "stream", None)) else None
        from sevolo.plugin_adapters import Provider as SandboxProvider
        sandboxed = isinstance(self.provider, SandboxProvider)
        # Rich refreshes its live status while console.input waits, hiding permission prompts.
        quiet = self.is_worker or (sandboxed and self.interactive and self.kernel.active_ui != "terminal")
        with (nullcontext() if quiet else ui.thinking()):
            if sink is not None:
                try:
                    if sandboxed:
                        reply = self.provider.stream(system, messages, tools, allow_tools, sink)
                    else:
                        reply = wait_interruptibly(self.provider.stream, system, messages, tools, allow_tools, sink)
                finally:
                    sink.end()
            else:
                if sandboxed:
                    # The sandbox host owns prompts and must stop issuing requests on cancellation.
                    reply = self.provider.complete(system, messages, tools, allow_tools)
                else:
                    reply = wait_interruptibly(self.provider.complete, system, messages, tools, allow_tools)
        self.last_streamed = sink is not None
        self.add_usage(reply["usage"])
        self.context_tokens = reply["usage"]["input"] + reply["usage"]["output"]
        return reply

    def dispatch(self, call):
        """执行一个工具调用，返回要交给模型的工具结果文字。"""
        name, args = call["name"], call["args"]
        reason = self.emit("tool_call", None, call=call)
        if reason:
            return f"已被拦截:{reason}"
        tool = self.kernel.tools().get(name)
        if tool is None:
            return f"未知工具:{name}"
        result = tool.run(args)
        if not isinstance(result, str):
            raise TypeError(f"工具 {name} 必须返回文本")
        return result

    def run_task(self, task=None):
        with runtime.task_scope(self, task):
            return self._execute_task(task)

    def _execute_task(self, task):
        self.limited = False
        try:
            return self._run_task(task)
        except BaseException:
            if not self.interactive and self.subagents:
                self.subagents.kill_all("主任务异常中断")
                self.subagents.wait(self.subagents.items)
            raise

    def _join_pending(self):
        if self.interactive or not self.subagents or not self.subagents.items:
            return False
        self.subagents.wait(self.subagents.items)
        if not self.pending_reports():
            return False
        self.collect_reports()
        return True

    def _run_task(self, task=None):
        """Agent loop：调用模型 → 执行它要的命令 → 把结果喂回去，直到模型不再调用工具。

        task 为 None 表示"不追加新的用户消息，只把后台子 Agent 的汇报投进去跑一轮"——
        交互模式在子 Agent 全部结束后用这种方式自动续上一轮（见 repl.start_task）。"""
        if not self.is_worker:
            self.load_extensions()  # 子 Agent 用自己的钩子副本（见 swarm.make_child），这里不再重载
        self.last_bash_ok = False
        if getattr(self, "planning", None):
            self.planning.submitted = False
        system = self.build_system(task)
        if task is not None:
            # REPL 已将附件编成结构化内容，粘贴的日志即使含 [image: ...] 也按原文发送。
            if getattr(task, "message_source", None) == "plan":
                source, content = "plan", str(task)
            else:
                source = "human"
                content = task if self.interactive or self.is_worker else parse_user_content(task, self.cwd)
            self.messages.append({"role": "user", "source": source, "content": content})
            self.save_session()  # 先存一份：任务中途被杀，至少能 /resume 回来

        answer, answer_streamed = None, False
        for step in itertools.count() if self.max_steps is None else range(self.max_steps):
            self.check_cancel()  # 主 Agent 被父会话中断后，子 Agent 不再开始新的一步
            self.current_step = step + 1
            self.current_task.step = self.current_step
            self.current_task.emit("turn.started")
            if self.step_sink:
                self.step_sink(self.current_step)
            self.collect_reports()  # 后台子 Agent 的汇报作为 user 消息插进来（只在步骤边界，不打断工具批次）
            self.check_inbox()      # 人类 / 主 Agent 的追加指示
            if step and self.take_steering and not self.is_worker:
                for content in self.take_steering():
                    self.messages.append({"role": "user", "source": "human", "content": content})
            self.emit("turn_start", step)
            reply = self.call_model(system)
            self.messages.append(reply)
            self.save_session()
            if not reply["tool_calls"]:
                if self._join_pending():
                    continue
                answer, answer_streamed = reply["text"], self.last_streamed
                break
            was_planning = self.plan_mode
            for call in reply["tool_calls"]:
                name, args = call["name"], call["args"]
                shown = args.get("command", "") if name == "bash" else ui.tool_label(name, args)
                self.last_action = " ".join(shown.split())[:60]
                self.note("command", self.last_action)
                if self.tool_view:
                    entry = self.tool_view.begin(name, args, self.label, shown)
                else:
                    ui.command(shown, self.label, tool=name)
                # tool_result 钩子也放在 try 里：扩展处理结果时抛异常，同样回填给模型，不让整个任务崩掉
                raw_output = ""
                try:
                    known = name in self.mcp.tool_map or any(name in ctx.tools for ctx in self.kernel.plugins.values())
                    tool = name if known and re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", name) else "unknown"
                    with runtime.operation(self.current_task, "tool", tool) as event:
                        if getattr(self, "planning", None) and self.planning.submitted:
                            raw_output = output = "计划已提交，后续调用未执行"
                            event["status"] = "cancelled"
                        elif self.cancel_event is not None and self.cancel_event.is_set():
                            raw_output = output = "（子任务已终止，未执行）"
                            event["status"] = "cancelled"
                        else:
                            raw_output = output = self.dispatch(call)
                            if output.startswith("已被拦截:"):
                                event["status"] = "denied"
                            elif output.startswith("未知工具:") or (name == "bash" and output.partition("\n")[0] != "exit=0"):
                                event["status"] = "failed"
                        output = self.emit("tool_result", output, call=call)
                except Exception as e:
                    output = f"工具:{name},执行出错:{e!r},检查参数后重试!"
                except BaseException:
                    if self.tool_view:
                        self.tool_view.end(entry, None)
                    raise
                if name == "bash":
                    self.last_bash_ok = output.partition("\n")[0] == "exit=0"
                self.note("output", ui.first_line(output))
                if self.tool_view:
                    shown_output = output
                    if name in file_tools.NAMES and output == truncate(raw_output, call):
                        shown_output = raw_output
                    self.tool_view.end(entry, shown_output)
                else:
                    if name in file_tools.NAMES and output.startswith("+"):
                        from sevolo.tool_view import diff_text
                        ui.console.print(diff_text(output))
                    else:
                        ui.output(output, self.label)
                self.messages.append({"role": "tool", "tool_call_id": call["id"], "content": output})
                self.save_session()  # 保存每项结果，恢复时只为未落盘的调用补占位
            if getattr(self, "planning", None) and self.planning.submitted:
                answer = self.planning.receipt()
                break
            if self.plan_mode != was_planning:
                system = self.build_system(task)

        if answer is None:
            self.check_cancel()
            self.limited = True
            self._join_pending()
            answer = self.summarize(system)
            answer_streamed = self.last_streamed
        self.last_answer_streamed = answer_streamed
        self.save_session()
        self.emit("agent_end", answer)
        return answer

    def summarize(self, system):
        """步数用完时再调用一次模型，只要文字总结（参考 Claude Code 的压缩请求）：
        system 和工具定义都不变，请求前缀和上一步一样，缓存能命中；总结说明作为一条 user 消息追加在历史末尾；
        工具定义照发，但用 tool_choice 禁止调用。之前把说明拼在 system 末尾、又允许调工具，
        实测模型两次接着调 bash、文字为空，缓存也全部失效。"""
        self.messages.append({"role": "user", "source": "summary", "content": SUMMARY_PROMPT.format(max_steps=self.max_steps)})
        reply = self.call_model(system, allow_tools=False)
        # 个别网关不认 tool_choice，模型仍然调了工具：丢掉这些调用，否则历史里会留下没有结果的工具调用，下一轮请求被拒绝
        reply["tool_calls"] = []
        # 模型连总结也没给（返回空文字）：由程序兜底。兜底文字也写进历史，空的 assistant 消息下一轮可能被拒绝
        if not reply["text"]:
            reply["text"] = self.fallback_summary()
        self.messages.append(reply)
        return reply["text"]

    def fallback_summary(self, n=5):
        """列出最后 n 个执行过的操作，至少让用户知道停在了哪里。"""
        calls = [c for m in self.messages if m["role"] == "assistant" for c in m["tool_calls"]][-n:]
        lines = [f"已达到最大步数 {self.max_steps}，模型没有给出总结。最后执行的 {len(calls)} 个操作："]
        for c in calls:
            text = c["args"].get("command") or c["name"]
            lines.append("- " + " ".join(text.split())[:100])  # 多行命令压成一行，太长截断
        lines.append("可以回复“继续”让它接着做，或者换个说法重新描述任务。")
        return "\n".join(lines)

    def close_dangling_calls(self, *, only_if_missing=False):
        """任务被 Ctrl+C 或报错打断时，给还没有结果的工具调用补一个结果，否则下一次请求会因为调用和结果对不上被拒绝。"""
        # Call IDs can repeat across turns. Only inspect the unfinished trailing batch.
        before = len(self.messages)
        index = before - 1
        done = set()
        while index >= 0 and self.messages[index]["role"] == "tool":
            done.add(self.messages[index]["tool_call_id"])
            index -= 1
        if index >= 0 and self.messages[index]["role"] == "assistant":
            for call in self.messages[index].get("tool_calls", []):
                if call["id"] not in done:
                    self.messages.append({"role": "tool", "tool_call_id": call["id"],
                                          "content": "（任务中断，执行结果未知，请核实后再决定是否重试）"})
                    done.add(call["id"])
        if not only_if_missing or len(self.messages) != before:
            self.save_session()
