---
name: blocker
description: >
  Core VALOR differentiator. Maintains a blocked_subsystems set that grows when tests fail.
  Before dispatching each test, checks if the test's subsystems overlap with blocked_subsystems.
  If overlap exists, marks the test SKIP and does not dispatch it. On FAIL verdict, expands
  blocked_subsystems according to the test's blocking_mode (cascade or subsystem_only).
  Supports SOFT_FAIL verdict — outcome recorded but blocked_subsystems NOT expanded.
  Use when: checking if a test should run (pre-dispatch) and when recording a FAIL verdict.
  DO NOT USE FOR: running tests, classifying results, SSH setup, or catalog loading.
argument-hint: "TestDescriptor (for pre-dispatch check) or ClassifiedResult (for post-classification update)"
user-invocable: false
---

# Blocker — Subsystem Dependency Guard

The core differentiator of VALOR. Prevents running tests that depend on already-failed subsystems,
eliminating cascading failures and redundant test noise.

---

## State

```python
blocked_subsystems: set[str] = set()
```

Maintained in-memory and persisted to SQLite for crash recovery.
Initial state: empty set at run start.
On restart/recovery: loaded from `valor_state.db`.

---

## Blocking Modes

Each `TestDescriptor` carries a `blocking_mode` field:

| Mode | Behavior on FAIL |
|---|---|
| `subsystem_only` | Only adds the test's own `subsystems` to `blocked_subsystems` (ignores `blocks_on_fail`) |
| `cascade` | Adds all entries in `blocks_on_fail` to `blocked_subsystems` |

**Default:** `subsystem_only`

Use `cascade` explicitly and sparingly — only when a HW subsystem failure is known to invalidate
an entire upstream layer (e.g. a critical memory controller failure that makes OS tests meaningless).

---

## Verdict Classes

| Verdict | Expands blocked_subsystems? |
|---|---|
| `PASS` | No |
| `FAIL` | Yes (per `blocking_mode`) |
| `SOFT_FAIL` | **No** — recorded as informational failure only |
| `SKIP` | No |
| `INCONCLUSIVE` | No |

### When to use SOFT_FAIL
Use `SOFT_FAIL` when a test fails due to known environment limitations rather than SUT defects:
- VM hypervisor blocking hardware counters (`Get-Counter` frequency readings)
- Missing optional tools that reduce test coverage without invalidating the subsystem
- Configuration-dependent tests that cannot run in this specific environment

The orchestrator emits `SOFT_FAIL` based on classifier output + a known-environment-limits list.

---

## API

### `should_skip(test: TestDescriptor) → (bool, reason: str)`

Pre-dispatch check.

```python
overlap = set(test.subsystems) & blocked_subsystems
if overlap:
    return True, f"blocked_subsystems overlap: {sorted(overlap)}"
return False, ""
```

---

### `record_fail(test: TestDescriptor, verdict: str) → set[str]`

Called when classifier returns `FAIL` or `SOFT_FAIL`.

```python
if verdict == "SOFT_FAIL":
    log(f"[BLOCKER] {test.id} SOFT_FAIL — recorded, no subsystems blocked")
    return set()   # no expansion

if test.blocking_mode == "cascade":
    new_blocks = set(test.blocks_on_fail)
else:  # subsystem_only (default)
    new_blocks = set(test.subsystems)

blocked_subsystems.update(new_blocks)
persist_to_db(blocked_subsystems)
return new_blocks
```

---

### `reset()`

Clears `blocked_subsystems`. Used only at start of a fresh run (not recovery).

---

## Example Scenario

```
MEM-005 FAILS  blocking_mode=subsystem_only  subsystems=["memory"]
               → blocked: {"memory"}
               → MEM-006 (subsystems=["memory"]) → SKIP ✓
               → OS tests (subsystems=["os_validation"]) → NOT blocked ✓

PWR-001 SOFT_FAIL  (VM cannot read CPU freq counter)
               → blocked_subsystems unchanged
               → PWR-002..005 → NOT blocked, run normally ✓

ACC-001 FAILS  blocking_mode=cascade  blocks_on_fail=["accelerator","os_validation"]
               → blocked: {"accelerator","os_validation"}
               → ACC-002 → SKIP (accelerator blocked)
               → all OS tests → SKIP (os_validation blocked)
```

---

## Behavioral Rules

- **NEVER block on SKIP, INCONCLUSIVE, or SOFT_FAIL** — only `FAIL` expands blocked set.
- **`subsystem_only` is the safe default** — use `cascade` only with explicit intent.
- **NEVER clear `blocked_subsystems` mid-run** — they accumulate until run resets.
- **ALWAYS persist after every `record_fail` call** — crash safety requires immediate write.
- **Overlap check is exact set intersection** — "ddr_quad" does NOT match "ddr".
- **Empty `blocks_on_fail` is valid** — a test can fail without blocking anything.
- **Log every block event**: `[BLOCKER] MEM-006 → SKIP (blocked by: ['memory'])`
- **Log every expansion event**: `[BLOCKER] MEM-005 FAIL → blocking: ['memory'] (subsystem_only)`
- **Log SOFT_FAIL**: `[BLOCKER] PWR-001 SOFT_FAIL → no subsystems blocked`
