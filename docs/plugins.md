# 插件与扩展开发指南

本文介绍 Sevolo 的内置包、沙箱插件（API 2）、可信进程内插件（API 1）、生命周期钩子、版本管理和权限授权。

使用前请先了解两类插件的根本区别：

| 类型 | 运行方式 | 权限与风险 | 适用场景 |
| --- | --- | --- | --- |
| API 2（沙箱包） | 每次注册和调用都在独立的沙箱进程中执行 | 默认无网络、不继承 API Key 环境变量，文件、网络和模型访问需逐项申请授权；受 CPU、内存和时长限制 | 第三方工具、自定义命令、沙箱 Provider 和界面 |
| API 1（可信包） | 直接加载进 Sevolo 主进程 | **拥有当前用户的完整权限**，可读写任意文件、访问网络；指纹只覆盖清单和固定入口 `plugin.py` | 自己编写的本地扩展、完全信任来源的包 |

## 内置包与内核调度

每个 Agent 持有独立的注册表。工具声明和调用共用同一份可见工具列表，斜杠命令、帮助与补全也共用同一份命令列表。内核先执行只读与文件范围检查，再执行命令审批，最后才调用普通钩子。任一权限钩子拒绝后立即停止，后面的钩子不能清除拒绝结果。

| 内置包 | 提供的能力 | 默认状态 |
|---|---|---|
| `readonly` | Plan、子任务写入范围与工具可见性 | 必加载 |
| `permission_gate` | 命令审批与会话内授权 | 必加载 |
| `providers` | OpenAI Chat、Responses 和 Anthropic Messages 协议 | 基础包，始终启用 |
| `terminal` | 默认交互终端 | 基础包，始终启用 |
| `workspace` | Bash 和文件工具 | 基础包，始终启用 |
| `memory` | 工作区说明、经验召回、用户确认保存和 `/memory` | 基础包，始终启用 |
| `compact` | 上下文压缩与可选的请求历史缩短 | 默认启用，可停用 |
| `planning` | 计划文件、审批、任务进度、`/plan` 和 `/todos` | 必加载 |
| `swarm` | 并行调度、角色提示、派发工具和 `/agents` 等命令 | 默认启用（Auto），可停用 |

默认挂载九个包，以 **Build + Swarm Auto** 启动。`/swarm off` 保留管理命令，`/disable swarm` 会一起移除该包的工具、提示和命令。`/enable swarm` 恢复包后可用 `/swarm auto` 开启自动派发。有子任务运行时请先等待结束。基础包与必加载策略包始终启用。

## 命令行与自动化管理

管理操作可直接运行，`sevolo plugin ...` 子命令同样可用。运行 `sevolo --help --json` 查询参数形式，管理命令追加 `--json` 后，标准输出为单个 JSON 对象，包含 `schema`、`command`、`ok` 和 `result` 或 `error`。成功退出码为 0，参数错误为 2，操作失败为 1。普通任务以管理命令开头时，用 `sevolo -- 任务` 传入。

```bash
sevolo config show --json
sevolo sandbox --json
sevolo install ./examples/plugins/sandbox-demo --json
sevolo list --json
sevolo update sandbox-demo --json
```

本地安装只复制清单声明的文件。更新会从原目录重新读取，GitHub 来源默认读取远端默认分支 HEAD，也可指定分支、标签或提交。相同内容复用已有版本。安装和更新不执行插件入口，不切换启用版本。项目 `.sevolo/packages/` 下的包已自动发现，无需额外安装。管理命令通过 filelock 串行写入，文件锁超时会返回错误。

用返回的 `result.ref` 替换下面的 `包名@指纹`。先审查来源、文件、依赖、权限和作用域，获得授权后再操作。安装到用户目录的插件一经启用，对所有项目生效。文件、网络和模型权限需要单独按项目批准。

| 操作 | 命令 |
| --- | --- |
| 查看版本详情，准备已审查的依赖 | `sevolo inspect 包名@指纹 --json`、`sevolo deps 包名@指纹 --json` |
| 启用、停用、切回上一版本 | `sevolo enable 包名@指纹`、`sevolo disable 包名`、`sevolo rollback 包名` |
| 查看已启用 API 2 插件的工具参数 | `sevolo tools 包名@指纹 --json` |
| 从标准输入传入 JSON 对象 | `printf '%s' '{}' \| sevolo call 包名@指纹 工具名 - --json` |
| 允许一项声明的权限、撤销授权 | `sevolo grant 包名@指纹 权限`、`sevolo revoke 包名 [权限]` |

