# 扩展与工具开发指南

本文面向为 Sevolo（`main` 分支）编写本地扩展、脚本工具、Skills 或配置 MCP 的开发者。

## 两级目录约定

Sevolo 沿用 Pi 的全局与项目两级目录设计（见 `sevolo/config.py`）：

| 类别 | 全局路径 | 项目路径（启动目录下） | 同名优先级 |
| --- | --- | --- | --- |
| 自研脚本工具 | `~/.sevolo/tools/` | `.sevolo/tools/` | 两边都会在系统提示词列出，按目录分组 |
| 生命周期扩展 | `~/.sevolo/extensions/*.py` | `.sevolo/extensions/*.py` | 先加载全局，再加载项目，钩子按顺序链式调用 |
| Skills 技能 | `~/.sevolo/skills/<名字>/SKILL.md` | `.sevolo/skills/<名字>/SKILL.md` | 同名时项目 Skill 生效 |

> **安全注意（`main` 分支行为）**：`main` 分支上的扩展是普通的 Python 文件，发现即通过 `importlib` 执行并调用 `register(agent)`，**拥有当前用户的全部权限**。项目目录下的 `.sevolo/extensions/*.py` 会在每个任务开始时自动加载，没有哈希审核或沙箱隔离。请只在你信任的项目目录中运行 Sevolo。若不想加载自定义扩展，可在启动前检查并清空 `.sevolo/extensions/`。

## 自研脚本工具（tools/）

模型最基础的扩展方式就是用 Bash 写一个脚本（Shell、Python 均可），放进 `tools/` 目录。

- 下一轮任务开始时，`prompt.py` 会扫描全局与项目 `tools/` 目录，把文件名列表写进系统提示词，模型按需用 Bash 调用（例如 `bash ~/.sevolo/tools/my-report.sh`）。
- `/tools` 在本地分组显示工具名称、路径与数量。
- `/tools global report.sh`：把 `report.sh` 从当前项目迁移到全局（请先检查是否含私有路径或密钥）。
- `/tools project report.sh`：把全局脚本移入当前项目，其他项目将不再看到它。
- 迁移规则（`toolbox.py`）：
  - 提供方向和文件名补全，支持带空格的单个文件名（无需加引号，但不要包含路径分隔符 `/`、`\`、`:`）。
  - 绝不自动执行脚本。
  - 目标位置已有同名文件时拒绝覆盖；检查目录和文件的符号链接，防止跨目录意外写入；失败时回滚临时复制。
  - 迁移完成后，下一次提问时系统提示词里的工具清单自动更新。

## 生命周期钩子与扩展（extensions/）

一个扩展就是一个定义了 `register(agent)` 函数的 `.py` 文件：

```python
def register(agent):
    def block_curl(_, call):
        if "curl" in call["args"].get("command", ""):
            return "禁止使用 curl"
    agent.on("tool_call", block_curl)
