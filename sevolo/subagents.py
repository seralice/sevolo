"""后台子 Agent 的注册表：派发、查看进度、追加指示、强制终止、汇报回收。

设计参考两个开源实现：
- opencode：子 Agent 一律后台运行，派发立刻返回 id；子 Agent 空闲时给父会话插一条汇报；
  父会话可以单独中断某个子会话，父会话被中断不会连带杀掉子 Agent。
- Crush：agent_dispatch / agent_send / agent_status / agent_stop 四个管理工具，
  侧栏显示每个子 Agent 的转圈、耗时、最近在做什么。

和这两个实现一样，子 Agent 是一个普通的 Agent 实例：自己的对话历史、自己的 provider，
看不到父会话的上下文，只能看到派发时写的 brief。区别只有三点：不能再开子 Agent、
步数上限跟着父 Agent 走、每一步都会把"正在执行什么"记进 trace 供人查看。
"""
import ctypes
import itertools
import threading
import time

MAX_TRACE = 40        # 每个子 Agent 保留最近多少条轨迹，/agent 查看用
MAX_BOARD_CHARS = 6000  # 一次汇报最多带回多少字，防止把父会话上下文撑爆

_ids = itertools.count(1)

WAITING = "等待"
RUNNING = "运行中"
DONE = "完成"
FAILED = "出错"
KILLED = "已终止"


class Subagent:
    """一次后台运行。状态只由自己线程改写，读的一方（UI / 主 Agent）容忍读到旧值。"""

    def __init__(self, manager, name, brief, max_steps, depends_on=None, *, role="worker"):
        self.manager = manager
        self.name = name or f"agent-{next(_ids)}"
        self.role = role
        # Snapshot permissions before the child thread starts, even if the user toggles Plan later.
        self.read_only = getattr(manager.owner, "plan_mode", False) or role in ("explorer", "verifier", "reviewer")
        self.paths = frozenset()
        self.model = None
        self.brief = brief
        self.max_steps = max_steps
        self.depends_on = list(depends_on or [])  # verifier 要等这些 worker 结束
        self.status = WAITING if self.depends_on else RUNNING
        self.step = 0
        self.last_action = ""      # 最近一条命令，侧栏显示"在干什么"
        self.started = time.monotonic()
        self.finished = None
        self.answer = ""
        self.error = ""
        self.stop_reason = ""
        self.trace = []            # [(kind, text)]，kind 是 command / output / note
        self.inbox = []            # 人类或主 Agent 发来的追加指示，下一步开始时交给它
        self.reported = False      # 汇报是否已经交给主 Agent
        self.kill_event = threading.Event()
        self.done = threading.Event()
        self.thread = None
        self.task = None
        self.agent = None          # 子 Agent 实例，run 之前是 None

    def set_step(self, step):
        self.step = step

    def record(self, kind, text):
        """子 Agent 每做一件事都记一条；侧栏和 /agent 靠它显示"在干什么"。
        只保留最近 MAX_TRACE 条，避免长时间运行的子 Agent 无限占内存。"""
        if kind == "command":
            self.last_action = text
        self.trace.append((kind, text))
        if len(self.trace) > MAX_TRACE:
            del self.trace[:-MAX_TRACE]

    # ---------- 主 Agent / UI 调用 ----------

    def send(self, text):
        """追加指示。子 Agent 在下一步开始时收到；正在跑的那一步不会被打断。"""
        text = (text or "").strip()
        if not text:
            return False
        if self.status not in (WAITING, RUNNING):
            return False
        self.inbox.append(text)
        return True

    def kill(self, reason="用户终止"):
        """强制终止：置位标记 + 给线程注入 KeyboardInterrupt（和 repl 的中断同一套办法）。"""
        if self.status not in (WAITING, RUNNING):
            return False
        self.stop_reason = reason
        self.kill_event.set()
        ident = self.thread.ident if self.thread is not None else None
        if ident is not None:
            # 线程可能在 join(0.1) / communicate(0.1) 里，最多 0.1 秒就能收到异常
            ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(ident), ctypes.py_object(KeyboardInterrupt))
        return True

    def elapsed(self):
        end = self.finished if self.finished is not None else time.monotonic()
        return end - self.started

    def step_text(self):
        return f"{self.step}/{self.max_steps}" if self.max_steps else f"{self.step}/∞"

    def tokens(self):
        usage = getattr(self.agent, "usage", {})
        return usage.get("input", 0) + usage.get("output", 0)

    def summary(self):
        """一行状态：名字、状态、步数、耗时、最近动作。侧栏和 agent_status 都用它。"""
        line = f"{self.name} [{self.role}]：{self.status} · {self.step_text()} · {self.elapsed():.0f}s"
        line += f" · {self.tokens():,} Token"
        if self.status == WAITING:
            line += " · 等待 " + "、".join(s.name for s in self.depends_on if not s.done.is_set())
        elif self.last_action and self.status == RUNNING:
            line += f" · {self.last_action}"
        return line

    def view(self, n=12):
        """给 /agent 看的详情：任务说明 + 最近轨迹 + 结果。"""
        lines = [f"# 子 Agent：{self.name} [{self.role}] · {self.tokens():,} Token",
                 f"状态：{self.status} · {self.step_text()} · {self.elapsed():.0f}s",
                 f"任务：{self.brief}"]
        if self.stop_reason:
            lines.append(f"终止原因：{self.stop_reason}")
        lines.append("")
        lines.append("# 最近的动作")
        for kind, text in self.trace[-n:]:
            lines.append(f"[{kind}] {text}")
        if self.answer:
            lines += ["", "# 汇报", self.answer]
        if self.error:
            lines += ["", "# 错误", self.error]
        return "\n".join(lines)


