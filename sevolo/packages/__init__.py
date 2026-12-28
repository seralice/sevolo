"""Composition root for the bundled plugins."""

from . import compact, memory, providers, swarm, terminal, workspace

REQUIRED = {"workspace", "memory", "providers", "terminal"}
BUILTINS = {
    "providers": providers.setup,
    "terminal": terminal.setup,
    "workspace": workspace.setup,
    "memory": memory.setup,
    "compact": compact.setup,
    "swarm": swarm.setup,
}
