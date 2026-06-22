# _OrchestratorMeta Schema Reference

Defines the metadata block embedded in every BiFrost JSON test file for VALOR orchestration.

---

## Full Schema

```json
{
  "_OrchestratorMeta": {
    "id": "CWF-WIN25-MEM-001",
    "criticality": "P0",
    "layer": "hw",
    "layer_order": 1,
    "estimated_runtime": "10m",
    "subsystems": ["memory"],

    "dependencies": {
      "blocks_on_fail": ["memory"],
      "blocking_mode": "subsystem_only"
    },

    "requires": {
      "prereq_group": "BASIC_WINDOWS",
      "tools": [
        {
          "name": "coreinfo",
          "path": "C:\\apps\\coreinfo\\Coreinfo.exe",
          "optional": false
        },
        {
          "name": "mlc",
          "path": "C:\\apps\\mlc\\mlc.exe",
          "optional": true
        }
      ],
      "required_args": [
      ]
    }
  }
}
```

---

## Field Reference

### Top-level fields

| Field | Type | Required | Description |
|---|---|---|---|
| `id` | string | Yes | Unique test identifier (e.g. `CWF-WIN25-MEM-001`) |
| `criticality` | string | Yes | `P0`, `P1`, `P2`, or `P3` |
| `layer` | string | Yes | `hw`, `fw`, or `os` |
| `layer_order` | integer | Yes | Execution order: HW=1, FW=2, OS=3 |
| `estimated_runtime` | string | Yes | e.g. `5m`, `10m`, `30m`, `2h` |
| `subsystems` | string[] | Yes | Subsystem tags this test covers |

### `dependencies` object

| Field | Type | Default | Description |
|---|---|---|---|
| `blocks_on_fail` | string[] | `[]` | Subsystems to block if this test fails |
| `blocking_mode` | string | `"subsystem_only"` | `"subsystem_only"` or `"cascade"` |

**`blocking_mode` values:**

| Value | Behavior |
|---|---|
| `subsystem_only` | On FAIL: blocks only `subsystems` (ignores `blocks_on_fail`) — safe default |
| `cascade` | On FAIL: blocks all entries in `blocks_on_fail` — use intentionally for cross-layer failures |

### `requires` object

| Field | Type | Required | Description |
|---|---|---|---|
| `prereq_group` | string | Yes | `BASIC_WINDOWS` or `BASIC_LINUX` |
| `tools` | ToolRequirement[] | Yes | Tools needed by the test |
| `required_args` | RequiredArg[] | No | Runtime args the test cannot run without |

### `ToolRequirement` object

| Field | Type | Required | Description |
|---|---|---|---|
| `name` | string | Yes | Short tool name (e.g. `ipmitool`) |
| `path` | string | Yes | Absolute path on target (e.g. `C:\BKCPkg\ipmitool\ipmitool.exe`) |
| `optional` | boolean | Yes | `false` → test SKIPs if missing; `true` → WARN and continue |

### `RequiredArg` object

| Field | Type | Required | Description |
|---|---|---|---|
| `name` | string | Yes | Argparse argument name (e.g. `--bmc-ip`) |
| `env_var` | string | No | VALOR env var that provides this value (e.g. `VALOR_BMC_IP`) |
| `description` | string | Yes | Human-readable explanation |

---

## Layer / blocking_mode Reference

| Layer | `layer_order` | Typical `blocking_mode` | Rationale |
|---|---|---|---|
| `hw` | 1 | `subsystem_only` | HW failure blocks same HW subsystem only |
| `hw` (critical) | 1 | `cascade` | Use when HW failure makes all OS tests invalid |
| `fw` | 2 | `subsystem_only` | FW failure blocks firmware subsystem |
| `os` | 3 | `subsystem_only` | OS tests don't block lower layers |

---

## Tool Path Conventions (Windows Server targets)

| Tool | Verified path |
|---|---|
| `ipmitool` | `C:\BKCPkg\ipmitool\ipmitool.exe` |
| `coreinfo` | `C:\apps\coreinfo\Coreinfo.exe` |
| `diskspd` | `C:\apps\diskspd\DiskSpd.exe` |
| `iperf3` | `C:\apps\iperf3\iperf3.exe` |
| `ptat` | `C:\Program Files\Intel\Power Thermal Utility - Server Edition 7.1.0\PTAT.exe` |

---

## Changelog

| Date | Change |
|---|---|
| 2026-06-22 | Added `layer`, `layer_order` fields |
| 2026-06-22 | Added `blocking_mode` to `dependencies` |
| 2026-06-22 | Added `path` + `optional` to `tools[]` |
| 2026-06-22 | Added `required_args[]` to `requires` |
