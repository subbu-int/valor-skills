---
name: prereq-checker
description: >
  Validates that the target machine satisfies all prerequisites for a test, based on its
  prereq_group (BASIC_WINDOWS, BASIC_LINUX), required tool paths, and required runtime args.
  Probes each tool path on the target filesystem (not just tool name). Runs a pre-run
  tool audit across all catalog tests before the execution loop starts.
  Results are TTL-cached per (target_host, tool_path) to avoid re-checking every test.
  Use before dispatching each test.
  DO NOT USE FOR: catalog loading, test execution, result classification, or SSH key setup.
argument-hint: "target_host, prereq_group, tools list, required_args"
user-invocable: false
---

# Prereq Checker

Validates target machine prerequisites before a test is dispatched. Implements TTL caching
so path probes are checked at most once per 10 minutes per target.

---

## Inputs

| Parameter | Required | Description |
|---|---|---|
| `target_host` | Yes | Hostname or IP of the target machine |
| `prereq_group` | Yes | `BASIC_WINDOWS`, `BASIC_LINUX`, or `null` (skip group check) |
| `tools` | Yes | `list[ToolRequirement]` from `TestDescriptor.tools` (with `name`, `path`, `optional`) |
| `required_args` | Yes | `list[RequiredArg]` from `TestDescriptor.required_args` |
| `transport` | No | `ssh` or `winrm` — must match executor transport for same target |
| `ssh_user` | No | SSH username |
| `winrm_user` | No | WinRM username |
| `winrm_pass` | No | WinRM password |

---

## Cache Schema

TTL cache stored in `~/.valor/prereq_cache.json`:

```json
{
  "<host>:group:<prereq_group>": {
    "result": "PASS" | "FAIL",
    "failures": [],
    "checked_at": "2025-01-01T00:00:00Z",
    "ttl_seconds": 600
  },
  "<host>:tool:<absolute_path>": {
    "result": "FOUND" | "MISSING",
    "found_at": "C:\\actual\\path\\tool.exe",
    "checked_at": "2025-01-01T00:00:00Z",
    "ttl_seconds": 600
  }
}
```

---

## Steps

### Step A — Group prereqs (BASIC_WINDOWS / BASIC_LINUX)

Cached per `(host, prereq_group)`. Run via SSH or WinRM:

**BASIC_WINDOWS:**

1. **Python ≥ 3.8** — `python --version` (accept 3.8+; not just 3.10)
2. **Admin rights** — `([Security.Principal.WindowsPrincipal]...).IsInRole("Administrator")`
3. **PowerShell ≥ 5.1** — `$PSVersionTable.PSVersion.Major` ≥ 5
4. **Execution policy** — `Get-ExecutionPolicy` ∈ {RemoteSigned, Unrestricted, Bypass}

**BASIC_LINUX:**

1. **Python ≥ 3.8** — `python3 --version`
2. **sudo access** — `sudo -n true && echo OK`
3. **bash ≥ 4** — `bash --version | head -1`

---

### Step B — Tool path probing

For each `ToolRequirement` in `tools`:

```
1. Check cache for (host, tool.path) — return cached if fresh.

2. Probe path on target:
   Windows (WinRM):
     Invoke-Command { Test-Path "<tool.path>" }
   Windows (SSH):
     ssh <target> "powershell -Command \"Test-Path '<tool.path>'\""
   Linux (SSH):
     ssh <target> "test -f '<tool.path>' && echo FOUND || echo MISSING"

3. If NOT FOUND:
   a. Run discovery scan in common install locations (see Discovery Scan below).
   b. If found at alternate path → log suggestion:
        [PREREQ] <name> not found at <declared_path>
                 → Found at: <actual_path>
                 → Update _OrchestratorMeta.requires.tools[].path
   c. Cache result (MISSING or FOUND+found_at).

4. Decision:
   - tool.optional == False AND MISSING → mark test SKIP, add to failures
   - tool.optional == True  AND MISSING → log WARN, test proceeds (steps self-skip)
   - FOUND → cache FOUND, continue
```

