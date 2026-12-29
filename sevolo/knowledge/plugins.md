# Providers, frontends and plugin versions

This guide covers trusted API 1 code. Read bundles and sandbox for isolated API 2 providers and frontends. A package exposes setup(ctx) in plugin.py. Declare api 1, a unique name, an optional version string and requires in sevolo.json. The package registers during enable, including when no model or UI is running. Defer network activity and client construction until needed. See examples/plugins/offline-demo in the source checkout.

## Mandatory policies

The kernel runs readonly then permission_gate before ordinary tool_call hooks, including for children. Neither can be disabled, replaced or overridden by a manifest. Hooks get separate argument copies and may only add restrictions. Keep command grants in the host. API 1 executes trusted Python and can access process state directly. Use API 2 for isolation.

## Providers

Register ctx.provider("offline", factory). The factory receives a copy of the settings dict and returns an instance with complete(system, messages, tools, allow_tools=True). Respect allow_tools. Return the shared assistant message format, including tool call IDs and normalized usage. A minimal implementation can return providers.assistant("ready", [], providers.make_usage()) from sevolo.providers. Keep the stored history protocol-independent. Optional stream(system, messages, tools, allow_tools, sink) must return the same format. See packages/providers for streaming and usage accounting.

Select with SEVOLO_API, the api config field or /api. Workers build a separate instance using the selected factory. Keep it independent of the parent agent. Other external registrations stay in the parent. Never log settings, keys or headers.

## UI

Register ctx.ui.frontend("preview", run). Interactive startup selects SEVOLO_UI, the ui config field or terminal by default. run(agent, run_one) owns the input loop. Use run_one(agent, text) to retain task checks and snapshots. Return to exit. For a terminal widget, pass a fast, zero-argument function returning plain text to ctx.ui.badge, ctx.ui.status or ctx.ui.panel. Empty text hides the widget. Rendering may repeat frequently. Keep it free of side effects. Switch away from an active protocol or frontend before replacing its package.

## Distribution and review

Use sevolo plugin install github:owner/repo[/directory][@ref] for a public repository. The installer resolves one commit and downloads sevolo.json plus the declared files. API 1 uses only plugin.py. Keep each below 1 MiB and the entry self-contained. Install and update never execute the entry. User approval runs trusted Python with full process access. The digest covers both files, excluding imported code. Avoid hidden dependencies.

Show the user sevolo plugin versions NAME and the code to review. The user chooses sevolo plugin enable NAME@FINGERPRINT. The CLI stores the path and full digest under ~/.sevolo/activations. Project approvals are specific to the working directory. Global and downloaded packages apply across projects. The CLI restores matching approvals in dependency order. Missing or changed files require review. Use /enable NAME@FINGERPRINT --session or /disable NAME --session for a temporary interactive change.

Use sevolo plugin update NAME [ref] to stage another version. The default ref is the repository HEAD. A separate enable selects the reviewed version. Use sevolo plugin rollback NAME or /plugin-rollback NAME to restore the previous approved files if still present. /rollback handles source snapshots. Test with isolated home and project directories, mocked providers and fresh CLI processes.
