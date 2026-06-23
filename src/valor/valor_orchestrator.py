"""
valor_orchestrator.py — VALOR autonomous validation orchestrator.

Drives the full test execution loop:
  catalog → transport negotiate → tool audit → prereq check →
  blocker check → checkpoint → dispatch → classify → block → store

Usage:
    python valor_orchestrator.py \\
        --catalog-dir "C:\\path\\to\\testcases" \\
        --target-host 10.138.178.164 \\
        --os windows \\
        [--dry-run] \\
        [--winrm-user Administrator] \\
        [--winrm-pass intel@123] \\
        [--recover]

Environment variables (override CLI args):
    VALOR_WINRM_USER, VALOR_WINRM_PASS, VALOR_TARGET_HOST
    VALOR_BMC_IP, VALOR_BMC_USER, VALOR_BMC_PASS
    VALOR_PEER_IP, VALOR_DB_PATH
"""

import argparse
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------------------
# Bootstrap: make sure store is importable from same directory
# ---------------------------------------------------------------------------
sys.path.insert(0, str(Path(__file__).parent))
try:
    from store import Store, ClassifiedResult
except ImportError:
    print("[VALOR] ERROR: store.py not found. Place store.py in the same directory.")
    sys.exit(1)


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class ToolRequirement:
    name: str
    path: str
    optional: bool


@dataclass
class RequiredArg:
    name: str
    env_var: Optional[str]
    description: str


@dataclass
class TestDescriptor:
    id: str
    criticality: str
    subsystems: list
    blocks_on_fail: list
    blocking_mode: str          # subsystem_only | cascade
    prereq_group: str
    estimated_runtime: str
    layer: str
    layer_order: int
    tools: list                 # list[ToolRequirement]
    required_args: list         # list[RequiredArg]
    main_script: Optional[str]
    json_path: str
    meta_source: str


# ---------------------------------------------------------------------------
# Catalog reader
# ---------------------------------------------------------------------------

def load_catalog(catalog_dir: str, os_filter: str = "windows") -> list:
    catalog = []
    base = Path(catalog_dir)
    if not base.exists():
        print(f"[CATALOG] ERROR: catalog_dir not found: {catalog_dir}")
        sys.exit(1)

    suffix = f"_{os_filter.upper()}.json"
    for jf in sorted(base.rglob(f"*{suffix}")):
        try:
            data = json.loads(jf.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"[CATALOG] WARN: invalid JSON {jf.name}: {e}")
            continue
        if not isinstance(data, dict):
            continue
        if "_TestStages" not in data and "_Workload_APP_NAME" not in data:
            continue

        m = data.get("_OrchestratorMeta", {})
        if not m:
            continue

        # main_script: .py or .ps1 only
        main_script = None
        meta_source = "ORCHESTRATOR_META"
        stages = data.get("_TestStages", {}).get("_main_test", {})
        if stages:
            first = next(iter(stages.values()), {})
            cp = first.get("command_params", "")
            for token in cp.split():
                if token.endswith(".py") or token.endswith(".ps1"):
                    main_script = token
                    break
            if not main_script:
                meta_source = "INFERRED_COMMAND"

        # Tools
        tools = []
        for t in m.get("requires", {}).get("tools", []):
            tools.append(ToolRequirement(
                name=t.get("name", ""),
                path=t.get("path", ""),
                optional=bool(t.get("optional", True))
            ))

        # Required args
        req_args = []
        for a in m.get("requires", {}).get("required_args", []):
            req_args.append(RequiredArg(
                name=a.get("name", ""),
                env_var=a.get("env_var"),
                description=a.get("description", "")
            ))

        deps = m.get("dependencies", {})
        catalog.append(TestDescriptor(
            id=m.get("id", jf.stem.upper().replace("_", "-")),
            criticality=m.get("criticality", "P1"),
            subsystems=m.get("subsystems", []),
            blocks_on_fail=deps.get("blocks_on_fail", []),
            blocking_mode=deps.get("blocking_mode", "subsystem_only"),
            prereq_group=m.get("requires", {}).get("prereq_group", "BASIC_WINDOWS"),
            estimated_runtime=m.get("estimated_runtime", "10m"),
            layer=m.get("layer", "os"),
            layer_order=int(m.get("layer_order", 3)),
            tools=tools,
            required_args=req_args,
            main_script=main_script,
            json_path=str(jf),
            meta_source=meta_source
        ))

    # Sort: criticality → layer_order → id
    crit_order = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
    catalog.sort(key=lambda t: (crit_order.get(t.criticality, 9), t.layer_order, t.id))

    null_script = sum(1 for t in catalog if not t.main_script)
    print(f"[CATALOG] Loaded {len(catalog)} tests  "
          f"(P0={sum(1 for t in catalog if t.criticality=='P0')})  "
          f"HW={sum(1 for t in catalog if t.layer=='hw')}  "
          f"FW={sum(1 for t in catalog if t.layer=='fw')}  "
          f"OS={sum(1 for t in catalog if t.layer=='os')}  "
          f"null_script={null_script}")
    return catalog


