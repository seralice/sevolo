# Sevolo

Sevolo 是一个在终端里工作的编程智能体。它通过 Bash 搜索代码、修改文件、运行测试，也能把反复用到的命令写成脚本，留给下次任务直接调用。

[使用指南](https://github.com/seralice/sevolo/blob/main/docs/usage.md) · [模型与 MCP 配置](https://github.com/seralice/sevolo/blob/main/docs/configuration.md) · [扩展开发](https://github.com/seralice/sevolo/blob/main/docs/extensions.md) · [架构设计](https://github.com/seralice/sevolo/blob/main/docs/architecture.md)

## 快速开始

需要 Python 3.10+ 和 Bash。Windows 用户可安装 [Git for Windows](https://gitforwindows.org/)，其中包含 Git Bash。

在已激活的 Python 虚拟环境中运行以下命令。

```sh
git clone https://github.com/seralice/sevolo.git
cd sevolo
python -m pip install -e .
sevolo --self-check
```

`--self-check` 在本地模拟模型请求，检查工具调用和结果回填，无需 API Key。

进入你信任的项目目录，运行 `sevolo`。如果还没有配置密钥，按提示选择接口，填写模型名和 API Key。支持 OpenAI Chat Completions、OpenAI Responses 和 Anthropic Messages。

> 请只在可信项目中启动。Sevolo 会自动加载 `.sevolo/extensions/` 下的 Python 扩展，这些代码拥有当前用户的权限。

## 给已有命令添加参数

想先了解改动范围，可以输入 `/plan on`。Sevolo 会限制可用的 Bash 命令，先调查代码并给出实施步骤。

例如，在 Sevolo 源码目录中启动会话后，可以这样提需求。

```text
给 /memory stats 增加一个可选的 --json 参数。
先找到命令入口和现有测试，说明怎么保留默认输出，再给出测试方案。
```

检查方案后，输入 `/plan off` 切回 Build，再告诉 Sevolo 要执行哪些步骤。按 `Ctrl+O` 可以展开命令和输出，任务运行时按 `Esc` 中断。

## 项目工具与经验记忆

让 Sevolo 把检查步骤写入 `.sevolo/tools/`，下次任务就能找到这些脚本。需要在工具执行前后运行自己的代码时，可以编写 Python 扩展。外部服务可以通过 MCP 接入。

如果 Sevolo 提出了值得保留的经验，输入 `/memory save project` 确认保存。以后可以用 `@主题名` 在新会话中引用它。

## 自演进与恢复

当 Sevolo 修改自己的 Python 源码或内置手册时，会在独立进程中自检，失败时尝试恢复快照。快照只覆盖 Sevolo 自身，项目文件仍需用 Git 等工具管理。

上例中的 `/memory stats` 就是 Sevolo 在隔离副本中为自己实现的命令。它还为这条命令编写了 [3 个回归测试](https://github.com/seralice/sevolo/blob/main/tests/test_memory_stats.py)。补丁通过[独立验证](https://github.com/seralice/sevolo/actions/runs/52060630019)后，经人工审阅[纳入项目](https://github.com/seralice/sevolo/commit/8a1292fb4a2556bb1bdaff2b2ad2edf8d48c795f)。

## 许可证

[Apache-2.0](https://github.com/seralice/sevolo/blob/main/LICENSE)