class Manager:
    """所有后台子 Agent。父 Agent 持有一个；子 Agent 自己是 None（不能再开子 Agent）。"""

    def __init__(self, owner):
        self.owner = owner
        self.items = []
        self.lock = threading.Lock()  # items 只增不改，锁只保护"收集汇报 / 清理"的竞争

    # ---------- 派发 ----------

    def spawn(self, name, brief, max_steps, depends_on=None, *, role="worker"):
        sub = Subagent(self, name, brief, max_steps, depends_on, role=role)
        with self.lock:
            self.items.append(sub)
        return sub

    def start(self, sub, child_factory, run):
        """在后台线程里跑 run(child)，child 由 child_factory() 创建（创建也要在后台，读扩展可能很慢）。

        run 里抛出的 KeyboardInterrupt 一律记成"已终止"，其他异常记成"出错"，
        跟主 Agent 的中断处理保持一致，绝不让一个子 Agent 拖垮整次会话。"""

        parent = getattr(self.owner, "current_task", None)
        if parent is not None:
            sub.task = self.owner.runtime.queue(self.owner.session, sub.role, parent)

        def target():
            try:
                child = child_factory(sub)
                sub.agent = child
                if sub.task:
                    child.runtime = self.owner.runtime
                    child.current_task = sub.task
                if sub.kill_event.is_set():  # 还没开始就被 kill 了
                    raise KeyboardInterrupt
                if not sub.depends_on:
                    sub.status = RUNNING
                    if sub.task:
                        sub.task.start()
                sub.answer = run(child, sub) or ""
                if sub.kill_event.is_set():
                    sub.status = KILLED
                else:
                    sub.status = "部分完成" if getattr(child, "limited", False) is True else DONE
            except KeyboardInterrupt:
                sub.status = KILLED
                sub.stop_reason = sub.stop_reason or "被中断"
                sub.answer = sub.answer or "（中途终止，没有完整汇报）"
            except BaseException as e:  # 子 Agent 出错不能拖垮父会话
                sub.status = FAILED
                sub.error = repr(e)
            finally:
                sub.finished = time.monotonic()
                try:
                    if sub.task:
                        status = {DONE: "succeeded", "部分完成": "limited", FAILED: "failed",
                                  KILLED: "cancelled"}.get(sub.status, "interrupted")
                        sub.task.finish(status)
                finally:
                    sub.done.set()

        sub.thread = threading.Thread(target=target, daemon=True, name=f"subagent-{sub.name}")
        try:
            sub.thread.start()
        except BaseException:
            sub.status = FAILED
            sub.finished = time.monotonic()
            sub.done.set()
            if sub.task:
                sub.task.finish("failed")
            raise
        return sub

    # ---------- 查找 ----------

    def get(self, ref):
        """同名任务结束后可复用名字，管理命令只定位最新一项。"""
        ref = (ref or "").strip()
        return next((s for s in reversed(self.items) if s.name == ref), None)

    def active(self):
        return [s for s in self.items if s.status in (WAITING, RUNNING)]

    def recent(self, n=5):
        done = [s for s in self.items if s.status not in (WAITING, RUNNING)]
        return done[-n:]

    # ---------- 汇报 ----------

    def collect_reports(self, batch=None, *, limit=MAX_BOARD_CHARS):
        """把还没交给主 Agent 的已完成汇报取出来并标记已读。只在父 Agent 的步骤边界调用。"""
        with self.lock:
            delivered = []
            out = []
            for s in (self.items if batch is None else batch):
                if s.reported or not s.done.is_set():
                    continue
                s.reported = True
                out.append(format_report(s, limit))
                if s.task:
                    delivered.append(s.task)
        for task in delivered:
            task.emit("report.delivered")
        return out

    def has_pending(self):
        return any(not s.reported and s.done.is_set() for s in self.items)

    def board(self):
        """一次性的共享看板（前台模式 / 查全部状态时用）。"""
        lines = ["# 共享看板"]
        for s in self.items:
            lines += [f"## {s.name} [{s.role}]", f"状态：{s.status} · {s.step_text()} · {s.elapsed():.0f}s"]
            if s.status in (WAITING, RUNNING):
                lines.append(f"正在做：{s.last_action or '（思考中）'}")
            elif s.answer:
                lines.append(s.answer[:MAX_BOARD_CHARS])
            if s.error:
                lines.append(f"错误：{s.error}")
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"

    def kill_all(self, reason="用户终止"):
        n = 0
        for s in self.active():
            if s.kill(reason):
                n += 1
        return n

    def wait(self, subs, timeout=None):
        """等一批子 Agent 结束。每 0.1 秒回一次 Python，Ctrl+C 才能马上生效。"""
        deadline = None if timeout is None else time.monotonic() + timeout
        for s in subs:
            while not s.done.is_set():
                if deadline is not None and time.monotonic() > deadline:
                    return False
                s.done.wait(0.1)
        return True


def format_report(s, limit=MAX_BOARD_CHARS):
    """交给主 Agent 的一段汇报。带上状态和步数，模型才知道该不该重派。"""
    head = f"# 子 Agent 汇报：{s.name}（{s.status}，{s.step_text()}，{s.elapsed():.0f}s）"
    if s.status == KILLED:
        body = s.stop_reason or "被终止"
    elif s.status == FAILED:
        body = f"执行出错：{s.error}"
    else:
        body = s.answer or "（没有文字汇报）"
    report = f"{head}\n{body}"
    if len(report) > limit:
        suffix = "…（汇报已截断）"
        return report[:limit - len(suffix)] + suffix
    return report
