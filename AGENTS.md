# Working on Sevolo

- Check Git status, staged and unstaged changes first. Keep unrelated changes intact.
- Use Python 3.10+ and the interpreter with project dependencies. Match the surrounding code and avoid unnecessary dependencies. Keep public CLI messages in Chinese and the core prompt and developer guides in English. Follow the user's language in conversation.
- Read the relevant guide under sevolo/knowledge before changing a subsystem. Add a focused regression test for behavior changes. Keep the prompt index short and package new guide files.
- Maintain matching tool calls and results, permission checks, cancellation, startup and recovery. Test destructive failure scenarios only in disposable copies with isolated home directories.
- From the source root run python -m sevolo --self-check before editing and python -m sevolo --verify-self after changes. Run focused tests and review git diff --check. Exercise changed interactive flows in a terminal. Do not use --live without explicit authorization.
