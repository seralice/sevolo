"""Per-agent runtime. Observers receive immutable facts, never permission or transform hooks."""

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, replace
import threading
import time
import uuid

TERMINAL = frozenset({"succeeded", "limited", "failed", "cancelled", "interrupted"})
TOKENS = ("input", "output", "cache_read", "cache_write")


@dataclass(frozen=True)
class Event:
    session_id: str
    task_id: str
    parent_id: str | None
    role: str
    kind: str
    time_ms: int
    seq: int = 0
    status: str = ""
    step: int = 0
    tool: str = ""
    duration_ms: int = 0
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0


def elapsed(start):
    return (time.monotonic_ns() - start) // 1_000_000


class Runtime:
    """One stream shared with workers. SQLite assigns sequence numbers across processes."""

    def __init__(self):
        self.lock = threading.RLock()
        self.recent = deque(maxlen=256)
        self.observers = []
        self.observer_errors = self.storage_errors = self.sequence = 0

    def subscribe(self, callback):
        with self.lock:
            self.observers.append(callback)

        def unsubscribe():
            with self.lock:
                if callback in self.observers:
                    self.observers.remove(callback)

        return unsubscribe

    def publish(self, task, event):
        with self.lock:
            self.sequence += 1
            seq = self.sequence
            if task.folder is not None:
                try:
                    from sevolo import runtime_store

                    if event.kind == "task.queued":
                        task.lease = runtime_store.acquire(task.folder, task.id)
                    seq = runtime_store.append(task.folder, event)
                except Exception:
                    # An unavailable journal must never repeat a tool or hide a cancellation.
                    self.storage_errors += 1
                    task.folder = None
                    if self.storage_errors == 1:
                        from sevolo import ui

                        ui.error("运行记录写入失败，任务继续执行，本次统计可能不完整")
            event = replace(event, seq=seq)
            self.recent.append(event)
            for callback in tuple(self.observers):
                try:
                    callback(event)
                except (Exception, SystemExit):
                    self.observer_errors += 1

    def queue(self, session, role="main", parent=None):
        return Task(self, session, role, parent)


class Task:
    """One owner finalizes a run, including its guard or worker teardown."""

    def __init__(self, runtime, session, role, parent):
        self.runtime = runtime
        self.session_id = session.id if session else ""
        self.folder = session.folder if session else None
        self.lease = None
        self.id = uuid.uuid4().hex
        self.parent_id = parent.id if parent else None
        self.role = role
        self.step = 0
        self.created = time.monotonic_ns()
        self.status = "queued"
        self.outcome = "succeeded"
        self.emit("task.queued", status=self.status)

    def emit(self, kind, **values):
        self.runtime.publish(
            self,
            Event(
                self.session_id,
                self.id,
                self.parent_id,
                self.role,
                kind,
                time.time_ns() // 1_000_000,
                step=self.step,
                **values,
            ),
        )

    def start(self):
        if self.status == "queued":
            self.status = "running"
            self.emit("task.started", status=self.status, duration_ms=elapsed(self.created))

    def finish(self, status):
        if self.status in TERMINAL:
            return
        if status not in TERMINAL:
            raise ValueError("无效的任务结束状态")
        self.status = status
        try:
            self.emit("task.finished", status=status, duration_ms=elapsed(self.created))
        finally:
            if self.lease:
                try:
                    self.lease.release()
                except OSError:
                    self.runtime.storage_errors += 1
                self.lease = None


@contextmanager
def task_scope(agent, task):
    """CLI owns the guard boundary. Direct run_task calls still get a full lifecycle."""
    if agent.current_task is not None:
        agent.current_task.start()
        yield agent.current_task
        return
    current = agent.runtime.queue(agent.session, "continuation" if task is None else "main")
    agent.current_task = current
    try:
        current.start()
        yield current
    except BaseException as exc:
        current.outcome = "cancelled" if isinstance(exc, KeyboardInterrupt) else "failed"
        raise
    finally:
        agent.current_task = None
        status = current.outcome
        if agent.limited and status == "succeeded":
            status = "limited"
        current.finish(status)


@contextmanager
def operation(task, kind, tool=""):
    if task is None:
        yield None
        return
    start = time.monotonic_ns()
    task.emit(kind + ".started", tool=tool)
    result = {"status": "succeeded"}
    try:
        yield result
    except BaseException as exc:
        result["status"] = "cancelled" if isinstance(exc, KeyboardInterrupt) else "failed"
        raise
    finally:
        task.emit(kind + ".finished", tool=tool, duration_ms=elapsed(start), **result)
