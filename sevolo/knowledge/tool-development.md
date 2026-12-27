# Adding a capability

Check the tool and skill indexes first. Run one-off operations directly. A script is for repeatable work, a skill describes a procedure, and an extension changes agent behavior.

## Scripts

Use the global tools directory for portable utilities with explicit inputs. Keep repository conventions, private data and project-specific dependencies local. If scope is uncertain, start local. Before promoting an existing script, review dependencies and obtain permission. The user can move it with /tools global NAME or /tools project NAME in the CLI.

Create the directory if needed. Do not overwrite an existing file. Use a Bash shebang on line one and a short usage comment on line two. Quote arguments, validate inputs and report errors via exit status. Use bash with the quoted absolute path. Test with disposable input, including a path with spaces and invalid input. Never embed credentials. The next task refreshes the tool list.

## Skills

Use skills/NAME/SKILL.md under the selected configuration directory. Include name and description in YAML front matter between lines containing three hyphens. Keep examples generic. Check discovery on the next task.

## Extensions

Use a Python module defining register(agent) and agent.on(event, callback). Prefer a project extension for local policy. Only change global behavior when the user intends it. Check /extensions after reload. Inspect Agent.emit before editing hooks.

- before_agent_start(system) can return a revised prompt.
- turn_start(step) runs before a model request.
- tool_call(value, call) can return a reason to decline a call. Only Bash has a command argument.
- tool_result(output, call) can return replacement output.
- agent_end(answer) observes completion.

A hook returning None preserves the current value. Preserve permission checks and test both allowed and refused cases. Do not install an extension to grant yourself permissions.
