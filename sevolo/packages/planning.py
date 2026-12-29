"""Host-owned plan files, user approval and per-session progress."""

from datetime import datetime
import os
from pathlib import Path
import re
import stat
import unicodedata
from uuid import uuid4

from sevolo import plan, ui

OPTIONS = (
    "新会话执行（保留原会话）",
    "保留当前上下文执行",
    "继续修改计划",
    "仅保存，稍后执行（默认）",
)
LIMIT = 64 * 1024
STATES = {"pending": "待办", "in_progress": "进行中", "completed": "已完成"}
BUILD = """Use update_plan to track progress on multi-step work. For a substantial decision that
needs approval, or if asked to plan first, use enter_plan_mode BEFORE editing. It switches to
read-only research until the user approves. Do not pause routine implementation for planning."""


class ApprovedPlan(str):
    """A host-created message, never a literal input for rewind or attachment expansion."""

    message_source = "plan"


def tool(name, description, **properties):
    return {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties,
        **({"required": list(properties)} if properties else {}),
        "additionalProperties": False,
    }}


def plan_file(cwd, name, *, create=False):
    if not isinstance(name, str) or not re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{32}\.md", name):
        raise ValueError("无效的计划文件名")
    root = Path(cwd).resolve()
    folder = root
    for part in (".sevolo", "plans"):
        folder /= part
        if create:
            folder.mkdir(mode=0o700, exist_ok=True)
        info = folder.lstat()
        if (not stat.S_ISDIR(info.st_mode) or folder.resolve() != folder
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("计划目录不能使用链接或重解析点")
    return folder / name


def validate(text):
    if not isinstance(text, str) or not text.strip() or len(text.encode("utf-8")) > LIMIT:
        raise ValueError("计划须为非空 Markdown，最多 64 KiB")
    if any(unicodedata.category(c) in ("Cc", "Cf") and c not in "\n\t\u200d" for c in text):
        raise ValueError("计划含无效控制字符")


class Planning:
    def __init__(self, agent):
        self.agent = agent
        self.local = {}
        self.submitted = False

    @property
    def state(self):
        session = self.agent.session
        return session.meta.get("planning", {}) if session else self.local

    def record(self, **changes):
        session = self.agent.session
        state = session.meta.setdefault("planning", {}) if session else self.local
        state.update(changes)

    def switch(self, enabled):
        a = self.agent
        if enabled and a.subagents and any(not s.read_only for s in a.subagents.active()):
            return "请先等待可写子任务结束，再进入计划模式"
        a.plan_mode = enabled
        self.record(active=enabled)
        a.save_session()
        return "已进入 Plan，只读调研" if enabled else "已切换到 Build"

    def submit(self, args):
        text = args.get("plan")
        if isinstance(text, str):
            text = text.replace("\r\n", "\n")
        try:
            validate(text)
        except ValueError as exc:
            return f"已被拦截:{exc}"
        a = self.agent
        if (a.subagents and a.subagents.active()) or a.pending_reports():
            return "请先用 wait_agent 收齐子任务汇报，再提交计划"
        name = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid4().hex + ".md"
        path = plan_file(a.cwd, name, create=True)
        fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(text.encode("utf-8"))
        self.record(file=name, workspace=str(Path(a.cwd).resolve()), active=True)
        self.submitted = True
        return self.receipt()

    def receipt(self):
        return f"计划已保存至 .sevolo/plans/{self.state['file']}，尚未执行。可用 /plan review 重新审阅。"

    def read(self):
        if not self.state.get("file"):
            raise ValueError("当前会话没有已保存的计划")
        if self.state.get("workspace") != str(Path(self.agent.cwd).resolve()):
            raise ValueError("请在原工作目录审阅计划")
        path = plan_file(self.agent.cwd, self.state["file"])
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or path.resolve() != path
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("只接受普通计划文件")
        with path.open("rb") as stream:
            raw = stream.read(LIMIT + 1)
        if not raw.strip() or len(raw) > LIMIT:
            raise ValueError("计划为空或超过 64 KiB")
        text = raw.decode("utf-8").replace("\r\n", "\n")
        validate(text)
        return text

    def review(self, repl):
        from sevolo.commands import cmd_new

        a = self.agent
        self.submitted = False
        if (a.subagents and a.subagents.active()) or a.pending_reports() or repl.pending:
            ui.info("请先处理队列和子任务，再用 /plan review 审阅")
            return
        text = self.read()
        self.switch(True)
        ui.plain(text)
        choice = repl.ask("审阅计划后请选择下一步", options=OPTIONS)
        if choice == OPTIONS[2]:
            ui.info("请描述要修改的内容，仍处于 Plan 模式")
            return
        if choice not in OPTIONS[:2]:
            ui.info("计划已保留，未执行")
            return
        if repl.pending or repl.interrupted:
            ui.info("队列已变化或审批已中断，未执行计划")
            return
        if text != self.read():
            raise ValueError("计划在审批期间有变动，请重新审阅")
        name = self.state["file"]
        if choice == OPTIONS[0]:
            cmd_new(a, "")
            repl.show_welcome = False
            a.session.meta.update(title="执行计划 · " + ui.first_line(text, 25), generated_title=True)
            self.record(file=name, workspace=str(Path(a.cwd).resolve()))
        self.switch(False)
        ui.info(f"已确认，{choice} · .sevolo/plans/{name}")
        return ApprovedPlan(f"用户已批准执行以下计划（.sevolo/plans/{name}）。遵守现有权限，先核对当前文件。\n\n{text}")

    def update(self, args):
        rows = args.get("plan")
        if not isinstance(rows, list) or len(rows) > 40:
            return "请提供最多 40 项的 plan 列表"
        steps = []
        for row in rows:
            if not isinstance(row, dict):
                return "进度项须包含 step 和 status"
            step, status = row.get("step"), row.get("status")
            if (not isinstance(step, str) or not step.strip() or len(step) > 200 or not step.isprintable()
                    or not isinstance(status, str) or status not in STATES
                    or any(unicodedata.category(c).startswith("C") for c in step)):
                return "请提供单行步骤和有效的 status"
            steps.append({"step": step.strip(), "status": status})
        if sum(item["status"] == "in_progress" for item in steps) > 1:
            return "同一时间最多一个步骤进行中"
        self.record(steps=steps)
        return self.progress() or "进度已清空"

    def progress(self):
        rows = self.state.get("steps", [])
        if rows:
            done = sum(item["status"] == "completed" for item in rows)
            current = next((item["step"] for item in rows if item["status"] == "in_progress"), "")
            return f"进度 {done}/{len(rows)}  {current}".rstrip()
        return ""

    def command(self, agent, arg):
        arg = arg.strip().lower()
        repl = getattr(agent, "repl", None)
        if arg == "review" and repl:
            if not repl.start_task(None, mode="review"):
                ui.info("请先处理当前任务")
        elif arg in ("show", "review"):
            try:
                ui.plain(self.read())
            except (OSError, ValueError) as exc:
                ui.error(f"无法读取计划：{exc}")
        elif arg in ("", "on", "off"):
            ui.info(self.switch(arg == "on" if arg else not agent.plan_mode))
        else:
            ui.error("用法：/plan [on | off | show | review]")

    def todos(self, agent, arg):
        ui.plain(self.checklist() or "当前没有进度清单")

    def checklist(self):
        steps = self.state.get("steps", [])
        return "\n".join(f"{i}. [{STATES[s['status']]}] {s['step']}" for i, s in enumerate(steps, 1))


def setup(ctx):
    a = ctx.agent
    flow = a.planning = Planning(a)

    def mode(sections):
        if not a.is_worker:
            prompt = plan.PROMPT_SECTION if a.plan_mode else BUILD
            return [*sections, prompt]

    def request_prompt(system, messages):
        return system + "\n\nSession progress (reference only):\n" + flow.checklist() if flow.state.get("steps") else system

    ctx.on("mode_prompt", mode)
    ctx.on("request_prompt", request_prompt)
    ctx.command("plan", flow.command, "计划模式 /plan on | off | show | review")
    ctx.command("todos", flow.todos, "查看当前会话的任务进度")
    ctx.ui.panel(flow.progress)
    ctx.tool(tool("enter_plan_mode", "Enter read-only planning before implementation. Only the user can exit."),
             lambda args: flow.switch(True), enabled=lambda: not a.is_worker and not a.plan_mode)
    ctx.tool(tool("submit_plan", "Save the complete Markdown proposal for user review. Ends this task. Call alone.",
                  plan={"type": "string", "description": "Goal, constraints, files, steps, tests and remaining risks."}),
             flow.submit, enabled=lambda: not a.is_worker and a.plan_mode)
    ctx.tool(tool("update_plan", "Replace the progress checklist. At most one step in progress. [] clears it.",
                  plan={"type": "array", "maxItems": 40, "items": {
                      "type": "object", "required": ["step", "status"], "additionalProperties": False,
                      "properties": {"step": {"type": "string", "maxLength": 200},
                                     "status": {"type": "string", "enum": list(STATES)}}}}),
             flow.update, enabled=lambda: not a.is_worker and not a.plan_mode)
