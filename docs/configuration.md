# 配置参考

本文列出 Sevolo（`main` 分支）的配置文件、环境变量和平台相关设置。

## 配置文件与环境变量

配置优先级：**环境变量 > `~/.sevolo/config.json` > 默认值**。

`config.json` 支持的通用字段及对应环境变量：

| 配置字段 | 环境变量 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `api` | `SEVOLO_API` | `chat` | 模型接口协议：`chat`（OpenAI Chat Completions）、`responses`（OpenAI Responses）、`anthropic`（Anthropic Messages） |
| `model` | `SEVOLO_MODEL` | `gpt-4o-mini` | 模型名称 |
| `base_url` | `SEVOLO_BASE_URL` | `null`（SDK 默认地址） | 网关或自建代理地址 |
| `api_key` | `SEVOLO_API_KEY` | `null` | API 密钥 |
| `effort` | `SEVOLO_EFFORT` | `null` | 思考强度：`none` / `low` / `medium` / `high` / `xhigh` / `max` |

仅在环境变量或配置文件中使用的其他变量：

| 环境变量 / 配置字段 | 作用 |
| --- | --- |
| `SEVOLO_BASH` | 显式指定 Bash 可执行文件路径（Windows 上默认自动找 Git Bash） |
| `SEVOLO_MAX_CONTEXT` | 触发上下文压缩的 token 阈值，默认 `272000` |
| `mcp_servers`（仅 `config.json`） | 配置 MCP 服务器字典，格式见[扩展开发指南](extensions.md#mcp-服务器) |
| `context_windows`（仅 `config.json`） | 例如 `{"my-model": 128000}`，配置后状态栏显示上下文使用占比，未配置只显示 token 用量 |

## 配置向导与密钥安全

交互终端首次运行 `sevolo`，若缺少 API key，会进入配置向导；也可随时运行 `sevolo init` 重新配置协议、模型和接口地址。

- 密钥在终端中隐藏输入。
- 如果 API Key 来自环境变量 `SEVOLO_API_KEY`，向导**不会**把它复制保存到 `config.json`。
- 首次启动时在向导中输入但选择不持久化的密钥，仅在当前进程内有效。
- 向导不联网验证密钥可用性，取消向导不会修改原有 `config.json`，已有的 `mcp_servers` 等其他字段会保留。
- 单次任务或管道模式缺少密钥时直接报错退出，不会挂起等待输入。
- `sevolo doctor` 离线检查 Python 版本、依赖库、Bash 路径、协议/模型/地址格式和密钥是否存在（只报告“已配置/未配置”，不打印密钥内容）。`doctor` 通过不代表远端网关能连通。

## 思考强度（effort）映射

交互模式下用 `/effort <档位>` 调整思考强度，`/effort default` 表示请求中不发送 effort 参数（用模型默认行为）。三种协议的映射关系：

- `chat`：发送 `reasoning_effort`
- `responses`：发送 `reasoning.effort`
- `anthropic`：发送 `output_config.effort`（部分 Anthropic 新模型无法完全关闭思考，`none` 会按 `low` 发送）

若网关或模型不认识该参数（返回 HTTP 400 / 422），客户端会自动去掉 effort 参数重发一次并给出提示，后续请求按模型默认值发送。

## 外部自动记忆兼容（只读）

Claude Code 和 Codex 的自动记忆均**默认关闭**，通过两个独立开关控制。`/memory` 可查看当前状态和选中的目录；`/memory compat claude on|off` 和 `/memory compat codex on|off` 只影响当前进程。长期生效请在 `~/.sevolo/config.json` 中设置：

```json
{
  "claude_auto_memory": false,
  "codex_auto_memory": true,
  "codex_memory_version": "auto"
}
```

旧字段 `external_memory` 不会启用任何自动记忆。开启后内容会作为上下文发送给当前模型；关闭后从下一轮起停止注入，已发出的对话不受影响，需要干净上下文可运行 `/clear`。开关只控制自动加载，不限制用户主动让模型用 Bash 查看文件。

### Codex 自动记忆（只读）

- 读取目录基于 `CODEX_HOME`（默认 `~/.codex`）。`codex_memory_version` 设为 `auto` 时先查 `memories/`，没有可用索引时再查 `memories_v2/`；也可固定为 `v1` 或 `v2`。Sevolo 不解析 Codex 自己的配置文件。
- 只读加载 `memory_summary.md` 的 User preferences 段（最多 1200 字符）；项目经验按当前任务关键词检索 `MEMORY.md` 的 Task Group 或摘要中引用的 `rollout_summaries/*.md`。要求记录中的绝对 `cwd` 属于当前工作树，缺少路径、混合项目或无法识别的格式一律跳过。每轮最多 3 条项目经验，每条最多 1200 字符。
- 最多检查摘要前 32000 字符、登记表前 512000 字符和 12 份匹配的摘要文件。不导入完整用户画像，不读原始会话或数据库，不写回 Codex。

### Claude Code 自动记忆（只读）

- 读取当前仓库对应的 `~/.claude/projects/<项目目录名>/memory/`。支持 `CLAUDE_CONFIG_DIR` 以及与其配合的 `CLAUDE_CODE_PROJECT_DIR_NAME`。不遍历其他项目目录。
- 每次读取 `MEMORY.md` 前 200 行（最多 6000 字符），按任务关键词匹配索引描述和文件名，最多再读同目录 3 篇主题文件（每篇最多 1200 字符）。不跟随符号链接或跨目录路径，不写回 Claude Code。
- 若路径推算不准（如长路径或自定义目录），可在 `config.json` 用 `"claude_memory_dirs": {"/path/to/repo": "/actual/memory/dir"}` 指定（Windows 路径键用正斜杠）。不会读取仓库内 `.claude/settings.json` 来重定向路径。

## 从 DevAgent 迁移

旧目录不会被自动移动或删除。首次切换时按需执行：

1. 将 `~/.devagent/config.json` 复制到 `~/.sevolo/config.json`（若目标已存在，手动合并字段）。将环境变量前缀 `DEVAGENT_` 改为 `SEVOLO_`。
2. 全局数据从 `~/.devagent/` 迁往 `~/.sevolo/`，项目数据从项目中的 `.devagent/` 迁往 `.sevolo/`。按需复制 `tools/`、`skills/`、`extensions/` 和会话目录，检查脚本里的旧路径、扩展的 Python 导入和 MCP 启动命令。
3. 旧快照保留在原目录。DevAgent 与 Sevolo 包名不同，快照不能混用。首次正常启动会自动建立 Sevolo 的已验证快照。