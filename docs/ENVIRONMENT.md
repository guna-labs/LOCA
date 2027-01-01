# Environment Report

**Date:** 2026-11-14  
**Target Environment:** Windows 11 Laptop

> [!WARNING]
> **Low Free Disk Space Warning:** Free disk space on the primary project drive (C:) is currently **4.92 GB**. `scripts/snapshot.py` enforces a safety threshold that prints free backup space and refuses to write zip backups if free space falls below 1.00 GB.

---

### Verified Environment Findings

| Property | Value | Verification Status | Notes |
| :--- | :--- | :--- | :--- |
| **Python Version (Target)** | `Python 3.11.9` | Verified by command | Checked via `py -3.11 --version` using session launcher path |
| **Python 3.11 Executable** | `C:\Users\<user>\AppData\Local\Programs\Python\Python311\python.exe` | Verified by command | Target interpreter for `.venv` creation |
| **System Default Python** | `Python 3.10.0` | Verified by command | Default `python --version` (excluded from project use) |
| **`tomllib` Availability** | `yes` | Verified by command | Standard library module verified importable under Python 3.11 |
| **Local Administrators Group** | `yes` | Verified by command | Confirmed via `whoami /groups` (SID `S-1-5-32-544` / `S-1-5-114`) |
| **PowerShell Session Elevation** | `no` | Verified by command | Medium Mandatory Level token (deny-only admin attribute; unelevated) |
| **Developer Mode** | `yes` (`1`) | Verified by command | Registry `HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\AppModelUnlock\AllowDevelopmentWithoutDevLicense = 1` |
| **Windows Edition (Registry)** | `Windows 10 Home Single Language` | Verified by command | Read from registry `HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProductName` |
| **Windows Actual OS** | `Windows 11` | Verified by command | Build `26200` with Display Version `25H2` corresponds to Windows 11 |
| **Windows Display Version** | `25H2` | Verified by command | Read from registry `HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\DisplayVersion` |
| **Windows Build & UBR** | `26200.9711` | Verified by command | Read from registry `CurrentBuildNumber` (`26200`) and `UBR` (`9711`) |
| **Drive Free Space** | `4.92 GB` | Verified by command | Read from `Get-PSDrive C` |
| **PowerShell Execution Policy** | `RemoteSigned` | Verified by command | Read from `Get-ExecutionPolicy` |

*(All references to local system identity sanitize usernames and hostnames as `<user>` and `<computer>`.)*