```

把它放到 `~/.sevolo/extensions/no-curl.py` 或项目 `.sevolo/extensions/no-curl.py` 即可。每个新任务开始时，`agent.load_extensions()` 会清空当前钩子列表并重新加载内置、全局和项目扩展，因此模型新写或修改的扩展在下一个任务自动生效。用 `/extensions` 查看已加载的扩展列表，加载失败的扩展会打印错误并跳过，不会拖垮整个 Agent。

### 钩子事件表

| 事件名 | 触发时机 | 返回值作用 |
| --- | --- | --- |
| `session_start` | 会话启动时一次 | 忽略返回值 |
| `before_agent_start(system)` | 每个任务开始组装系统提示词时 | 返回新字符串则替换系统提示词 |
| `turn_start(step)` | 每次调用模型之前 | 忽略返回值（可做上下文压缩等副作用） |
| `tool_call(None, call)` | 执行任何工具之前 | 返回非空字符串表示拦截，该字符串作为结果返回给模型 |
| `tool_result(output, call)` | 工具执行之后 | 返回非 `None` 值则替换交给模型的工具输出 |
| `agent_end(answer)` | 整个任务结束 | 忽略返回值 |

同一事件上的多个处理函数按注册顺序依次执行：如果函数返回值不是 `None`，就用返回值替换当前值再传给下一个处理函数。对于 `tool_call`，返回拦截理由会立即阻止本次工具执行。

### 内置扩展

`sevolo/extensions/` 自带三个内置扩展（位于最优先加载的“内置”层级）：

- `permission_gate`：用正则匹配危险命令（如 `rm -rf`、`sudo`、`mkfs`、`dd if=`、`shutdown`、`reboot`、`> /dev/sd`、`git push`）。命中时弹出 `[危险命令] ... [y/N]` 询问用户，默认拒绝（直接回车、输入非 `y` 或管道 EOF 均视为拒绝）。它只拦截这些模式，**不是所有命令的通用审批器**。
- `output_limit`：工具输出超过 4000 字符时截断，避免超长输出直接撑爆上下文。
- `compact`：上下文超过阈值时（`SEVOLO_MAX_CONTEXT`，默认 272,000 token，按上一次请求的输入+输出合计判断），调用模型把较早消息总结成摘要，保留最近 6 条原文；切点若落在 `tool` 消息上会向前回退，保证 assistant 工具调用与其 tool 结果不被拆散。原文存档到 `.sevolo/archives/`，摘要里写明存档路径供模型需要时用 Bash/grep 找回。总结请求中图片块替换为 `[图片]` 占位符。

## Skills（技能）

一个 Skill 是 `<目录>/<名字>/SKILL.md` 文件，开头是 `---` 包起来的 frontmatter（至少包含 `name` 和 `description`），后面是 Markdown 正文：

```markdown
---
name: release
description: 打版本号、改 CHANGELOG、构建测试包
---
# 步骤
1. 更新 pyproject.toml 中的版本号
...
```

- 放在 `~/.sevolo/skills/`（全局）或 `.sevolo/skills/`（项目），同名时项目优先。
- 系统提示词里只列每个 Skill 的 `name`、`description` 和 `SKILL.md` 路径，**不加载正文**。
- 模型判断当前任务与某个 Skill 描述相符时，自己用 Bash `cat` 读取该文件获取完整步骤。
- 格式不合法（缺 frontmatter、缺 `name` 或 `description`）的文件跳过并打印一行警告，不影响启动。

## MCP 服务器

MCP Server 写在 `~/.sevolo/config.json` 的 `mcp_servers` 字段里。仓库自带一个示范 Server（`sevolo/demo_server.py`），提供 `calculate` 和 `get_system_time` 两个工具：

```json
{
  "mcp_servers": {
    "demo": {
      "command": "python",
      "args": ["-m", "sevolo.demo_server"]
    }
  }
}
```

`sevolo/mcp.py` 是不依赖第三方库的 MCP 客户端：通过子进程标准输入/输出管道收发 JSON-RPC 2.0 消息，完成 `initialize` 握手、`tools/list` 和 `tools/call`。请求按 id 登记，由后台读线程配对响应。多个 Server 的工具合并后交给模型，调用时按工具名路由；不同 Server 的工具重名时自动加上 Server 前缀消歧。

## 命令执行器细节

`sevolo/bash.py` 负责执行模型的 `bash` 工具调用：

- 在 Windows 上优先读取 `SEVOLO_BASH` 环境变量；未设置时通过 PATH 中的 `git.exe` 向上找到 Git 安装目录，使用 `Git/bin/bash.exe`（而不是 `usr/bin/bash.exe`，前者配好了 PATH）。找不到 Git Bash 会直接报错退出，**不会**回退到 `System32\bash.exe`（WSL）。
- 单条命令默认超时 60 秒；如果命令以 `python -m sevolo --verify-self` 结尾（跑全量自检回归），超时放宽到 360 秒。
- 返回格式为 `exit=<返回码>\n<stdout><stderr>`。
- 超时或中断时，Windows 用 `taskkill /F /T /PID` 结束整个进程树，避免 `bash.exe` 被杀掉后其派生的子进程仍在后台运行。