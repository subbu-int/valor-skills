---
name: ssh-setup
description: >
  Guides passwordless SSH key setup for VALOR test target machines.
  Covers both Windows targets (OpenSSH authorized_keys) and Linux targets (ssh-copy-id).
  Also covers WinRM setup as an alternative transport when SSH is unavailable.
  Use when: setting up a new test target, rotating SSH keys, or troubleshooting BatchMode failures.
  DO NOT USE FOR: running tests, catalog loading, or prereq checking.
argument-hint: "runner_os (windows|linux), target_host, target_os (windows|linux), ssh_user"
user-invocable: true
---

# SSH / WinRM Setup — Remote Access for VALOR

Configures remote access between the VALOR runner and test target machines.
VALOR supports two transports — **SSH** (preferred) and **WinRM** (fallback for Windows targets).
Set up SSH first; configure WinRM only if SSH BatchMode cannot be established.

---

## Transport Decision Guide

```
1. Try SSH BatchMode first (Section A below)
2. If SSH fails (wrong domain, key auth unavailable, firewall):
   → Configure WinRM (Section B below)
3. VALOR executor auto-negotiates which transport to use at runtime
```

---

# Section A — SSH Setup (Preferred)

## A1 — Generate SSH key pair (on VALOR runner)

### Windows runner

```powershell
if (-not (Test-Path "$env:USERPROFILE\.ssh\id_ed25519")) {
    ssh-keygen -t ed25519 -C "valor-runner" -f "$env:USERPROFILE\.ssh\id_ed25519" -N '""'
}
```

### Linux runner

```bash
if [ ! -f ~/.ssh/id_ed25519 ]; then
    ssh-keygen -t ed25519 -C "valor-runner" -f ~/.ssh/id_ed25519 -N ""
fi
```

---

## A2 — Copy public key to target

### Linux target

```bash
# From Linux runner
ssh-copy-id -i ~/.ssh/id_ed25519.pub <ssh_user>@<target_host>

# From Windows runner
$pubKey = Get-Content "$env:USERPROFILE\.ssh\id_ed25519.pub"
ssh <ssh_user>@<target_host> "mkdir -p ~/.ssh && echo '$pubKey' >> ~/.ssh/authorized_keys && chmod 700 ~/.ssh && chmod 600 ~/.ssh/authorized_keys"
```

### Windows target (Administrator account)

The `authorized_keys` file for Administrator is in a special location:

```powershell
# On target (run as Administrator):
$authKeys = "C:\ProgramData\ssh\administrators_authorized_keys"
if (-not (Test-Path $authKeys)) { New-Item $authKeys -Force }
icacls $authKeys /inheritance:r /grant "Administrators:F" /grant "SYSTEM:F"

# From runner — append public key:
$pubKey = Get-Content "$env:USERPROFILE\.ssh\id_ed25519.pub"
ssh <ssh_user>@<target_host> "Add-Content 'C:\ProgramData\ssh\administrators_authorized_keys' '$pubKey'"
```

For **non-Administrator** Windows accounts: use `~/.ssh/authorized_keys` (standard path).

---

## A3 — Configure ~/.ssh/config on runner

```
Host <target_alias>
    HostName <target_host>
    User <ssh_user>
    IdentityFile ~/.ssh/id_ed25519
    StrictHostKeyChecking no
    BatchMode yes
    ConnectTimeout 10
    ServerAliveInterval 30
    ServerAliveCountMax 3
```

---

## A4 — Verify SSH

```powershell
# BatchMode test — must return OK with no prompts
ssh -o BatchMode=yes <ssh_user>@<target_host> "echo OK"
```

---

## A5 — Install OpenSSH server on Windows target (if absent)

```powershell
# Run on Windows target as Administrator
Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0
Start-Service sshd
Set-Service -Name sshd -StartupType Automatic
New-NetFirewallRule -Name sshd -DisplayName 'OpenSSH Server' -Enabled True `
    -Direction Inbound -Protocol TCP -Action Allow -LocalPort 22
