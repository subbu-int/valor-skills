# VALOR Orchestrator — Updated Execution Protocol

This document captures the updated VALOR orchestration logic based on RUN3 findings.
It supplements the agent instructions and must be applied whenever VALOR runs.

---

## Updated Core Execution Loop

```
[BOOTSTRAP]
  catalog-reader.load(catalog_dir)          → sorted TestDescriptor queue
  executor.negotiate_transport(target_host)  → SSH | WINRM (cached for run)
  prereq-checker.check_group(target_host)    → group prereqs (Python, admin, PS version)
  prereq-checker.audit_tools(catalog, host)  → pre-run tool audit + user confirmation
  orchestrator.resolve_required_args(catalog) → collect missing args, prompt user, or mark SKIP

[MAIN LOOP — for each test in queue]
  blocker.should_skip(test)          → if blocked: store SKIP, continue
  prereq-checker.check(test)         → tool paths + required args → if fails: store SKIP
  store.checkpoint(run_id, test.id)  → crash recovery point
  executor.dispatch(test, host)      → run via SSH or WinRM
  classifier.classify(exec_result)   → PASS | FAIL | SOFT_FAIL | SKIP | INCONCLUSIVE
  blocker.record_fail(test, verdict) → FAIL only expands blocked set (SOFT_FAIL does not)
  store.save_result(classified)      → persist verdict

[POST-LOOP]
  inconclusive = results where verdict == INCONCLUSIVE
  for test in inconclusive: re-run once (no blocker expansion on second INCONCLUSIVE)
  store.complete_run()
  print run summary
```

---

## Step 0A — Transport Negotiation (new)

Runs once before the first test dispatch. Result cached for the entire run.

```powershell
# Try SSH first
$sshOk = (ssh -o BatchMode=yes -o ConnectTimeout=5 <user>@<host> "echo OK" 2>&1) -eq "OK"
if ($sshOk) {
    $transport = "SSH"
} else {
    # Try WinRM
    try {
        $s = New-PSSession -ComputerName <host> -Port 5985 -Authentication Negotiate -Credential $cred
        Remove-PSSession $s
        $transport = "WINRM"
    } catch {
        Write-Error "[VALOR] Cannot reach $host via SSH or WinRM. Aborting."
        exit 1
    }
}
Write-Host "[VALOR] Transport: $transport"
```

---

## Step 0B — Pre-Run Tool Audit (new)

```
prereq_checker.audit_tools(catalog, target_host)
```

- Probes every unique tool path across all 67 tests in one pass
- Groups by tool, shows which tests are affected
- Displays ✅/⚠️ per tool with test counts
- If any required (non-optional) tools are missing: prompt user to continue or abort
- Pre-marks affected tests as SKIP in the queue (so they don't reach dispatch)

**Do not start the execution loop until the audit completes.**

---

## Step 0C — Required Args Resolution (new)

Before the execution loop, scan all `TestDescriptor.required_args`:

```
for test in catalog:
    for arg in test.required_args:
        value = env.get(arg.env_var) or user_config.get(arg.name)
        if value is None:
            unresolved[test.id].append(arg)

if unresolved:
    print("[VALOR] The following tests have missing required arguments:")
    for test_id, args in unresolved.items():
        for arg in args:
            print(f"  {test_id}: {arg.name} — {arg.description}")
            print(f"           Set env var: {arg.env_var}")
    print("These tests will be SKIP unless args are provided.")
    # continue with run, tests will SKIP at prereq-checker stage
```

---

## Blocking Mode Rules (updated)

The orchestrator must pass `verdict` to `blocker.record_fail()`:

```python
if classified.verdict == "FAIL":
    blocker.record_fail(test, verdict="FAIL")      # may expand blocked set
elif classified.verdict == "SOFT_FAIL":
    blocker.record_fail(test, verdict="SOFT_FAIL") # logs only, no expansion
```

VM-specific failures that should be SOFT_FAIL (known environment limits):
- `Get-Counter` CPU frequency counter errors on Hyper-V VMs
- WinSAT returning non-zero in restricted environments
- Optional tool absent (mlc, HWiNFO64, QAT tools) when hardware not installed

---

## Updated Run Summary Format

```
╔══════════════════════════════════════════════════════════╗
║  VALOR Run Summary  [run_id: run3-20260622]              ║
╠══════════════════════════════════════════════════════════╣
║  Transport : WINRM (SSH BatchMode failed — domain mismatch)
║  Total tests    : 67                                     ║
║  PASS           : 29                                     ║
║  FAIL           : 2                                      ║
║  SOFT_FAIL      : 0                                      ║
║  SKIP           : 36  (5 blocker-hw, 31 blocker-os)      ║
║  INCONCLUSIVE   : 0                                      ║
╠══════════════════════════════════════════════════════════╣
║  Blocked subsystems : memory, os_validation, power       ║
║  First FAIL         : CWF-WIN25-MEM-005                  ║
║  Missing tools      : mlc, qat_service, HWiNFO64         ║
║  Missing args       : --bmc-ip (RAS-003, STO-004)        ║
╚══════════════════════════════════════════════════════════╝
```

---

## Environment Variables (updated)

| Variable | Default | Description |
|---|---|---|
| `VALOR_SSH_USER` | current user | SSH username |
| `VALOR_WINRM_USER` | — | WinRM username (required if WinRM transport) |
| `VALOR_WINRM_PASS` | — | WinRM password |
| `VALOR_WINRM_PORT` | `5985` | WinRM port |
| `VALOR_REMOTE_WORKDIR` | `C:\valor\tests` (Win) / `/opt/valor/tests` (Linux) | Remote test dir |
| `VALOR_TARGET_HOST` | — | Default target host |
| `VALOR_DB_PATH` | `~/.valor/valor_state.db` | SQLite store |
| `VALOR_LOG_DIR` | `~/.valor/logs` | Local log directory |
| `VALOR_PREREQ_TTL` | `600` | Prereq + tool path cache TTL (seconds) |
| `VALOR_BMC_IP` | — | BMC IP for IPMI-dependent tests (RAS-003, STO-004) |
| `VALOR_BMC_USER` | — | BMC username |
| `VALOR_BMC_PASS` | — | BMC password |
| `VALOR_PEER_IP` | — | Peer IP for network throughput tests (NET-002, NET-004) |
