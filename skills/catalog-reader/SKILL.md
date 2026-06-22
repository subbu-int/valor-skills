---
name: catalog-reader
description: >
  Scans a directory of BiFrost JSON test files and builds an ordered execution queue.
  Reads _OrchestratorMeta from each file to extract id, criticality, subsystems,
  blocks_on_fail, prereq_group, estimated_runtime, layer_order, and requires.tools.
  Sorts by criticality (P0 first), then layer_order (HW→FW→OS), then by id.
  Falls back to filename-based inference when _OrchestratorMeta is absent.
  Use when: VALOR needs to load the test catalog before scheduling.
  DO NOT USE FOR: running tests, classifying results, or managing targets.
argument-hint: "catalog_dir — path to directory containing *_WINDOWS.JSON or *_LINUX.JSON test files"
user-invocable: false
---

# Catalog Reader

Builds the test execution queue from a directory of BiFrost JSON files.

---

## Inputs

| Parameter | Required | Description |
|---|---|---|
| `catalog_dir` | Yes | Directory containing BiFrost JSON files (recurses into subdirs) |
| `os_filter` | No | `windows` or `linux` — filter by filename OS indicator (default: all) |

---

## Steps

### Step 1 — Discover BiFrost files

1. Walk `catalog_dir` recursively.
2. Collect all `*.json` files.
3. Skip:
   - Files that parse as a JSON array (e.g. `catalog.json`)
   - Files missing both `_Workload_APP_NAME` and `_TestStages`
4. If `os_filter` is set: keep only files where filename contains `_WINDOWS` or `_LINUX`
   matching the filter value (case-insensitive).

### Step 2 — Parse each file

For each BiFrost JSON:

**If `_OrchestratorMeta` is present:**

| Field | Source |
|---|---|
| `id` | `_OrchestratorMeta.id` |
| `criticality` | `_OrchestratorMeta.criticality` (P0/P1/P2/P3) |
| `subsystems` | `_OrchestratorMeta.subsystems` |
| `blocks_on_fail` | `_OrchestratorMeta.dependencies.blocks_on_fail` (default: `[]`) |
| `blocking_mode` | `_OrchestratorMeta.dependencies.blocking_mode` (`cascade` or `subsystem_only`, default: `subsystem_only`) |
| `prereq_group` | `_OrchestratorMeta.requires.prereq_group` (default: `null`) |
| `estimated_runtime` | `_OrchestratorMeta.estimated_runtime` (e.g. `5m`, `10m`) |
| `layer` | `_OrchestratorMeta.layer` (`hw`, `fw`, `os`) |
| `layer_order` | `_OrchestratorMeta.layer_order` (integer; HW=1, FW=2, OS=3) |
| `tools` | `_OrchestratorMeta.requires.tools[]` — full objects with `name`, `path`, `optional` |
| `required_args` | `_OrchestratorMeta.requires.required_args[]` — list of `{name, env_var, description}` |
| `main_script` | See main_script extraction rule below |

**`main_script` extraction rule:**
1. Read `_TestStages._main_test.<first_stage>.command_params`
2. Split on whitespace, find the first token ending in `.py` or `.ps1`
3. If no `.py`/`.ps1` token found → set `main_script = null`, flag `meta_source: INFERRED_COMMAND`
4. **Never** use `-Command`, `-File`, or other PowerShell/Python flags as the script name

**If `_OrchestratorMeta` is absent (inference fallback):**

- `id`: filename stem, stripped of OS suffix, uppercased, `_` → `-`
- `criticality`: `P0` if name contains `BASIC/INIT/BOOT/SYS`, `P1` otherwise
- `subsystems`: infer from filename segment (MEM→memory, NET→network, SEC→os_validation, etc.)
- `blocks_on_fail`: `[]`
- `blocking_mode`: `subsystem_only`
- `layer`: infer from filename (ACC/CXL/MEM/NET/PCI/PWR/RAS/RST/STO → `hw`; FW → `fw`; else → `os`)
- `layer_order`: hw=1, fw=2, os=3
- `prereq_group`: `BASIC_WINDOWS` if filename contains `WINDOWS`, else `BASIC_LINUX`
- Emit `meta_source: INFERRED_FALLBACK`

### Step 3 — Sort

Order the queue:
1. `P0` tests first, then `P1`, `P2`, `P3`
2. Within same criticality: ascending `layer_order` (HW before FW before OS)
3. Within same layer: alphabetical by `id`

### Step 4 — Emit catalog

Return a list of `TestDescriptor` objects:

```python
@dataclass
class ToolRequirement:
    name: str
    path: str | None      # absolute path on target, e.g. "C:\\BKCPkg\\ipmitool\\ipmitool.exe"
    optional: bool        # if True, absence → WARN; if False, absence → SKIP test

@dataclass
class RequiredArg:
    name: str             # argparse arg name, e.g. "--bmc-ip"
    env_var: str | None   # environment variable that provides this, e.g. "VALOR_BMC_IP"
    description: str      # human-readable, e.g. "BMC IP address for IPMI access"

@dataclass
class TestDescriptor:
    id: str
    criticality: str              # P0/P1/P2/P3
    subsystems: list[str]
    blocks_on_fail: list[str]
    blocking_mode: str            # "cascade" | "subsystem_only"
    prereq_group: str | None
    estimated_runtime: str        # e.g. "5m"
    layer: str                    # "hw" | "fw" | "os"
    layer_order: int              # 1=HW, 2=FW, 3=OS
    tools: list[ToolRequirement]  # full objects (name + path + optional)
    required_args: list[RequiredArg]
    json_path: Path
    main_script: str | None       # e.g. "cwf-win25-sys-001-windows.py" — always .py or .ps1
    meta_source: str              # "ORCHESTRATOR_META" | "INFERRED_FALLBACK" | "INFERRED_COMMAND"
```

### Step 5 — Report

Print a summary table to stdout:

```
Catalog loaded: 67 tests
  P0: 67  P1: 0  P2: 0  P3: 0
  Layer: HW=35  FW=1  OS=31
  With _OrchestratorMeta: 67
  Inferred fallback: 0  Inferred command: 2
  Windows: 67   Linux: 0
  Tests with required_args: 4 (RAS-003, STO-004, NET-002, NET-004)
  Tests with null main_script: 2 (CERT-001, HLK-001)
```

---

## Error Handling

| Condition | Action |
|---|---|
| `catalog_dir` does not exist | Print error and exit 1 |
| File is not valid JSON | Log as WARNING, skip file, continue |
| `_OrchestratorMeta` present but missing required fields | Log as WARNING, use inference fallback for missing fields only |
| `command_params` has no `.py`/`.ps1` token | Set `main_script=null`, `meta_source=INFERRED_COMMAND`, log WARNING |
| No files found | Print warning, return empty list |

---

## Output contract

Returns `list[TestDescriptor]` sorted P0→layer_order→id. Caller (orchestrator) owns the queue.