# ---------------------------------------------------------------------------
# Transport negotiation
# ---------------------------------------------------------------------------

def negotiate_transport(target_host: str, winrm_user: str = None,
                        winrm_pass: str = None) -> dict:
    print(f"[TRANSPORT] Negotiating for {target_host}...")

    # Try SSH BatchMode
    try:
        r = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
             "-o", "StrictHostKeyChecking=no", f"Administrator@{target_host}", "echo OK"],
            capture_output=True, text=True, timeout=10
        )
        if "OK" in r.stdout:
            print(f"[TRANSPORT] SSH  →  {target_host}")
            return {"type": "SSH", "host": target_host}
    except Exception:
        pass

    # Try WinRM
    user = winrm_user or os.environ.get("VALOR_WINRM_USER", "Administrator")
    pw   = winrm_pass or os.environ.get("VALOR_WINRM_PASS", "")
    if pw:
        ps = f"""
$pass = ConvertTo-SecureString '{pw}' -AsPlainText -Force
$cred = New-Object System.Management.Automation.PSCredential('{user}', $pass)
$s = New-PSSession -ComputerName {target_host} -Port 5985 -Authentication Negotiate -Credential $cred -ErrorAction Stop
Invoke-Command -Session $s {{ hostname }}
Remove-PSSession $s
"""
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True, text=True, timeout=20
            )
            if r.returncode == 0:
                print(f"[TRANSPORT] WINRM  →  {target_host}  (user={user})")
                return {"type": "WINRM", "host": target_host, "user": user, "pass": pw}
        except Exception:
            pass

    print(f"[TRANSPORT] ERROR: cannot reach {target_host} via SSH or WinRM")
    sys.exit(1)


# ---------------------------------------------------------------------------
# Tool audit
# ---------------------------------------------------------------------------

