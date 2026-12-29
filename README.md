# Sevolo

**Small core. Infinite evolution.**

Sevolo 是一个用 Python 编写的命令行编程助手。它内置 Bash 和 read、write、edit 三个文件工具，能为自己编写工具和扩展。修改自身源码后，Sevolo 会在新进程中验证启动和工具调用，失败时尝试恢复快照。设计参考 [Pi](https://github.com/badlogic/pi-mono)。

**自演进案例** · [Sevolo 给自己加了 `/memory stats`](#自演进案例)。它用 Bash 修改源码、补了 3 个测试。测试程序重启 CLI 后，验证了新命令和跨会话经验召回。

- **能力自举**：模型需要的新能力，自己写成脚本存进 `tools/`，之后的任务会在系统提示词里看到这些脚本，直接复用。
- **行为自举**：模型可以编写本地插件，供用户审查、启用。项目中的旧式 Python 扩展需要用户单独核准。

可跨项目复用的脚本默认放在 `~/.sevolo/tools/`，依赖项目路径或私有配置的脚本放在当前目录的 `.sevolo/tools/`。临时操作无需保存。输入 `/extensions` 查看已加载的扩展。

| 交互命令 | 用途 |
| --- | --- |
| `/tools` | 分组列出工具、路径与数量 |
| `/tools global report.sh` | 从当前项目移到全局，迁移前请确认脚本不含私有信息 |
| `/tools project report.sh` | 从全局移入当前项目，其他项目将不再看到它 |
| `/memory` | 管理经验和外部记忆开关 |
| `/memory stats` | 分别统计当前项目和全局的经验主题数 |
| `/guide` | 列出开发手册，输入 `/guide verification` 查看验证步骤 |
| `/check` | 用新进程对磁盘上的源码做离线自检 |

迁移命令提供方向和文件名补全，支持带空格的单个文件名（直接输入，无需加引号）。不会执行脚本或覆盖已有文件。下一次提问时工具清单更新。

## 架构

```
boot.py                 启动器：import 之前先自检，起不来就用上一份已验证快照恢复
      │
cli.py / repl.py        命令行入口；常驻底部输入框，Agent 在后台线程运行，可随时按 Esc 中断
      │
agent.py                模型循环、消息配对、任务取消、工具调度
      │
      ├── kernel.py     每个 Agent 独立的工具、命令、事件注册与插件生命周期
      ├── scopes.py     worker 文件范围、写入冲突和读取证据
      │
      ├── plugin_store.py   GitHub 下载、版本校验与持久启用记录
      ├── bash.py       命令执行工具：Git Bash / bash，可中断，超时后结束整个进程树
      ├── mcp.py        零依赖的 MCP 客户端（JSON-RPC 2.0 over Stdio）
      ├── prompt.py     系统提示词：环境、已有工具、技能清单、开发手册索引、经验与根目录项目说明
      ├── skills.py     读取 ~/.sevolo/skills 和 .sevolo/skills 下的 SKILL.md（只解析 frontmatter）
      ├── extensions/   只读与命令审批策略、输出截断，兼容旧 compact 导入
      ├── plan.py       计划模式的命令白名单检查
      ├── packages/     官方包 providers、terminal、workspace、memory、compact、planning、swarm
      ├── subagents.py  后台子 Agent 注册表：状态、轨迹、追加指示、强制终止、汇报回收
      ├── snapshot.py   自举自救：任务前后快照 + 子进程自检 + 自动回滚
      ├── session.py    会话落盘：每个会话一个 id，/resume 找回
      ├── clipboard.py  Alt+V 读取剪贴板图片
      └── ui.py         rich 渲染 + 流式输出（思考内容折叠）
```

### 多协议适配

对话历史统一存成内部格式，每种协议各写一个适配器，负责请求转换和 usage 归一化（input / output / cache_read / cache_write）。所以中途用 `/api` 切换协议、用 `/model` 切换模型时，历史不会丢。

Anthropic 协议会手动设置 `cache_control` 断点：静态的系统提示词放在前面，动态内容放在后面。实测一个 14 步的长任务（逐个读 9 个源文件），整体缓存命中率 88%，后半程单步 97%～99%。

### 插件和包

每个 Agent 持有独立的注册表。工具声明和调用共用同一份可见工具列表，斜杠命令、帮助与补全也共用同一份命令列表。内核先执行只读与文件范围检查，再执行命令审批，最后才调用普通钩子。任一权限钩子拒绝后立即停止，后面的钩子不能清除拒绝结果。

| 内置包 | 提供的能力 |
|---|---|
| `readonly` | Plan、子任务写入范围与工具可见性，必加载 |
| `permission_gate` | 命令审批与会话内授权，必加载 |
| `providers` | OpenAI Chat、Responses 和 Anthropic Messages 协议，基础包 |
| `terminal` | 默认交互终端，基础包 |
| `workspace` | Bash 和文件工具，基础包 |
| `memory` | 工作区说明、经验召回、用户确认保存和 `/memory`，基础包 |
| `compact` | 上下文压缩与可选的请求历史缩短 |
| `planning` | 计划文件、审批、任务进度、`/plan` 和 `/todos`，必加载 |
| `swarm` | 并行调度、角色提示、派发工具和 `/agents` 等命令 |

默认挂载九个包，以 **Build + Swarm Auto** 启动。`/swarm off` 保留管理命令，`/disable swarm` 会一起移除该包的工具、提示和命令。`/enable swarm` 恢复包后可用 `/swarm auto` 开启自动派发。有子任务运行时请先等待结束。基础包始终启用。

#### 给 AI 和脚本的管理命令

管理操作可直接运行，原有的 `sevolo plugin ...` 命令继续可用。运行 `sevolo --help --json` 查询参数形式，管理命令追加 `--json` 后，标准输出为单个 JSON 对象，包含 `schema`、`command`、`ok` 和 `result` 或 `error`。成功退出码为 0，参数错误为 2，操作失败为 1。普通任务以管理命令开头时用 `sevolo -- 任务`。

```bash
sevolo config show --json
sevolo sandbox --json
sevolo install ./examples/plugins/sandbox-demo --json
sevolo list --json
sevolo update sandbox-demo --json
```

本地安装只复制清单声明的文件。更新会从原目录重新读取，GitHub 来源默认读取远端 HEAD，也可指定分支、标签或提交。相同内容复用已有版本。安装和更新不执行插件入口，不切换启用版本。项目 `.sevolo/packages/` 下的包已自动发现，无需额外安装。管理命令通过 filelock 串行写入，文件锁超时会返回错误。

用返回的 `result.ref` 替换下面的 `包名@指纹`。先审查来源、文件、依赖、权限和作用域，获得授权后再操作。安装到用户目录的插件一经启用，对所有项目生效。文件、网络和模型权限需要单独按项目批准。

| 操作 | 命令 |
| --- | --- |
| 查看版本详情，准备已审查的依赖 | `sevolo inspect 包名@指纹 --json`、`sevolo deps 包名@指纹 --json` |
| 启用、停用、切回上一版本 | `sevolo enable 包名@指纹`、`sevolo disable 包名`、`sevolo rollback 包名` |
| 查看已启用 API 2 插件的工具参数 | `sevolo tools 包名@指纹 --json` |
| 从标准输入传入 JSON 对象 | `printf '%s' '{}' \| sevolo call 包名@指纹 工具名 - --json` |
| 允许一项声明的权限、撤销授权 | `sevolo grant 包名@指纹 权限`、`sevolo revoke 包名 [权限]` |

`call` 和 `tools` 只恢复内置包和已核准的沙箱插件。调用工具可能使用已有授权，包括会计费的模型权限。插件输出需按不可信数据处理。使用 `sevolo config set model 模型名`、`sevolo config unset model` 修改持久配置，允许字段为 `api`、`model`、`ui`、`effort` 和 `safe_mode`。环境变量优先。密钥和地址只报告是否已配置，仍通过原有配置方式设置。

**安全模式** 通过 `sevolo config set safe_mode true` 或 `SEVOLO_SAFE_MODE=1` 开启。下次启动跳过 API 1、自动加载的传统扩展和 MCP，保留启用记录。内置 Bash、文件工具及已授权的沙箱能力仍可使用。默认保持旧版行为。

**可选 Docker 后端** 使用本地 Linux 容器引擎，需提前准备固定摘要的镜像。Linux 默认使用 Bubblewrap，Windows 默认使用 AppContainer。显式选择后端后，启动失败会拒绝执行，不自动拉取镜像或切换后端。

```bash
docker pull python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
export SEVOLO_SANDBOX=docker
sevolo sandbox --json
```

Docker 仅挂载临时目录中的包文件、依赖和执行器副本，关闭网络，使用只读根目录、非 root 用户和 seccomp 限制。每次调用单独启动容器，总等待时间增加 5 秒启动余量。宿主需能连接本地 Docker 套接字，拥有 Docker 权限的用户应信任本地引擎。文件授权要求宿主支持安全的目录描述符操作，见自检的 `project_files`。当前已在 Linux 验证。

#### 多文件沙箱包（API 2）

新工具可以打包成多个 Python 模块，使用相对导入并携带 JSON、文本等资源。见[终端列宽示例](examples/plugins/text-width)。目录名须与清单中的包名相同。

```text
text-width/
├── sevolo.json
└── width/
    ├── main.py
    ├── measure.py
    └── labels.json
```

```json
{
  "name": "text-width",
  "api": 2,
  "version": "1.0.0",
  "entry": "width/main.py",
  "files": ["width/measure.py", "width/labels.json"],
  "dependencies": {
    "wcwidth-0.2.13-py2.py3-none-any.whl": "3da69048e4540d84af32131829ff948f1e022c1c6bdb8d6102117aac784f6859"
  }
}
```

1. 在 Windows 使用原生 AppContainer，或显式选择上面的 Docker 后端。Linux 默认需要用户命名空间、Bubblewrap（需要 `/usr/bin/bwrap` 支持 `--disable-userns`）和 `libseccomp.so.2`。沙箱无法启动时拒绝加载。其他平台仍可用原有 CLI 和可信插件。
2. 运行 `sevolo plugin install github:seralice/sevolo/examples/plugins/text-width@refactor/plugin-kernel`。也可以把示例目录复制到项目的 `.sevolo/packages/`，用 `sevolo plugin list` 查看指纹。
3. 审查清单、源码和依赖来源，使用输出里的实际指纹执行 `sevolo plugin deps text-width@指纹`，再运行 `sevolo plugin enable text-width@指纹`。在交互终端输入 `/width 你好`，结果为 `4 列`。
4. 离线准备可用 `sevolo plugin deps 包名@指纹 本地wheel目录`。交互命令为 `/deps`。没有 Python 依赖时跳过此步骤。

**依赖与版本。** `requires` 列出须先启用的插件，支持 `["workspace", "helper==1.2.0"]`。插件间只检查启用关系和版本。Python 库在 `dependencies` 中逐个锁定文件名与 SHA256，包括传递依赖。仅支持可从 zip 直接导入的纯 Python wheel，最多 16 个，每个最多 8 MiB，合计最多 32 MiB。依赖管理器检查版本约束和 Python 兼容性，拒绝源码构建、原生扩展、URL 依赖和 extras。缓存位于 `~/.sevolo/wheels/`，各包只看见自己锁定的依赖。启用和重启只校验缓存，不自动联网或修改宿主 Python 环境。

**隔离范围。** 注册和每次调用都在新的沙箱进程执行，包文件只读。Linux 使用命名空间和系统调用白名单，Windows 使用下述原生隔离。宿主不传递 API Key 环境变量。每次执行限制为 5 秒（宿主授权和服务等待另计）、3 秒 CPU 时间、256 MiB 内存限制。单条 JSON 消息最多 256 KiB，Provider 输入上限为 8 MiB。工具接收参数字典，斜杠命令接收参数文本，两者都返回文本。支持静态徽章、状态和面板。传入的参数对插件可见，返回内容仍可能影响模型。完整开发示例见 `/guide bundles`。

#### 沙箱 Provider 与交互界面

[离线回声示例](examples/plugins/sandbox-demo)同时注册了协议和界面。它不需要模型密钥。可以把目录复制到项目的 `.sevolo/packages/sandbox-demo/`，或运行下面的安装命令。

```bash
sevolo plugin install github:seralice/sevolo/examples/plugins/sandbox-demo@refactor/plugin-kernel
sevolo plugin versions sandbox-demo
```

核对源码和权限后，用输出中的实际指纹运行 `sevolo plugin enable sandbox-demo@指纹`。在含有可公开测试内容的 `note.txt` 的目录启动交互终端。

```bash
SEVOLO_API=box-echo SEVOLO_UI=box-ui sevolo
```

输入 `?` 显示帮助，普通文本会回显。输入 `note` 时宿主询问是否允许读取该文件一次。使用 `/grant sandbox-demo@指纹 read:note.txt` 可以记住选择，`/revoke sandbox-demo` 撤销该包在当前项目的全部授权。插件启用与权限授权分开管理。

- `ctx.provider(name, complete)` 每次接收模型名、系统提示和对话历史，返回整轮文本或结构化回答。**只选择可信任其处理对话内容的 Provider**。配置密钥和 SDK 客户端留在宿主。生成器可逐段 yield 文本，最后 return 用量和工具调用，不能重复返回正文。每轮最多 4096 段，增量 JSON 帧合计最多 256 KiB。宿主代理的模型请求仍整轮返回。会话标题在本地生成，避免后台重复调用插件。
- `ctx.ui.frontend(name, render)` 接收启动、输入、任务结果事件，可返回文字、提示符、菜单状态和动作。终端、权限确认、斜杠命令和任务快照由宿主处理，只有用户输入原文能提交任务。

在 API 2 清单中通过 `"permissions": ["read:note.txt"]` 等声明权限。插件在回调中通过 `ctx.request(权限, 可选文本)` 按需申请。每次调用最多 8 次申请，其中模型请求最多 1 次。

| 权限示例 | 授权范围 |
|---|---|
| `read:note.txt`、`create:out.txt` | 读取或新建指定项目文件，UTF-8，最多 64 KiB。拒绝覆盖、隐藏路径和链接 |
| `get:https://example.org/status`、`post:https://example.org/data` | 精确匹配方法和公网 HTTPS 路径，禁止重定向和查询串。只发送插件提供的请求体，使用宿主配置的代理 |
| `model:chat:example` | 通过内置协议调用指定模型，可能计费。提供文本只发送该提示，Provider 省略文本时会转发本轮上下文 |
| `agent-tools` | **高权限**。允许 Provider 提出包括 Bash 在内的 Agent 工具调用，仍受角色、计划模式及危险命令检查约束。必须显式持久授权 |

`/packages` 可查看权限状态。授权记录绑定工作目录、包路径和完整指纹。非交互任务和插件斜杠命令需要事先授权。也可用 `sevolo plugin grant 包名@指纹 权限` 或 `sevolo plugin revoke 包名 [权限]`。拒绝会中止本次回调，撤销对后续请求生效。授权联网可能把已读取的内容发送到外部，请按最小范围授权。完整接口见 `/guide sandbox`。

#### 可信本地包（API 1）

在项目的 `.sevolo/packages/hello/` 或全局的 `~/.sevolo/packages/hello/` 下创建两个文件。清单 `sevolo.json` 中的名称要与目录一致。

```json
{"name": "hello", "api": 1, "requires": []}
```

入口 `plugin.py` 可以同时提供命令和模型工具。

```python
from sevolo import ui

def setup(ctx):
    ctx.command("hello", lambda agent, arg: ui.plain("你好 " + arg), "问好")
    ctx.tool({
        "name": "hello",
        "description": "Return a greeting.",
        "parameters": {"type": "object", "properties": {}}
    }, lambda args: "你好")
```

1. 输入 `/packages` 查看来源和指纹。发现包时只读取清单与入口，不执行它们。
2. 审查代码后，照抄列表里的 `/enable hello@指纹`，再试 `/hello Sevolo`。依赖包须先启用。重名或与内置工具、命令、MCP 工具冲突时会拒绝注册。
3. `/reload` 刷新旧扩展，重载已授权且内容未变的包。它会跳过其他包依赖的包和正在使用的协议或界面。更改入口或清单后，请复核新指纹再启用。注册失败时保留原有注册项。
4. `/disable hello` 停用该包。依赖它的包应先停用。注册的清理函数按逆序执行。Plan 模式不提供外部包的模型工具。

**启停默认持久化。** CLI 在 `~/.sevolo/activations/` 记录选择，启动时核对路径和内容摘要。项目包只在授权的工作目录生效，全局包、GitHub 下载的包和可选内置包的启停对所有项目生效。只想在本次交互试用时，输入 `/enable hello@指纹 --session` 或 `/disable hello --session`。

#### 从 GitHub 安装与切换版本

插件管理命令无需模型密钥。以仓库中的[离线示例](examples/plugins/offline-demo)为例，先下载，再按输出中的路径审查两个文件。

```bash
sevolo plugin install github:seralice/sevolo/examples/plugins/offline-demo@refactor/plugin-kernel
sevolo plugin versions offline-demo
```

确认可信后，运行输出中带有实际指纹的 `sevolo plugin enable offline-demo@指纹`。下面两条命令分别验证自定义协议和交互界面。示例只返回固定文本，无需联网调用模型。

```bash
SEVOLO_API=offline sevolo "hello"
SEVOLO_API=offline SEVOLO_UI=preview sevolo
```

| 操作 | 命令 |
|---|---|
| 查看来源、版本、提交与指纹 | `sevolo plugin list` 或 `/packages` |
| 并排下载，不自动切换 | `sevolo plugin update 包名 [分支、标签或提交]`，省略版本取仓库默认分支的最新提交 |
| 选择已审查版本 | `sevolo plugin enable 包名@指纹` |
| 切回上次核准且文件仍在的版本 | `sevolo plugin rollback 包名` 或 `/plugin-rollback 包名`。单独的 `/rollback` 用于源码快照 |
| 停用和移除 | `sevolo plugin disable 包名`，然后 `sevolo plugin remove 包名@指纹`。保留用于回滚的版本 |

支持公开 GitHub 仓库的根目录或子目录。安装器将分支或标签解析到一个提交，下载清单和列出的文件。API 1 使用固定入口 `plugin.py`。API 2 支持最多 64 个代码与资源文件，单文件最多 1 MiB，含清单总计最多 8 MiB。入口和所有声明文件的路径与内容都计入指纹。清单可声明 `"version": "1.0.0"`。安装器不执行入口，也不安装依赖。

#### Provider 和界面

可信的 API 1 包可用 `ctx.provider` 注册协议，用 `ctx.ui.frontend` 提供交互界面，或通过 `badge`、`status`、`panel` 给终端添加文字。启用后，用 `/api` 或 `SEVOLO_API` 选择协议，用 `SEVOLO_UI` 选择交互界面。也可在 `~/.sevolo/config.json` 设置 `api` 和 `ui`。新界面只接管交互入口，单次任务和管道输入继续使用原流程。子 Agent 为选中的协议创建独立实例，不继承外部包的界面、命令和工具。开发接口见 `/guide plugins`。

**仅在信任作者和代码时启用 API 1。** 这类插件与 CLI 共用进程及用户权限。指纹仅覆盖清单和入口，不能验证作者、导入的其他模块或外部资源。注册回滚只撤销框架管理的注册和显式清理操作，无法撤销任意文件写入。全局 `~/.sevolo/extensions/*.py` 仍按用户权限自动执行。项目旧扩展默认跳过。如需保留，在用户 `~/.sevolo/config.json` 的 `trusted_project_extensions` 对象中，以入口绝对路径（正斜杠）为键，填入审核过的原始文件的 64 位小写 SHA-256 十六进制摘要。修改后需重新核准。安全模式跳过两者。更多接口见 `/guide tool-development`。

### 生命周期钩子

| 事件 | 时机 | 返回值 |
|---|---|---|
| `session_start` | 启动时一次 | — |
| `before_agent_start(system)` | 每个任务开始 | 新的系统提示词 |
| `turn_start(step)` | 每次调用模型前 | — |
| `tool_call(None, call)` | 执行工具前 | 字符串表示拦截，作为拒绝原因返回给模型 |
| `tool_result(output, call)` | 执行工具后 | 新的工具输出 |
| `agent_end(answer)` | 任务结束 | — |

普通事件按加载顺序链式执行，返回值为 `None` 时保留当前值。`tool_call` 使用独立的参数副本，首个非空拒绝理由生效。已核准的旧版 `register(agent)` 单文件扩展在下一个任务开始时重新加载。以下是一个示例。

```python
def register(agent):
    def block_curl(_, call):
        if "curl" in call["args"].get("command", ""):
            return "禁止使用 curl"
    agent.on("tool_call", block_curl)
```

内置保护和压缩策略如下。

- `readonly`：优先检查只读模式和写入范围，Plan 允许已配置的 MCP 查询，隐藏其他外部工具和写工具。
- `permission_gate`：交互式 Build 命令需审批，见下方“命令审批”。
- `output_limit`：工具输出超过 4000 字符时截断
- `compact`：上下文超过阈值时，总结较早的消息（保留最近几条原文，切点不落在工具结果上），原文存档到 `.sevolo/archives/`，摘要里写明存档路径

### Skills（技能）

一个 skill 是 `<目录>/<名字>/SKILL.md`：开头是 `---` 包起来的 frontmatter，至少有 `name` 和 `description`，后面是正文。全局的放 `~/.sevolo/skills/`，项目的放当前目录的 `.sevolo/skills/`，同名时项目的生效。

```markdown
---
name: release
description: 打版本号、改 CHANGELOG、发测试包
---
# 步骤
1. 改 pyproject.toml 的 version
...
```

系统提示词里只列每个 skill 的 name、description 和 SKILL.md 路径，正文不加载，模型判断任务和某个描述相符时再用 bash 读那个文件。格式不对（没有 frontmatter、缺 name / description）的文件跳过并打一行警告，不影响运行。

### MCP 客户端

`mcp.py` 不依赖第三方库：用子进程管道收发 JSON-RPC 2.0 消息，完成 `initialize` 握手、`tools/list`、`tools/call`。请求按 id 登记，由后台读线程配对响应。多个 Server 的工具合并后交给模型，调用时按工具名路由；工具重名时加上 Server 前缀。

### 可中断

Ctrl+C 通过向工作线程注入 `KeyboardInterrupt` 实现，但线程阻塞在网络或子进程的 C 调用里时收不到。所以模型请求、bash 子进程、MCP 调用都改成了 0.1 秒一次的短超时等待：模型请求放到 daemon 线程里跑，外面循环 `join(0.1)`；子进程用 `communicate(timeout=0.1)`；MCP 用 `event.wait(0.1)`。这样无论在等什么，都能在 1 秒内停下。结束 bash 时，Windows 上用 `taskkill /T` 结束整个进程树，不留残留进程。

## 安装与运行

需要 Python 3.10+。Linux 和 macOS 需要 Bash，Windows 可使用 Git Bash 或 PowerShell 7。

### Windows 下的命令执行

在 PowerShell 7 中输入 `sevolo` 即可启动。AI 使用的 `bash` 工具优先选择 Git for Windows 自带的 Git Bash，未找到时使用 `pwsh.exe`。不调用 System32 下的 WSL 启动器。用 `sevolo doctor` 核对实际路径。已设置的 `SEVOLO_BASH` 优先级最高，指定路径不可用时请在 pwsh 里用 `Remove-Item Env:SEVOLO_BASH` 恢复自动选择。

工具名称保持 `bash`，系统提示、工具说明、内置手册和自检会采用实际执行器的语法。选定执行器后，命令出错不会切到另一种 Shell 重试。pwsh 使用无配置文件、非交互模式。计划模式和限定写入范围的子任务只允许一小组单条只读命令。已有 Bash 脚本仍依赖 Bash。

Windows 上 API 2 默认使用 `appcontainer`，无需 Docker。每次调用新建 Python 目录与 AppContainer 配置文件，仅给该容器授予运行目录读取和执行权限。宿主用白名单构造环境，挂起启动进程，加入限制为一个进程的 Job Object 后才恢复。初始化失败即拒绝。用 `sevolo sandbox --json` 检查；设置 `$env:SEVOLO_SANDBOX = 'docker'` 可显式选择容器，删除该变量可恢复默认。

项目文件通过宿主逐项授权，Windows 文件代理拒绝重解析点、硬链接和设备名。系统 ACL 已向应用开放的文件可能仍可见。不要将机密放在公共可读位置、工具参数或不受信任的 Provider 上下文中。

### 任务状态与运行记录

每次执行都会分配任务 ID，Swarm 子任务另外记录父 ID。交互里用 `/tasks`、`/events`、`/stats` 查看当前会话。也能在另一个终端里查询，无需模型密钥。

```powershell
sevolo tasks
sevolo stats --json
$run = (sevolo tasks --json | ConvertFrom-Json).result
$task = ($run.tasks | Where-Object { !$_.parent_id } | Select-Object -First 1).task_id
sevolo events --session $run.session_id --task $task --limit 50 --json
```

独立命令默认选择当前目录最近有运行记录的会话。可加 `--session 会话ID`。用 `--task 任务ID` 查询任务及其子任务，支持至少四位的唯一前缀。事件页用 `next_after` 配合下一次的 `--after`，每页上限 500 项。

- 状态涵盖等待、运行、成功、达到轮次上限、失败、取消、异常中断。自举检查失败会计入失败。检测到进程退出且任务锁已释放时，查询会补记中断，耗时计算到最后一条事件。用 `/resume` 恢复对话，缺失的工具结果标为未知，不自动重放命令。
- `stats` 分别统计主任务和子任务 Token、派发、汇报、工具失败、权限拦截、模型及工具累计耗时。输入已含缓存部分。并行耗时可能重叠，请用任务的 `duration_ms` 查看实际历时。运行记录不覆盖后台标题生成、SDK 内部重试或外部计费。
- 本地 SQLite 记录保存在 `~/.sevolo/sessions/<会话ID>/runtime.sqlite3`，随会话保留。只存结构化事件，不复制指令、参数、输出、原始异常或凭证。原有会话消息仍保存在 `messages.json`。旧会话不补算历史用量。无会话对象时仅保留最近 256 条内存事件。

### 安装命令行工具

v0.2.0 发布到 PyPI 后，可任选一种方式安装：

```bash
uv tool install sevolo
pipx install sevolo
python -m pip install sevolo  # 在虚拟环境内执行
```

也可用 `uvx sevolo --self-check` 临时体验。安装后运行 `sevolo --version` 查看版本，运行 `sevolo` 开始首次配置。用 uv 安装的工具可通过 `uv tool upgrade sevolo` 升级。

### 从源码开发

需要修改自身源码或运行完整回归时，建议在独立虚拟环境中，从仓库根目录以可编辑模式安装。

```bash
python -m pip install -e .
sevolo --self-check         # 离线验证，无需 API 密钥
```

### 从 DevAgent 迁移

旧目录不会被自动移动或删除。首次切换时，请按需迁移：

1. 将 `~/.devagent/config.json` 复制到 `~/.sevolo/config.json`。若新文件已经存在，手动合并需要的字段。将环境变量前缀 `DEVAGENT_` 改为 `SEVOLO_`。
2. 全局数据从 `~/.devagent/` 迁往 `~/.sevolo/`，项目数据从项目中的 `.devagent/` 迁往 `.sevolo/`。按需复制工具、技能、扩展和会话，检查脚本里的旧路径、扩展的 Python 导入和 MCP 启动命令。
3. 保留旧快照在原目录。旧包名与新包名不同，不能混用快照。首次正常启动会建立 Sevolo 的已验证快照。

### 配置与启动

配置优先级：环境变量 > `~/.sevolo/config.json` > 默认值。

交互终端首次运行 `sevolo`，若缺少 API key，会进入配置向导；也可以随时运行
`sevolo init` 修改协议、模型和接口地址。密钥隐藏输入，默认不保存明文；环境变量
里的密钥不会复制到配置文件。首次启动时输入但不保存的密钥仅供本进程使用。
向导不会联网验证，取消不会修改配置，已有的 MCP 等其他字段会保留。
脚本或管道缺少密钥时直接报错，不会停下来等待输入。

```bash
sevolo init           # 交互式配置
sevolo doctor         # 离线检查 Python、依赖、Bash、配置及密钥是否存在
sevolo --help
```

`doctor` 不展示密钥，不启动 Agent、不调用模型；通过只代表本地检查通过，
不能证明网关或模型连接成功。也可以直接用环境变量配置：

```bash
export SEVOLO_API=anthropic          # chat / responses / anthropic
export SEVOLO_MODEL=claude-sonnet-4-5
export SEVOLO_BASE_URL=https://api.anthropic.com
export SEVOLO_API_KEY=...
export SEVOLO_EFFORT=high             # 可选：none / low / medium / high / xhigh / max

sevolo                                  # 交互模式
sevolo "统计当前目录下 Python 文件的总行数"   # 单次任务
python -m sevolo                        # 也可从 Python 模块启动
```

思考强度也可以在交互模式里用 `/effort <档位>` 随时调整，`/effort default` 恢复为不发（用模型默认值）。各协议自动映射：chat 发 `reasoning_effort`，responses 发 `reasoning.effort`，anthropic 发 `output_config.effort`（Anthropic 新模型关不掉思考，`none` 按 `low` 发）。网关或模型不认识这个参数（返回 400 / 422）时，自动去掉它重发一次并提示，之后按模型默认值继续。

MCP Server 写在 `~/.sevolo/config.json` 里（仓库自带一个示范 Server，提供 `calculate`、`get_system_time` 两个工具）：

```json
{
  "mcp_servers": {
    "demo": { "command": "python", "args": ["-m", "sevolo.demo_server"], "plan_tools": ["get_system_time"] }
  }
}
```

计划模式下，主 Agent 可使用每个服务的 `plan_tools` 列表中明确允许的工具。比如在搜索服务的配置中添加 `"plan_tools": ["search", "fetch_page"]`，使用服务原始工具名；服务间重名仍分别授权。省略表示仅在 Build 中使用该服务。只列出你信任的只读查询。工具描述和服务自报的只读标记不能授予权限，宿主也无法保证服务端无副作用。只读子任务和限定路径的 worker 不继承这项授权。

交互模式下的命令：`/help`、`/memory`、`/guide`、`/check`、`/tools`、`/model`、`/api`、`/effort`、`/usage`、`/new`、`/session`、`/resume`、`/system`、`/plan`、`/swarm`、`/agents`、`/agent`、`/back`、`/send`、`/kill`、`/snapshot`、`/rollback`、`/exit`。

### 终端操作

首条消息发送后欢迎页会收起。输入 `/` 查看命令，也可以用中文筛选，例如 `/工具`。用方向键选择，按 Enter 补全，再按 Enter 执行。空闲时按 Shift+Tab 在 Build 和 Plan 间切换，保留当前草稿。子任务运行中或等待确认时不能用快捷键切换。

### 命令审批

交互式 Build 中，模型调用 `bash` 时默认选中拒绝。↑↓ 选择后按 Enter，Esc 或 Ctrl+C 拒绝。审批期间保留输入草稿和光标。可仅允许本次，也可在符合条件时选择 Don't ask。界面显示本次规则：

- `git status *` 包括 `git status`、`git status --short src` 等普通状态查询。
- `git push *` 可跨远端名和分支复用，例如 `git push origin feature/doc`。仅在接受这个范围时选择。

星号仅代表受限的字面参数。强推、删除、未知选项、重定向、复合命令、变量、引用、命令替换、sudo 等只能逐次审批。规则仅保存在当前 Agent 的当前会话，切换、恢复或新建会话后失效，不写入插件授权记录。管道输入不会当作同意；没有终端时只放行满足只读规则的命令。Plan 与限定路径的子任务先执行只读检查，已有授权也不能放行被禁止的操作。文件工具和 MCP 有各自的权限边界，命令审批不覆盖它们。

### 计划模式

默认处于 Build。需要先调研时，主 Agent 可以调用 `enter_plan_mode` 进入 Plan，用户也可以输入 `/plan on`。有可写子任务时须等它结束。进入后立即按只读策略检查后续调用，包括同一批次的调用。子任务也只能调研。模型没有退出 Plan 的工具。

调研结束后，主 Agent 用 `submit_plan` 提交一份可独立阅读的 Markdown。宿主为每版生成独立的 `.sevolo/plans/<时间>-<随机标识>.md` 文件，最多 64 KiB。模型不能指定写入路径。默认终端显示全文，用 PgUp/PgDn 翻页、Home/End 跳首尾、↑↓ 选择、Enter 确认。

| 选项 | 确认后的行为 |
|---|---|
| 新会话执行 | 新开 Build 会话，仅把获批计划作为任务交接。旧对话仍可 `/resume`，旧会话命令授权、已读范围和子任务记录不带入 |
| 保留当前上下文执行 | 在当前会话进入 Build，保留调研历史和已读范围 |
| 继续修改计划 | 留在 Plan，输入修改意见，再提交完整的新版本 |
| 仅保存，稍后执行 | 默认选项。Esc 也只保存，留在 Plan 等待后续指令 |

`/plan show` 查看当前会话的最新提案，`/plan review` 再次审阅。审批期间文件发生变化会取消执行。两种执行方式都会重新开始一次受任务守卫检查的任务，命令审批仍然生效。新会话仍加载正常的项目规范和记忆。单任务和管道输入不会自动执行提案，可在原工作目录启动终端并 `/resume` 原会话后审阅。用户手动 `/plan off`、`/plan` 或 Shift+Tab 切回 Build 只切换模式，不执行计划。

Build 中，主 Agent 可调用 `update_plan` 更新当前会话的进度清单。每次传完整 `plan` 数组，每项包含 `step` 和 `status`（`pending`、`in_progress`、`completed`），同一时间最多一项进行中。终端显示完成数和当前步骤，`/todos` 查看全部，空数组清空进度。更新进度不改动已提交的 Markdown。

在 Plan 下，
`bash` 只放行只读命令（`ls`、`cat`、`grep`、`rg`、`find`、`git status / diff / log / show` 等），限单行字面命令，禁用路径形式的程序名和变量、通配展开，Bash 管道、`;`、`&&` 连接的每一段都要在白名单里；
引号外的 `< > ( )`（重定向、进程替换、子 shell）、命令替换、`find -exec`、`rg --pre`、`git --ext-diff` 这类会写文件或执行外部程序的写法一律拦截。
被拦的命令不执行，原因作为工具结果交给模型。

> 白名单只用来防误操作，不是安全边界：shell 语法太多，真要隔离应该用沙箱（只读文件系统、禁网）。

### 后台子 Agent（swarm）

`/swarm auto` 是默认策略。主 Agent 根据任务能否拆分、预期收益和额外 Token 开销决定是否派发。`/swarm off` 或启动参数 `--no-swarm` 关闭派发。`/swarm on` 或 `--swarm` 鼓励并行调查。例子如下。

```bash
sevolo --swarm "检查调用链与现有测试，修复导入错误并验证"
```

显式开启 On 后，主 Agent 会主动寻找独立任务，例如把调用链和测试预期分开调查，再整合与验收。小改动、强依赖步骤或用户明确要求独立处理时，可以不派发。仅 On 模式下，连续六轮只调用 read 或 bash 并且没有活跃子任务时，第七轮会临时提醒一次。提醒不新增模型请求，不写入聊天历史，但可能影响当轮缓存命中。

主 Agent 可使用以下工具。单任务和交互模式都支持异步派发。

| 工具 | 作用 |
|---|---|
| `spawn_agent` | 一次启动一个独立任务，默认只读 explorer。并行工作可在同一轮派发多次 |
| `agent_status` | 查看进度，指定 name 可查看轨迹与结果 |
| `send_message` | 在子任务下一步补充要求 |
| `wait_agent` | 仅在等待依赖时使用，可指定一个名字，也可等待全部。汇报只投递一次 |
| `close_agent` | 通知指定任务在当前操作结束后停止，已完成的结果仍可查看 |
| `read_evidence` | 用 name、path、offset 和 limit 请求子任务读过的一个范围。文件版本匹配时展示对应行，只为这些行登记编辑权限 |

派发前先确认接口和分工。只读角色 explorer、reviewer、verifier 分别负责调查、审查和验证。worker 必须提供可写文件列表 paths。模型调用的 worker 只能在分配路径上使用 edit/write，所有子任务的 Bash 遵循计划模式过滤，不开放 MCP 和递归派发。主 Agent 负责执行需要完整权限的测试。所有角色共享工作目录，文件工具阻止并发争用，主 Agent 的 Shell 仍须遵守文件分工。这不是系统级隔离。

每个任务最多同时运行 8 个子任务。默认轮数分别为 explorer 10、worker 30、reviewer 12、verifier 15，且不超过主任务的轮数上限。用完操作轮数时可额外请求一次禁工具总结，状态标为部分完成。可在用户配置 config.json 设置如下选项，缺省模型继承主模型，模型覆盖值沿用同一服务端和凭证。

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

为某角色设置独立模型时，在其对象中添加 model 字段。默认向模型提供上表的异步工具。旧版自定义提示若依赖批量派发，可在用户配置中显式设置 `"swarm_legacy_tools": true`，再开启 Swarm。这会额外开放 `swarm`、`agent_send` 和 `agent_kill`。旧批次沿用共享目录与原有 worker 写入权限，不强制声明 paths，且可以额外带一名核验者。需要限制写入范围时，请使用默认的异步接口。Python 调用方仍可使用 `swarm.run`。

#### 上下文长度与任务累计用量

每个 Agent 独立维护上下文。`SEVOLO_MAX_CONTEXT` 的默认值为 272,000，控制该 Agent 在后续轮次何时尝试压缩历史。调整时要考虑所用模型和服务端支持的窗口，并为下一轮工具结果与模型输出留出空间。

CLI 会记录各 Agent 的 Token 用量，单 Agent 和 Swarm 都不会因累计 Token 数停止任务。旧配置项 `swarm_max_tokens` 已失效，可以删除。无人值守模式的主任务仍有 90 轮操作上限。SWE-Bench Pro V2 的累计用量限制仅由[评测脚本](eval/swe_bench_pro_v2/budget.py)执行。

人在终端里：

- 输入框上方常驻面板显示运行中的子 Agent：名字、第几步、耗时、正在执行的命令
- `/agents` 列出本进程的派发数、角色、状态、步数与子任务 Token，`/system` 可核对当前模式提示。`/agent <名字>` 查看详情并**进入它的对话窗口**，之后输入的文字直接发给它；`/back` 返回
- `/kill <名字|all>` 强制终止。Ctrl+C 只中断主任务，后台子 Agent 继续跑完再汇报
- 无人值守（单任务 / 管道）允许主任务并行推进，最终答复前自动收齐未交付的汇报

### 经验记忆

Sevolo 将长期经验和对话历史分开。全局经验放在 `~/.sevolo/memory/global/`，当前项目经验放在启动目录的 `.sevolo/memory/project/`，每个主题一份 UTF-8 Markdown。项目文件应保持本地，注意不要把私有经验提交进版本库。

| 命令 | 用途 |
| --- | --- |
| `/memory` | 查看主题、待确认经验和兼容状态 |
| `/memory stats` | 只读统计已保存的 Sevolo 主题，Plan 模式也可用。两个范围内的同名主题分别计数，不含待确认经验和外部自动记忆 |
| `/memory add project Maven-构建 本项目使用 JDK 21` | 手动保存项目经验 |
| `/memory show project Maven-构建` | 查看一条完整经验 |
| `/memory forget project Maven-构建` | 删除指定主题 |
| `/memory save project` | 确认保存本轮候选，跨项目复用时可改用 `global` |
| `/memory compat claude on` 或 `off` | 仅切换 Claude Code 自动记忆。旧命令 `/memory compat on` 和 `/memory compat off` 仍只影响 Claude Code |
| `/memory compat codex on` 或 `off` | 仅切换 Codex 自动记忆 |

交互式 Build 任务中，模型可在回答末尾提出一条 `Memory: 主题 | 现象、原因、解决方法和验证`。仅当本轮最后一次 Bash 返回 0 且任务及守卫检查成功时，CLI 才提供待确认候选。退出码不能证明经验正确，请在保存前检查内容和作用域。候选随下一条任务或切换会话清除，回答本身仍在会话历史中。没有额外的总结请求。Plan 模式不能写入或删除经验。

每轮任务开始时按输入文字匹配主题名，英文按单词、中文按相邻字对匹配。可在任务里用 `@Maven-构建` 优先指定主题。项目同名经验覆盖全局，同等匹配时项目优先。最多读取 3 条，每条限 1200 字符。保存时不覆盖同名文件。主题用中英文、数字、下划线和连字符，最长 64 个字符。请勿存入密钥、原始日志和用户隐私。

#### 项目说明与外部自动记忆

全局和项目说明默认启用，分别按下表从左到右选取第一份可读、非空的文件。先加载全局说明，再加载项目说明。两者冲突时优先遵循项目说明。

| 范围 | 首选 | 第二选择 | 第三选择 |
| --- | --- | --- | --- |
| 全局 | `~/.sevolo/SEVOLO.md` | `~/.claude/CLAUDE.md` | `~/.codex/AGENTS.md` |
| 项目 | `SEVOLO.md` | `CLAUDE.md` | `AGENTS.md` |

从 Git 子目录启动时使用当前工作树根目录，没有 Git 仓库时使用启动目录。每层最多读取 8000 字符，也识别全小写文件名。用 `/memory` 查看两层选中的文件。选中说明会随提示词发送给当前模型，即使两个自动记忆开关都关闭也会加载。请不要在说明文件中存放密钥。

两种自动记忆均默认关闭，独立控制。`/memory` 会分别显示状态和已启用的目录。命令只影响当前进程，长期设置请在 `~/.sevolo/config.json` 合并以下字段。示例仅启用 Codex。旧字段 `external_memory` 不启用任何自动记忆。

```json
{
  "claude_auto_memory": false,
  "codex_auto_memory": true,
  "codex_memory_version": "auto"
}
```

**[Codex 自动记忆](https://developers.openai.com/codex/memories/)**

- 使用 `CODEX_HOME`，默认 `~/.codex`。`auto` 先查 `memories/`，没有可用的非空索引或摘要时再查 `memories_v2/`。两套目录并存时只选一套，可设为 `v1` 或 `v2` 指定。Sevolo 不解析 Codex 的配置文件。
- 只读加载 `memory_summary.md` 的 User preferences 段（最多 1200 字符）。项目经验按当前任务关键词检索 `MEMORY.md` 的 Task Group 或摘要中引用的 `rollout_summaries/*.md`。要求记录中的绝对 `cwd` 能归入当前工作树。缺少路径、混合项目、无法识别的格式会跳过。每轮最多 3 条项目经验，每条最多 1200 字符。
- 只检查摘要前 32000 字符、登记表前 512000 字符和最多 12 份匹配的摘要文件。不导入整个用户画像，不读取原始会话、`raw_memories.md` 或数据库，不写回 Codex。

**[Claude Code 自动记忆](https://code.claude.com/docs/en/memory)**

- 开启后，Sevolo 尝试只读访问当前仓库对应的 `~/.claude/projects/<项目目录名>/memory/`。支持 `CLAUDE_CONFIG_DIR`，也支持与它一起设置的 `CLAUDE_CODE_PROJECT_DIR_NAME`。不会遍历其他项目或导入会话记录。
- 每次读取 `MEMORY.md` 的前 200 行，最多 6000 字符。按任务关键词匹配索引描述和文件名，最多再读取同目录 3 篇主题，每篇最多 1200 字符。不跟随文件链接或索引中的跨目录路径，不写回 Claude Code。
- 路径推算可能不适用于长路径或自定义存储位置。若 `/memory` 显示的目录不对，请在 Sevolo 用户配置里为主工作树指定实际路径，例如 `"claude_memory_dirs": {"/home/me/repo": "/home/me/custom-memory"}`。Windows 路径键使用正斜杠。不会采用仓库内的 Claude 设置重定向读取位置。

两种自动记忆开启后，选中的偏好、索引或经验会作为上下文发送给当前模型。关闭后从下一轮停止注入，既有对话和已运行的任务不受影响。需要干净上下文时可使用 `/new`。此开关只控制自动加载，不限制用户主动要求的文件访问或其他扩展。

### 开发手册与自我修改

核心提示词和内置开发手册使用英文，默认用用户的语言回复。`/system` 展示基础提示词和当前运行环境。它区分当前工作目录、实际导入的 Sevolo 包、解释器和任务快照状态。分支使用交互界面最近一次观测的结果，写入前仍需核对目标仓库。

每次请求只在基础提示词中列出手册索引和读取命令。模型按需通过 Bash 读取单篇，用户也可用 `/guide` 在本地查看。手册随 wheel 发布。

| 命令 | 内容 |
| --- | --- |
| `/guide architecture` | 源码地图与模块边界 |
| `/guide self-development` | 确认修改目标、保留已有改动、建立验证基线 |
| `/guide tool-development` | 选择工具、技能或扩展，判断项目和全局作用域 |
| `/guide sandbox` | 沙箱 Provider、交互式界面和权限管理 |
| `/guide bundles` | 编写多文件沙箱插件、锁定依赖与测试自举 |
| `/guide plugins` | 注册模型协议和界面，管理插件版本与持久授权 |
| `/guide verification` | 验证分级、失败处理和独立恢复 |

修改受信任的源码仓库时，先用当前解释器在目标根目录运行 `python -m sevolo --self-check`，再复现问题、修改并执行针对性测试。完成后运行 `python -m sevolo --verify-self`。它将包、测试及必要的项目文件复制到临时目录，执行离线自检和 unittest 回归。需要源码仓库且会以当前用户权限执行测试。单独执行验证命令不会覆盖源文件或更新已验证快照。模型按提示选择手册和测试，运行时不会强制每轮跑全套测试。手动回归失败本身不会触发自动回滚。

### 自演进案例

想知道当前项目积累了多少条经验，以前需要在 `/memory` 的列表里逐条数。现在直接输入：

```text
❯ /memory stats
  项目 2 · 全局 1
```

这条命令由 Sevolo 在一次真实模型实验中实现。我们指定了命令、输出格式和验收条件，Sevolo 在隔离副本里用 Bash 修改 [命令处理逻辑](sevolo/commands.py)，编写并运行 [3 个测试](tests/test_memory_stats.py)，覆盖空列表、分范围计数和 Plan 模式。

验收程序独立运行全套回归，再启动新的 CLI 进程，分别检查空目录、仅有一条项目经验以及上例中的混合数据。把生成的补丁应用到另一份干净副本后，61 项测试全部通过。

**新会话能记住什么？** 验收程序代替用户确认保存模型提出的项目经验，其中包含随机校验串。新进程只收到主题名 `@memory-stats` 和取回校验串的要求，模型从按需加载的经验中返回了正确结果。日常使用仍需用户确认保存。

[成功运行记录](https://github.com/seralice/sevolo/actions/runs/52060630019) · [实验方法与限制](eval/self_evolution/README.md)。这次成功运行共发出 11 次模型请求。实验只生成候选补丁，采用前需人工审核。

### 自举自救

启动时、任务修改了包内 Python 源码或内置手册后，自动检查语法、手册可读性与离线调用链。新进程使用临时用户目录、无缓存源码副本和单任务 CLI 入口，通过 OpenAI Chat 适配器发起两轮请求。SDK 网络调用由本地模拟响应替代。第一轮请求 Bash 读取临时文件中的随机串，第二轮核对工具调用 ID、退出码、回填内容和最终回答。自动检查不消耗模型额度。

任务后检查失败，先试跑任务前快照。启动失败则试跑上一次已验证快照。旧版本也失败时保留当前文件，避免因缺少 Bash 或依赖而误回滚。恢复后再运行一次检查。最近一次通过验证的快照会在清理时保留。启动恢复前另外备份当前源码。

```bash
sevolo --self-check         # 只检查，成功返回 0，失败返回非零
sevolo --self-check --live  # 使用配置的模型，可能计费，失败不会触发回滚
sevolo --rollback           # 查看快照
sevolo --rollback <id>      # 手动恢复
sevolo --no-recover         # 禁止启动时自动恢复
python rescue.py              # 在源码根目录执行，适用于启动入口损坏
python -m unittest discover -s tests -v
```

在线验证只允许一次固定的 `cat probe.txt` 调用，使用临时目录，不加载用户工具、MCP、项目指令或第三方扩展。检查覆盖单任务模式，未覆盖交互式流式输出。自动检查仅验证 Chat 协议，其他协议可用在线模式验证。临时目录不提供操作系统沙箱。

救援脚本依赖本安装目录在此版本正常启动后留下的已验证快照。恢复覆盖 `sevolo/` 包内的 Python 源码和 `sevolo/knowledge/*.md`，可能移除快照之后新增的同类文件。旧版纯 Python 快照不改动手册。它无法修复解释器、依赖、用户配置或损坏的快照。恢复后重启进程使用新源码。

### 流式输出与思考折叠

交互模式用全屏布局，在最新消息处输入框位于底部，输出与输入之间留一行。模型接口返回思考流时，单行显示最新内容，结束后折叠为耗时和字数。正文按 Markdown 渲染。`/think` 可查看最近一次思考。

思考内容会随回复原样存进对话历史，下一轮回传给同协议、同模型：DeepSeek 带 tools 的请求必须回传 `reasoning_content`，
否则 400；Anthropic 新模型默认就思考，thinking 块（带 signature）要按原顺序回传；Responses 在 `store=false` 下回传
带 `encrypted_content` 的 reasoning item。换协议或换模型时不回传（签名和加密内容只对产生它的模型有效）。原样回传不改变
请求前缀，不影响缓存。上下文压缩时，保留下来的消息会去掉 Anthropic 的 thinking 块（签名绑定了被摘要替换掉的前文）。
子 Agent 和无人值守模式不流式，避免多个线程抢同一个终端。

部分网关会把整段回答放在一个 chunk 里返回，这种网关下看不到逐字效果，但解析和拼接走的是同一套代码。

### 输入、粘贴和排队

| 操作 | 效果 |
| --- | --- |
| Enter | 空闲时发送。忙时追加指令（Steer），本批工具全部返回后交给模型。若模型已结束本轮，追加指令先于排队任务执行 |
| Alt+Enter 或 Ctrl+Q | 忙时排队（Queue），当前任务成功结束后按提交顺序逐条运行 |
| Alt+↑ 或 Alt+Q | 取回最近一条尚未发送的消息。当前输入会暂存为草稿 |
| Ctrl+C | 确认请求优先拒绝。有输入时清空，空框按 ↑ 可恢复最近 10 条草稿。空框忙时中断主任务，空闲时两秒内连按两次退出 |
| Esc | 先拒绝确认、关闭补全菜单或收起工具详情，否则中断主任务 |
| Ctrl+V 或 Alt+V | 先尝试读取剪贴板图片，再尝试文字。终端接管 Ctrl+V 时可用 Alt+V |
| ← / →、Backspace / Delete、Ctrl+Z | 整块跨过、删除或撤销编辑。空框按 ↑ 也能回看本次会话发过的附件 |
| Shift+Tab | 空闲时切换 Plan / Build |

任务出错、中断或源码自检失败时，剩余消息暂停。用 Alt+↑ 逐条取回，清空队列后可重新发送。
队列和草稿只在当前进程保存。忙时斜杠命令留在输入框，不会排队执行。

支持 bracketed paste 的终端一次粘贴超过 10 行或 1000 个字符时会显示摘要，如 `[Paste #1 · 35 行]`。
发送时展开原文。粘贴或拖入单个本地图片路径会显示 `[Image #2]`，逐字输入路径时第一次回车先确认附件。
图片按插入位置与文字一起发送。交互输入中的 `[image: 路径]` 作为普通文字，单任务和管道模式保留旧语法。
含附件的输入不写入命令历史文件，发送后完整内容仍会存入会话记录。

滚轮、框选复制和右键粘贴由终端管理。Windows Terminal 可在设置中启用 `"copyOnSelect": true`。
右键通常只传文本，贴截图请用 Alt+V。Windows 可用 Pillow 或 PowerShell，macOS 取图需安装 Pillow，
Linux 取图使用 wl-paste 或 xclip。SSH 会话读取远端剪贴板，无法访问本机截图时可传入远端图片路径。

### 输入区与状态栏

左侧色带贯穿输入框和模式行，等待确认时变为橙色。底部显示当前工作目录名和 Git 分支。
上下文用量取自最近一次请求的输入与输出 token 总数。若知道模型窗口大小，可以在
`~/.sevolo/config.json` 中加入 `"context_windows": {"my-model": 128000}`，
把 `my-model` 换成实际模型名。匹配时显示占比，未配置时仅显示用量。
`SEVOLO_MAX_CONTEXT` 只控制自动压缩阈值。默认在上一次请求的输入和输出合计超过 272,000 token 后，于下一轮开始时尝试压缩。使用较小上下文窗口的模型时，请提前调低阈值。

### 查看工具调用

交互模式下，每次调用都有编号。滚动区保留命令摘要、耗时和结果，成功时预览前两行，失败时显示退出码和最后三行。主任务和子 Agent 共用编号，按开始顺序排列。

- 可在配置文件中设置 `"compress_tool_history": true` 试用历史工具输出压缩，默认关闭。仅缩短发送给模型的较早成功结果，保留最近两轮工具输出和会话记录。可能降低前缀缓存命中率。
- 先用 Bash 的 rg -n 定位，再用 read 按行查看（offset 从 1 起，limit 为最多行数，按提示续读）。edit 只修改已读范围，支持单次 old_string/new_string 或 edits 数组批量替换。同一批基于同一份原文匹配，任一项不唯一或重叠则整批取消。write 可新建文件，覆盖前需读完整个文件。连续 edit 会保留已读范围并按替换长度调整位置，未读区域仍需 read。用 write 写入或外部修改后需重新读取。差异仍以红绿 Diff 展示。仅处理工作目录内 1 MiB 以内的 UTF-8 文本。Plan 模式下文件工具仅开放 read，提案由宿主单独保存。
- 修改成功后，左列为旧行号，右列为新行号，红色 - 表示删除，绿色 + 表示新增。
- 快速连按两次 Esc 回退到上一条真实输入并放回编辑框，可连续回退。原会话可通过 /resume 找回，项目文件保持原样。已有文件必须重新 read 才能使用专用工具修改。Bash 仍可运行脚本。
- 按 **Ctrl+O** 隐藏输入区，进入全局只读预览，展开思考、命令、结果和粘贴的文字。图片显示为占位符。
- 方向键、滚轮和 PgUp / PgDn 浏览，Home / End 跳到首尾。再按 Ctrl+O 或 Esc 返回，草稿保留。
- 普通模式用滚轮或 PgUp 上滑时隐藏输入区。滑回底部或开始输入即可恢复，并保留草稿。在聊天输出区或展开预览中按住左键拖选，松手复制可见文字。终端未转发鼠标事件时可尝试按住 Shift 拖选。

预览保留本次交互最近 2000 个显示块，新建或切换会话时清空。
详情显示的是扩展处理后交给模型的内容，无法还原已被输出限制扩展截断的部分。

### 会话持久化

对话不再只存在内存里。每次启动开一个新会话，目录在 `~/.sevolo/sessions/<id>/`：

```
<id>/meta.json      创建 / 更新时间、目录、协议、模型、标题、条数、用量
<id>/messages.json  内部消息格式的完整历史（换协议也能读）
```

- 每步（模型回复、工具结果）结束后整份覆盖，先写 `.tmp` 再 `os.replace`，进程被杀不会留下坏文件
- `/new`（兼容旧命令 `/clear`）返回欢迎页并**新开一个会话**，而不是清空内存继续写同一个文件——第二轮自举评测里会话功能被打回，
  就是因为旧对话被新对话覆盖了
- `/session` 看当前会话的 id、路径、条数；`/resume` 用 ↑/↓ 或 W/S 选择会话，Enter 恢复并回放已保存的消息，Esc 取消。也可用 `/resume <序号|id 前缀>` 直接恢复。
- 新交互会话首轮成功后，后台用主模型额外请求一次标题（可能计费，仅取首条输入的前 600 个文字字符，不带图片或工具）。失败时沿用本地摘要。终端标题随会话显示为 sevolo: 会话标题，空会话显示 sevolo。
  （前缀撞到多个会列出候选）
- 恢复会带回对话历史、用量、上下文大小，以及当时用的协议和模型；原会话在别的目录打开的会提示一句

会话只存对话，不存进程状态：恢复之后 bash 仍然在**当前**目录执行，这一点和 Claude Code 的 `--resume` 一致。

## License

Apache-2.0
