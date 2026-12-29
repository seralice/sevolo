"""Small prompt index and explicitly requested developer guides."""
import shlex
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "knowledge"
GUIDES = {
    "architecture": "Locate the responsible module and its boundaries.",
    "tool-development": "Create local plugins, scripts, hooks and skills.",
    "runtime": "Inspect task states, Swarm dispatches and usage without calling a model.",
    "management": "Configure Sevolo and use plugins through the JSON CLI.",
    "sandbox": "Use isolated providers, UI events and scoped permissions.",
    "bundles": "Build sandboxed multi-file plugins with locked dependencies.",
    "plugins": "Register providers and frontends, manage approved versions.",
    "self-development": "Before editing Sevolo, identify the checkout and protect existing work.",
    "verification": "Baseline, regression tests, self-check, rollback and restart.",
}


def _read_command(path):
    from sevolo import bash

    if bash.POWERSHELL:
        return "[Console]::Write((Get-Content -LiteralPath '" + path.as_posix().replace("'", "''") + "' -Raw))"
    return "cat " + shlex.quote(path.as_posix())


def index():
    return "\n".join(
        f"- {name} — {description} Read with bash: {_read_command(ROOT / (name + '.md'))}"
        for name, description in GUIDES.items()
    )


def read(name):
    if name not in GUIDES:
        raise ValueError("未知手册，请用 /guide 查看列表")
    text = (ROOT / (name + ".md")).read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"手册为空：{name}")
    return text
