# Verifying a change

Use the exact Python executable from the runtime section, quoted for Bash. Run commands from the target checkout. Replace PYTHON below with that executable. Confirm the import points at the intended package before trusting results.

1. Before editing, run PYTHON -m sevolo --self-check. Record the result and run a focused failing example if applicable.
2. After editing, run the relevant regression test, for example PYTHON -m unittest discover -s tests -p test_ui.py -v. For CLI work, also exercise the changed keys in a terminal. For providers, test request construction and tool results. For recovery work, test corruption and restoration only on a disposable copy.
3. In a trusted source checkout run PYTHON -m sevolo --verify-self. It checks an isolated package copy and runs the repository tests in a temporary copy. Tests execute code with your permissions. This is not a security sandbox. Review git diff --check, git diff --cached --check and untracked files separately.
4. The offline probe checks Python syntax, bundled guides, CLI startup, a simulated model request, one fixed Bash call, tool result delivery and the final answer. It cannot prove live provider compatibility. Only use PYTHON -m sevolo --self-check --live with explicit authorization for a potentially billable request. Never print secrets.
5. On failure inspect the first failing stage. Fix and rerun it before repeating the full check. If blocked, preserve unrelated work, revert only your own changes when appropriate and report the remaining failure. Never edit stored snapshots or mark a failed version good.

At task end, a changed active package triggers an offline check. On failure, the guard tries the previous snapshot in isolation before restoring and rechecking. A failed test suite alone does not trigger automatic rollback. If the old version also fails, inspect dependencies and Bash availability. If startup is broken, review recovery options with the user before running rescue.py from the source root. Restart to use changed core modules.
