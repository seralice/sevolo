# Adding a capability

Check the tool and skill indexes first. Run one-off operations directly. A script is for repeatable work, a skill describes a procedure, and an extension changes agent behavior.

## Scripts

Use the global tools directory for portable utilities with explicit inputs. Keep repository conventions, private data and project-specific dependencies local. If scope is uncertain, start local. Before promoting an existing script, review dependencies and obtain permission. The user can move it with /tools global NAME or /tools project NAME in the CLI.

Create the directory if needed. Do not overwrite an existing file. Use a Bash shebang on line one and a short usage comment on line two. Quote arguments, validate inputs and report errors via exit status. Use bash with the quoted absolute path. Test with disposable input, including a path with spaces and invalid input. Never embed credentials. The next task refreshes the tool list.

## Skills

Use skills/NAME/SKILL.md under the selected configuration directory. Include name and description in YAML front matter between lines containing three hyphens. Keep examples generic. Check discovery on the next task.

## Local packages

For sandboxed tools or commands, read bundles first. This section describes trusted API 1 plugins. Create .sevolo/packages/hello/sevolo.json with {"name":"hello","api":1,"requires":[]} and plugin.py in the same directory. Use ~/.sevolo/packages only when asked for global scope. Dependencies are names of already enabled packages. Keep the entry self-contained. No dependency installer runs.

    def setup(ctx):
        ctx.tool({"name": "hello", "description": "Greet.",
                  "parameters": {"type": "object", "properties": {}}},
                 lambda args: "hello")
        ctx.command("hello", lambda agent, arg: print("hello", arg), "问好")

Register only during setup. ctx.on(event, fn) uses the events below. ctx.prompt(fn) wraps before_agent_start. ctx.on_cleanup(fn) unwinds resources in reverse order on failure, replacement, disable or exit. Tool functions take an argument dict and return text. Use ctx.agent for this agent only. Do not patch global registries.

Test in a disposable directory with a mocked provider. Show the user the files and /packages output. Only the user should enable reviewed code with /enable name@fingerprint. Never enable a package on their behalf. CLI activation persists by default. Append --session for temporary interactive changes. Read the plugins guide for provider, UI and version management. An edit requires fresh review. /disable name removes contributions. API 1 packages run as trusted Python and can access credentials. Only the manifest and entry are fingerprinted. External side effects need explicit cleanup.

## Legacy extensions

Use a Python module defining register(agent) and agent.on(event, callback). Global extensions are trusted. Project files require an absolute forward-slash path and SHA-256 pin in trusted_project_extensions in the user's config.json. Changes require new review. Safe mode skips both. Prefer a reviewed local package. Check /extensions after reload.

- before_agent_start(system) can return a revised prompt.
- turn_start(step) runs before a model request.
- tool_call(value, call) can return a reason to decline a call. Only Bash has a command argument.
- tool_result(output, call) can return replacement output.
- agent_end(answer) observes completion.

A hook returning None preserves the current value. Policy hooks see copies and stop at the first refusal. Preserve permission checks and test both allowed and refused cases. Do not install an extension to grant yourself permissions.