def audit_tools(catalog: list, transport: dict) -> dict:
    """Probe all unique tool paths across catalog. Returns {path: 'FOUND'|'MISSING'}."""
    unique_tools = {}
    for test in catalog:
        for tool in test.tools:
            if tool.path and tool.path not in unique_tools:
                unique_tools[tool.path] = {"name": tool.name, "optional": tool.optional,
                                           "tests": [], "status": None, "found_at": None}
            if tool.path:
                unique_tools[tool.path]["tests"].append(test.id)

    if not unique_tools:
        print("[AUDIT] No tool paths declared in catalog — skipping tool audit")
        return {}

    print(f"\n[AUDIT] Tool audit — {len(unique_tools)} unique tools on {transport['host']}")

    # Build PowerShell probe script
    probe_lines = ["$results = @{}"]
    for path in unique_tools:
        safe = path.replace("'", "''")
        probe_lines.append(f"$results['{safe}'] = (Test-Path '{safe}').ToString()")

    # Also discovery scan for missing tools
    discovery = {}
    common_roots = [
        r"C:\BKCPkg", r"C:\apps", r"C:\tools",
        r"C:\Program Files\Intel", r"C:\Windows\System32"
    ]
    for path, info in unique_tools.items():
        name = info["name"]
        alts = []
        for root in common_roots:
            alts += [f"{root}\\{name}\\{name}.exe",
                     f"{root}\\{name}\\{name}64.exe",
                     f"{root}\\{name}.exe"]
        discovery[path] = [a for a in alts if a != path]

    probe_lines.append("$results | ConvertTo-Json -Compress")
    probe_ps = "\n".join(probe_lines)

    result_json = _run_remote_ps(probe_ps, transport)
    try:
        probe_results = json.loads(result_json.strip().splitlines()[-1])
    except Exception:
        probe_results = {}

    for path, info in unique_tools.items():
        found = str(probe_results.get(path, "False")).lower() == "true"
        info["status"] = "FOUND" if found else "MISSING"
        if not found and discovery.get(path):
            # run discovery
            for alt in discovery[path]:
                safe = alt.replace("'", "''")
                alt_ps = f"(Test-Path '{safe}').ToString()"
                alt_result = _run_remote_ps(alt_ps, transport)
                if "True" in alt_result:
                    info["found_at"] = alt
                    break

    # Print audit table
    present = sum(1 for i in unique_tools.values() if i["status"] == "FOUND")
    missing = sum(1 for i in unique_tools.values() if i["status"] == "MISSING")
    for path, info in unique_tools.items():
        tests_str = f"({len(set(info['tests']))} tests)"
        if info["status"] == "FOUND":
            print(f"  ✅  {info['name']:<16} {path}")
        elif info["found_at"]:
            print(f"  ⚠️   {info['name']:<16} NOT at declared path  →  Found at: {info['found_at']}  {tests_str}")
        elif info["optional"]:
            print(f"  ⚠️   {info['name']:<16} NOT FOUND (optional — steps self-skip)  {tests_str}")
        else:
            print(f"  ❌  {info['name']:<16} NOT FOUND (required — tests will SKIP)  {tests_str}")

    print(f"\n  ✅ {present} tools present   ⚠️/❌ {missing} tools missing\n")
    return unique_tools


# ---------------------------------------------------------------------------
# Remote execution helper
# ---------------------------------------------------------------------------

def _run_remote_ps(ps_block: str, transport: dict) -> str:
    """Run a PowerShell block on the remote target, return stdout."""
    if transport["type"] == "SSH":
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no",
               f"Administrator@{transport['host']}",
               f"powershell -NoProfile -Command \"{ps_block}\""]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        return r.stdout + r.stderr
    else:
        user = transport["user"]
        pw   = transport["pass"]
        wrapper = f"""
$pass = ConvertTo-SecureString '{pw}' -AsPlainText -Force
$cred = New-Object System.Management.Automation.PSCredential('{user}', $pass)
$s = New-PSSession -ComputerName {transport['host']} -Port 5985 -Authentication Negotiate -Credential $cred
$out = Invoke-Command -Session $s -ScriptBlock {{ {ps_block} }}
Remove-PSSession $s
$out
"""
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command", wrapper],
            capture_output=True, text=True, timeout=60
        )
        return r.stdout + r.stderr


