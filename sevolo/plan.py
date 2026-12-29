"""计划模式：只接受字面参数，对每段命令分别检查。"""
import re
import shlex

from sevolo import bash

# 允许的简单命令（只看每段的第一条命令）
SIMPLE_COMMANDS = {"ls", "cat", "head", "tail", "grep", "rg", "find", "wc", "pwd"}
# git 只允许这几个只读子命令
GIT_SUBCOMMANDS = {"status", "diff", "log", "show"}
GIT_FLAGS = {
    "-s", "-b", "-sb", "-bs", "--short", "--branch", "--porcelain", "--porcelain=v1",
    "--porcelain=v2", "--stat", "--cached", "--staged", "--name-only", "--name-status",
    "--summary", "--oneline", "--no-color", "--no-patch", "--no-ext-diff", "--no-textconv",
    "--no-renames", "--graph", "--all", "--decorate", "-p", "-U0", "-n", "--",
}
# 这些参数会执行外部程序或写文件，精确匹配（取 = 前面那段再比）
FORBIDDEN_ARGS = {
    "find": {"-exec", "-execdir", "-ok", "-okdir", "-delete",
             "-fls", "-fprint", "-fprint0", "-fprintf"},
    # rg 的 --pre 每处理一个文件都先跑一次外部程序
    "rg": {"--pre", "--pre-glob", "--hostname-bin", "--search-zip"},
}


def allowed_summary():
    if bash.POWERSHELL:
        return "Get-Location, Get-ChildItem, Get-Content -LiteralPath 'path' -Raw, git status, git diff, git log, git show"
    names = "、".join(sorted(SIMPLE_COMMANDS))
    return f"{names}，以及 {' / '.join('git ' + s for s in sorted(GIT_SUBCOMMANDS))}"


def _segments(line):
    """Split only at unquoted operators. Reject expansions before shlex removes quotes."""
    start = i = 0
    quote = None
    while i < len(line):
        c = line[i]
        if quote == "'":
            if c == "'":
                quote = None
        elif c == "\\":
            i += 1
        elif c in "$`":
            raise ValueError("不允许命令或变量展开")
        elif quote:
            if c == quote:
                quote = None
        elif c in "'\"":
            quote = c
        elif c in "<>(){}*?[]#~":
            raise ValueError("不允许重定向、括号、注释或通配展开")
        elif c in "|&;":
            yield line[start:i]
            if line[i:i + 2] in ("|&", "||", "&&"):
                i += 1
            start = i + 1
        i += 1
    yield line[start:]


def _check_segment(segment):
    """segment 是一段命令的 token 列表。不合规返回原因，合规返回 None。"""
    shown = " ".join(segment)
    name = segment[0]
    if name == "git":
        if len(segment) < 2 or segment[1] not in GIT_SUBCOMMANDS:
            return f"`{shown}` 里的 git 子命令不是只读的"
        args = segment[2:]
    elif name in SIMPLE_COMMANDS:
        args = segment[1:]
    else:
        return f"`{name}` 不在计划模式的白名单里"
    for arg in args:
        if name == "git" and arg.startswith("-") and arg not in GIT_FLAGS and not re.fullmatch(r"-n[0-9]+", arg):
            return "不允许此 Git 参数"
        if name == "rg" and re.match(r"^-[^-]*z", arg):
            return "不允许启动解压程序"
        if arg.split("=", 1)[0] in FORBIDDEN_ARGS.get(name, ()):
            return f"`{shown}` 里的 {arg} 会执行外部命令或写文件"
    return None


def _check_line(line):
    try:
        for part in _segments(line):
            words = shlex.split(part, comments=False)
            if not words:
                return "命令片段为空"
            reason = _check_segment(words)
            if reason:
                return reason
    except ValueError as exc:
        return f"无法解析只读命令（{exc}）"


def _powershell_readonly(command):
    # A separate positive grammar. PowerShell quoting and interpolation differ from shlex.
    if re.fullmatch(r"(?:pwd|Get-Location|ls|Get-ChildItem|git (?:status|diff|log|show))", command, re.I | re.ASCII):
        return True
    if command.startswith("[Console]::Write((Get-Content -LiteralPath ") and command.endswith(" -Raw))"):
        command = command[len("[Console]::Write(("):-2]
    match = re.fullmatch(
        r"(?:Get-Content -LiteralPath|Get-ChildItem -LiteralPath|cat|ls) "
        r"'((?:[^'\r\n]|'')+)'(?: -Raw)?", command, re.I | re.ASCII
    )
    if not match:
        return False
    path = match[1].replace("''", "'")
    return all(ch.isprintable() and ch not in "‘’‚‛`" for ch in path) and ":" not in re.sub(r"^[A-Za-z]:/", "", path)


def violation(command):
    """命令能执行返回 None，否则返回拦截原因（作为工具结果交给模型）。"""
    if not isinstance(command, str) or not command.strip():
        return "命令为空"
    if any(not c.isprintable() and c != "\t" for c in command):
        return "只允许单行只读命令"
    if bash.POWERSHELL:
        if _powershell_readonly((command or "").strip()):
            return None
        return "当前 PowerShell 只读模式只允许单条命令：" + allowed_summary()
    reason = _check_line(command)
    if reason:
        return f"{reason}。计划模式只允许只读命令：{allowed_summary()}"


PROMPT_SECTION = """# 当前是计划模式（只调研，不改文件）
用户开启了计划模式，这次你只能调研，不能修改任何东西。可用已获准的 MCP 查询工具：
- bash 只能执行只读命令：ls、cat、head、tail、grep、rg、find、wc、pwd，以及 git status / git diff / git log / git show。
  其他命令会被拦截；重定向（> >> < <<）、命令替换（$(...) 和反引号）、进程替换（<(...)）也会被拦截；
  find 的 -exec / -delete、rg 的 --pre、git 的 --ext-diff / --textconv 这类会执行外部程序的参数同样会被拦截。
- 不要创建、修改、删除任何文件，不要提交、不要推送到远端。要改动的地方先写进计划。
- 调研尽量做全：读关键文件、看 git 历史和现状、确认调用关系，再下结论。
- 最后输出一份编号的实施计划：每一步写清改哪个文件、具体改什么、怎么验证；
  后面列出你的假设、风险和需要用户确认的选择。用户执行 /plan off 之后你再动手。"""


if bash.POWERSHELL:
    PROMPT_SECTION = (
        "Plan mode is read-only. Use read for files and approved MCP tools for research. The bash tool accepts only single literal "
        "PowerShell commands from this list: " + allowed_summary() +
        ". Do not modify files or run scripts. Return a numbered plan and validation steps."
    )
