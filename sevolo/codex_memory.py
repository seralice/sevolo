"""Read selected Codex summaries. Do not follow transcript paths or inspect raw memories."""
import os
import re
from pathlib import Path

from sevolo import memory

STORES = {"v1": "memories", "v2": "memories_v2"}


def enabled(settings):
    return settings.get("codex_auto_memory") is True


def directory(settings):
    if not enabled(settings):
        return None
    try:
        home = os.environ.get("CODEX_HOME")
        base = Path(home).expanduser() if home else Path.home() / ".codex"
        if not base.is_absolute() or base.is_symlink():
            return None
        version = settings.get("codex_memory_version", "auto")
        for key, name in STORES.items():
            if version not in ("auto", key):
                continue
            folder = base / name
            if folder.is_symlink() or not folder.is_dir():
                continue
            for filename in ("memory_summary.md", "MEMORY.md"):
                path = folder / filename
                if not path.is_symlink() and path.is_file() and path.stat().st_size:
                    return folder
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _read(path, limit):
    try:
        return memory.read(path, limit)
    except (OSError, ValueError):
        return ""


def _belongs(cwd, root):
    """Require a concrete absolute cwd within this worktree, not a project-name match."""
    try:
        path = Path(cwd.strip().strip(" `\"'"))
        if not path.is_absolute() or ".." in path.parts or not path.is_relative_to(root):
            return False
        resolved = path.resolve()
        return resolved.is_relative_to(root) and memory.project_root(resolved) == root
    except (OSError, ValueError, RuntimeError):
        return False


def _groups(registry, root, query):
    # Older MEMORY.md registries group related tasks with cwd metadata per source.
    blocks = re.split(r"(?m)^# Task Group:\s*", registry)[1:]
    for block in blocks:
        paths = re.findall(r"(?m)\bcwd=([^\n;]+?)(?=,\s*\w+=|;|\)|$)", block)
        if not paths or len(paths) != block.count("cwd=") or not all(_belongs(path, root) for path in paths):
            continue
        body = "\n".join(line for line in block.splitlines()
                         if not any(k in line for k in ("rollout_path", "rollout_summaries/", "thread_id", "cwd=")))
        score = len(query & memory.terms(body))
        if score:
            yield score, "MEMORY.md", body.strip()


def _summaries(folder, summary, root, query):
    # V2 uses descriptive pointers. Only open direct filenames, never arbitrary links.
    sources = folder / "rollout_summaries"
    if sources.is_symlink() or not sources.is_dir():
        return
    ranked = []
    for line in summary.splitlines():
        match = re.match(r"^\s*[-*] `?rollout_summaries/([A-Za-z0-9_-]{1,240}\.md)`?(?:\s|$)", line)
        if match:
            score = len(query & memory.terms(line.split("thread_id=")[0]))
            if score:
                ranked.append((score, match[1]))
    for score, name in sorted(ranked, key=lambda item: -item[0])[:12]:
        source = _read(sources / name, 12000)
        header, _, body = source.partition("\n\n")
        paths = re.findall(r"(?m)^cwd: (.+)$", header)
        if len(paths) == 1 and _belongs(paths[0], root) and body.strip():
            yield score, "rollout summary", body.strip()


def notes(root, settings, task):
    folder = directory(settings)
    if not folder:
        return []
    summary = _read(folder / "memory_summary.md", 32000)
    notes = []
    # Never inject a cross-project summary wholesale.
    prefs = re.search(r"(?ims)^## User preferences[ \t]*\n(.*?)(?=^#|\Z)", summary)
    if prefs and prefs[1].strip():
        notes.append("[Codex / user preferences]\n" + prefs[1].strip()[:memory.LIMIT])
    query = memory.terms(memory.task_text(task))
    if not query:
        return notes
    registry = _read(folder / "MEMORY.md", 512000)
    if registry.endswith("…"):
        registry = registry.rpartition("\n# Task Group:")[0]
    items = list(_groups(registry, root, query))
    items.extend(_summaries(folder, summary, root, query))
    seen = set()
    for _, label, body in sorted(items, key=lambda item: -item[0]):
        excerpt = body[:memory.LIMIT]
        if excerpt and excerpt not in seen:
            notes.append(f"[Codex / {label}]\n{excerpt}")
            seen.add(excerpt)
        if len(seen) == memory.TOP_K:
            break
    return notes