**Discovery scan locations (Windows):**
```
C:\BKCPkg\<name>\<name>.exe
C:\BKCPkg\<name>\<name>64.exe
C:\apps\<name>\<name>.exe
C:\apps\<name>\<name>64.exe
C:\Program Files\<name>\<name>.exe
C:\Program Files (x86)\<name>\<name>.exe
C:\tools\<name>.exe
C:\Windows\System32\<name>.exe
```
Also search common variant names: if looking for `Coreinfo64.exe`, also try `Coreinfo.exe`.

---

### Step C — Required args check

For each `RequiredArg` in `required_args`:

```
1. Check if env_var is set in the VALOR runner environment.
2. Check if a --<name> value was supplied via orchestrator config.
3. If neither → test cannot run:
   - Add to failures: "Missing required arg: <name> (<description>)"
   - Mark test SKIP (not FAIL — this is an environment gap, not an SUT defect)
   - Log: [PREREQ] <test_id> SKIP — missing required arg: --bmc-ip (set VALOR_BMC_IP)
```

---

## Pre-Run Tool Audit (orchestrator calls this before execution loop)

```
prereq_checker.audit_tools(catalog: list[TestDescriptor], target_host: str)
```

Runs once before the main execution loop. Probes all unique tool paths across the full catalog:

```
[VALOR] Tool audit — 67 tests, 12 unique tools on 10.138.178.164
  ✅ ipmitool    C:\BKCPkg\ipmitool\ipmitool.exe         (used by 8 tests)
  ✅ diskspd     C:\apps\diskspd\DiskSpd.exe              (used by 4 tests)
  ✅ coreinfo    C:\apps\coreinfo\Coreinfo.exe            (used by 6 tests)
  ⚠️  mlc         C:\apps\mlc\mlc.exe — NOT FOUND         (used by 2 tests: MEM-003, MEM-005)
  ⚠️  qat_service C:\QAT\bin\qat_service.exe — NOT FOUND  (used by 3 tests: ACC-001..003)
  ⚠️  HWiNFO64   C:\apps\HWiNFO64\HWiNFO64.exe NOT FOUND (used by 2 tests: PWR-001, PWR-002)

  ✅ 9 tools present  ⚠️  3 tools missing → 7 tests will SKIP or SOFT_FAIL
  Continue with run? [y/N]
```

Returns `AuditReport` with per-tool status. Orchestrator uses this to pre-mark affected tests
as SKIP before the loop, avoiding runtime argparse/path errors.

---

## Return Value

```python
@dataclass
class PrereqResult:
    host: str
    prereq_group: str
    passed: bool
    failures: list[str]       # empty if passed
    from_cache: bool
    missing_tools: list[str]  # tools that were not found (for logging)
    missing_args: list[str]   # required args not supplied (for logging)
```

---

## Error Handling

| Condition | Action |
|---|---|
| Transport connection refused | `passed=False`, `failures=["transport_failed: <host>"]` |
| Transport timeout (>30s) | `passed=False`, `failures=["transport_timeout: <host>"]` |
| `prereq_group` is `null` | Return `passed=True`, skip group check |
| Unknown `prereq_group` | Log WARNING, skip group check, return `passed=True` |
| Tool has no `path` field | Fall back to `Get-Command <name>` / `which <name>` (name-only probe) |

---

## Behavioral Rules

- **Probe actual filesystem paths**, not just tool names in PATH.
- **Run discovery scan on miss** — always suggest the correct path before giving up.
- **Cache per `(host, path)`**, not just per `(host, prereq_group)`.
- **Missing required tool → SKIP** (not FAIL) — environment gap, not SUT defect.
- **Missing optional tool → WARN** — test proceeds; steps that use the tool self-skip.
- **Missing required_arg → SKIP** — surface the env var needed to fix it.
- **Pre-run audit is mandatory** — call `audit_tools()` before the first test dispatch.
- **Log all tool paths** (found and missing) to `~/.valor/prereq_failures.log`.
