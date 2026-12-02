import json
import re as _re
import sqlite3
import threading

from tools.base import YOLO_HOME

DB_PATH = YOLO_HOME / "yolo_v2.db"
_CONNECTION_TIMEOUT_SECONDS = 10

# Persistent shared connection (WAL mode allows safe concurrent reads/writes).
# A single connection avoids repeated open/close overhead on hot paths
# (notification worker every 10s, cron every 60s, every save_session call).
_conn_lock = threading.RLock()
_shared_conn: sqlite3.Connection | None = None


def _connect() -> sqlite3.Connection:
    global _shared_conn
    with _conn_lock:
        if _shared_conn is None:
            conn = sqlite3.connect(
                DB_PATH,
                timeout=_CONNECTION_TIMEOUT_SECONDS,
                check_same_thread=False,
                isolation_level=None,  # autocommit; we manage transactions explicitly
            )
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute("PRAGMA temp_store = MEMORY")
            _shared_conn = conn
        return _shared_conn


class _ConnContext:
    """Context manager wrapper that does NOT close the shared connection."""

    def __init__(self) -> None:
        self.conn = _connect()

    def __enter__(self) -> sqlite3.Connection:
        _conn_lock.acquire()
        return self.conn

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if exc_type is None:
                # Jitter-based retry loop to handle SQLite WAL contention
                import time, random
                max_retries = 5
                retry_min_s = 0.1
                for attempt in range(max_retries):
                    try:
                        self.conn.commit()
                        break
                    except sqlite3.OperationalError as e:
                        if "database is locked" in str(e).lower() and attempt < max_retries - 1:
                            time.sleep(retry_min_s + random.random() * 0.2)
                        else:
                            raise
            else:
                self.conn.rollback()
        finally:
            _conn_lock.release()


def _conn_ctx() -> _ConnContext:
    return _ConnContext()


def _ensure_column_exists(
    conn: sqlite3.Connection, table_name: str, column_name: str, column_definition: str
) -> None:
    # Validate identifiers to prevent SQL injection
    _IDENT_RE = _re.compile(r'^[a-zA-Z_][a-zA-Z0-9_]*$')
    if not _IDENT_RE.match(table_name) or not _IDENT_RE.match(column_name):
        raise ValueError(f"Invalid identifier: {table_name}.{column_name}")
    existing_columns = {
        row[1] for row in conn.execute(f"PRAGMA table_info({table_name})")
    }
    if column_name not in existing_columns:
        conn.execute(
            f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_definition}"
        )


