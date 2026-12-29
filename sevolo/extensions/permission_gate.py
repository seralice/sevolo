"""Session-local command approvals. Only a positive literal grammar can issue a rule."""

import re
import sys

from sevolo import bash, plan, ui

_STATUS = {"-s", "--short", "-b", "--branch", "-sb", "-bs", "--porcelain", "--porcelain=v1",
           "--porcelain=v2", "-uno", "-uall", "--untracked-files=no", "--untracked-files=all"}
_PUSH = {"-u", "--set-upstream", "--dry-run", "-n", "--verbose", "-v", "--porcelain"}
_WORD = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
_PATH = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9_./-]*")


def rule_for(command):
    # No shell parsing or normalization: Bash and pwsh must agree on every token.
    if not re.fullmatch(r"[A-Za-z0-9_./= -]+", command):
        return None
    words = command.split()
    if len(words) < 2 or words[0] != "git":
        return None
    verb, args = words[1], words[2:]
    if verb == "status" and all(arg in _STATUS or _PATH.fullmatch(arg) for arg in args):
        return "git status *"
    if verb == "push":
        refs = [arg for arg in args if arg not in _PUSH]
        if len(refs) <= 2 and (not refs or _WORD.fullmatch(refs[0])) and (
            len(refs) < 2 or _PATH.fullmatch(refs[1])
        ):
            return "git push *"
    return None


def check(_, call, *, rules=None):
    if call.get("name", "bash") != "bash":
        return
    command = call["args"]["command"]
    rule = rule_for(command) if rules is not None else None
    if rule and rule in rules:
        return
    answer = ui.confirm(f"执行命令 {command!r}？", rule=rule)
    if rule and answer == "session":
        rules.add(rule)
    elif answer is not True:
        return "用户拒绝执行该命令"


def setup(ctx):
    agent = ctx.agent
    rules = set()
    session = agent.session

    def approve(value, call):
        nonlocal session
        if session is not agent.session:
            session = agent.session
            rules.clear()
        if call["name"] != "bash":
            return
        # Read-only roles already passed the mandatory grammar. Unattended tasks
        # may use the same subset, but never consume a line of piped input as consent.
        if agent.plan_mode or agent.write_paths:
            return
        if not agent.interactive and not sys.stdin.isatty() and not plan.violation(call["args"]["command"]):
            return
        return check(value, call, rules=rules if agent.interactive else None)

    ctx.on("tool_call", approve)
