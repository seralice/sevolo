"""Composition root for the bundled plugins."""
from . import compact, memory, swarm, workspace

REQUIRED = {"workspace", "memory"}
BUILTINS = {"workspace": workspace.setup, "memory": memory.setup, "compact": compact.setup, "swarm": swarm.setup}
