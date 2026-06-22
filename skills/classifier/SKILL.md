---
name: classifier
description: >
  Maps an executor ExecResult to one of four verdicts: PASS, FAIL, SKIP, INCONCLUSIVE.
  Reads exit code, stdout/stderr content, and timed_out flag.
  Use immediately after executor returns to classify every test before storing.
  DO NOT USE FOR: running tests, blocking subsystems, storing results, or catalog loading.
argument-hint: "ExecResult from executor skill"
user-invocable: false
---

# Classifier

Converts a raw `ExecResult` into one of four verdicts: `PASS`, `FAIL`, `SKIP`, `INCONCLUSIVE`.

---

## Inputs

| Parameter | Required | Description |
|---|---|---|
| `result` | Yes | `ExecResult` from executor skill |
| `test_id` | Yes | Test identifier from `TestDescriptor.id` |

---

## Verdict Decision Tree

Evaluate in this order (first match wins):

```
1. timed_out == True
   → INCONCLUSIVE (reason: "test_timeout")

2. exit_code == -2
   → INCONCLUSIVE (reason: "transport_unreachable")

3. exit_code == -3
   → SKIP (reason: "no_main_script")

4. exit_code == -1 AND timed_out == False
   → INCONCLUSIVE (reason: "process_killed")

5. stdout or stderr contains ARGPARSE ERROR patterns
   → INCONCLUSIVE (reason: "missing_required_args")
   ARGPARSE patterns (case-insensitive):
     "error: the following arguments are required",
     "argparse error",
     "usage: " + test_id (argparse usage line)

6. stdout or stderr contains SKIP patterns
   → SKIP (reason: "test_self_skip")
   SKIP patterns (case-insensitive):
     "SKIPPING", "SKIP: ", "skipped", "not applicable", "prereq not met",
     "feature not supported", "platform not supported"

7. stdout contains "VERDICT: PASS"
   → PASS (reason: "verdict_pass")

8. stdout contains "VERDICT: FAIL"
   → FAIL (reason: "verdict_fail")

9. stdout contains "VERDICT: SKIP"
   → SKIP (reason: "verdict_skip")

10. stdout contains "VERDICT: INCONCLUSIVE"
    → INCONCLUSIVE (reason: "verdict_inconclusive")

11. stdout or stderr contains FAIL prefix lines WITHOUT any VERDICT: line
    → INCONCLUSIVE (reason: "unmatched_fail_lines")
    FAIL prefix pattern: line starting with "FAIL:" or "[FAIL]" (case-insensitive)
    Rationale: test logged failure but did not emit a VERDICT line — state is unknown.

12. exit_code == 0 AND no ERROR patterns in stdout/stderr
    → PASS (reason: "exit_0_clean")

13. exit_code == 0 AND ERROR patterns present
    → FAIL (reason: "exit0_with_errors")
    ERROR patterns: "FAIL", "ERROR", "CRITICAL", "Exception", "Traceback", "assert"

14. exit_code != 0
    → FAIL (reason: "nonzero_exit")
```

---

## Return Value

```python
@dataclass
class ClassifiedResult:
    test_id: str
    verdict: str              # PASS | FAIL | SKIP | INCONCLUSIVE
    reason: str               # short slug (e.g. "nonzero_exit", "test_timeout")
    exit_code: int
    elapsed_seconds: float
    timed_out: bool
    log_path: Path
    stdout_snippet: str       # last 500 chars of stdout for quick display
    stderr_snippet: str       # last 500 chars of stderr for quick display
```

---

## Special Cases

### Argparse errors (`missing_required_args`)
When a script requires `--bmc-ip`, `--peer-ip`, or similar arguments not supplied at dispatch
time, argparse prints to stderr and exits with code 2. The executor captures this in stdout/stderr.
Classify as `INCONCLUSIVE` — the test environment is misconfigured, not the SUT.
The orchestrator must surface these as actionable prereq gaps before the next run.

### Unmatched FAIL lines (`unmatched_fail_lines`)
If stdout contains lines like `FAIL: cannot read baseline frequency` but no `VERDICT:` line,
the script aborted mid-execution. The SUT state is unknown. Classify as `INCONCLUSIVE`
so the orchestrator replays the test once at end of run.

### Exit code propagation (WinRM)
When using WinRM transport, `$LASTEXITCODE` must be captured **inside** the `Invoke-Command`
block. If executor returns `exit_code=0` but stdout/stderr contains clear error signals,
rules 5, 11, and 13 catch the misclassification.

---

## Behavioral Rules

- **Argparse errors are INCONCLUSIVE, not FAIL** — the SUT was not exercised.
- **VERDICT: lines always win over exit code** (rules 7–10 before rules 12–14).
- **Unmatched FAIL lines → INCONCLUSIVE** — do not assume FAIL without a VERDICT line.
- **INCONCLUSIVE means "unknown"** — do not block subsystems; orchestrator replays once.
- **SKIP is not a failure** — blocker must not expand `blocked_subsystems` on SKIP.
- **Log every verdict**: `[CLASSIFIER] CWF-WIN25-MEM-001 → FAIL (verdict_fail, exit=0, 45.2s)`
- **Pattern matching uses case-insensitive substring search**, not regex, for portability.
