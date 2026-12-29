# API 2 providers, interactive frontends and access

Read bundles for packaging and isolation. See examples/plugins/sandbox-demo for a keyless provider and event-driven frontend. Test with a disposable home and project. Do not grant yourself access or call live models as a test.

On Windows, run sevolo sandbox --json to verify AppContainer startup and the selected backend. Each call uses a new runtime directory. The host assigns the suspended worker to a one-process job before resuming it. Broker permissions are separate from shell approvals.

## Providers

Register ctx.provider("echo", complete). Each complete(request) call receives a fresh JSON object containing model, system, messages, tools and allow_tools. Only select a provider you trust with the whole conversation, including prior tool results. The host does not supply SDK settings, environment credentials or an Agent object.

Return text or a dict with text, optional usage and optional tool_calls. Usage has nonnegative integer input, output, cache_read and cache_write. Calls require unique id, a visible name and a dict of args. The agent-tools permission must be explicitly granted before any tools are offered. It allows the provider to drive agent tools, including Bash, subject to the same host checks as other providers. Treat this as high privilege. Never request it for a text-only provider. A generator may yield text chunks and return optional usage and tool_calls. Omit final text when yielding. The host accepts up to 4096 chunks and 256 KiB of JSON delta frames per turn. It joins chunks for history and unattended output. A delegated model request returns a complete response.

## Interactive UI

Register ctx.ui.frontend("menu", render). Each render(event) runs in a new process. Events have type start, input (with line) or result (with ok). Return a dict with optional plain text, prompt, JSON state and action. The host passes state back on the next event. Actions are continue, exit or submit. Only input events can submit. The default for input is submit. The host runs the original user line through cli.run_one with snapshots. The host owns the terminal, slash commands and permission prompts. Never collect API keys in plugin input.

## Capabilities

List exact permissions in sevolo.json, for example ["read:note.txt","model:chat:example"]. setup runs without access at registration. Use ctx.request inside callbacks. Each invocation allows eight requests and at most one model request.

- ctx.request("read:note.txt") reads UTF-8. ctx.request("create:out.txt", text) creates a file without overwriting. Use simple project-relative file names with existing parent directories. Links and hidden paths are excluded.
- ctx.request("get:https://example.org/status") returns UTF-8. Use post with a text argument for a JSON body. Only public HTTPS paths without redirects, ports or query strings work. Approved network destinations can receive data from a plugin. The host honors its configured HTTPS proxy.
- ctx.request("model:chat:example", prompt) sends only that prompt without tools. A provider can omit the prompt to delegate the current turn, including context, to the configured host SDK. Use chat, responses or anthropic. Authorization names the protocol and exact model. Credentials stay on the host. Requests may incur charges.

Inspect permissions with /packages. A user can allow an interactive request once, use /grant NAME@FINGERPRINT RULE or /revoke NAME [RULE]. CLI equivalents use sevolo plugin grant and revoke. Approval records bind the workspace, package path and full digest. A denied request aborts the callback. Commands and unattended tasks require prior grants. Plan and workers cannot create or POST. Workers cannot request extra project files. Registration and normal callbacks have 256 KiB JSON frames. Provider inputs allow 8 MiB. Network and model waits have separate deadlines. A timeout or revocation cannot undo a request already sent.
