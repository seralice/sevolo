# Sevolo

> One tool. Infinite evolution.

[![CI](https://github.com/seralice/sevolo/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/seralice/sevolo/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-Apache--2.0-green)](LICENSE)

Sevolo 是一个用 Python 编写的命令行编程智能体（CLI Agent），设计受到 [Pi](https://github.com/badlogic/pi-mono) 极简理念的启发。它**只内置 `bash` 一个本地工具**：读写文件、搜索代码、运行测试、安装依赖，全部通过 Shell 命令完成。在此之上，智能体可以用 Bash 为自己编写脚本工具（`tools/`）和行为扩展（`extensions/`），或者修改自身源码。修改后的代码会在独立进程中做离线自检，启动异常时自动尝试恢复上一份已验证快照。

当前还支持 MCP 外部工具、OpenAI Chat / Responses / Anthropic Messages 三种模型协议、Plan 只读调研模式、Swarm 后台子 Agent 和跨会话经验记忆。

[快速开始](#快速开始) · [核心能力](#核心能力) · [使用指南](https://github.com/seralice/sevolo/blob/main/docs/usage.md) · [扩展开发](https://github.com/seralice/sevolo/blob/main/docs/extensions.md) · [配置参考](https://github.com/seralice/sevolo/blob/main/docs/configuration.md) · [架构说明](https://github.com/seralice/sevolo/blob/main/docs/architecture.md) · [更新记录](https://github.com/seralice/sevolo/blob/main/CHANGELOG.md)

> 正在开发的重构分支 `refactor/plugin-kernel`（[PR #5](https://github.com/seralice/sevolo/pull/5)）引入了 `read` / `write` / `edit` 文件工具、插件内核与 API 2 沙箱插件。在 PR #5 合并前，`main` 分支不包含这些能力，本文与 `main` 分支的实际源码保持一致。

## 核心能力

- **只内置 Bash**：基础工具只有 `bash`，模型通过 Shell 完成文件读写、检索和测试，不会因专用工具不足而被束住手脚。外部能力通过零依赖的 MCP 客户端（Stdio JSON-RPC 2.0）接入。
- **能力自举（脚本）**：模型把可复用的操作流程写成脚本放进 `tools/`，之后每轮系统提示词都会列出可用脚本清单，模型按需用 Bash 调用。
- **行为自举（扩展）**：模型可以编写定义 `register(agent)` 的 Python 扩展挂到生命周期钩子上（例如拦截某类命令、处理工具输出）。每个新任务开始时自动重新加载扩展，不用重启 CLI。
- **自我修改与快照恢复**：支持修改自身 Python 源码，并在独立子进程中模拟模型请求和 Bash 调用验证启动链路。启动前自检失败时，尝试回滚到上一份已验证快照。
- **分层记忆**：区分会话历史与长期经验。经验分项目与全局两级，模型提出的经验候选需用户确认后保存，按主题关键词匹配按需召回（非向量检索）。支持 `SEVOLO.md` / `CLAUDE.md` / `AGENTS.md` 回退加载，以及 Claude Code、Codex 自动记忆的只读兼容开关。
- **多协议与会话持久化**：统一内部消息格式，适配 OpenAI Chat、OpenAI Responses 和 Anthropic Messages。中途切换协议或模型不丢历史。会话逐步原子落盘，`/resume` 可恢复。

## 运行环境

- Python **3.10 及以上**
- **Bash**：Linux/macOS 使用系统 `bash`；Windows **必须安装 [Git for Windows](https://gitforwindows.org/)**（程序会显式定位 `Git\bin\bash.exe`，避免误用 `System32` 下的 WSL `bash`）。也可用环境变量 `SEVOLO_BASH` 指定 `bash.exe` 路径。
- 运行自检或自研脚本不需要图形界面。

## 快速开始

> **发布状态说明**：当前代码版本号为 `0.2.0`，PyPI 包 `sevolo` 尚未正式公开发布（发布工作流已配置好 PyPI Trusted Publishing，将在发布 GitHub Release 后自动上传）。在 PyPI 上架前，请使用下面的**从源码安装**方式。

### 从源码安装（当前推荐）

```bash
git clone https://github.com/seralice/sevolo.git
cd sevolo
python -m pip install -e .
```

安装后做离线检查（不需要 API Key，不消耗模型额度）：

```bash
sevolo --version
sevolo doctor
sevolo --self-check
```

自检通过时会输出：

```text
启动 → 模拟模型 → Bash → 结果回填  ✓
```

### 配置模型

首次在交互终端运行 `sevolo` 时，如果还没有配置 API Key，会自动进入配置向导。也可以随时手动运行：

```bash
sevolo init      # 交互式配置（密钥隐藏输入，默认不写明文到 config.json）
sevolo doctor    # 离线检查 Python、依赖、Bash 与配置是否存在
```

也可以用环境变量配置（适合 CI 或临时切换）：

```bash
export SEVOLO_API=chat                 # chat / responses / anthropic
export SEVOLO_MODEL=your-model-name
export SEVOLO_BASE_URL=https://api.example.com/v1
export SEVOLO_API_KEY=your-api-key
export SEVOLO_EFFORT=high              # 可选：none / low / medium / high / xhigh / max

sevolo                                 # 交互模式
sevolo "统计当前目录下 Python 文件的总行数"   # 单次任务（无人值守，最多 90 步）
python -m sevolo                       # 等价于 sevolo
```

配置优先级为：**环境变量 > `~/.sevolo/config.json` > 默认值**。完整配置项见[配置参考](https://github.com/seralice/sevolo/blob/main/docs/configuration.md)。

> 发布到 PyPI 之后，将可以直接使用 `uv tool install sevolo`、`pipx install sevolo` 或 `pip install sevolo` 安装，无需克隆仓库。

## 常用命令速查

交互模式输入 `/` 可查看命令补全（支持中文筛选，例如 `/工具`），输入 `/help` 查看完整列表。

| 命令 | 用途 |
| --- | --- |
| `/plan on` / `/plan off` / `/plan` | 开启 / 关闭 / 切换 Plan 只读调研模式（也可按 Shift+Tab） |
| `/swarm on` / `/swarm off` / `/swarm` | 开启 / 关闭 / 切换 Swarm 子 Agent 模式 |
| `/agents` / `/agent 名字` / `/back` | 查看子 Agent / 进入子 Agent 对话窗口 / 返回主窗口 |
| `/send 名字 指示` / `/kill 名字` | 给子 Agent 追加指示 / 强制终止子 Agent（`/kill all` 终止全部） |
| `/tools` | 分组列出全局与项目 `tools/` 下的自研脚本 |
| `/tools global 文件名` / `/tools project 文件名` | 在全局 `~/.sevolo/tools/` 和项目 `.sevolo/tools/` 之间迁移脚本 |
| `/extensions` | 列出当前已加载的扩展及其来源（内置 / 全局 / 项目） |
| `/memory` / `/memory stats` | 管理经验和外部记忆开关 / 统计项目与全局经验主题数 |
| `/memory save project` | 确认保存本轮模型提出的经验候选（也可选 `global`） |
| `/guide` | 查看内置开发手册索引（如 `/guide verification`） |
| `/model` / `/api` / `/effort` | 查看或切换模型、接口协议、思考强度 |
| `/clear` | **新建一个会话文件**并清空当前对话，旧会话保留在磁盘上，可用 `/resume` 找回 |
| `/session` / `/resume` | 查看当前会话信息 / 列出最近会话并用 `/resume <序号或id前缀>` 恢复 |
| `/check` / `/snapshot` / `/rollback` | 离线自检 / 手动拍源码快照 / 查看快照或恢复指定快照 |
| `/usage` / `/system` / `/think` | 查看 Token 与缓存统计 / 查看当前系统提示词 / 查看上一次思考内容 |

## 常用按键

| 按键 | 效果 |
| --- | --- |
| Enter | 空闲时发送；任务运行中按 Enter 为追加指令（Steer），本批工具返回后交给模型 |
| Alt+Enter 或 Ctrl+Q | 忙时把消息加入队列（Queue），当前任务成功结束后依次执行 |
| Alt+↑ 或 Alt+Q | 取回最近一条尚未发送的排队消息（原输入暂存为草稿） |
| Esc | 先拒绝确认请求、关闭补全菜单，否则中断当前主任务 |
| Ctrl+C | 确认请求优先拒绝；有输入时清空；空框忙时中断主任务；空闲空框两秒内连按两次退出 |
| Ctrl+V 或 Alt+V | 粘贴剪贴板图片或文本（终端接管 Ctrl+V 时用 Alt+V） |
| Shift+Tab | 空闲时切换 Plan / Build 模式，保留输入草稿 |
| Ctrl+O | 进入/退出全局只读预览，展开查看完整思考、命令和结果 |

## 自演进体系与边界

Sevolo 的自演进不是无约束地乱改代码，而是分三层递进：

1. **脚本工具（`tools/`）**：模型用 Bash 写脚本，存入 `~/.sevolo/tools/` 或 `.sevolo/tools/`。清单自动进入系统提示词。跨全局与项目迁移用 `/tools global|project`，只移动文件、绝不自动执行或覆盖已有同名文件。把项目脚本提升到全局前请确认不含私有路径或密钥。
2. **扩展（`extensions/`）**：模型编写 `register(agent)` 函数挂接钩子。注意：`main` 分支上的扩展**以当前用户权限直接在主进程运行**，且项目目录 `.sevolo/extensions/*.py` 会在任务开始时自动加载。运行来源不可信的仓库时，请先检查其 `.sevolo/extensions/` 目录。接口与钩子表见[扩展开发指南](https://github.com/seralice/sevolo/blob/main/docs/extensions.md)。
3. **修改源码（`sevolo/`）**：模型修改自身 Python 源码前，开发手册引导它先跑 `python -m sevolo --self-check` 建立基线，修改并跑完测试后执行 `python -m sevolo --verify-self`（复制到临时目录跑离线自检和 unittest 回归，不覆盖源码、不更新已验证快照）。

日常启动时，`boot.py` 在导入主模块前先做离线自检。自检失败时，若存在上一份已验证快照且未指定 `--no-recover`，会自动尝试恢复快照。常用恢复命令：

```bash
sevolo --self-check         # 只检查不修改，成功返回 0
sevolo --self-check --live  # 使用真实模型验证（可能计费，需自行确认），失败不触发回滚
sevolo --rollback           # 列出可用快照
sevolo --rollback <id>      # 恢复到指定快照后退出
python rescue.py            # 启动入口损坏时，在源码根目录用独立脚本恢复
```

## 自演进实验：Sevolo 给自己加了 /memory stats

`/memory stats` 这条命令是 Sevolo 在一次真实模型自演进实验中独立实现的。我们给定了命令名称、输出格式和验收标准，Sevolo 在隔离副本中用 Bash 修改了[命令处理逻辑](https://github.com/seralice/sevolo/blob/main/sevolo/commands.py)，并自主编写了 [3 个回归测试](https://github.com/seralice/sevolo/blob/main/tests/test_memory_stats.py)，覆盖空列表、项目与全局分范围计数以及 Plan 模式可用性。

```text
❯ /memory stats
  项目 2 · 全局 1
```

外部验收程序在另一份干净副本上验证了全部 **61 项**测试通过，并启动新 CLI 进程检查了空目录、仅项目经验、项目与全局混合计数三种场景。随后测试程序代替用户确认保存模型提出的项目经验（内含随机校验串），再开新会话仅凭 `@memory-stats` 主题要求取回校验串，模型从按需召回的经验中正确返回。

- **成功运行共发出 11 次模型请求**：[GitHub Actions 运行记录 #52060630019](https://github.com/seralice/sevolo/actions/runs/52060630019)
- **实验方法与限制**：[eval/self_evolution/README.md](https://github.com/seralice/sevolo/blob/main/eval/self_evolution/README.md)
- **结果采用**：生成的补丁经独立验证和人工审核后才正式合入。日常使用中的经验保存始终需要用户确认。

> 说明：61 项是该实验当时版本的测试规模，与后续开发分支或更早历史版本的测试数量属于不同测试范围，不宜直接比较。实验中的容器隔离、请求次数与字符上限、代替用户确认经验，都是**测试框架**提供的条件，不是 Sevolo 日常运行的默认行为。

## 架构概览

```mermaid
flowchart TD
    U["用户输入<br>交互终端 / 单任务 / 管道"] --> B["boot.py 启动自检与快照恢复"]
    B --> C["cli.py / repl.py<br>会话管理、输入队列、确认与中断"]
    C --> A["agent.py<br>模型循环、事件钩子、工具分发"]
    A --> P["providers.py<br>Chat / Responses / Anthropic"]
    P --> A
    A --> T["bash 工具（唯一内置工具）"]
    A --> M["mcp.py<br>MCP 外部工具"]
    A --> S["swarm.py / subagents.py<br>后台子 Agent（开启 /swarm 时）"]
    A --> E["extensions/<br>钩子扩展（危险命令确认、输出截断、压缩）"]
    A --> G["snapshot.py<br>源码快照与任务守卫"]
    A --> F[("~/.sevolo/sessions/<id>/<br>会话历史落盘")]
```

## 文档导航

| 文档 | 内容 |
| --- | --- |
| [使用指南](https://github.com/seralice/sevolo/blob/main/docs/usage.md) | 完整快捷键与排队机制、Plan 只读命令白名单、Swarm 前后台派发细节、经验记忆与外部记忆兼容 |
| [扩展开发](https://github.com/seralice/sevolo/blob/main/docs/extensions.md) | 生命周期钩子、`register(agent)` 扩展编写、Skills、MCP 配置与命令执行器实现细节 |
| [配置参考](https://github.com/seralice/sevolo/blob/main/docs/configuration.md) | `config.json` 字段、环境变量、思考强度映射、外部自动记忆、从 DevAgent 迁移 |
| [架构说明](https://github.com/seralice/sevolo/blob/main/docs/architecture.md) | 模块划分、多协议思考内容回传、中断机制、会话持久化与内置开发手册 |

## 从 DevAgent 迁移

Sevolo 由 DevAgent 更名而来，旧配置和数据目录不会自动移动或删除：

1. 将 `~/.devagent/config.json` 复制到 `~/.sevolo/config.json`（若已存在请手动合并字段），环境变量前缀 `DEVAGENT_` 改为 `SEVOLO_`。
2. 按需将 `~/.devagent/` 中的全局数据和项目中的 `.devagent/` 复制到对应的 `.sevolo/`，检查脚本中的旧路径、扩展的导入名和 MCP 启动命令。
3. 旧快照保留在原目录（包名不同不能混用），首次正常启动会建立 Sevolo 的已验证快照。

## 开发与贡献

```bash
python -m pip install -e .
python -m sevolo --self-check
python -m unittest discover -s tests -v

# 修改源码后：在临时目录副本中运行离线自检与全量 unittest（需几分钟）
python -m sevolo --verify-self
```

CI 在 Python 3.10 和 3.12 上执行离线自检、隔离启动与回归测试以及自演进评测框架测试（全程不调用模型）。请勿在未授权时运行 `--self-check --live` 等计费测试。贡献代码前请阅读 [AGENTS.md](https://github.com/seralice/sevolo/blob/main/AGENTS.md)。

## License

[Apache-2.0](https://github.com/seralice/sevolo/blob/main/LICENSE)