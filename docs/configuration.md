# 配置参考

本文列出 Sevolo 的配置文件、环境变量、MCP、外部记忆兼容、Skills 和平台相关的详细行为。

## 配置位置与优先级

配置优先级：**环境变量 > `~/.sevolo/config.json` > 默认值**。

目录约定（与 Pi 的两级结构一致）：

- 全局配置与数据：`~/.sevolo/`（Windows 下为 `%USERPROFILE%\.sevolo\`）
- 项目级数据：当前启动目录下的 `.sevolo/`（工具、技能、包、计划、归档和经验）

常用环境变量：

| 环境变量 | 对应配置字段 / 作用 | 说明 |
| --- | --- | --- |
| `SEVOLO_API` | `api` | 模型接口协议：`chat`、`responses`、`anthropic`，或已启用的插件协议名 |
| `SEVOLO_MODEL` | `model` | 模型名称 |
| `SEVOLO_BASE_URL` | `base_url` | API 接口地址（网关地址） |
| `SEVOLO_API_KEY` | `api_key` | API 密钥 |
| `SEVOLO_EFFORT` | `effort` | 思考强度：`none` / `low` / `medium` / `high` / `xhigh` / `max` |
| `SEVOLO_UI` | `ui` | 交互前端名称（默认终端或已启用的界面插件） |
| `SEVOLO_SAFE_MODE` | `safe_mode` | 设为 `1`/`true` 开启安全模式，`0`/`false` 关闭 |
| `SEVOLO_BASH` | 命令执行器路径 | 显式指定 Bash 或 PowerShell 可执行文件路径，优先级最高 |
| `SEVOLO_MAX_CONTEXT` | 上下文压缩阈值 | 默认 `272000`（token），控制何时尝试压缩较早历史 |
| `SEVOLO_SANDBOX` | 插件沙箱后端 | 默认自动选择平台原生沙箱，可设为 `docker` |

环境变量优先于 `config.json` 中的同名字段。修改配置后可用 `sevolo doctor` 做离线检查（不展示密钥、不调用模型）。

## 配置向导与密钥处理

交互终端首次运行 `sevolo`，若缺少 API key，会进入配置向导；也可以随时运行 `sevolo init` 修改协议、模型和接口地址。密钥隐藏输入，默认不保存明文；环境变量里的密钥不会复制到配置文件。首次启动时输入但不保存的密钥仅供本进程使用。向导不会联网验证，取消不会修改配置，已有的 MCP 等其他字段会保留。脚本或管道缺少密钥时直接报错，不会停下来等待输入。

`sevolo doctor` 检查 Python、依赖、命令执行器和配置是否存在。通过只代表本地检查通过，不能证明网关或模型连接成功。

### 思考强度映射

思考强度可在交互模式里用 `/effort <档位>` 随时调整，`/effort default` 恢复为不发送该参数（用模型默认值）。各协议自动映射：

- `chat`：发送 `reasoning_effort`
- `responses`：发送 `reasoning.effort`
- `anthropic`：发送 `output_config.effort`（Anthropic 新模型关不掉思考，`none` 按 `low` 发送）

网关或模型不认识这个参数（返回 400 / 422）时，自动去掉它重发一次并提示，之后按模型默认值继续。

## MCP 服务器

MCP Server 配置在 `~/.sevolo/config.json` 的 `mcp_servers` 字段中（仓库自带一个示范 Server，提供 `calculate`、`get_system_time` 两个工具）：

```json
{
  "mcp_servers": {
    "demo": {
      "command": "python",
      "args": ["-m", "sevolo.demo_server"],
      "plan_tools": ["get_system_time"]
    }
  }
}
```

计划模式下，主 Agent 可使用每个服务的 `plan_tools` 列表中明确允许的工具。比如在搜索服务的配置中添加 `"plan_tools": ["search", "fetch_page"]`，使用服务原始工具名；不同服务下的同名工具仍分别授权。省略 `plan_tools` 表示该服务仅在 Build 中可用。只列出你信任的只读查询：工具描述和服务自报的只读标记不能授予权限，宿主也无法保证服务端没有副作用。只读子任务和限定路径的 worker 不继承这项授权。

## Windows 下的命令执行器

在 PowerShell 7 中输入 `sevolo` 即可启动。AI 使用的 `bash` 工具优先选择 Git for Windows 自带的 Git Bash，未找到时使用 `pwsh.exe`。不调用 System32 下的 WSL 启动器。用 `sevolo doctor` 核对实际路径。已设置的 `SEVOLO_BASH` 优先级最高，指定路径不可用时请在 PowerShell 里用 `Remove-Item Env:SEVOLO_BASH` 恢复自动选择。

工具名称保持 `bash`，系统提示、工具说明、内置手册和自检会采用实际执行器的语法。选定执行器后，命令出错不会切到另一种 Shell 重试。`pwsh` 使用无配置文件（`-NoProfile`）、非交互模式。计划模式和限定写入范围的子任务只允许一小组单条只读命令。已有的 `.sh` Bash 脚本仍依赖 Bash 执行环境。

## Windows 沙箱补充说明

Windows 上 API 2 默认使用 AppContainer，无需 Docker。每次调用新建 Python 目录与 AppContainer 配置文件，仅给该容器授予运行目录读取和执行权限。宿主用白名单构造环境，挂起启动进程，加入限制为一个进程的 Job Object 后才恢复。初始化失败即拒绝执行。用 `sevolo sandbox --json` 检查；设置 `$env:SEVOLO_SANDBOX = 'docker'` 可显式选择容器，删除该变量可恢复默认。

项目文件通过宿主逐项授权，Windows 文件代理拒绝重解析点、硬链接和设备名。系统 ACL 已向应用开放的文件可能仍可见。不要将机密放在公共可读位置、工具参数或不受信任的 Provider 上下文中。

## 外部自动记忆兼容（只读）

Claude Code 和 Codex 的自动记忆均默认关闭，通过两个独立开关控制，`/memory` 会分别显示状态和已启用的目录。斜杠命令只影响当前进程，长期设置请在 `~/.sevolo/config.json` 合并以下字段：

```json
{
  "claude_auto_memory": false,
  "codex_auto_memory": true,
  "codex_memory_version": "auto"
}
```

旧字段 `external_memory` 不会启用任何自动记忆。两种自动记忆开启后，选中的内容会作为上下文发送给当前模型；关闭后从下一轮停止注入，既有对话和已运行的任务不受影响。需要干净上下文时可使用 `/new`。此开关只控制自动加载，不限制用户主动要求的文件访问或其他扩展。

### Codex 自动记忆

- 目录基于 `CODEX_HOME`（默认 `~/.codex`）。`codex_memory_version` 为 `auto` 时先查 `memories/`，没有可用的非空索引或摘要时再查 `memories_v2/`。两套目录并存时只选一套，也可设为 `v1` 或 `v2` 指定。Sevolo 不解析 Codex 的配置文件。
- 只读加载 `memory_summary.md` 的 User preferences 段（最多 1200 字符）。项目经验按当前任务关键词检索 `MEMORY.md` 的 Task Group 或摘要中引用的 `rollout_summaries/*.md`。要求记录中的绝对 `cwd` 能归入当前工作树。缺少路径、混合项目、无法识别的格式会跳过。每轮最多 3 条项目经验，每条最多 1200 字符。
- 只检查摘要前 32000 字符、登记表前 512000 字符和最多 12 份匹配的摘要文件。不导入整个用户画像，不读取原始会话、`raw_memories.md` 或数据库，不写回 Codex。

### Claude Code 自动记忆

- 开启后，Sevolo 尝试只读访问当前仓库对应的 `~/.claude/projects/<项目目录名>/memory/`。支持 `CLAUDE_CONFIG_DIR`，也支持与它一起设置的 `CLAUDE_CODE_PROJECT_DIR_NAME`。不会遍历其他项目或导入会话记录。
- 每次读取 `MEMORY.md` 的前 200 行（最多 6000 字符）。按任务关键词匹配索引描述和文件名，最多再读取同目录 3 篇主题，每篇最多 1200 字符。不跟随文件链接或索引中的跨目录路径，不写回 Claude Code。
- 路径推算可能不适用于长路径或自定义存储位置。若 `/memory` 显示的目录不对，请在 `~/.sevolo/config.json` 中为主工作树指定实际路径，例如 `"claude_memory_dirs": {"/home/me/repo": "/home/me/custom-memory"}`。Windows 路径键使用正斜杠。不会采用仓库内的 Claude 设置重定向读取位置。

## 上下文、压缩与 Swarm 参数

| 配置字段（`~/.sevolo/config.json`） | 默认值 | 说明 |
| --- | --- | --- |
| `context_windows` | 无 | 如 `{"my-model": 128000}`，状态栏据此显示上下文占比；未配置时只显示 token 用量 |
| `compress_tool_history` | `false` | 开启后，仅缩短发送给模型的较早成功工具结果，保留最近两轮工具输出和本地会话记录。可能降低前缀缓存命中率 |
| `swarm_roles` | 见下 | 配置各子 Agent 角色的默认轮数上限与可选 `model` 覆盖 |
| `swarm_legacy_tools` | `false` | 兼容依赖旧批量派发接口的自定义提示，额外开放 `swarm`、`agent_send`、`agent_kill` |

`swarm_roles` 示例（缺省模型继承主模型，模型覆盖值沿用同一服务端和凭证）：

```json
{
  "swarm_roles": {
    "explorer": {"max_turns": 10},
    "worker": {"max_turns": 30},
    "reviewer": {"max_turns": 12},
    "verifier": {"max_turns": 15}
  }
}
```

子任务轮数不超过主任务的轮数上限。旧配置项 `swarm_max_tokens` 已失效，可以删除：CLI 记录 Token 用量，但不会因累计 Token 数停止单 Agent 或 Swarm 任务。累计用量预算限制仅在评测脚本（如 `eval/swe_bench_pro_v2/budget.py`）中实现。

## Skills（技能）

一个 skill 是 `<目录>/<名字>/SKILL.md`：开头是 `---` 包起来的 YAML frontmatter，至少有 `name` 和 `description`，后面是正文。全局的放 `~/.sevolo/skills/`，项目的放当前目录的 `.sevolo/skills/`，同名时项目的生效。

```markdown
---
name: release
description: 打版本号、改 CHANGELOG、发测试包
---
# 步骤
1. 更新 pyproject.toml 中的版本号
...
```

系统提示词里只列每个 skill 的 name、description 和 SKILL.md 路径，正文不加载。模型判断任务和某个描述相符时，再用 Bash 读取那个文件。格式不对（没有 frontmatter、缺 name 或 description）的文件跳过并打一行警告，不影响运行。

## 命令审批的细节

交互式 Build 中，模型调用 `bash` 时默认选中拒绝。↑↓ 选择后按 Enter，Esc 或 Ctrl+C 拒绝。审批期间保留输入草稿和光标。可仅允许本次，也可在符合条件时选择 Don't ask（本会话不再询问）。界面会显示本次授权的规则，例如：

- `git status *`：包括 `git status`、`git status --short src` 等普通状态查询。
- `git push *`：可跨远端名和分支复用，例如 `git push origin feature/doc`。仅在接受这个范围时选择。

星号仅代表受限的字面参数。强推（`git push --force`）、删除、未知选项、重定向、复合命令、变量、引用、命令替换、`sudo` 等只能逐次审批。规则仅保存在当前 Agent 的当前会话中，切换、恢复或新建会话后失效，不写入插件授权记录，也不写入磁盘。管道输入不会当作同意；没有终端时只放行满足只读规则的命令。Plan 与限定路径的子任务先执行只读检查，已有授权也不能放行被禁止的操作。文件工具和 MCP 有各自的权限边界，命令审批不覆盖它们。

## 从 DevAgent 迁移

旧目录不会被自动移动或删除。首次切换时，请按需迁移：

1. 将 `~/.devagent/config.json` 复制到 `~/.sevolo/config.json`。若新文件已经存在，手动合并需要的字段。将环境变量前缀 `DEVAGENT_` 改为 `SEVOLO_`。
2. 全局数据从 `~/.devagent/` 迁往 `~/.sevolo/`，项目数据从项目中的 `.devagent/` 迁往 `.sevolo/`。按需复制工具、技能、扩展和会话，检查脚本里的旧路径、扩展的 Python 导入和 MCP 启动命令。
3. 保留旧快照在原目录。旧包名与新包名不同，不能混用快照。首次正常启动会建立 Sevolo 的已验证快照。
