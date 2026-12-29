"""Composition root for the bundled plugins."""

from sevolo.extensions import permission_gate, readonly
from . import compact, memory, planning, providers, swarm, terminal, workspace

POLICIES = ("readonly", "permission_gate")
REQUIRED = frozenset((*POLICIES, "workspace", "memory", "providers", "terminal", "planning"))
BUILTINS = {
    "readonly": readonly.setup,
    "permission_gate": permission_gate.setup,
    "providers": providers.setup,
    "terminal": terminal.setup,
    "workspace": workspace.setup,
    "memory": memory.setup,
    "compact": compact.setup,
    "planning": planning.setup,
    "swarm": swarm.setup,
}
