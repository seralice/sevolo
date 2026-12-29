# 架构与运行机制

本文介绍 Sevolo（`main` 分支）的模块划分与内部运行机制。

## 模块结构

```text
boot.py                 启动器：import 主程序前先自检，失败时尝试用上一份已验证快照恢复
  └─ cli.py / repl.py   命令行入口；全屏常驻底部输入框，Agent 在后台线程运行，可 Esc 中断
       └─ agent.py      模型循环、事件总线（钩子）、扩展加载、工具分发（bash / MCP / swarm）
            ├─ providers.py   内部消息格式 ↔ OpenAI Chat / OpenAI Responses / Anthropic Messages
            ├─ bash.py        唯一的内置本地工具：Git Bash / bash，可中断，超时结束进程树
            ├─ mcp.py         零依赖 MCP 客户端（JSON-RPC 2.0 over Stdio）
            ├─ prompt.py      系统提示词组装：环境、自研脚本清单、Skills、手册索引、经验与项目说明
            ├─ skills.py      扫描两级 skills 目录的 SKILL.md frontmatter
            ├─ plan.py        计划模式下的 bash 只读命令白名单检查
            ├─ extensions/    内置扩展：危险命令确认、输出截断（4000 字符）、上下文压缩
            ├─ swarm.py       Swarm 模式：派发子 Agent 的 4 个工具（swarm / status / send / kill）
            ├─ subagents.py   后台子 Agent 注册表：状态、轨迹、收件箱、终止、汇报回收
            ├─ snapshot.py    自举自救：任务前后快照 + 子进程自检 + 自动回滚
            ├─ session.py     会话落盘：每个会话独立 id，原子写入，/resume 恢复
            ├─ clipboard.py   Alt+V / Ctrl+V 读取剪贴板图片
            └─ ui.py / tool_view.py / transcript.py  Rich 渲染、工具摘要配对与只读预览
```

`pyproject.toml` 中的命令行入口 `sevolo` 指向 `sevolo.boot:main`。`boot.py` 只依赖标准库，确保 `agent.py` 等模块因修改出错导致 import 崩溃时，启动器仍能在导入它们之前执行自检并恢复快照。

## 工具集与消息配对

`Agent.tool_specs()` 返回给模型的工具列表：

- 基础只有 `[BASH_TOOL]` 加上从 MCP 服务器发现的工具。
- 开启 `/swarm on` 且当前不是子 Agent 时，额外加入 `swarm`、`agent_status`、`agent_send`、`agent_kill` 四个工具。
- `main` 分支没有内置的 `read` / `write` / `edit` 工具，文件读写和搜索均通过 `bash` 执行。

每一轮工具调用结束后，所有 `tool_call_id` 都会配对对应的 `tool` 结果消息写入历史后再发下一次模型请求，保证协议要求的调用-结果配对完整性。

## 多协议适配与思考内容回传

`providers.py` 把统一的内部消息格式转换为各协议的请求体，并把 usage 归一化为 `input` / `output` / `cache_read` / `cache_write`。因此交互中用 `/api` 切换协议或用 `/model` 切换模型时，对话历史可以无缝继续。

Anthropic 协议适配器手动设置 `cache_control` 缓存断点（静态系统提示词在前、动态内容在后）。开发过程中实测一个 14 步长任务（逐个读取 9 个源文件）整体缓存命中率 88%、后半程单步 97%～99%（具体命中率取决于网关和模型实现）。

模型返回的思考内容会随回复存入对话历史，并在下一轮回传给**同协议、同模型**：

- DeepSeek：带 tools 的请求必须回传 `reasoning_content`，否则服务端返回 400。
- Anthropic：thinking 块（带 signature）按原顺序回传。
- OpenAI Responses：`store=false` 时回传带 `encrypted_content` 的 reasoning item。

切换协议或模型时不回传这些专有字段。上下文压缩时，保留消息中的 Anthropic thinking 块会被去掉（其签名绑定的前文已被摘要替换）。子 Agent 和无人值守模式关闭流式渲染，避免多线程抢同一个终端输出。

## 可中断机制

直接向 Python 工作线程注入 `KeyboardInterrupt` 无法打断阻塞在 C 层的网络或子进程调用。为此：

- 模型请求放在 daemon 线程中执行，主循环以 `join(0.1)` 轮询。
- Bash 子进程用 `communicate(timeout=0.1)` 循环等待。
- MCP 请求用 `event.wait(0.1)` 等待响应。

因此按 Esc 或 Ctrl+C 中断时，无论当前在等模型、命令还是 MCP，都能在约 1 秒内响应。

## 会话持久化

每次启动创建一个新会话目录 `~/.sevolo/sessions/<id>/`：

- `meta.json`：创建/更新时间、工作目录、协议、模型、标题、消息条数、用量。
- `messages.json`：完整内部格式对话历史。

每条助手回复或工具结果写入后，先写 `.tmp` 再 `os.replace` 原子覆盖。`/clear` 会新建一个会话 id 并清空当前显示与上下文，旧会话文件完整保留在磁盘上，可用 `/resume` 找回。`/resume` 不带参数列出最近会话，支持 `/resume <序号|id 前缀>`；若 id 前缀匹配到多个会话会列出候选。会话标题取首条用户消息的前 40 个字符（图片块显示为 `[图片]`）。

注意：会话只记录对话历史，不记录 Shell 当前目录状态。恢复会话后，Bash 依然在**当前启动目录**执行（与 Claude Code `--resume` 一致）。

## 内置开发手册

核心提示词和随包发布的开发手册（`sevolo/knowledge/*.md`）使用英文，模型默认用用户的语言回复。系统提示词中只包含手册索引和读取命令，模型按需用 Bash 读取单篇，用户也可以用 `/guide` 本地查看。

`main` 分支共内置 4 篇手册：

| 命令 | 内容 |
| --- | --- |
| `/guide architecture` | 源码地图与模块职责边界 |
| `/guide self-development` | 修改自身源码前确认目标仓库、保护未提交改动 |
| `/guide tool-development` | 选择写脚本、Skill 还是钩子扩展，判断全局或项目作用域 |
| `/guide verification` | 验证基线、分级测试、自检、快照恢复和重启要求 |

`/system` 可查看当前实际生效的系统提示词和运行环境信息（当前工作目录、实际导入的 `sevolo` 包路径、Python 解释器路径、快照状态等）。