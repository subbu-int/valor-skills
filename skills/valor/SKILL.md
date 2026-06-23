---
name: valor
description: >
  VALOR (Autonomous Validation Orchestrator) — drives the full test execution loop:
  catalog → transport negotiate → tool audit → prereq check → blocker pre-check →
  checkpoint → executor dispatch → classifier → blocker update → store.
  Recovers automatically from crashes using SQLite checkpoint state in ~/.valor/valor_state.db.
  Activated via the VS Code Set Agent menu or by invoking @valor.
argument-hint: "catalog_dir, target_host, os (windows|linux), [dry_run], [recover]"
user-invocable: true
---

# VALOR — Autonomous Validation Orchestrator

Drives the complete hardware validation test loop from catalog to persistent results.

---

## Quick Start

```powershell
# Dry-run (catalog preview only)
python src\valor\valor_orchestrator.py `
    --catalog-dir "C:\path\to\testcases" `
    --target-host 10.138.178.164 `
    --os windows `
    --dry-run

# Full run
python src\valor\valor_orchestrator.py `
    --catalog-dir "C:\path\to\testcases" `
    --target-host 10.138.178.164 `
    --os windows `
    --winrm-user Administrator `
    --winrm-pass intel@123

# Recover from crash
python src\valor\valor_orchestrator.py `
    --catalog-dir "C:\path\to\testcases" `
    --target-host 10.138.178.164 `
    --os windows `
    --recover

# List past runs
python src\valor\valor_orchestrator.py --list-runs
```

---

## Implementation Files

| File | Purpose |
|---|---|
| `src/valor/valor_orchestrator.py` | Main orchestration loop |
| `src/valor/store.py` | SQLite WAL persistence (`~/.valor/valor_state.db`) |

---

## Execution Protocol

```
[BOOTSTRAP]
  1. load_catalog(catalog_dir)           → sorted TestDescriptor queue (P0 → layer_order → id)
  2. negotiate_transport(target_host)    → SSH (BatchMode) | WINRM fallback
  3. store.start_run() | store.recover() → run_id, blocked_subsystems
  4. audit_tools(catalog, transport)     → probe all tool paths; pre-skip missing required tools
  5. resolve_required_args(catalog)      → check env vars; pre-skip tests with missing required args

[MAIN LOOP — per test]
  6.  if test in completed_ids           → skip (recovery)
  7.  if test.main_script is None        → SKIP (no_main_script)
  8.  if test.id in pre_skip             → SKIP (prereq_tool_missing)
  9.  if test.id in unresolved_args      → SKIP (missing_required_args)
  10. if test.subsystems ∩ blocked ≠ ∅  → SKIP (blocker)
  11. store.checkpoint(run_id, test.id)  → crash recovery point
  12. executor.dispatch(test, transport) → (exit_code, stdout, stderr, elapsed, timed_out)
  13. classifier.classify(...)           → PASS | FAIL | SOFT_FAIL | SKIP | INCONCLUSIVE
  14. store.save_result(run_id, result)  → persist immediately
  15. if FAIL: blocker.record_fail()     → expand blocked_subsystems per blocking_mode

[POST LOOP]
  16. replay each INCONCLUSIVE once      → store final verdict
  17. store.complete_run(run_id)
  18. store.print_summary(run_id)
```

---

## Transport Auto-Negotiation

```
1. Try SSH BatchMode=yes to target
   → if OK: transport = SSH
2. Try WinRM port 5985 (Negotiate auth) with VALOR_WINRM_USER/PASS
   → if OK: transport = WINRM
3. Both fail → abort
```

---

## Pre-Run Tool Audit

Before the execution loop, all unique tool paths across the catalog are probed on the target:

```
[AUDIT] Tool audit — 9 tools on 10.138.178.164
  ✅  ipmitool        C:\BKCPkg\ipmitool\ipmitool.exe
  ✅  coreinfo        C:\apps\coreinfo\Coreinfo.exe
  ⚠️   mlc             NOT FOUND (optional — steps self-skip)   (2 tests)
  ❌  qat_service     NOT FOUND (required — tests will SKIP)    (3 tests)
```

- Required tool missing → test **pre-skipped** before dispatch
- Optional tool missing → test runs; individual steps self-skip

---

## Blocking Modes

| `blocking_mode` | On FAIL: blocks |
|---|---|
| `subsystem_only` (default) | Only the test's own `subsystems` |
| `cascade` | All entries in `blocks_on_fail` |

`SOFT_FAIL` verdict: recorded but **never** expands `blocked_subsystems`.

---

## Crash Recovery

`store.checkpoint()` is called **before every dispatch**.
On restart with `--recover`:
1. Loads last incomplete `run_id` from `~/.valor/valor_state.db`
2. Skips already-completed tests
3. Marks in-flight tests (checkpointed but no result) as `INCONCLUSIVE`
4. Restores `blocked_subsystems`
5. Resumes from next pending test

---

## Persistent Results

All results written to `~/.valor/valor_state.db` (SQLite WAL mode):

| Table | Contents |
|---|---|
| `runs` | One row per run: run_id, target, transport, status |
| `results` | One row per test per run: verdict, reason, elapsed, snippets |
| `checkpoints` | Pre-dispatch safety record |
| `blocked_subsystems` | Current blocked set per run |

---

## Environment Variables

| Variable | Description |
|---|---|
| `VALOR_WINRM_USER` | WinRM username (default: Administrator) |
| `VALOR_WINRM_PASS` | WinRM password |
| `VALOR_TARGET_HOST` | Default target host |
| `VALOR_DB_PATH` | Override SQLite DB path |
| `VALOR_BMC_IP` | BMC IP for IPMI tests (RAS-003, STO-004, MGMT-001) |
| `VALOR_BMC_USER` | BMC username |
| `VALOR_BMC_PASS` | BMC password |
| `VALOR_PEER_IP` | Peer IP for network throughput tests (NET-002, NET-004) |

---

## Classifier Rules (in priority order)

1. `timed_out` → INCONCLUSIVE
2. `exit_code == -2` → INCONCLUSIVE (transport unreachable)
3. `exit_code == -3` → SKIP (no main_script)
4. Argparse `"error: the following arguments are required"` → INCONCLUSIVE
5. `VERDICT: PASS/FAIL/SKIP/INCONCLUSIVE` in stdout → that verdict (takes priority over exit code)
6. Unmatched `FAIL:` lines + exit_code=0 → INCONCLUSIVE
7. `exit_code == 0` + no error patterns → PASS
8. `exit_code == 0` + error patterns → FAIL
9. `exit_code != 0` → FAIL

---

## When to Use This Skill

| User says | Action |
|---|---|
| `catalog_dir: "..." --target-host ... --dry-run` | Load catalog, print queue, no execution |
| `catalog_dir: "..." --target-host ... --os windows` | Full run: audit → execute → store |
| `Run P0 tests` | Full run using last known catalog_dir and target |
| `recover last run` | Resume with `--recover` flag |
| `show past runs` | Call `--list-runs` |