`call` 和 `tools` 只恢复内置包和已核准的沙箱插件。调用工具可能使用已有授权，包括会计费的模型权限。插件输出需按不可信数据处理。使用 `sevolo config set model 模型名`、`sevolo config unset model` 修改持久配置，允许字段为 `api`、`model`、`ui`、`effort` 和 `safe_mode`。环境变量优先。密钥和地址只报告是否已配置，仍通过原有配置方式设置。

交互终端内对应的斜杠命令为 `/packages`、`/enable`、`/disable`、`/install`、`/update`、`/remove`、`/versions`、`/plugin-rollback`、`/grant`、`/revoke`、`/deps`、`/reload`。

### 插件启停的持久化

启停默认持久化。CLI 在 `~/.sevolo/activations/` 记录选择，启动时核对路径和内容摘要。项目包只在授权的工作目录生效，全局包、GitHub 下载的包和可选内置包的启停对所有项目生效。只想在本次交互试用时，输入 `/enable hello@指纹 --session` 或 `/disable hello --session`。

## 多文件沙箱包（API 2）

新工具可以打包成多个 Python 模块，使用相对导入并携带 JSON、文本等资源。见[终端列宽示例](../examples/plugins/text-width)。目录名须与清单中的包名相同。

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

1. 沙箱环境要求：Windows 使用原生 AppContainer，或显式选择 Docker 后端；Linux 默认需要用户命名空间、Bubblewrap（需要 `/usr/bin/bwrap` 支持 `--disable-userns`）和 `libseccomp.so.2`。沙箱无法启动时拒绝加载，不会静默降级到宿主进程。其他平台仍可使用原有 CLI 和可信插件。
2. 在源码仓库根目录安装本地示例：`sevolo plugin install ./examples/plugins/text-width`。也可以把示例目录复制到项目的 `.sevolo/packages/`，用 `sevolo plugin list` 查看指纹。
3. 审查清单、源码和依赖来源，使用输出里的实际指纹执行 `sevolo plugin deps text-width@指纹`，再运行 `sevolo plugin enable text-width@指纹`。在交互终端输入 `/width 你好`，结果为 `4 列`。
4. 离线准备依赖可用 `sevolo plugin deps 包名@指纹 本地wheel目录`。交互命令为 `/deps`。没有 Python 依赖时跳过此步骤。

从 GitHub 安装时支持公开仓库的根目录或子目录，格式为 `github:作者/仓库/子目录[@分支、标签或提交]`。`examples/plugins/` 下的示例随当前开发分支提供，合并到默认分支前请显式带上对应分支名，例如 `github:seralice/sevolo/examples/plugins/text-width@refactor/plugin-kernel`；也可以克隆仓库后使用本地路径安装。

### 依赖锁定与资源限制

**依赖与版本。** `requires` 列出须先启用的插件，支持 `["workspace", "helper==1.2.0"]`。插件间只检查启用关系和版本。Python 库在 `dependencies` 中逐个锁定文件名与 SHA256，包括传递依赖。仅支持可从 zip 直接导入的纯 Python wheel，最多 16 个，每个最多 8 MiB，合计最多 32 MiB。依赖管理器检查版本约束和 Python 兼容性，拒绝源码构建、原生扩展、URL 依赖和 extras。缓存位于 `~/.sevolo/wheels/`，各包只看见自己锁定的依赖。启用和重启只校验缓存，不自动联网或修改宿主 Python 环境。

**隔离范围。** 注册和每次调用都在新的沙箱进程执行，包文件只读。Linux 使用命名空间和系统调用白名单，Windows 使用原生隔离。宿主不传递 API Key 环境变量。每次执行限制为 5 秒（宿主授权和服务等待另计）、3 秒 CPU 时间、256 MiB 内存限制。单条 JSON 消息最多 256 KiB，Provider 输入上限为 8 MiB。工具接收参数字典，斜杠命令接收参数文本，两者都返回文本。支持静态徽章、状态和面板。传入的参数对插件可见，返回内容仍可能影响模型。完整开发示例见交互命令 `/guide bundles`。

## 沙箱 Provider 与交互界面

[离线回声示例](../examples/plugins/sandbox-demo)同时注册了协议和界面。它不需要模型密钥。可以把目录复制到项目的 `.sevolo/packages/sandbox-demo/`，或运行下面的安装命令。

