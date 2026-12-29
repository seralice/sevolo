"""Session-local append-only event journal. Tasks and counters are projections of the same rows."""

from contextlib import closing
from dataclasses import asdict
import os
import re
import sqlite3
import time

from filelock import FileLock, Timeout

from sevolo.runtime import Event, TOKENS

DB = "runtime.sqlite3"
SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
 seq INTEGER PRIMARY KEY, session_id TEXT, task_id TEXT, parent_id TEXT, role TEXT,
 kind TEXT, time_ms INTEGER, status TEXT, step INTEGER, tool TEXT, duration_ms INTEGER,
 input INTEGER, output INTEGER, cache_read INTEGER, cache_write INTEGER
);
CREATE INDEX IF NOT EXISTS task_events ON events(task_id, seq);
CREATE INDEX IF NOT EXISTS children ON events(parent_id);
CREATE UNIQUE INDEX IF NOT EXISTS one_finish ON events(task_id) WHERE kind='task.finished';
PRAGMA user_version=1;
"""
INSERT = """
INSERT INTO events(session_id,task_id,parent_id,role,kind,time_ms,status,step,tool,duration_ms,
                   input,output,cache_read,cache_write)
VALUES(:session_id,:task_id,:parent_id,:role,:kind,:time_ms,:status,:step,:tool,:duration_ms,
       :input,:output,:cache_read,:cache_write)
"""


def acquire(folder, task_id):
    if not re.fullmatch("[a-f0-9]{32}", task_id):
        raise ValueError("无效任务 ID")
    lease = FileLock(folder / (task_id + ".lock"), thread_local=False)
    lease.acquire(timeout=0)
    return lease


def _connect(folder):
    path = folder / DB
    if path.is_symlink() or folder.is_symlink():
        raise ValueError("运行记录路径无效")
    if not path.exists():
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    db = sqlite3.connect(path, timeout=1)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if not version:
            db.executescript(SCHEMA)
        elif version != 1:
            raise ValueError("运行记录版本不兼容")
        return db
    except BaseException:
        db.close()
        raise


def append(folder, event):
    with closing(_connect(folder)) as db, db:
        return db.execute(INSERT, asdict(event)).lastrowid


def _recover(db, folder):
    # Kernel locks vanish on process death. A slow model or a waiting verifier keeps its lock.
    rows = db.execute("""SELECT * FROM events q WHERE q.kind='task.queued' AND NOT EXISTS
                       (SELECT 1 FROM events f WHERE f.task_id=q.task_id AND f.kind='task.finished')""").fetchall()
    for row in rows:
        try:
            lease = acquire(folder, row["task_id"])
        except Timeout:
            continue
        try:
            with db:
                last = db.execute(
                    "SELECT * FROM events WHERE task_id=? ORDER BY seq DESC LIMIT 1", (row["task_id"],)
                ).fetchone()
                event = Event(
                    row["session_id"],
                    row["task_id"],
                    row["parent_id"],
                    row["role"],
                    "task.finished",
                    time.time_ns() // 1_000_000,
                    status="interrupted",
                    step=last["step"],
                    duration_ms=max(0, last["time_ms"] - row["time_ms"]),
                )
                db.execute(INSERT + " ON CONFLICT DO NOTHING", asdict(event))
        finally:
            lease.release()


PROJECTION = """
SELECT task_id,parent_id,role,min(seq) AS first_seq,
 min(time_ms) AS started_ms, max(step) AS steps,
 coalesce(max(CASE WHEN kind='task.finished' THEN status END),
          max(CASE WHEN kind='task.started' THEN status END),'queued') AS status,
 max(CASE WHEN kind='task.finished' THEN duration_ms END) AS duration_ms,
 sum(kind='model.started') AS model_calls,
 sum(kind='model.finished' AND status='failed') AS model_errors,
 sum(CASE WHEN kind='model.finished' THEN duration_ms ELSE 0 END) AS model_ms,
 sum(kind='tool.started') AS tool_calls,
 sum(kind='tool.finished' AND status='failed') AS tool_errors,
 sum(kind='tool.finished' AND status='denied') AS denied,
 sum(CASE WHEN kind='tool.finished' THEN duration_ms ELSE 0 END) AS tool_ms,
 sum(kind='report.delivered') AS reports,
 sum(kind='session.failed') AS save_errors,
 sum(input) AS input,sum(output) AS output,sum(cache_read) AS cache_read,sum(cache_write) AS cache_write
FROM events
"""
COUNTERS = (
    "model_calls",
    "model_errors",
    "model_ms",
    "tool_calls",
    "tool_errors",
    "tool_ms",
    "denied",
    "reports",
    "save_errors",
    "steps",
    *TOKENS,
)


def query(folder, action, *, task=None, after=0, limit=30):
    result = {"session_id": folder.name if folder else None}
    rows = []
    if folder and (folder / DB).is_file():
        with closing(_connect(folder)) as db:
            _recover(db, folder)
            db.execute("BEGIN")
            where = ""
            params = []
            if task:
                if not re.fullmatch("[0-9a-f]{4,32}", task):
                    raise ValueError("请提供至少四位任务 ID")
                ids = db.execute(
                    "SELECT DISTINCT task_id FROM events WHERE task_id LIKE ? LIMIT 2", (task + "%",)
                ).fetchall()
                if len(ids) != 1:
                    raise ValueError("找不到任务或 ID 前缀不唯一")
                where = " WHERE (task_id=? OR parent_id=?)"
                params = [ids[0][0]] * 2
            if action == "events":
                clause = " AND " if where else " WHERE "
                rows = db.execute(
                    "SELECT * FROM events" + where + clause + "seq>? ORDER BY seq LIMIT ?",
                    (*params, after, limit + 1),
                ).fetchall()
            else:
                sql = PROJECTION + where + " GROUP BY task_id ORDER BY first_seq DESC"
                if action == "tasks":
                    sql += " LIMIT ?"
                    params.append(limit)
                rows = db.execute(sql, params).fetchall()
    elif task:
        raise ValueError("找不到任务")
    if action == "events":
        page = [dict(row) for row in rows[:limit]]
        return dict(
            result,
            events=page,
            has_more=len(rows) > limit,
            next_after=page[-1]["seq"] if page else after,
        )
    if action == "tasks":
        now = time.time_ns() // 1_000_000
        tasks = [dict(row) for row in rows]
        for item in tasks:
            if item["duration_ms"] is None:
                item["duration_ms"] = max(0, now - item["started_ms"])
        return dict(result, tasks=tasks)
    counts = {}
    for row in rows:
        status = row["status"]
        counts[status] = counts.get(status, 0) + 1
    result.update({key: sum(r[key] for r in rows) for key in COUNTERS})
    result["child_tokens"] = sum(r["input"] + r["output"] for r in rows if r["parent_id"])
    result["main_tokens"] = result["input"] + result["output"] - result["child_tokens"]
    result.update(
        tasks=len(rows), statuses=counts, dispatches=sum(r["parent_id"] is not None for r in rows)
    )
    return result
