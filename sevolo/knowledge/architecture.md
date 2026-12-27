# Sevolo architecture

Paths below are relative to the Sevolo checkout. Confirm the active package path in the runtime section. Read the relevant code before relying on this map.

- Startup runs through sevolo/__main__.py or the installed console script into boot.py. boot.py checks the package before importing cli.py. snapshot.py owns backup, validation and recovery. The repository's rescue.py is a separate entry point.
- cli.py selects one-shot, piped or interactive operation. run_one wraps a task in a snapshot guard. repl.py owns input, confirmation, cancellation, steering and queued turns. editor.py maps atomic attachments to model input. ui.py formats output. transcript.py renders the full-screen history and read-only preview. tool_view.py pairs tool summaries with expanded details.
- agent.py builds a prompt per task, calls the provider, dispatches a batch of tools and appends their results. Keep a matching tool result for every call ID before adding another user message. providers.py translates the shared history to each wire protocol. session.py persists it.
- prompt.py composes runtime facts and local instructions. handbook.py lists packaged guides. memory.py ranks note topics before opening selected files. Only the user can confirm a proposal with /memory. Global guidance selects ~/.sevolo/SEVOLO.md, ~/.claude/CLAUDE.md or ~/.codex/AGENTS.md in order. Workspace guidance independently selects SEVOLO.md, CLAUDE.md or AGENTS.md at the project root and takes precedence over global defaults. Claude Code and Codex auto memory are independent, read-only opt-ins. codex_memory.py filters shared stores by task and working directory. skills.py discovers reusable workflows. config.py resolves global and project paths.
- bash.py runs the built-in shell tool. plan.py restricts commands in Plan mode. extensions/ handles confirmation, output limits and compaction. toolbox.py moves user scripts. mcp.py bridges external tools.
- swarm.py constructs workers and verifiers. subagents.py manages background tasks. A child's role, cancellation state and permissions must remain scoped.

For a UI change, trace an input from repl.py through cli.run_one to Agent.run_task. For a provider change, trace both the model request and the tool result on the next turn.