def dispatch_test(test: TestDescriptor, transport: dict,
                  remote_workdir: str = r"C:\valor\tests") -> tuple:
    """
    Dispatch a single test. Returns (exit_code, stdout, stderr, elapsed, timed_out).
    Captures exit code INSIDE the remote session.
    """
    if not test.main_script:
        return -3, "", "no main_script", 0.0, False

    app_name = test.id.lower()
    remote_py = f"{remote_workdir}\\{app_name}\\{test.main_script}"

    # Parse timeout
    rt = test.estimated_runtime
    if rt.endswith("h"):
        timeout_s = int(rt[:-1]) * 3600 * 1.2
    elif rt.endswith("m"):
        timeout_s = int(rt[:-1]) * 60 * 1.2
    else:
        timeout_s = 600

    start = time.time()
    timed_out = False

    if transport["type"] == "SSH":
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no",
               f"Administrator@{transport['host']}",
               f"C:\\Python38\\python.exe {remote_py} --output both"]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)
            return r.returncode, r.stdout, r.stderr, time.time()-start, False
        except subprocess.TimeoutExpired:
            return -1, "", "timeout", time.time()-start, True
    else:
        user = transport["user"]
        pw   = transport["pass"]
        ps = f"""
$pass = ConvertTo-SecureString '{pw}' -AsPlainText -Force
$cred = New-Object System.Management.Automation.PSCredential('{user}', $pass)
$s = New-PSSession -ComputerName {transport['host']} -Port 5985 -Authentication Negotiate -Credential $cred -ErrorAction Stop
$r = Invoke-Command -Session $s -ScriptBlock {{
    param($py)
    $out = & C:\\Python38\\python.exe $py --output both 2>&1
    @{{ output=($out -join "`n"); exit_code=$LASTEXITCODE }}
}} -ArgumentList '{remote_py}'
Remove-PSSession $s
$r.output
"__EXITCODE__$($r.exit_code)"
"""
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True, text=True, timeout=timeout_s
            )
            stdout = r.stdout
            exit_code = 0
            for line in stdout.splitlines():
                if line.startswith("__EXITCODE__"):
                    try:
                        exit_code = int(line.replace("__EXITCODE__", "").strip())
                    except ValueError:
                        pass
                    stdout = stdout.replace(line, "").strip()
                    break
            return exit_code, stdout, r.stderr, time.time()-start, False
        except subprocess.TimeoutExpired:
            return -1, "", "timeout", time.time()-start, True


# ---------------------------------------------------------------------------
# Classifier
# ---------------------------------------------------------------------------

def classify(test_id: str, exit_code: int, stdout: str, stderr: str,
             timed_out: bool) -> tuple:
    """Returns (verdict, reason)."""
    combined = (stdout + "\n" + stderr).lower()

    if timed_out:
        return "INCONCLUSIVE", "test_timeout"
    if exit_code == -2:
        return "INCONCLUSIVE", "transport_unreachable"
    if exit_code == -3:
        return "SKIP", "no_main_script"
    if exit_code == -1 and not timed_out:
        return "INCONCLUSIVE", "process_killed"

    # Argparse errors → INCONCLUSIVE (not FAIL)
    if "error: the following arguments are required" in combined:
        return "INCONCLUSIVE", "missing_required_args"

    # VERDICT lines take priority over exit code
    if "verdict: pass" in combined:
        return "PASS", "verdict_pass"
    if "verdict: fail" in combined:
        return "FAIL", "verdict_fail"
    if "verdict: skip" in combined:
        return "SKIP", "verdict_skip"
    if "verdict: inconclusive" in combined:
        return "INCONCLUSIVE", "verdict_inconclusive"

    # SKIP patterns
    for pat in ["skipping", "skip: ", "skipped", "not applicable",
                "prereq not met", "feature not supported", "platform not supported"]:
        if pat in combined:
            return "SKIP", "test_self_skip"

    # Unmatched FAIL lines with clean exit → INCONCLUSIVE
    fail_lines = [l for l in stdout.splitlines() if l.lower().startswith(("fail:", "[fail]", "error:"))]
    if fail_lines and exit_code == 0:
        return "INCONCLUSIVE", "unmatched_fail_lines"

    if exit_code == 0:
        return "PASS", "exit_0_clean"
    return "FAIL", f"nonzero_exit_{exit_code}"


# ---------------------------------------------------------------------------
# Required args resolution
# ---------------------------------------------------------------------------

def resolve_required_args(catalog: list) -> dict:
    """
    Scan catalog for required_args. Check env vars.
    Returns dict {test_id: [unresolved arg names]}.
    """
    unresolved = {}
    for test in catalog:
        missing = []
        for arg in test.required_args:
            val = None
            if arg.env_var:
                val = os.environ.get(arg.env_var)
            if not val:
                missing.append(arg)
        if missing:
            unresolved[test.id] = missing

    if unresolved:
        print("\n[PREREQ] Tests with missing required arguments (will SKIP unless env vars set):")
        for tid, args in unresolved.items():
            for a in args:
                hint = f"  set {a.env_var}" if a.env_var else ""
                print(f"  {tid}: {a.name} — {a.description}{hint}")
        print()
    return unresolved