```bash
sevolo plugin install ./examples/plugins/sandbox-demo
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

## 沙箱后端与安全模式

### 沙箱后端选择

默认后端：Linux 使用 Bubblewrap，Windows 使用 AppContainer。可选 Docker 后端使用本地 Linux 容器引擎，需提前准备固定摘要的镜像。显式选择后端后，启动失败会拒绝执行，不自动拉取镜像或切换后端。

```bash
docker pull python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
export SEVOLO_SANDBOX=docker
sevolo sandbox --json
```

Docker 仅挂载临时目录中的包文件、依赖和执行器副本，关闭网络，使用只读根目录、非 root 用户和 seccomp 限制。每次调用单独启动容器，总等待时间增加 5 秒启动余量。宿主需能连接本地 Docker 套接字，拥有 Docker 权限的用户应信任本地引擎。文件授权要求宿主支持安全的目录描述符操作，见自检的 `project_files`。当前已在 Linux 验证。

### 安全模式（safe_mode）

通过 `sevolo config set safe_mode true` 或 `SEVOLO_SAFE_MODE=1` 开启。下次启动跳过 API 1、自动加载的传统扩展和 MCP，保留启用记录。内置 Bash、文件工具及已授权的沙箱能力仍可使用。默认关闭（保持旧版行为）。注意：安全模式用于减少自动执行的第三方代码，不等于完整的操作系统隔离。

## 可信本地包（API 1）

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

### Provider、界面与传统扩展

可信的 API 1 包可用 `ctx.provider` 注册协议，用 `ctx.ui.frontend` 提供交互界面，或通过 `badge`、`status`、`panel` 给终端添加文字。启用后，用 `/api` 或 `SEVOLO_API` 选择协议，用 `SEVOLO_UI` 选择交互界面。也可在 `~/.sevolo/config.json` 设置 `api` 和 `ui`。新界面只接管交互入口，单次任务和管道输入继续使用原流程。子 Agent 为选中的协议创建独立实例，不继承外部包的界面、命令和工具。开发接口见 `/guide plugins`。

**仅在信任作者和代码时启用 API 1。** 这类插件与 CLI 共用进程及用户权限。指纹仅覆盖清单和入口，不能验证作者、导入的其他模块或外部资源。注册回滚只撤销框架管理的注册和显式清理操作，无法撤销任意文件写入。全局 `~/.sevolo/extensions/*.py` 仍按用户权限自动执行。项目旧扩展默认跳过。如需保留，在用户 `~/.sevolo/config.json` 的 `trusted_project_extensions` 对象中，以入口绝对路径（正斜杠）为键，填入审核过的原始文件的 64 位小写 SHA-256 十六进制摘要。修改后需重新核准。安全模式跳过两者。更多接口见 `/guide tool-development`。

## 从 GitHub 安装与切换版本

插件管理命令无需模型密钥。以仓库中的[离线示例](../examples/plugins/offline-demo)为例，先下载，再按输出中的路径审查两个文件。

```bash
sevolo plugin install ./examples/plugins/offline-demo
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

## 生命周期钩子

| 事件 | 时机 | 返回值 |
|---|---|---|
| `session_start` | 启动时一次 | 无 |
| `before_agent_start(system)` | 每个任务开始 | 新的系统提示词 |
| `turn_start(step)` | 每次调用模型前 | 无 |
| `tool_call(None, call)` | 执行工具前 | 字符串表示拦截，作为拒绝原因返回给模型 |
| `tool_result(output, call)` | 执行工具后 | 新的工具输出 |
| `agent_end(answer)` | 任务结束 | 无 |

普通事件按加载顺序链式执行，返回值为 `None` 时保留当前值。`tool_call` 使用独立的参数副本，首个非空拒绝理由生效。已核准的旧版 `register(agent)` 单文件扩展在下一个任务开始时重新加载。示例：

```python
def register(agent):
    def block_curl(_, call):
        if "curl" in call["args"].get("command", ""):
            return "禁止使用 curl"
    agent.on("tool_call", block_curl)
```

内置保护和压缩策略的执行顺序：

1. `readonly`：优先检查只读模式和写入范围，Plan 允许已配置的 MCP 查询，隐藏其他外部工具和写工具。
2. `permission_gate`：交互式 Build 命令需审批。
3. 普通生命周期钩子与第三方扩展。
4. `output_limit`：工具输出超过 4000 字符时截断。
5. `compact`：上下文超过阈值时总结较早的消息（保留最近几条原文，切点不落在工具结果上），原文存档到 `.sevolo/archives/`，摘要里写明存档路径。
