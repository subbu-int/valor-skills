---
name: executor
description: >
  Dispatches a single test to a target machine via SSH or WinRM and captures its output.
  Runs the main_script from _TestStages._main_test using the pattern:
    python <script>.py --output both
  Enforces a timeout watchdog and streams log output to a local file.
  Transport is auto-negotiated: SSH BatchMode first, WinRM fallback for Windows targets.
  Use when: a test has passed prereq check and blocker check.
  DO NOT USE FOR: catalog loading, prereq checking, result classification, or SSH key setup.
argument-hint: "test descriptor, target_host, log_dir"
user-invocable: false
---

# Executor

Dispatches a single test to the target machine, captures output, and enforces timeout.
Supports two transports: **SSH** (preferred) and **WinRM** (fallback for Windows targets).

---

## Inputs

| Parameter | Required | Description |
|---|---|---|
| `test` | Yes | `TestDescriptor` from catalog-reader skill |
| `target_host` | Yes | Hostname or IP of target machine |
| `log_dir` | Yes | Local directory to write the log file into |
| `transport` | No | `ssh` or `winrm` — override auto-negotiation |
| `ssh_user` | No | SSH username (default: `$VALOR_SSH_USER` or current user) |
| `winrm_user` | No | WinRM username (default: `$VALOR_WINRM_USER`) |
| `winrm_pass` | No | WinRM password (default: `$VALOR_WINRM_PASS`) |
| `remote_workdir` | No | Remote working directory where test files are located (default: `$VALOR_REMOTE_WORKDIR`) |

---

## Step 0 — Transport negotiation (runs once per target, cached)

```
1. If transport is explicitly set → use it, skip negotiation.
2. Try SSH: ssh -o BatchMode=yes -o ConnectTimeout=5 <user>@<host> "echo OK"
   - If "OK" returned → transport = SSH
3. Else try WinRM: New-PSSession -ComputerName <host> -Port 5985 -Authentication Negotiate
   - If session created → transport = WINRM
4. If both fail → abort, exit_code=-2 (unreachable)
5. Cache result per (host) for the duration of the run.
```

Log: `[EXECUTOR] Transport for <host>: SSH | WINRM | FAILED`

---

## Step 1 — Resolve command

From `test.main_script`, build the remote command:

```
python <main_script> --output both
```

Rules:
- **Always use `--output both`** — never pass a file path as the `--output` value.
- On Windows targets (`BASIC_WINDOWS`): use `python` (check `C:\Python38\python.exe` if `python` not in PATH).
- On Linux targets (`BASIC_LINUX`): use `python3`.
- If `main_script` is `None` → skip dispatch, return `exit_co`.

---

## Step 2 — Compute timeout

Parse `test.estimated_runtime` (e.g. `"5m"`, `"30m"`, `"2h"`):
- `Nm` → N × 60 seconds
- `Nh` → N × 3600 seconds
- Unknown → default 600 seconds (10 min)
a 20% buffer: `timeout_seconds = parsed * 1.2`

---

## Step 3a — SSH dispatch

```bash
# Linux/macOS runner
ssh -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=no \
    <ssh_user>@<target_host> "<remote_command>"
```

```powershell
# Windows runner
ssh -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=no `
    <ssh_user>@<target_host> "<remote_command>"
```

Run with `subprocess.run(cmd, timeout=timeout_seconds, capture_output=True, text=True)`.

---

## Step 3b — WinRM dispatch (Windows runner → Windows target)

```powershell
$pass = ConvertTo-SecureString $winrm_pass -AsPlainText -Force
$cred = New-Object System.Management.Automation.PSCredential($winrm_user, $pass)
$s = New-PSSession -ComputerName $target_host -Port 5985 -Authentication Negotiate -Credential $cred

# CRITICAL: Capture exit code INSIDE the session block before closing
$result = Invoke-Command -Session $s -ScriptBlock {
    param($py, $pythonExe)
    $out = & $pythonExe $py --output both 2>&1
    @{ output = ($out -join "`n"); exit_code = $LASTEXITCODE }
} -ArgumentList $remotePy, "C:\Python38\python.exe"

Remove-PSSession $s
# $result.exit_code and $result.output are now available locally
```

**Important:** `$LASTEXITCODE` must be read **inside** `Invoke-Command` before `Remove-PSSession`.
Reading it after session close always returns 0.

---

## Step 4 — Stream log

Write stdout + stderr to `<log_dir>/<test.id>.log`:

```
=== VALOR Executor Log ===
Test ID  : CWF-WIN25-MEM-001
Target   : 192.168.1.50
Transport: WINRM
Command  : python cwf-win25-mem-001-windows.py --output both
Started  : 2025-07-01T10:00:00Z
---
<stdout from remote execution>
---
STDERR:
<stderr if any>
---
Exit code: 0
Elapsed  : 45.2s
=== END LOG ===
```

---

## Step 5 — Return execution result

```python
@dataclass
class ExecResult:
    test_id: str
    exit_code: int            # remote process exit code (captured inside session)
    stdout: str
    stderr: str
    elapsed_seconds: float
    timed_out: bool           # True if timeout exceeded
    log_path: Path            # absolute path to the written log file
    transport: str            # "SSH" or "WINRM"
```

---

## Error Handling

| Condition | Action |
|---|---|
| Timeout exceeded | Kill process/session, set `timed_out=True`, `exit_code=-1` |
| SSH connection refused / unreachable | `exit_code=-2`, log error |
| WinRM session creation failed | Try SSH fallback; if both fail, `exit_code=-2` |
| `main_script` is None | Skip dispatch, `exit_code=-3`, log WARNING |
| Remote command not found (argparse error) | Captured in stdout; classifier handles it |

---

## Behavioral Rules

- **Never interpret the exit code** — that is the classifier skill's responsibility.
- **Always use `--output both`** — never pass a file path to `--output`.
- **Always capture exit code inside the remote session**, not after session teardown.
- **Always write a log file** even on failure, connection errors, or timeout.
- **Never retry** inside this skill — retry policy is the orchestrator's responsibility.
- **Timeout must be enforced** — do not allow a single test to block the run indefinitely.
- **SSH BatchMode=yes is mandatory** — if SSH requires a password, fall back to WinRM.
- **Log transport used** in every log file header.
