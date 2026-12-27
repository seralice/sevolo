# Editing Sevolo itself

1. Confirm the requested behavior and a concrete acceptance check. A request to modify the user's app does not authorize changes to Sevolo. In Plan mode, inspect and propose only.
2. Compare the intended checkout with the active package. Check the target's pyproject.toml, sevolo/ directory and Git root. Run git status --short --branch, git diff and git diff --cached there. Use the supplied workspace guidance. Honor the external memory setting. If editing a different checkout, its changes are outside the active guard. Never silently patch site-packages. If the target is ambiguous, ask before writing.
3. Read the architecture and verification guides. Establish a passing offline baseline and reproduce the issue. Record existing failures. Ensure the target can be recovered before changing core files. If the task snapshot failed, use an isolated copy or worktree and preserve the original. Never discard user edits.
4. Prefer a small script, skill or hook when sufficient. Keep production changes focused, follow adjacent code and add a regression test. Avoid new dependencies unless needed. Cover path quoting, UTF-8, user cancellation and platform differences where relevant. Update documentation for changed behavior.
5. Treat boot.py, snapshot.py, probe.py and rescue.py as recovery infrastructure. Test changes to them on a disposable copy first. Never weaken a check to get a pass. Keep a recovery path independent of changed code. Do not run concurrent writers on the same sources.
6. Verify in a new process before claiming success. Review the final diff and explicitly report changed files, checks, remaining risk and whether restart is required. Only commit, push or merge as authorized.

The running process may still contain old modules. The task guard covers Python files and packaged Markdown guides under its active sevolo/ directory. It does not protect dependencies, packaging metadata, tests, rescue.py, external extensions or the user's project.