def init_db():
    """Initialize the global Yolo database."""
    with _conn_ctx() as conn:
        cursor = conn.cursor()

        # Sessions Table: Stores persistent conversation history and flags
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                user_id INTEGER PRIMARY KEY,
                history TEXT,
                yolo_mode BOOLEAN,
                think_mode BOOLEAN,
                think_mode_policy TEXT,
                pending_confirmation TEXT,
                last_active TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Background Tasks Table: Tracks long-running autonomous missions
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS background_tasks (
                task_id TEXT PRIMARY KEY,
                user_id INTEGER,
                objective TEXT,
                status TEXT,
                result TEXT,
                history TEXT,
                swarm_id TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                notified BOOLEAN DEFAULT 0
            )
        """)

        # Crons Table: Stores recurring scheduled tasks
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS crons (
                cron_id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                task_description TEXT,
                interval_minutes INTEGER,
                last_run TIMESTAMP,
                next_run TIMESTAMP,
                active BOOLEAN DEFAULT 1
            )
        """)

        # Swarm Messages Table: For inter-agent communication
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS swarm_messages (
                message_id INTEGER PRIMARY KEY AUTOINCREMENT,
                swarm_id TEXT,
                sender_task_id TEXT,
                sender_role TEXT,
                message TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Background Jobs Table: Durable OS execution for builds, renders, downloads, installs, and test suites
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS background_jobs (
                job_id TEXT PRIMARY KEY,
                user_id INTEGER,
                name TEXT,
                kind TEXT,
                command TEXT,
                cwd TEXT,
                env_json TEXT,
                status TEXT,
                pid INTEGER,
                pgid INTEGER,
                exit_code INTEGER,
                attempt INTEGER DEFAULT 1,
                max_retries INTEGER DEFAULT 2,
                progress_pct REAL DEFAULT 0.0,
                progress_stage TEXT DEFAULT '',
                eta_seconds REAL,
                checkpoint_json TEXT DEFAULT '{}',
                expected_artifacts_json TEXT DEFAULT '[]',
                artifact_report_json TEXT DEFAULT '{}',
                diagnosis_json TEXT DEFAULT '[]',
                log_path TEXT DEFAULT '',
                log_summary TEXT DEFAULT '',
                notify_on_complete BOOLEAN DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                started_at TIMESTAMP,
                completed_at TIMESTAMP
            )
        """)

        # Migrations
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cursor.execute("SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 1")
        row = cursor.fetchone()
        current_version = row[0] if row else 0

        if current_version < 1:
            _ensure_column_exists(conn, "sessions", "think_mode", "BOOLEAN")
            _ensure_column_exists(conn, "sessions", "think_mode_policy", "TEXT")
            _ensure_column_exists(conn, "sessions", "pending_confirmation", "TEXT")
            _ensure_column_exists(conn, "background_tasks", "history", "TEXT")
            cursor.execute("INSERT INTO schema_migrations (version) VALUES (1)")
            
        if current_version < 2:
            # Table swarm_messages was added above
            cursor.execute("INSERT INTO schema_migrations (version) VALUES (2)")

        if current_version < 3:
            _ensure_column_exists(conn, "background_tasks", "swarm_id", "TEXT")
            cursor.execute("INSERT INTO schema_migrations (version) VALUES (3)")

        if current_version < 4:
            cursor.execute("INSERT INTO schema_migrations (version) VALUES (4)")


def add_cron(user_id: int, task_description: str, interval_minutes: int):
    if interval_minutes <= 0:
        raise ValueError("interval_minutes must be greater than 0")

    with _conn_ctx() as conn:
        cursor = conn.cursor()
        # Set next_run to now + interval
        cursor.execute(
            """
            INSERT INTO crons (user_id, task_description, interval_minutes, next_run)
            VALUES (?, ?, ?, datetime('now', '+' || ? || ' minutes'))
        """,
            (user_id, task_description, interval_minutes, interval_minutes),
        )


def get_due_crons():
    with _conn_ctx() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT cron_id, user_id, task_description, interval_minutes 
            FROM crons 
            WHERE active = 1 AND (next_run IS NULL OR next_run <= CURRENT_TIMESTAMP)
            ORDER BY next_run ASC
        """)
        return cursor.fetchall()


def update_cron_run(cron_id: int, interval_minutes: int):
    if interval_minutes <= 0:
        raise ValueError("interval_minutes must be greater than 0")

    with _conn_ctx() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE crons 
            SET last_run = CURRENT_TIMESTAMP, 
                next_run = datetime('now', '+' || ? || ' minutes')
            WHERE cron_id = ?
        """,
            (interval_minutes, cron_id),
        )


def list_crons(user_id: int):
    with _conn_ctx() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT cron_id, task_description, next_run FROM crons WHERE user_id = ? AND active = 1 ORDER BY next_run ASC",
            (user_id,),
        )
        return cursor.fetchall()


def delete_cron(cron_id: int, user_id: int):
    with _conn_ctx() as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE crons SET active = 0 WHERE cron_id = ? AND user_id = ?", (cron_id, user_id))
        return cursor.rowcount > 0


def save_session(
    user_id: int,
    history: list,
    yolo_mode: bool,
    think_mode: bool = False,
    think_mode_policy: str = "auto",
    pending_confirmations: list | None = None,
):
    pending_confirmations_json = (
        json.dumps(pending_confirmations) if pending_confirmations is not None else None
    )

    with _conn_ctx() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO sessions (user_id, history, yolo_mode, think_mode, think_mode_policy, pending_confirmation, last_active)
            VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(user_id) DO UPDATE SET
                history=excluded.history,
                yolo_mode=excluded.yolo_mode,
                think_mode=excluded.think_mode,
                think_mode_policy=excluded.think_mode_policy,
                pending_confirmation=excluded.pending_confirmation,
                last_active=CURRENT_TIMESTAMP
        """,
            (
                user_id,
                json.dumps(history, default=str),
                yolo_mode,
                think_mode,
                think_mode_policy,
                pending_confirmations_json,
            ),
        )