```

---

# Section B — WinRM Setup (Fallback for Windows Targets)

Use WinRM when SSH BatchMode cannot be established (e.g. domain mismatch, key auth unavailable,
or corporate network policies block port 22).

## B1 — Enable WinRM on Windows target

```powershell
# Run on target as Administrator
Enable-PSRemoting -Force
Set-Item WSMan:\localhost\Client\TrustedHosts -Value "*" -Force  # or restrict to runner IP
Set-Service -Name WinRM -StartupType Automatic
Start-Service WinRM

# Allow firewall (port 5985 HTTP, 5986 HTTPS)
New-NetFirewallRule -Name "WinRM-HTTP" -DisplayName "WinRM HTTP" -Enabled True `
    -Direction Inbound -Protocol TCP -Action Allow -LocalPort 5985
```

## B2 — Verify WinRM from runner

```powershell
# From Windows runner
$pass = ConvertTo-SecureString "<password>" -AsPlainText -Force
$cred = New-Object System.Management.Automation.PSCredential("<user>", $pass)
$s = New-PSSession -ComputerName <target_host> -Port 5985 -Authentication Negotiate -Credential $cred
Invoke-Command -Session $s { hostname }
Remove-PSSession $s
```

Expected output: target hostname, no errors.

## B3 — Set VALOR environment variables for WinRM

```powershell
# Windows runner
$env:VALOR_WINRM_USER = "Administrator"
$env:VALOR_WINRM_PASS = "<password>"   # use a secrets vault in production
$env:VALOR_TARGET_HOST = "10.138.178.164"
$env:VALOR_REMOTE_WORKDIR = "C:\valor\tests"
```

```bash
# Linux runner (WinRM via pywinrm or PowerShell Core)
export VALOR_WINRM_USER="Administrator"
export VALOR_WINRM_PASS="<password>"
export VALOR_TARGET_HOST="10.138.178.164"
```

> ⚠️ Never hardcode credentials in scripts. Use `$env:` variables or a vault integration.

## B4 — WinRM authentication modes

| Mode | When to use |
|---|---|
| `Negotiate` (NTLM/Kerberos) | Domain-joined targets — works across subnets |
| `Basic` | Workgroup targets — requires HTTPS (port 5986) for security |
| `CredSSP` | Double-hop scenarios — not recommended for VALOR |

For cross-domain scenarios (runner in GAR, target in IIND):
- Use `Negotiate` with explicit `PSCredential` containing the target domain user
- Do **not** rely on Kerberos ticket from the runner's domain

---

## SSH Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `Permission denied (publickey)` | Key not in `authorized_keys` | Verify key content and file permissions |
| Windows: `Permission denied` after key copy | Wrong `authorized_keys` location | Use `C:\ProgramData\ssh\administrators_authorized_keys` for admin |
| `Host key verification failed` | `StrictHostKeyChecking yes` | Add `StrictHostKeyChecking no` to config |
| Port 22 refused | OpenSSH server not running | Start `sshd` on target |
| Hangs indefinitely | No `BatchMode=yes` + passphrase key | Use passphrase-free key or `ssh-agent` |
| Domain mismatch (GAR vs IIND) | Kerberos realm mismatch | Fall back to WinRM with explicit credentials |

## WinRM Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `WinRM cannot complete the operation` | WinRM not enabled on target | Run `Enable-PSRemoting -Force` on target |
| `Access is denied` | Wrong credentials or auth mode | Check user/pass; try `-Authentication Negotiate` |
| Firewall blocks port 5985 | No inbound rule | Add `New-NetFirewallRule` for port 5985 |
| Works on LAN, fails remotely | TrustedHosts not set | `Set-Item WSMan:\localhost\Client\TrustedHosts -Value "*"` |

---

## VALOR Environment Variables

| Variable | SSH | WinRM | Description |
|---|---|---|---|
| `VALOR_SSH_USER` | ✅ | — | SSH username |
| `VALOR_WINRM_USER` | — | ✅ | WinRM username |
| `VALOR_WINRM_PASS` | — | ✅ | WinRM password |
| `VALOR_WINRM_PORT` | — | ✅ | WinRM port (default: 5985) |
| `VALOR_TARGET_HOST` | ✅ | ✅ | Default target IP/hostname |
| `VALOR_REMOTE_WORKDIR` | ✅ | ✅ | Remote test file directory |
