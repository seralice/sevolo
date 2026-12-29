# 架构与运行机制

本文面向希望理解 Sevolo 内部实现的开发者和贡献者。模型在运行时阅读的精简源码地图位于 `sevolo/knowledge/architecture.md`（可用 `/guide architecture` 查看），本文提供更完整的模块说明与运行机制解释。

## 模块结构

```text
boot.py                 启动器：import 主程序之前先自检，起不来就用上一份已验证快照恢复
  └─ cli.py / repl.py   命令行入口；常驻底部输入框，Agent 在后台线程运行，可随时按 Esc 中断
       └─ agent.py      模型循环、消息配对、任务取消、工具调度
            ├─ kernel.py           每个 Agent 独立的工具、命令、事件注册与插件生命周期
            ├─ scopes.py           worker 文件范围、写入冲突和读取证据
            ├─ plugin_store.py     GitHub 下载、版本校验与持久启用记录
            ├─ bash.py             命令执行工具：Git Bash / pwsh，可中断，超时后结束整个进程树
            ├─ mcp.py              零依赖的 MCP 客户端（JSON-RPC 2.0 over Stdio）
            ├─ prompt.py           系统提示词组装：环境、已有工具、技能、手册索引、经验与项目说明
            ├─ skills.py           扫描 ~/.sevolo/skills 和 .sevolo/skills 下的 SKILL.md frontmatter
            ├─ extensions/         只读与命令审批策略、输出截断，兼容旧 compact 导入
            ├─ plan.py             计划模式的命令白名单检查
            ├─ packages/           官方包 providers、terminal、workspace、memory、compact、planning、swarm
            ├─ subagents.py        后台子 Agent 注册表：状态、轨迹、追加指示、终止、汇报回收
            ├─ snapshot.py         自举自救：任务前后快照 + 子进程自检 + 自动回滚
            ├─ session.py          会话落盘：每个会话一个 id，/resume 找回
            ├─ clipboard.py        Ctrl+V / Alt+V 读取剪贴板图片
            └─ ui.py / transcript.py  Rich 渲染、流式输出与全屏只读预览
```

核心入口总是 `boot.py`。它只依赖标准库（`snapshot` 延迟导入），保证即使 `agent.py` 或 `cli.py` 被改坏导致 import 失败，启动器仍有机会在导入主程序之前执行自检和快照恢复。

## 多协议适配与思考内容回传

对话历史统一存成内部格式，每种协议各写一个适配器（位于 `sevolo/packages/providers/`），负责请求转换和 usage 归一化（input / output / cache_read / cache_write）。所以中途用 `/api` 切换协议、用 `/model` 切换模型时，历史不会丢。

Anthropic 协议会手动设置 `cache_control` 断点：静态的系统提示词放在前面，动态内容放在后面。在开发过程中实测一个 14 步的长任务（逐个读 9 个源文件），整体缓存命中率 88%，后半程单步 97%～99%（该数据取决于模型与网关实现，仅供理解设计动机参考）。如果网关返回的 Anthropic `input_tokens` 已包含缓存部分，可在 `config.json` 中把 `anthropic_input_includes_cache` 设为 `true`，避免缓存命中率被算低。

### 思考内容的跨轮回传

模型接口返回思考流时，终端单行显示最新内容，结束后折叠为耗时和字数，正文按 Markdown 渲染，`/think` 可查看最近一次完整思考。

思考内容会随回复原样存进对话历史，下一轮回传给同协议、同模型：

- DeepSeek：带 tools 的请求必须回传 `reasoning_content`，否则返回 400。
- Anthropic：新模型默认开启思考，thinking 块（带 signature）要按原顺序回传。
- Responses：在 `store=false` 下回传带 `encrypted_content` 的 reasoning item。

换协议或换模型时不回传这些字段（签名和加密内容只对产生它的模型有效）。原样回传不改变请求前缀，不影响前缀缓存。上下文压缩时，保留下来的消息会去掉 Anthropic 的 thinking 块（因为签名绑定了被摘要替换掉的前文）。

子 Agent 和无人值守模式不做流式渲染，避免多个线程争抢同一个终端。部分网关会把整段回答放在一个 chunk 里返回，这种网关下看不到逐字输出效果，但解析和拼接走的是同一套代码。

## 工具文件读取与修改约束

文件工具（`read`、`write`、`edit`）在 `sevolo/file_tools.py` 中实现，用于减少模型凭猜测直接改代码的问题：

1. 推荐先用 Bash 的 `rg -n` 定位，再用 `read` 按行查看（`offset` 从 1 起，`limit` 为最多行数，按返回提示续读）。Shell 的 `cat` 输出不会登记为已读范围。
2. `edit` 只修改已读范围，支持单次 `old_string`/`new_string` 或 `edits` 数组批量替换。同一批替换基于同一份未修改原文匹配，任一项不唯一或区间重叠则整批取消。
3. `write` 可新建文件；覆盖已有文件前必须已读完整个文件。
4. 连续 `edit` 会保留已读范围并按替换长度调整位置，未读区域仍需重新 `read`。用 `write` 写入或文件被外部修改后，已读状态失效，需重新读取。
5. 修改成功后，UI 展示 unified diff（左列为旧行号，右列为新行号，红色 `-` 表示删除，绿色 `+` 表示新增）。
6. 仅处理工作目录内 1 MiB 以内的 UTF-8 文本。Plan 模式下文件工具仅开放 `read`。

Bash 始终保留完整能力，系统提示词会引导模型优先使用专用文件工具，但不会禁用 Bash 执行脚本。

## 流式中断与取消机制

