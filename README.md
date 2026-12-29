# Sevolo

Sevolo 是一个在终端里工作的编程智能体。它能按行读取代码、批量编辑文件、运行测试，也能把互相独立的调查交给多个子智能体并行处理。

[使用指南](https://github.com/seralice/sevolo/blob/preview/docs/usage.md) · [模型与 MCP 配置](https://github.com/seralice/sevolo/blob/preview/docs/configuration.md) · [插件开发](https://github.com/seralice/sevolo/blob/preview/docs/plugins.md) · [架构设计](https://github.com/seralice/sevolo/blob/preview/docs/architecture.md)

## 快速开始

使用 Python 3.10 或更高版本。Linux 和 macOS 使用 Bash。Windows 优先使用 Git Bash，也支持 PowerShell 7。

在已激活的 Python 虚拟环境中运行以下命令。

```sh
git clone --branch preview https://github.com/seralice/sevolo.git
cd sevolo
python -m pip install -e .
sevolo --self-check
```

`--self-check` 在本地模拟模型请求，检查工具调用和结果回填，无需 API Key。

进入你信任的项目目录，运行 `sevolo`。如果还没有配置密钥，按提示选择接口，填写模型名和 API Key。支持 OpenAI Chat Completions、OpenAI Responses 和 Anthropic Messages。

> 交互模式下，Shell 命令默认需要审批。文件工具和 MCP 工具各有自己的权限规则。Shell 可以直接改写文件，使用前请检查命令。

## 给已有命令添加参数

启动时默认使用 Build 模式，Swarm 按需分配子任务。输入 `/plan on` 进入 Plan 模式。Sevolo 也可以主动进入 Plan，执行计划需要你确认。

例如，在 Sevolo 源码目录中启动会话后，可以这样提需求。

```text
给 /memory stats 增加一个可选的 --json 参数。
先找到命令入口和现有测试，说明怎么保留默认输出，再给出测试方案。
```

Sevolo 会把提交的计划写入 `.sevolo/plans/`。你可以在当前会话执行、开新会话执行、要求修改，或只保存计划。执行时，`edit` 和 `write` 修改已有文件前必须先用 `read` 读取相应内容。`edit` 的增删会以差异视图显示。

## 项目工具与经验记忆

把常用检查写成 `.sevolo/tools/` 下的脚本，或用插件添加命令和工具。外部服务可以通过 MCP 接入。

如果 Sevolo 提出了值得保留的经验，输入 `/memory save project` 确认保存。以后可以用 `@主题名` 在新会话中引用它。

## 自演进与恢复

当 Sevolo 修改自己的 Python 源码或内置手册时，会在独立进程中自检，失败时尝试恢复快照。快照只覆盖 Sevolo 自身，项目文件仍需用 Git 等工具管理。

上例中的 `/memory stats` 就是 Sevolo 在隔离副本中为自己实现的命令。它还为这条命令编写了 [3 个回归测试](https://github.com/seralice/sevolo/blob/preview/tests/test_memory_stats.py)。补丁通过[独立验证](https://github.com/seralice/sevolo/actions/runs/52060630019)后，经人工审阅[纳入项目](https://github.com/seralice/sevolo/commit/8a1292fb4a2556bb1bdaff2b2ad2edf8d48c795f)。

## 许可证

[Apache-2.0](https://github.com/seralice/sevolo/blob/preview/LICENSE)
