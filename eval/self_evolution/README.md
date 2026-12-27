# Live self-evolution experiment

This is a historical benchmark. The [successful run](https://github.com/seralice/devagent/actions/runs/52060630019) used [292c14e](https://github.com/seralice/devagent/tree/292c14eacd3ae2cfcee03a3ff03a82448baa83c2), before the generated command was adopted. Reproduce it from that revision. The baseline deliberately rejects a checkout that already supports `/memory stats`. To benchmark a new feature, change the task and its acceptance checks together.

The GitHub job uses the sevolo-e2e environment on feat/self-check-toolbox.
Set SEVOLO_BASE_URL (HTTPS ending in /v1), SEVOLO_API_KEY and SEVOLO_MODEL
as environment secrets. The workflow is triggered by edits to its own YAML
on that branch by seralice. Re-running a job incurs additional model costs.
Run offline checks with python -m unittest discover -s eval/self_evolution.

Review the host broker, workflow and image recipe before allowing a run.
Only the broker contacts the configured provider. The provider sees prompts,
source excerpts and tool output. The broker caps calls at 14, total serialized
request characters at 240,000 and requested output at 3,500 tokens per call.
These limits are not a monetary cap. Use a dedicated limited-budget key.

The worker runs without external networking, credentials or a writable
checkout mount. It drives Sevolo's interactive task handler without a TTY,
checks a focused Bash test, accepts the proposed lesson into disposable
project memory and runs the full offline verification. New CLI processes
check counts and explicit topic recall with a random marker. Acceptance is
automated for this experiment only. Nothing writes to real user memory.

Once the changed-file checks pass, candidate.diff is retained for two days, even if later checks fail. Review both code and
tests manually. The experiment measures behavior, not resistance to malicious
generated code. The worker and the generated program share a container.