def list_sessions():
    with _conn_ctx() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT user_id, last_active FROM sessions ORDER BY last_active DESC"
        )
        return cursor.fetchall()


def load_session(user_id: int):
    with _conn_ctx() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT history, yolo_mode, think_mode, think_mode_policy, pending_confirmation FROM sessions WHERE user_id = ?",
            (user_id,),
        )
        row = cursor.fetchone()
        if row:
            try:
                history = json.loads(row[0]) if row[0] else []
            except json.JSONDecodeError:
                history = []

            pending_confirmations = []
            if row[4]:
                try:
                    pending_confirmations = json.loads(row[4])
                except json.JSONDecodeError:
                    pending_confirmations = []

            raw_policy = str(row[3] or "").strip().lower()
            if raw_policy not in {"auto", "force_on", "force_off"}:
                raw_policy = "force_on" if bool(row[2]) else "auto"

            return (
                history,
                bool(row[1]),
                bool(row[2]),
                raw_policy,
                pending_confirmations,
            )
        return None, None, None, None, None


def add_background_task(task_id: str, user_id: int, objective: str):
    with _conn_ctx() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO background_tasks (task_id, user_id, objective, status)
            VALUES (?, ?, ?, 'running')
        """,
            (task_id, user_id, objective),
        )


def update_background_task(task_id: str, status: str, result: str):
    with _conn_ctx() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE background_tasks SET status = ?, result = ? WHERE task_id = ?
        """,
            (status, result, task_id),
        )


def get_pending_notifications():
    with _conn_ctx() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT task_id, user_id, objective, status, result 
            FROM background_tasks 
            WHERE status IN ('completed', 'failed') AND notified = 0
        """)
        return cursor.fetchall()


def update_background_task_history(task_id: str, history: list):
    with _conn_ctx() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE background_tasks SET history = ? WHERE task_id = ?
        """,
            (json.dumps(history), task_id),
        )


def get_background_task_history(task_id: str) -> list:
    with _conn_ctx() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT history FROM background_tasks WHERE task_id = ?",
            (task_id,),
        )
        row = cursor.fetchone()
        if row and row[0]:
            try:
                return json.loads(row[0])
            except json.JSONDecodeError:
                return []
        return []


def mark_notified(task_id: str):
    with _conn_ctx() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE background_tasks SET notified = 1 WHERE task_id = ?", (task_id,)
        )


