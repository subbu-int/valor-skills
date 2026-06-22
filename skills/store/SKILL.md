---
name: store
description: >
  SQLite WAL-mode persistence for VALOR results and orchestrator state.
  Provides crash recovery by checkpointing state before each test dispatch.
  On restart, the orchestrator loads the previous checkpoint and resumes from
  where it left off, replaying only tests that were not yet completed.
  Use when: storing a ClassifiedResult, checkpointing pre-dispatch state,
  or recovering run state after crash/restart.
  DO NOT USE FOR: running tests, classification, blocker logic, or SSH setup.
argument-hint: "db_path (default: ~/.valor/valor_state.db)"
user-invocable: false
---

# Store — SQLite WAL Persistence

Crash-safe SQLite store for VALOR results and orchestrator checkpoints.

---

## Database Location

Default: `~/.valor/valor_state.db`  
Override via: `$VALOR_DB_PATH`

---

## Schema

```sql
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS results (
    id               TEXT PRIMARY KEY,      -- test_id e.g. CWF-WIN25-MEM-001
    verdict          TEXT NOT NULL,         -- PASS | FAIL | SKIP | INCONCLUSIVE
    reason           TEXT,                  -- e.g. nonzero_exit, test_timeout
    exit_code        INTEGER,
    elapsed_seconds  REAL,
    timed_out        INTEGER DEFAULT 0,     -- 0/1 bool
    log_path         TEXT,
    stdout_snippet   TEXT,
    stderr_snippet   TEXT,
    run_id           TEXT NOT NULL,         -- UUID for this run
    recorded_at      TEXT NOT NULL          -- ISO-8601 UTC timestamp
);

CREATE TABLE IF NOT EXISTS checkpoints (
    run_id              TEXT NOT NULL,
    dispatched_test_id  TEXT NOT NULL,      -- test about to be dispatched
    blocked_subsystems  TEXT NOT NULL,      -- JSON array of blocked subsystem strings
    checkpoint_at       TEXT NOT NULL,      -- ISO-8601 UTC timestamp
    PRIMARY KEY (run_id, dispatched_test_id)
);

CREATE TABLE IF NOT EXISTS blocked_subsystems (
    run_id      TEXT NOT NULL,
    subsystem   TEXT NOT NULL,
    added_at    TEXT NOT NULL,
    PRIMARY KEY (run_id, subsystem)
);

CREATE TABLE IF NOT EXISTS runs (
    run_id       TEXT PRIMARY KEY,
    catalog_dir  TEXT NOT NULL,
    os_filter    TEXT,
    target_host  TEXT NOT NULL,
    started_at   TEXT NOT NULL,
    completed_at TEXT,
    status       TEXT DEFAULT 'RUNNING'    -- RUNNING | COMPLETE | ABORTED
);
```

---

## API

### `start_run(catalog_dir, os_filter, target_host) → run_id: str`

Inserts a row into `runs`, returns UUID `run_id`. Sets `status = 'RUNNING'`.

### `save_result(result: ClassifiedResult, run_id: str)`

Upsert into `results` table. Commits immediately (WAL mode).

### `save_blocked_subsystems(run_id: str, blocked: set[str])`

Replaces all rows for `run_id` in `blocked_subsystems`. Called by blocker after every `record_fail`.

### `checkpoint(run_id: str, next_test_id: str, blocked_subsystems: set[str])`

Inserts a row into `checkpoints` table before dispatching a test.
This is the crash recovery point: if VALOR crashes between checkpoint and result save,
the test is treated as INCONCLUSIVE on restart.

### `load_recovery_state(run_id: str) → RecoveryState`

Returns:

```python
@dataclass
class RecoveryState:
    completed_test_ids: set[str]      # tests with a stored result
    inconclusive_test_ids: set[str]   # tests checkpointed but no result (were in-flight)
    blocked_subsystems: set[str]      # subsystems blocked at time of crash
```

Used by orchestrator on restart to skip completed tests and recover blocker state.

### `find_incomplete_run() → run_id | None`

Returns the most recent `run_id` with `status = 'RUNNING'`. Returns `None` if none found.
The orchestrator calls this at startup to detect if recovery is needed.

### `complete_run(run_id: str)`

Sets `status = 'COMPLETE'`, `completed_at = now()`.

---

## Recovery Flow (Orchestrator uses this)

1. On startup: call `find_incomplete_run()`
2. If found: call `load_recovery_state(run_id)`
3. Skip tests in `completed_test_ids`
4. Treat tests in `inconclusive_test_ids` as INCONCLUSIVE (store result, do not re-run immediately)
5. Restore `blocked_subsystems` from recovery state
6. Resume from next pending test

---

## Behavioral Rules

- **WAL mode must be set at connection open**, before any read/write.
- **All writes must commit immediately** — no deferred transactions for results or checkpoints.
- **`checkpoint` must be called before `subprocess.run`**, not after.
- **Never delete result rows mid-run** — only append. Idempotent upsert on `test_id`.
- **`valor_state.db` is local to the runner machine** — not stored on the test target.
