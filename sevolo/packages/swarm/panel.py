"""Text contributions for the active Swarm tasks."""
import time


def rows(agent):
    active = agent.subagents.active() if agent.subagents else []
    frame = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"[int(time.monotonic() * 10) % 10]
    for sub in active[:3]:
        action = f" · {sub.last_action[:52]}" if sub.last_action else ""
        yield f"{frame} {sub.name} {sub.step_text()} · {sub.elapsed():.0f}s{action}"
    if len(active) > 3:
        yield f"… 还有 {len(active) - 3} 个（/agents 查看）"