def list_background_tasks(user_id: int, limit: int = 5):
    with _conn_ctx() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT task_id, objective, status, created_at 
            FROM background_tasks 
            WHERE user_id = ? 
            ORDER BY created_at DESC 
            LIMIT ?
        """,
            (user_id, limit),
        )
        return cursor.fetchall()


def add_worker_task(task_id: str, user_id: int, role: str, objective: str, swarm_id: str = None):
    with _conn_ctx() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO background_tasks (task_id, user_id, objective, status, swarm_id) VALUES (?, ?, ?, ?, ?)",
            (task_id, user_id, f"[{role}] {objective}", "running", swarm_id),
        )


def get_worker_status(task_id: str) -> dict:
    with _conn_ctx() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT status, result FROM background_tasks WHERE task_id = ?", (task_id,))
        row = cursor.fetchone()
        if row:
            return {"status": row[0], "result": row[1]}
        return {"status": "not_found", "result": None}


def list_worker_tasks(user_id: int, limit: int = 50) -> list[dict]:
    """List role workers owned by a user, excluding detached missions."""
    with _conn_ctx() as conn:
        rows = conn.execute(
            "SELECT task_id, objective, status, created_at FROM background_tasks "
            "WHERE user_id = ? AND task_id GLOB 'w_*' "
            "ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
    return [dict(zip(("task_id", "objective", "status", "created_at"), row)) for row in rows]


def read_worker_task(user_id: int, task_id: str) -> dict | None:
    """Read a worker's full result/history only within its owner's session."""
    with _conn_ctx() as conn:
        row = conn.execute(
            "SELECT task_id, objective, status, result, history, swarm_id, created_at "
            "FROM background_tasks WHERE user_id = ? AND task_id = ? AND task_id GLOB 'w_*'",
            (user_id, task_id),
        ).fetchone()
    if row is None:
        return None
    record = dict(zip(("task_id", "objective", "status", "result", "history", "swarm_id", "created_at"), row))
    try:
        history = json.loads(record["history"] or "[]")
        record["history"] = history if isinstance(history, list) else []
    except (ValueError, TypeError):
        record["history"] = []
    return record


def update_worker_status(task_id: str, status: str, result: str):
    with _conn_ctx() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE background_tasks SET status = ?, result = ? WHERE task_id = ?",
            (status, result, task_id),
        )


def close_db():
    """Close the shared database connection."""
    global _shared_conn
    with _conn_lock:
        if _shared_conn:
            _shared_conn.close()
            _shared_conn = None


def add_swarm_message(swarm_id: str, sender_task_id: str, sender_role: str, message: str):
    """Add a message to the swarm's message bus."""
    with _conn_ctx() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO swarm_messages (swarm_id, sender_task_id, sender_role, message)
            VALUES (?, ?, ?, ?)
            """,
            (swarm_id, sender_task_id, sender_role, message),
        )


def get_swarm_messages(swarm_id: str, limit: int = 50) -> list[dict]:
    """Retrieve recent messages for a specific swarm."""
    with _conn_ctx() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT message_id, sender_task_id, sender_role, message, created_at
            FROM swarm_messages
            WHERE swarm_id = ?
            ORDER BY message_id DESC
            LIMIT ?
            """,
            (swarm_id, limit),
        )
        rows = cursor.fetchall()
        
    # Reverse to return them in chronological order
    rows.reverse()
        
    return [
        {
            "message_id": r[0],
            "sender_task_id": r[1],
            "sender_role": r[2],
            "message": r[3],
            "created_at": r[4]
        }
        for r in rows
    ]


_BACKGROUND_JOB_COLS = (
    "job_id",
    "user_id",
    "name",
    "kind",
    "command",
    "cwd",
    "env_json",
    "status",
    "pid",
    "pgid",
    "exit_code",
    "attempt",
    "max_retries",
    "progress_pct",
    "progress_stage",
    "eta_seconds",
    "checkpoint_json",
    "expected_artifacts_json",
    "artifact_report_json",
    "diagnosis_json",
    "log_path",
    "log_summary",
    "notify_on_complete",
    "created_at",
    "updated_at",
    "started_at",
    "completed_at",
)


