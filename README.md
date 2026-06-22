# VALOR Skills

Skill definitions for the **VALOR** (Autonomous Validation Orchestrator) agent.
These skills are loaded by GitHub Copilot to orchestrate hardware validation test runs
against Intel Windows Server targets.

## Skills

| Skill | Purpose | Key Changes (2026-06-22) |
|---|---|---|
| `catalog-reader` | Load & sort BiFrost JSON test queue | `main_script` extraction (`.py`/`.ps1` only); `layer_order` sort; `tools[].path` + `optional`; `required_args`; `blocking_mode` |
| `executor` | Dispatch tests via SSH or WinRM | WinRM as first-class transport; `--output both` enforced; exit code captured inside session |
| `classifier` | Map ExecResult → PASS/FAIL/SKIP/INCONCLUSIVE | Argparse errors → INCONCLUSIVE; unmatched FAIL lines → INCONCLUSIVE; VERDICT: lines take priority |
| `blocker` | Guard and cascade subsystem blocks | `blocking_mode` (subsystem_only / cascade); `SOFT_FAIL` verdict (logs but does not block) |
| `prereq-checker` | Validate target prerequisites before dispatch | Tool path probing on target filesystem; path discovery on miss; `required_args` check; pre-run tool audit |
| `ssh-setup` | Configure remote access | WinRM setup section added as SSH fallback |
| `store` | SQLite persistence for results and state | (unchanged) |

## Schema

See [`schema/OrchestratorMeta.md`](schema/OrchestratorMeta.md) for the full `_OrchestratorMeta`
JSON schema including new fields: `layer`, `layer_order`, `blocking_mode`, `tools[].path`,
`tools[].optional`, `required_args`.

## Orchestrator Protocol

See [`VALOR-ORCHESTRATOR.md`](VALOR-ORCHESTRATOR.md) for the updated execution loop including:
- Transport negotiation (SSH → WinRM fallback)
- Pre-run tool audit
- Required args resolution
- `SOFT_FAIL` handling

## Target Verified

- Hostname: `WINADMI-5VM478R` (`10.138.178.164`)
- OS: Windows Server 2025
- Transport: WinRM port 5985 (Negotiate auth)
- Python: `C:\Python38\python.exe`

## RUN3 Results (2026-06-22)

| Verdict | Count |
|---|---|
| PASS | 29 |
| FAIL | 2 (MEM-005, PWR-001) |
| SKIP | 36 (5 hw-blocker + 31 os_validation cascade) |
