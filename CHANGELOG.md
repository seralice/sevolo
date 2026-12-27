# 更新记录

## v0.2.0

Sevolo 由 DevAgent 更名而来，保留 Bash 工具、MCP 客户端和三种模型接口。

- 新增项目与全局经验、按主题召回和 `/memory stats`。保存模型提出的经验需要用户确认。
- 支持工具迁移、开发手册、离线自检、源码快照和恢复。
- 终端支持粘贴图片、折叠长文本、排队和查看工具调用。
- 新增首次启动配置向导、`sevolo init`、离线 `sevolo doctor`，并支持隐藏密钥输入。
- 新增 `sevolo --version` 和 `sevolo --help`，无需模型配置即可使用。
- 需要 Python 3.10+ 和 Bash。Windows 用户请安装 Git Bash。

发布后可用 `uv tool install sevolo` 安装，运行 `sevolo --self-check` 检查启动与 Bash 调用。旧用户请按 [迁移说明](https://github.com/seralice/sevolo#从-devagent-迁移) 迁移配置，保留旧快照在原目录。