在 Python 中直接向工作线程注入 `KeyboardInterrupt` 时，如果线程阻塞在网络或子进程的 C 调用里，异常无法及时送达。因此模型请求、命令子进程和 MCP 调用都改成了 0.1 秒一次的短超时等待：模型请求放到 daemon 线程里执行，外面循环 `join(0.1)`；子进程用 `communicate(timeout=0.1)`；MCP 用 `event.wait(0.1)`。这样无论在等待什么，都能在约 1 秒内响应中断。结束命令子进程时，Windows 上用 `taskkill /T` 结束整个进程树，不留残留子进程。

## MCP 客户端

`mcp.py` 不依赖第三方 MCP SDK：直接通过子进程标准输入输出管道收发 JSON-RPC 2.0 消息，完成 `initialize` 握手、`tools/list`、`tools/call`。请求按 id 登记，由后台读线程配对响应。多个 Server 的工具合并后交给模型，调用时按工具名路由；工具重名时加上 Server 前缀消歧。

## 会话与运行记录存储

### 会话文件

每次启动开一个新会话，存放在 `~/.sevolo/sessions/<id>/`：

```text
<id>/meta.json          创建/更新时间、目录、协议、模型、标题、消息条数、用量
<id>/messages.json      内部消息格式的完整历史（切换协议后仍能读取）
<id>/runtime.sqlite3    本地结构化运行事件记录
```

- 每步（模型回复、工具结果）结束后原子覆盖写入：先写 `.tmp` 再 `os.replace`，进程被杀死也不会留下半截 JSON。
- `/new`（兼容旧命令 `/clear`）返回欢迎页并**新建一个独立会话文件**，旧会话保留在磁盘上，可用 `/resume` 找回。这比在原文件上清空更不容易丢失历史。
- `/session` 查看当前会话的 id、路径、条数；`/resume` 用 ↑/↓ 或 W/S 选择会话，Enter 恢复并回放已保存的消息，Esc 取消；也可用 `/resume <序号|id 前缀>` 直接恢复。
- 新交互会话首轮成功后，后台用主模型额外请求一次标题（可能计费，仅取首条输入的前 600 个文字字符，不带图片或工具）。失败时沿用本地摘要。终端标题显示为 `sevolo: 会话标题`，空会话显示 `sevolo`。
- 恢复会话会带回对话历史、用量、上下文大小，以及当时使用的协议和模型；如果原会话是在别的目录打开的，会提示一句。

注意：**会话只保存对话与状态记录，不绑定 Shell 工作目录**。恢复会话后，Bash 仍然在**当前启动目录**执行（与 Claude Code 的 `--resume` 行为一致）。快速连按两次 Esc 只回退对话并把上一条真实用户输入放回编辑框，**不回滚项目文件**。

### 任务状态与运行事件

每次执行都会分配任务 ID，Swarm 子任务另外记录父 ID。交互里用 `/tasks`、`/events`、`/stats` 查看当前会话。也能在另一个终端里查询，无需模型密钥：

```powershell
sevolo tasks
sevolo stats --json
$run = (sevolo tasks --json | ConvertFrom-Json).result
$task = ($run.tasks | Where-Object { !$_.parent_id } | Select-Object -First 1).task_id
sevolo events --session $run.session_id --task $task --limit 50 --json
```

独立命令默认选择当前目录最近有运行记录的会话，可加 `--session 会话ID`。用 `--task 任务ID` 查询任务及其子任务，支持至少四位的唯一前缀。事件分页用返回的 `next_after` 配合下一次的 `--after`，每页上限 500 项。

- 状态涵盖等待、运行、成功、达到轮次上限、失败、取消、异常中断。自举检查失败会计入失败。检测到进程退出且任务锁已释放时，查询会补记中断，耗时计算到最后一条事件。用 `/resume` 恢复对话时，缺失的工具结果标为未知，不自动重放命令。
- `stats` 分别统计主任务和子任务 Token、派发、汇报、工具失败、权限拦截、模型及工具累计耗时。输入 Token 已含缓存部分。并行耗时可能重叠，请用任务的 `duration_ms` 查看实际历时。运行记录不覆盖后台标题生成、SDK 内部重试或外部计费。
- 本地 SQLite 记录保存在 `~/.sevolo/sessions/<会话ID>/runtime.sqlite3`，随会话保留。只存结构化事件，不复制指令、参数、输出、原始异常或凭证。无会话对象时仅保留最近 256 条内存事件。

## 模型自带开发手册

核心提示词和内置开发手册使用英文（模型默认用用户的语言回复）。`/system` 展示基础提示词和当前运行环境，区分当前工作目录、实际导入的 Sevolo 包路径、解释器和任务快照状态。

每次请求只在基础提示词中列出开发手册索引和读取命令。模型按需通过命令执行器读取单篇手册，避免把所有手册一次性塞进上下文。用户也可用 `/guide` 在本地查看。手册随 wheel 一起发布，共有 9 篇：

| 命令 | 内容 |
| --- | --- |
| `/guide architecture` | 源码地图与模块边界 |
| `/guide self-development` | 确认修改目标、保留已有改动、建立验证基线 |
| `/guide tool-development` | 选择工具、技能或扩展，判断项目和全局作用域 |
| `/guide sandbox` | 沙箱 Provider、交互式界面和权限管理 |
| `/guide bundles` | 编写多文件沙箱插件、锁定依赖与测试自举 |
| `/guide plugins` | 注册模型协议和界面，管理插件版本与持久授权 |
| `/guide runtime` | 查看任务状态、Swarm 派发和运行统计 |
| `/guide management` | 通过 JSON 管理命令配置 Sevolo 和使用插件 |
| `/guide verification` | 验证分级、失败处理和独立恢复 |
