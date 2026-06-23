"""
store.py — SQLite WAL-mode persistence for VALOR results and orchestrator state.

Usage:
    from valor.store import Store
    db = Store()                          # uses ~/.valor/valor_state.db
    run_id = db.start_run(catalog_dir, os_filter, target_host)
    db.checkpoint(run_id, test_id, blocked_subsystems)
    db.save_result(run_id, classified_result)
    db.save_blocked_subsystems(run_id, blocked_subsystems)
    db.complete_run(run_id)

    # On restart:
    run_id = db.find_incomplete_run()
    if run_id:
        state = db.load_recovery_state(run_id)
"""

import sqlite3
import uuid
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


DEFAULT_DB_PATH = Path.home() / ".valor" / "valor_state.db"


@dataclass
class ClassifiedResult:
    test_id: str
    verdict: str           # PASS | FAIL | SOFT_FAIL | SKIP | INCONCLUSIVE
    reason: str
    exit_code: int
    elapsed_seconds: float
    timed_out: bool
    log_path: str
    stdout_snippet: str
    stderr_snippet: str


@dataclass
class RecoveryState:
    completed_test_ids: set
    inconclusive_test_ids: set
    blocked_subsystems: set


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or os.environ.get("VALOR_DB_PATH", DEFAULT_DB_PATH))
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS runs (
                    run_id       TEXT PRIMARY KEY,
                    catalog_dir  TEXT NOT NULL,
                    os_filter    TEXT,
                    target_host  TEXT NOT NULL,
                    transport    TEXT,
                    started_at   TEXT NOT NULL,
                    completed_at TEXT,
                    status       TEXT DEFAULT 'RUNNING'
                );

                CREATE TABLE IF NOT EXISTS results (
                    test_id          TEXT NOT NULL,
                    run_id           TEXT NOT NULL,
                    verdict          TEXT NOT NULL,
                    reason           TEXT,
                    exit_code        INTEGER,
                    elapsed_seconds  REAL,
                    timed_out        INTEGER DEFAULT 0,
                    log_path         TEXT,
                    stdout_snippet   TEXT,
                    stderr_snippet   TEXT,
                    recorded_at      TEXT NOT NULL,
                    PRIMARY KEY (test_id, run_id)
                );

                CREATE TABLE IF NOT EXISTS checkpoints (
                    run_id              TEXT NOT NULL,
                    dispatched_test_id  TEXT NOT NULL,
                    blocked_subsystems  TEXT NOT NULL,
                    checkpoint_at       TEXT NOT NULL,
                    PRIMARY KEY (run_id, dispatched_test_id)
                );

                CREATE TABLE IF NOT EXISTS blocked_subsystems (
                    run_id      TEXT NOT NULL,
                    subsystem   TEXT NOT NULL,
                    added_at    TEXT NOT NULL,
                    PRIMARY KEY (run_id, subsystem)
                );
            """)

    # ── Run lifecycle ──────────────────────────────────────────────────────────

    def start_run(self, catalog_dir: str, target_host: str,
                  os_filter: str = "windows", transport: str = "UNKNOWN") -> str:
        run_id = str(uuid.uuid4())[:8]
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO runs (run_id, catalog_dir, os_filter, target_host, transport, started_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, catalog_dir, os_filter, target_host, transport, _now())
            )
        print(f"[STORE] Run started: {run_id}  target={target_host}  transport={transport}")
        return run_id

    def complete_run(self, run_id: str):
        with self._connect() as conn:
            conn.execute(
                "UPDATE runs SET status='COMPLETE', completed_at=? WHERE run_id=?",
                (_now(), run_id)
            )
        print(f"[STORE] Run complete: {run_id}")

    def find_incomplete_run(self) -> Optional[str]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT run_id FROM runs WHERE status='RUNNING' ORDER BY started_at DESC LIMIT 1"
            ).fetchone()
        return row["run_id"] if row else None

    # ── Result persistence ─────────────────────────────────────────────────────

    def save_result(self, run_id: str, result: ClassifiedResult):
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO results "
                "(test_id, run_id, verdict, reason, exit_code, elapsed_seconds, "
                " timed_out, log_path, stdout_snippet, stderr_snippet, recorded_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (result.test_id, run_id, result.verdict, result.reason,
                 result.exit_code, result.elapsed_seconds, int(result.timed_out),
                 result.log_path, result.stdout_snippet, result.stderr_snippet, _now())
            )

    def save_result_simple(self, run_id: str, test_id: str, verdict: str,
                           reason: str, exit_code: int = 0,
                           elapsed: float = 0.0, stdout: str = "", stderr: str = ""):
        """Convenience wrapper that doesn't require a ClassifiedResult dataclass."""
        r = ClassifiedResult(
            test_id=test_id, verdict=verdict, reason=reason,
            exit_code=exit_code, elapsed_seconds=elapsed, timed_out=False,
            log_path="", stdout_snippet=stdout[-500:], stderr_snippet=stderr[-500:]
        )
        self.save_result(run_id, r)

    # ── Blocker persistence ────────────────────────────────────────────────────

    def save_blocked_subsystems(self, run_id: str, blocked: set):
        with self._connect() as conn:
            conn.execute("DELETE FROM blocked_subsystems WHERE run_id=?", (run_id,))
            for sub in blocked:
                conn.execute(
                    "INSERT OR IGNORE INTO blocked_subsystems (run_id, subsystem, added_at) VALUES (?,?,?)",
                    (run_id, sub, _now())
                )

    # ── Checkpointing ──────────────────────────────────────────────────────────

    def checkpoint(self, run_id: str, next_test_id: str, blocked: set):
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO checkpoints "
                "(run_id, dispatched_test_id, blocked_subsystems, checkpoint_at) VALUES (?,?,?,?)",
                (run_id, next_test_id, json.dumps(sorted(blocked)), _now())
            )

    # ── Recovery ──────────────────────────────────────────────────────────────

    def load_recovery_state(self, run_id: str) -> RecoveryState:
        with self._connect() as conn:
            completed = {r["test_id"] for r in conn.execute(
                "SELECT test_id FROM results WHERE run_id=?", (run_id,)
            )}
            checkpointed = {r["dispatched_test_id"] for r in conn.execute(
                "SELECT dispatched_test_id FROM checkpoints WHERE run_id=?", (run_id,)
            )}
            blocked = {r["subsystem"] for r in conn.execute(
                "SELECT subsystem FROM blocked_subsystems WHERE run_id=?", (run_id,)
            )}
        inconclusive = checkpointed - completed  # dispatched but no result = was in-flight
        return RecoveryState(
            completed_test_ids=completed,
            inconclusive_test_ids=inconclusive,
            blocked_subsystems=blocked
        )

    # ── Reporting ─────────────────────────────────────────────────────────────

    def get_run_summary(self, run_id: str) -> dict:
        with self._connect() as conn:
            run = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
            rows = conn.execute("SELECT verdict, COUNT(*) as n FROM results WHERE run_id=? GROUP BY verdict", (run_id,)).fetchall()
            blocked = [r["subsystem"] for r in conn.execute(
                "SELECT subsystem FROM blocked_subsystems WHERE run_id=?", (run_id,)
            )]
        counts = {r["verdict"]: r["n"] for r in rows}
        return {
            "run_id": run_id,
            "target_host": run["target_host"] if run else "?",
            "transport": run["transport"] if run else "?",
            "started_at": run["started_at"] if run else "?",
            "status": run["status"] if run else "?",
            "PASS": counts.get("PASS", 0),
            "FAIL": counts.get("FAIL", 0),
            "SKIP": counts.get("SKIP", 0),
            "INCONCLUSIVE": counts.get("INCONCLUSIVE", 0),
            "SOFT_FAIL": counts.get("SOFT_FAIL", 0),
            "blocked_subsystems": blocked,
        }

    def print_summary(self, run_id: str):
        s = self.get_run_summary(run_id)
        total = s["PASS"] + s["FAIL"] + s["SKIP"] + s["INCONCLUSIVE"] + s["SOFT_FAIL"]
        sep = "=" * 62
        print(f"\n{sep}")
        print(f"  VALOR Run Summary  [{s['run_id']}]")
        print(sep)
        print(f"  Target      : {s['target_host']}")
        print(f"  Transport   : {s['transport']}")
        print(f"  Started     : {s['started_at']}")
        print(f"  Status      : {s['status']}")
        print(sep)
        print(f"  Total       : {total}")
        print(f"  PASS        : {s['PASS']}")
        print(f"  FAIL        : {s['FAIL']}")
        print(f"  SOFT_FAIL   : {s['SOFT_FAIL']}")
        print(f"  SKIP        : {s['SKIP']}")
        print(f"  INCONCLUSIVE: {s['INCONCLUSIVE']}")
        print(sep)
        print(f"  Blocked     : {', '.join(s['blocked_subsystems']) or 'none'}")
        print(sep)

    def list_runs(self, limit: int = 10):
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT run_id, target_host, transport, started_at, status FROM runs "
                "ORDER BY started_at DESC LIMIT ?", (limit,)
            ).fetchall()
        print(f"\n{'Run ID':<10} {'Target':<18} {'Transport':<8} {'Started':<26} {'Status'}")
        print("-" * 80)
        for r in rows:
            print(f"{r['run_id']:<10} {r['target_host']:<18} {r['transport']:<8} {r['started_at']:<26} {r['status']}")