# ---------------------------------------------------------------------------
# Main orchestration loop
# ---------------------------------------------------------------------------

def run(args):
    catalog_dir = args.catalog_dir
    target_host = args.target_host or os.environ.get("VALOR_TARGET_HOST", "")
    winrm_user  = args.winrm_user or os.environ.get("VALOR_WINRM_USER", "Administrator")
    winrm_pass  = args.winrm_pass or os.environ.get("VALOR_WINRM_PASS", "")
    dry_run     = args.dry_run

    # ── Step 1: Load catalog ────────────────────────────────────────────────
    catalog = load_catalog(catalog_dir, args.os)
    if dry_run:
        print("\n[VALOR] DRY-RUN mode — no tests will be executed\n")
        print(f"{'ID':<26} {'Crit':<5} {'Layer':<4} {'Runtime':<8} {'Script'}")
        print("-" * 80)
        for t in catalog:
            script = t.main_script or f"NULL ({t.meta_source})"
            print(f"{t.id:<26} {t.criticality:<5} {t.layer:<4} {t.estimated_runtime:<8} {script}")
        return

    # ── Step 2: Transport negotiation ───────────────────────────────────────
    transport = negotiate_transport(target_host, winrm_user, winrm_pass)

    # ── Step 3: Store — start run or recover ────────────────────────────────
    db = Store()
    run_id = None
    blocked = set()

    if args.recover:
        run_id = db.find_incomplete_run()
        if run_id:
            state = db.load_recovery_state(run_id)
            blocked = state.blocked_subsystems
            print(f"[STORE] Recovering run {run_id}  "
                  f"completed={len(state.completed_test_ids)}  "
                  f"inflight={len(state.inconclusive_test_ids)}  "
                  f"blocked={blocked}")
        else:
            print("[STORE] No incomplete run found — starting fresh")

    if not run_id:
        run_id = db.start_run(catalog_dir, target_host, args.os, transport["type"])

    # ── Step 4: Tool audit ──────────────────────────────────────────────────
    tool_status = audit_tools(catalog, transport)

    # Build pre-skip set from audit (required tools missing)
    pre_skip = {}
    for test in catalog:
        for tool in test.tools:
            if not tool.path:
                continue
            info = tool_status.get(tool.path, {})
            if info.get("status") == "MISSING" and not tool.optional and not info.get("found_at"):
                pre_skip[test.id] = f"prereq_tool_missing:{tool.name}"

    # ── Step 5: Resolve required args ───────────────────────────────────────
    unresolved_args = resolve_required_args(catalog)

    # ── Step 6: Load recovery state completed tests ─────────────────────────
    completed_ids = set()
    if args.recover and run_id:
        state = db.load_recovery_state(run_id)
        completed_ids = state.completed_test_ids
        # Mark inflight as INCONCLUSIVE
        for tid in state.inconclusive_test_ids:
            db.save_result_simple(run_id, tid, "INCONCLUSIVE", "crash_recovery_inflight")

    # ── Step 7: Main execution loop ─────────────────────────────────────────
    print(f"\n[VALOR] Run {run_id} starting — {len(catalog)} tests — transport={transport['type']}\n")
    inconclusive_ids = []

    for test in catalog:
        # Skip already completed (recovery)
        if test.id in completed_ids:
            print(f"[SKIP] {test.id}  (already completed in recovered run)")
            continue

        # Pre-skip: null main_script
        if not test.main_script:
            print(f"[SKIP] {test.id}  (no_main_script — {test.meta_source})")
            db.save_result_simple(run_id, test.id, "SKIP", "no_main_script")
            continue

        # Pre-skip: required tool missing
        if test.id in pre_skip:
            reason = pre_skip[test.id]
            print(f"[SKIP] {test.id}  (prereq: {reason})")
            db.save_result_simple(run_id, test.id, "SKIP", reason)
            continue

        # Pre-skip: required args missing
        if test.id in unresolved_args:
            missing = ", ".join(a.name for a in unresolved_args[test.id])
            print(f"[SKIP] {test.id}  (missing_required_args: {missing})")
            db.save_result_simple(run_id, test.id, "SKIP", f"missing_required_args:{missing}")
            continue

        # Blocker check
        overlap = set(test.subsystems) & blocked
        if overlap:
            reason = f"blocker:{','.join(sorted(overlap))}"
            print(f"[SKIP] {test.id}  ({reason})")
            db.save_result_simple(run_id, test.id, "SKIP", reason)
            continue

        # Checkpoint BEFORE dispatch (crash safety)
        db.checkpoint(run_id, test.id, blocked)

        # Dispatch
        exit_code, stdout, stderr, elapsed, timed_out = dispatch_test(test, transport)

        # Classify
        verdict, reason = classify(test.id, exit_code, stdout, stderr, timed_out)

        # Log
        elapsed_str = f"{elapsed:.1f}s"
        snippet = "\n".join(
            l for l in stdout.splitlines()
            if any(k in l.upper() for k in ["VERDICT", "FAIL:", "PASS:", "STEP", "WARN", "ERROR"])
        ).splitlines()[-3:]
        print(f"[{verdict}] {test.id}  ({reason}, {elapsed_str})")
        for s in snippet:
            print(f"        {s}")

        # Store result
        db.save_result(run_id, ClassifiedResult(
            test_id=test.id, verdict=verdict, reason=reason,
            exit_code=exit_code, elapsed_seconds=elapsed, timed_out=timed_out,
            log_path="", stdout_snippet=stdout[-500:], stderr_snippet=stderr[-200:]
        ))

        # Blocker update
        if verdict == "FAIL":
            if test.blocking_mode == "cascade":
                new_blocks = set(test.blocks_on_fail)
            else:
                new_blocks = set(test.subsystems)
            blocked.update(new_blocks)
            db.save_blocked_subsystems(run_id, blocked)
            print(f"        [BLOCKER] {test.blocking_mode} → blocked: {', '.join(sorted(new_blocks))}")

        if verdict == "INCONCLUSIVE":
            inconclusive_ids.append(test)

    # ── Step 8: INCONCLUSIVE replay (once) ──────────────────────────────────
    if inconclusive_ids:
        print(f"\n[VALOR] Replaying {len(inconclusive_ids)} INCONCLUSIVE tests (once)")
        for test in inconclusive_ids:
            exit_code, stdout, stderr, elapsed, timed_out = dispatch_test(test, transport)
            verdict, reason = classify(test.id, exit_code, stdout, stderr, timed_out)
            print(f"  [REPLAY] {test.id} → {verdict}  ({reason}, {elapsed:.1f}s)")
            db.save_result(run_id, ClassifiedResult(
                test_id=test.id, verdict=verdict, reason=f"replay_{reason}",
                exit_code=exit_code, elapsed_seconds=elapsed, timed_out=timed_out,
                log_path="", stdout_snippet=stdout[-500:], stderr_snippet=stderr[-200:]
            ))

    # ── Step 9: Complete run & print summary ─────────────────────────────────
    db.complete_run(run_id)
    db.print_summary(run_id)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="VALOR — Autonomous Validation Orchestrator")
    parser.add_argument("--catalog-dir", required=True, help="Path to BiFrost JSON test catalog")
    parser.add_argument("--target-host", default=None, help="Target machine IP or hostname")
    parser.add_argument("--os", default="windows", choices=["windows", "linux"])
    parser.add_argument("--dry-run", action="store_true", help="Load catalog and print queue, no execution")
    parser.add_argument("--winrm-user", default=None)
    parser.add_argument("--winrm-pass", default=None)
    parser.add_argument("--recover", action="store_true", help="Recover from last incomplete run")
    parser.add_argument("--list-runs", action="store_true", help="Show past runs and exit")
    parser.add_argument("--db-path", default=None, help="Override SQLite DB path")
    args = parser.parse_args()

    if args.db_path:
        os.environ["VALOR_DB_PATH"] = args.db_path

    if args.list_runs:
        Store().list_runs()
        sys.exit(0)

    run(args)
