# Sevolo

> Small core. Infinite evolution.

[![CI](https://github.com/seralice/sevolo/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/seralice/sevolo/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-Apache--2.0-green)](https://github.com/seralice/sevolo/blob/main/LICENSE)

Sevolo 是一个用 Python 编写的命令行编程智能体（CLI Agent）。它以精简内核配合 Bash 和 `read`、`write`、`edit` 文件工具工作，支持 MCP、并行子 Agent（Swarm）和插件扩展，并且能够为自己编写工具、编写扩展，甚至修改自身源码。修改后的代码会在独立进程中做离线验证，启动异常时尝试回滚到上一份已验证快照。

设计受到 [Pi](https://github.com/badlogic/pi-mono) 的启发：把核心做小，把可复用的能力沉淀为脚本和插件，让智能体在使用中逐步扩展自己的能力边界。

[快速开始](#快速开始) · [核心能力](#核心能力) · [使用指南](https://github.com/seralice/sevolo/blob/main/docs/usage.md) · [插件开发](https://github.com/seralice/sevolo/blob/main/docs/plugins.md) · [配置参考](https://github.com/seralice/sevolo/blob/main/docs/configuration.md) · [架构说明](https://github.com/seralice/sevolo/blob/main/docs/architecture.md) · [更新记录](https://github.com/seralice/sevolo/blob/main/CHANGELOG.md)

## 核心能力

- **精简而受控的工具层**：内置 Bash 与 `read` / `write` / `edit` 三个文件工具。修改已有文件必须先 `read`，批量替换做唯一性与重叠检查，差异以红绿 Diff 展示。支持 MCP 服务器接入外部工具。
- **自演进与自我恢复**：模型可以用脚本扩展工具、编写本地插件改变行为，也可以修改自身 Python 源码。启动器在导入主程序前先做离线自检（模拟模型请求 → Bash 调用 → 结果回填），失败时自动尝试快照恢复。
- **Plan 模式**：先只读调研、写出 Markdown 计划文件，由用户审阅后决定“新会话执行 / 保留上下文执行 / 继续修改 / 仅保存”。AI 可以主动进入 Plan，但不能自行退出。
- **Swarm 多 Agent 协作**：默认开启 Swarm Auto，主 Agent 可按需派发只读调查、代码审查、验证或限定路径写入的子任务，人在终端可实时查看进度并介入。
- **分层记忆**：区分会话历史与长期经验。经验按项目和全局分开存放，模型提出候选后由用户确认保存，按主题关键词匹配按需召回。支持回退读取 `SEVOLO.md` / `CLAUDE.md` / `AGENTS.md`，并提供独立的只读开关兼容 Claude Code 和 Codex 的自动记忆。
- **多模型协议**：内置 OpenAI Chat Completions、OpenAI Responses 和 Anthropic Messages 三种适配器，会话中途切换协议或模型不丢历史。
- **交互终端**：常驻底部输入框，支持多行粘贴折叠、图片剪贴板附件、Steer 追加指令与队列排队、工具调用与思考折叠、只读全局预览（Ctrl+O）和会话恢复（`/resume`）。

## 运行环境

- Python **3.10 及以上**
- 命令执行环境：Linux/macOS 使用 Bash；Windows 自动优先使用 Git for Windows 自带的 **Git Bash**，未找到时使用 **PowerShell 7（`pwsh`）**。不调用 WSL 启动器。用 `sevolo doctor` 查看当前实际选中的执行器。
- 若需要运行已有的 `.sh` 自研脚本，仍需安装 Bash（Windows 上安装 [Git for Windows](https://gitforwindows.org/) 即可）。
- API 2 沙箱插件默认使用操作系统原生隔离：Linux 需要 Bubblewrap（`bwrap`）与 `libseccomp.so.2`，Windows 使用 AppContainer（无需 Docker）。不使用插件沙箱时无需安装这些依赖。

## 快速开始

> **发布状态说明**：当前版本号为 `0.2.0`，PyPI 包 `sevolo` 尚未正式公开发布（发布工作流已配置好 PyPI Trusted Publishing，将在发布 GitHub Release 后自动上传）。在 PyPI 上架前，请使用下面的**从源码安装**方式。

### 从源码安装（当前推荐）

```bash
git clone https://github.com/seralice/sevolo.git
cd sevolo
python -m pip install -e .
```

如果使用 `uv`，也可以在虚拟环境中执行 `uv pip install -e .`。

安装后验证环境（全程离线，不需要 API Key，不消耗模型额度）：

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
sevolo init
```

向导支持选择协议（OpenAI Compatible / OpenAI Responses / Anthropic）、填写 Base URL、隐藏输入 API Key 和指定模型。密钥默认只保存在当前进程或交给环境变量，不会明文写入配置文件。

也可以通过环境变量配置（适合 CI 或临时切换）：

```bash
export SEVOLO_API=chat                 # chat / responses / anthropic
export SEVOLO_MODEL=your-model-name
export SEVOLO_BASE_URL=https://api.example.com/v1
export SEVOLO_API_KEY=your-api-key
```

完整环境变量与 `config.json` 字段见[配置参考](https://github.com/seralice/sevolo/blob/main/docs/configuration.md)。

### 启动与使用

```bash
sevolo                                 # 进入交互终端
sevolo "统计当前目录下 Python 文件的总行数"   # 单次任务（无人值守）
sevolo --swarm "检查项目测试失败的原因并修复"  # 鼓励并行派发子任务
python -m sevolo                       # 等价于 sevolo
```

在交互终端中输入 `/help` 查看全部斜杠命令。

> 发布到 PyPI 之后，将可以直接使用 `uv tool install sevolo`、`pipx install sevolo` 或 `pip install sevolo` 安装，无需克隆仓库。

## 常用操作速查

### 模式与协作

| 命令 / 操作 | 说明 |
| --- | --- |
| `Shift+Tab` 或 `/plan on`、`/plan off` | 切换 Plan / Build 模式（保留当前输入草稿） |
| `/plan show` / `/plan review` | 查看当前计划提案 / 重新打开审阅界面 |
| `/todos` | 查看当前会话的任务进度清单 |
| `/swarm auto` / `on` / `off` | 设置子 Agent 策略：自动决定（默认）/ 鼓励并行 / 关闭 |
| `/agents` / `/agent 名字` / `/back` | 查看子任务列表 / 进入子任务对话窗口 / 返回主窗口 |
| `/kill 名字` 或 `/kill all` | 终止指定或全部子任务 |

Plan 模式下模型调用 `submit_plan` 后，终端会展示计划并给出四个选项：**新会话执行**、**保留当前上下文执行**、**继续修改计划**、**仅保存，稍后执行**（默认，按 Esc 也只保存）。模型没有任何工具可以绕过用户批准自行退出 Plan。

### 会话与编辑

| 命令 / 按键 | 说明 |
| --- | --- |
| `/new`（兼容 `/clear`） | 新建一个独立会话并回到欢迎页，旧会话保留在磁盘上 |
| `/resume` | 交互选择历史会话恢复，也支持 `/resume <序号或 id 前缀>` |
| `/model` / `/api` / `/effort` | 查看或切换模型、接口协议、思考强度 |
| 快速连按两次 `Esc` | 把上一条真实用户输入放回输入框（只回退对话，**不动项目文件**，可连续回退） |
| `Enter` / `Alt+Enter` | 任务运行中：追加指令（Steer）/ 排到当前任务结束后执行（Queue） |
| `Ctrl+V` 或 `Alt+V` | 粘贴剪贴板图片或文本 |
| `Ctrl+O` | 打开/退出只读全览模式，展开查看思考、命令输出与 Diff |

### 工具、经验与自我检查

| 命令 | 用途 |
| --- | --- |
| `/tools` | 列出模型可复用的自研脚本工具及所在位置 |
| `/tools global 文件名` / `/tools project 文件名` | 在全局 `~/.sevolo/tools/` 与项目 `.sevolo/tools/` 之间迁移脚本 |
| `/memory` / `/memory stats` | 管理经验与查看外部记忆状态 / 统计项目与全局经验条数 |
| `/memory save project` | 确认保存模型提出的本轮经验候选（也可选 `global`） |
| `/guide` | 查看 Sevolo 自带的开发手册索引（如 `/guide verification`） |
| `/check` | 在交互终端内用新进程对磁盘上的源码做离线自检 |
| `/snapshot` / `/rollback` | 手动创建源码快照 / 查看快照或恢复指定快照 |

脚本迁移只移动文件，不会执行脚本或覆盖同名文件，支持带空格的文件名（无需引号）。把脚本移入全局前请确认不含项目私有路径或密钥。

## 自演进体系

Sevolo 把“演进”分成风险递增的三层，每一层都有明确的确认或验证机制，而不是让模型无限制地改自己：

1. **编写脚本工具（低风险）**
   模型把可复用的操作流程写成脚本，保存在 `~/.sevolo/tools/`（全局）或 `.sevolo/tools/`（项目）。下一轮任务开始时，脚本清单会出现在系统提示词里供模型调用。用 `/tools` 查看和管理。
2. **编写扩展与插件（中风险）**
   通过生命周期钩子或本地包（API 1 / API 2）改变行为。API 2 插件在沙箱进程中运行，权限需逐项授权；API 1 和传统扩展拥有用户级权限，项目目录中的旧式扩展默认不自动执行，需按 SHA-256 摘要显式核准。详见[插件开发指南](https://github.com/seralice/sevolo/blob/main/docs/plugins.md)。
3. **修改自身源码（高风险，带快照保护）**
   修改受信任的 Sevolo 源码前，开发手册引导模型先建立验证基线：

   ```bash
   python -m sevolo --self-check      # 修改前：确认当前源码能通过离线自检
   # ... 修改代码与补充测试 ...
   python -m sevolo --verify-self     # 修改后：复制到临时目录跑离线自检 + unittest 回归
   ```

   - `--verify-self` 在临时副本中运行测试，不覆盖源码，也不更新已验证快照。需要源码仓库环境，测试以当前用户权限执行（无操作系统沙箱）。
   - 日常运行中，启动器 `boot.py` 在 import 主模块前执行离线自检；若源码损坏无法启动，会尝试用上一份已验证快照恢复（可用 `--no-recover` 禁用）。
   - 任务运行修改了包内 Python 源码或内置手册后，运行时会做修改后自检。任务后自检失败时先尝试任务前快照；启动失败时尝试最近已验证快照；若旧快照也无法通过自检，则保留当前文件并报告失败，避免盲目覆盖。
   - 手动恢复快照：`sevolo --rollback` 列出快照，`sevolo --rollback <id>` 恢复。若启动入口本身损坏，在源码根目录运行 `python rescue.py`。
   - 使用真实模型做一次在线自检（**可能计费**，需自行确认）：`sevolo --self-check --live`。只检查不修改。

### 真实自演进实验：/memory stats

`/memory stats` 这条命令本身是一次受控自演进实验的产物。实验要求 Sevolo 为自己新增“统计项目与全局经验主题数”的命令：

```text
❯ /memory stats
  项目 2 · 全局 1
```

在隔离的实验副本中，模型通过 Bash 修改了[命令处理源码](https://github.com/seralice/sevolo/blob/main/sevolo/commands.py)，并自主编写了 [3 个回归测试](https://github.com/seralice/sevolo/blob/main/tests/test_memory_stats.py)，覆盖空记忆、分范围计数和 Plan 模式。外部验收程序随后独立启动新进程验证完整测试集，并验证“测试程序代替用户确认保存经验后，新会话能按 `@memory-stats` 主题召回随机校验串”。

- **运行结果**：成功那次共发出 **11 次模型请求**，生成补丁在独立干净副本上通过了当时版本的全部 **61 项**回归测试，随后经人工审核正式合入。
- **验证记录**：[GitHub Actions 成功运行 #52060630019](https://github.com/seralice/sevolo/actions/runs/52060630019)
- **方法与限制**：[eval/self_evolution/README.md](https://github.com/seralice/sevolo/blob/main/eval/self_evolution/README.md)

> 注：61 项是该历史基线提交（`292c14e`）的测试规模。当前代码库的测试规模已随插件内核与沙箱等功能大幅增长（本地全量 250 项，跳过 28 项平台相关测试），两者测试范围不同，不能直接对比。实验中的 Docker 隔离、请求次数上限和代替用户确认经验，都是**测试框架**提供的条件，不代表 Sevolo 日常运行默认处于容器隔离中，也不代表经验会绕过用户确认自动保存。

## 架构概览

```mermaid
flowchart TD
    U["用户输入<br>交互终端 / 单任务 / 管道"] --> B["boot.py 启动自检与快照恢复"]
    B --> R["repl.py / cli.py<br>输入队列、Steer、审批与取消"]
    R --> A["agent.py<br>模型循环与工具调度"]
    A --> P["packages/providers<br>Chat / Responses / Anthropic 适配"]
    P --> A
    A --> K["kernel.py 插件内核与钩子链"]
    K --> RO["readonly 只读与范围策略"]
    RO --> PG["permission_gate 命令审批"]
    PG --> W["workspace: Bash + read/write/edit"]
    PG --> M["memory / planning / swarm"]
    PG --> X["API 1 插件 / API 2 沙箱插件 / MCP"]
    A --> S["snapshot.py 任务快照与回归验证"]
    A --> DB[("sessions/*.json + runtime.sqlite3<br>会话与运行事件")]
```

| 目录 / 文件 | 职责 |
| --- | --- |
| `sevolo/boot.py`、`sevolo/snapshot.py` | 启动前自检、源码快照、自动恢复与手动回滚 |
| `sevolo/agent.py`、`sevolo/kernel.py` | 模型循环、工具调用配对、插件注册表与生命周期钩子 |
| `sevolo/extensions/` | 必加载的只读策略与命令审批策略、输出截断 |
| `sevolo/packages/` | 内置功能包：`providers`、`terminal`、`workspace`、`memory`、`compact`、`planning`、`swarm` |
| `sevolo/plugin_sandbox.py` 等 | API 2 插件沙箱（Bubblewrap / AppContainer / 可选 Docker）与权限代理 |
| `sevolo/knowledge/` | 随包发布的英文开发手册（模型按需读取，`/guide` 可查看） |

深入阅读：[架构与运行机制](https://github.com/seralice/sevolo/blob/main/docs/architecture.md) · [插件开发指南](https://github.com/seralice/sevolo/blob/main/docs/plugins.md)

## 文档导航

| 文档 | 适合谁看 | 内容 |
| --- | --- | --- |
| [使用指南](https://github.com/seralice/sevolo/blob/main/docs/usage.md) | 日常使用者 | 完整快捷键、附件与队列、Plan 白名单与四个选项、Swarm 角色与轮数、经验生成/召回细节、`SEVOLO.md` 回退规则 |
| [插件开发指南](https://github.com/seralice/sevolo/blob/main/docs/plugins.md) | 扩展开发者 | 内置包与调度顺序、API 2 多文件清单与 SHA256 依赖锁定、沙箱权限、API 1 可信插件、GitHub 安装与版本回滚、生命周期钩子 |
| [配置参考](https://github.com/seralice/sevolo/blob/main/docs/configuration.md) | 进阶用户与运维 | 全部环境变量、`config.json` 字段、MCP `plan_tools`、Windows 执行器与 AppContainer、Claude/Codex 外部记忆只读兼容、Skills、从 DevAgent 迁移 |
| [架构与运行机制](https://github.com/seralice/sevolo/blob/main/docs/architecture.md) | 源码贡献者 | 模块职责、多协议适配与思考内容回传、文件已读状态追踪、中断机制、会话与 SQLite 运行记录结构、内置开发手册索引 |
| [更新记录](https://github.com/seralice/sevolo/blob/main/CHANGELOG.md) | 所有用户 | 版本变更历史 |

模型运行时内置的开发手册也可以直接在源码的 `sevolo/knowledge/` 下阅读，或在交互终端用 `/guide` 查看。

## 从 DevAgent 迁移

Sevolo 的前身是 DevAgent，旧配置和数据目录不会自动迁移。简要步骤：

1. 将 `~/.devagent/config.json` 复制到 `~/.sevolo/config.json`，环境变量前缀从 `DEVAGENT_` 改为 `SEVOLO_`。
2. 按需把 `~/.devagent/` 下的全局数据和项目中的 `.devagent/` 数据复制到对应的 `.sevolo/` 目录，并检查脚本内的旧路径与 Python 导入名。
3. 旧快照保留在原目录（包名不同不能混用），首次正常启动会自动建立 Sevolo 的已验证快照。

详细检查清单见[配置参考 - 从 DevAgent 迁移](https://github.com/seralice/sevolo/blob/main/docs/configuration.md#从-devagent-迁移)。

## 开发与贡献

建议在虚拟环境中以可编辑模式安装，运行测试无需模型 API Key（全流程离线）：

```bash
python -m pip install -e .
python -m sevolo --self-check
python -m unittest discover -s tests -v

# 修改源码后执行完整隔离验证（复制到临时目录跑自检和 unittest）
python -m sevolo --verify-self
```

CI 会在 Python 3.10 和 3.12 上运行离线自检、Linux 沙箱探测、完整回归测试、自演进评测框架测试（不调用模型）以及发行包构建与 `twine check`。Windows 运行时另有独立工作流验证。

提交代码前请阅读 [AGENTS.md](https://github.com/seralice/sevolo/blob/main/AGENTS.md)，其中约定了工具调用配对、权限检查顺序、提示词语言和破坏性测试隔离等工程规范。请勿在未获得明确授权时运行 `--self-check --live` 或其他消耗模型额度的测试。

## License

[Apache-2.0](https://github.com/seralice/sevolo/blob/main/LICENSE)