def upsert_background_job(job_data: dict) -> None:
    """Insert or update a durable background job record in SQLite."""
    init_db()
    with _conn_ctx() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO background_jobs (
                job_id, user_id, name, kind, command, cwd, env_json, status,
                pid, pgid, exit_code, attempt, max_retries, progress_pct,
                progress_stage, eta_seconds, checkpoint_json,
                expected_artifacts_json, artifact_report_json, diagnosis_json,
                log_path, log_summary, notify_on_complete, created_at,
                updated_at, started_at, completed_at
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                COALESCE(?, CURRENT_TIMESTAMP), CURRENT_TIMESTAMP, ?, ?
            )
            ON CONFLICT(job_id) DO UPDATE SET
                user_id=excluded.user_id,
                name=excluded.name,
                kind=excluded.kind,
                command=excluded.command,
                cwd=excluded.cwd,
                env_json=excluded.env_json,
                status=excluded.status,
                pid=excluded.pid,
                pgid=excluded.pgid,
                exit_code=excluded.exit_code,
                attempt=excluded.attempt,
                max_retries=excluded.max_retries,
                progress_pct=excluded.progress_pct,
                progress_stage=excluded.progress_stage,
                eta_seconds=excluded.eta_seconds,
                checkpoint_json=excluded.checkpoint_json,
                expected_artifacts_json=excluded.expected_artifacts_json,
                artifact_report_json=excluded.artifact_report_json,
                diagnosis_json=excluded.diagnosis_json,
                log_path=excluded.log_path,
                log_summary=excluded.log_summary,
                notify_on_complete=excluded.notify_on_complete,
                updated_at=CURRENT_TIMESTAMP,
                started_at=COALESCE(excluded.started_at, background_jobs.started_at),
                completed_at=excluded.completed_at
            """,
            (
                job_data["job_id"],
                int(job_data.get("user_id", 1)),
                job_data.get("name", ""),
                job_data.get("kind", "custom"),
                job_data.get("command", ""),
                job_data.get("cwd", ""),
                json.dumps(job_data.get("env", {})),
                job_data.get("status", "running"),
                job_data.get("pid"),
                job_data.get("pgid"),
                job_data.get("exit_code"),
                int(job_data.get("attempt", 1)),
                int(job_data.get("max_retries", 2)),
                float(job_data.get("progress_pct", 0.0)),
                job_data.get("progress_stage", ""),
                job_data.get("eta_seconds"),
                json.dumps(job_data.get("checkpoint", {})),
                json.dumps(job_data.get("expected_artifacts", [])),
                json.dumps(job_data.get("artifact_report", {})),
                json.dumps(job_data.get("diagnosis", [])),
                job_data.get("log_path", ""),
                job_data.get("log_summary", ""),
                1 if job_data.get("notify_on_complete", True) else 0,
                job_data.get("created_at"),
                job_data.get("started_at"),
                job_data.get("completed_at"),
            ),
        )


def _row_to_job_dict(row: tuple) -> dict:
    rec = dict(zip(_BACKGROUND_JOB_COLS, row))
    for json_col, field_name, default_val in (
        ("env_json", "env", {}),
        ("checkpoint_json", "checkpoint", {}),
        ("expected_artifacts_json", "expected_artifacts", []),
        ("artifact_report_json", "artifact_report", {}),
        ("diagnosis_json", "diagnosis", []),
    ):
        raw = rec.pop(json_col, None)
        try:
            rec[field_name] = json.loads(raw) if raw else default_val
        except Exception:
            rec[field_name] = default_val
    rec["notify_on_complete"] = bool(rec.get("notify_on_complete", 1))
    return rec


def get_background_job(job_id: str) -> dict | None:
    """Retrieve a single background job record by ID."""
    init_db()
    with _conn_ctx() as conn:
        row = conn.execute(
            f"SELECT {', '.join(_BACKGROUND_JOB_COLS)} FROM background_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
    return _row_to_job_dict(row) if row else None


def list_background_jobs(user_id: int | None = None, limit: int = 20) -> list[dict]:
    """List durable background jobs ordered by creation time descending."""
    init_db()
    with _conn_ctx() as conn:
        if user_id is not None:
            rows = conn.execute(
                f"SELECT {', '.join(_BACKGROUND_JOB_COLS)} FROM background_jobs "
                "WHERE user_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT {', '.join(_BACKGROUND_JOB_COLS)} FROM background_jobs "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
    return [_row_to_job_dict(r) for r in rows]
