# Local task history

Use the installed sevolo command or the running interpreter with -m sevolo. These commands need no credentials and execute no model or plugin code.

- sevolo tasks --json lists recent tasks in the latest recorded session for the current directory. Use --session ID for an explicit session. The terminal commands /tasks, /events and /stats default to the current session.
- sevolo events --session ID --task TASK --after 0 --limit 50 --json returns ordered facts for one task and its children. Use next_after for the next page and keep the session fixed. Sequence numbers are local to the session. Use the full ID or a unique prefix of at least four characters for tasks. Omitting --task selects the session.
- sevolo stats --session ID --task TASK --json aggregates counts. main_tokens and child_tokens include input and output. Cache counters describe parts of input. Never add them to total tokens. Model and tool times sum operation durations, which may overlap. Use task duration_ms for elapsed time. A model call is an Agent provider invocation including compaction. This is not a bill or a count of transport retries or background titles.

A run starts when the agent accepts work. Child tasks have their own IDs and retain their parent ID across threads. Background follow-ups use role continuation. Dispatch counts come from child registrations, not tool names or model claims. A queued verifier may be waiting for dependencies. After a child finishes, report.delivered records collection by the parent.

Terminal states are succeeded, limited, failed, cancelled and interrupted. A failed tool can be handled within a successful task. A failed source guard makes the task fail. An abandoned task is marked interrupted on inspection after its OS lock is released. Its duration ends at the last recorded event. Use /resume to review the conversation. Never replay unknown operations automatically. Inspect actual effects before deciding whether a retry is safe.

runtime.py publishes immutable events separately from kernel policy and transformation hooks. runtime_store.py stores a per-session SQLite journal with counters, timestamps, roles and tool names. No command text, raw error, output, model prompt, message text, credential or tool argument belongs in this journal. Session messages remain separate and may contain private data. A journal write error must never prevent work or trigger retries. Sessions from older releases have no historical metrics.

On Windows the user can launch Sevolo from pwsh. The bash tool prefers Git Bash. When Git Bash is absent the host uses pwsh without a profile. Follow the runtime shell syntax. Check sevolo doctor for the executable. Never automatically retry a failed command with another interpreter.
