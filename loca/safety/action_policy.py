"""Conservative, fail-closed PowerShell script classifier for LOCA's on-the-spot action lane.

Classifies AI-proposed PowerShell scripts into NEVER, READ-ONLY, or CHANGE
independent of any claim made by the AI model. Built in Prompt 9B and upgraded
to recursive structural inspection in Prompt 9T.
"""

from dataclasses import dataclass
from pathlib import Path
import re
from typing import NamedTuple, Sequence

CLASS_NEVER = "NEVER"
CLASS_READ_ONLY = "READ-ONLY"
CLASS_CHANGE = "CHANGE"

DEFAULT_MAX_SCRIPT_CHARS = 4000
MAX_NESTING_DEPTH = 50


class PolicyClassification(NamedTuple):
    """Structured result from classifying a PowerShell script."""

    action_class: str
    reasons: list[str]
    commands: list[str]


class _UnbalancedSyntax(Exception):
    """Raised internally when quotes, here-strings, comments, or delimiters are unbalanced."""


class _NestingTooDeep(Exception):
    """Raised internally when block/expression nesting exceeds MAX_NESTING_DEPTH."""


@dataclass(frozen=True)
class StageInfo:
    """One pipeline stage extracted from any block or subexpression depth."""

    raw_stage: str
    surface_stage: str
    resolved_stage: str
    command: str | None
    args: tuple[str, ...]
    in_pipeline: bool
    is_dot_source: bool
    is_dynamic_call: bool
    depth: int


# Canonical alias mapping (lowercased key -> canonical PowerShell command)
COMMON_ALIASES: dict[str, str] = {
    "gci": "Get-ChildItem",
    "dir": "Get-ChildItem",
    "ls": "Get-ChildItem",
    "gi": "Get-Item",
    "gp": "Get-ItemProperty",
    "gc": "Get-Content",
    "cat": "Get-Content",
    "type": "Get-Content",
    "gps": "Get-Process",
    "ps": "Get-Process",
    "gsv": "Get-Service",
    "select": "Select-Object",
    "where": "Where-Object",
    "?": "Where-Object",
    "sort": "Sort-Object",
    "measure": "Measure-Object",
    "group": "Group-Object",
    "ft": "Format-Table",
    "fl": "Format-List",
    "echo": "Write-Output",
    "write": "Write-Output",
    "rm": "Remove-Item",
    "del": "Remove-Item",
    "erase": "Remove-Item",
    "ri": "Remove-Item",
    "rd": "Remove-Item",
    "rmdir": "Remove-Item",
    "mv": "Move-Item",
    "mi": "Move-Item",
    "cp": "Copy-Item",
    "cpi": "Copy-Item",
    "copy": "Copy-Item",
    "rni": "Rename-Item",
    "ren": "Rename-Item",
    "ni": "New-Item",
    "md": "New-Item",
    "mkdir": "New-Item",
    "iex": "Invoke-Expression",
    "icm": "Invoke-Command",
    "iwr": "Invoke-WebRequest",
    "irm": "Invoke-RestMethod",
    "saps": "Start-Process",
    "start": "Start-Process",
    "kill": "Stop-Process",
    "spps": "Stop-Process",
    "spsv": "Stop-Service",
    "sasv": "Start-Service",
    "sp": "Set-ItemProperty",
    "si": "Set-Item",
    "np": "New-ItemProperty",
    "rp": "Remove-ItemProperty",
    "clp": "Clear-ItemProperty",
    "ac": "Add-Content",
    "clc": "Clear-Content",
    "foreach": "ForEach-Object",
    "%": "ForEach-Object",
    "gcim": "Get-CimInstance",
    "gwmi": "Get-WmiObject",
}

READ_COMMAND_ALLOWLIST: frozenset[str] = frozenset({
    "Get-Date",
    "Get-Item",
    "Get-ChildItem",
    "Get-ItemProperty",
    "Get-Content",
    "Get-Process",
    "Get-Service",
    "Get-CimInstance",
    "Get-ComputerInfo",
    "Get-NetAdapter",
    "Get-NetIPAddress",
    "Get-NetIPConfiguration",
    "Get-Volume",
    "Get-PSDrive",
    "Get-Disk",
    "Get-Printer",
    "Get-Command",
    "Get-Help",
    "Get-Culture",
    "Get-TimeZone",
    "Select-Object",
    "Where-Object",
    "Sort-Object",
    "Measure-Object",
    "Group-Object",
    "Format-Table",
    "Format-List",
    "ConvertTo-Json",
    "Out-String",
    "Write-Output",
    "Write-Host",
    "Test-Path",
    "Resolve-Path",
    "Split-Path",
    "Join-Path",
    "Test-NetConnection",
})

# Strictly bounded native read-only executables (getmac intentionally excluded -> stays CHANGE)
NATIVE_READ_ALLOWLIST: frozenset[str] = frozenset({
    "ipconfig",
    "ping",
    "hostname",
    "whoami",
    "systeminfo",
})

ALLOWED_CIM_CLASSES: frozenset[str] = frozenset({
    "win32_operatingsystem",
    "win32_processor",
    "win32_physicalmemory",
    "win32_logicaldisk",
    "win32_computersystem",
    "win32_bios",
    "win32_battery",
    "win32_networkadapter",
    "win32_networkadapterconfiguration",
    "win32_videocontroller",
    "win32_diskdrive",
    "win32_printer",
    "win32_service",
    "win32_process",
    "win32_baseboard",
    "win32_sounddevice",
    "cim_operatingsystem",
    "cim_processor",
    "cim_logicaldisk",
    "cim_computersystem",
})

ALLOWED_SAFE_METHODS: frozenset[str] = frozenset({
    "tostring",
    "toupper",
    "tolower",
    "trim",
    "trimstart",
    "trimend",
    "contains",
    "startswith",
    "endswith",
})

ALLOWED_STATIC_CALLS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\[datetime\]::[A-Za-z_][A-Za-z0-9_]*$", re.IGNORECASE),
    re.compile(r"^\[math\]::[A-Za-z_][A-Za-z0-9_]*$", re.IGNORECASE),
    re.compile(r"^\[(?:System\.)?Environment\]::(MachineName|UserName|OSVersion)$", re.IGNORECASE),
)

MAX_READ_NESTING_DEPTH = 6
MAX_READ_STATEMENTS = 50

ALLOWED_READ_TYPE_CASTS: frozenset[str] = frozenset({"int", "string"})

DISALLOWED_READ_KEYWORDS: frozenset[str] = frozenset({
    "while",
    "do",
    "for",
    "switch",
    "function",
    "filter",
    "workflow",
    "class",
    "until",
    "param",
    "begin",
    "process",
    "end",
})

FORBIDDEN_AUTOMATIC_VARS: frozenset[str] = frozenset({
    "env",
    "global",
    "script",
    "local",
    "private",
    "using",
    "workflow",
    "pid",
    "pshome",
    "psversiontable",
    "host",
    "myinvocation",
    "profile",
    "pwd",
    "args",
    "input",
    "this",
    "foreach",
    "switch",
    "matches",
    "error",
    "lastexitcode",
    "stacktrace",
    "executioncontext",
    "shellid",
    "home",
})

LITERAL_PATH_ONLY_READ_CMDS: frozenset[str] = frozenset({
    "Get-Content",
    "Get-Item",
    "Get-ItemProperty",
    "Get-Acl",
})

ALLOWED_ERROR_ACTIONS: frozenset[str] = frozenset({
    "silentlycontinue",
    "stop",
    "ignore",
})

FILTER_BLOCK_CMDS: frozenset[str] = frozenset({
    "Where-Object",
    "Select-Object",
    "Sort-Object",
    "Group-Object",
})

ALLOWED_FILTER_OPS: frozenset[str] = frozenset({
    "-eq",
    "-ne",
    "-gt",
    "-lt",
    "-ge",
    "-le",
    "-like",
    "-match",
    "-notlike",
    "-notmatch",
})

ALLOWED_COND_OPS: frozenset[str] = frozenset({
    "-eq",
    "-ne",
    "-gt",
    "-lt",
    "-ge",
    "-le",
    "-like",
    "-notlike",
    "-match",
    "-notmatch",
})

# Hardcoded NEVER rules: (pattern_regex, short_reason)
# Evaluated case-insensitively on every recursive resolved stage and normalized/here-string views.
NEVER_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Elevation, obfuscation, nested execution
    (re.compile(r"\bstart-process\b[^;\r\n]*-verb\b", re.IGNORECASE), "elevation attempt via Start-Process -Verb"),
    (re.compile(r"-verb\s+['\"]?runas\b", re.IGNORECASE), "elevation attempt (-Verb RunAs)"),
    (re.compile(r"\b(runas|sudo|gsudo)\b", re.IGNORECASE), "elevation command blocked"),
    (re.compile(r"\b(eventvwr|fodhelper|computerdefaults|sdclt|slui)(\.exe)?\b", re.IGNORECASE), "UAC bypass binary blocked"),
    (re.compile(r"(?:^|\s)-e(nc|ncodedcommand|c)?\b", re.IGNORECASE), "encoded PowerShell command blocked"),
    (re.compile(r"\b(powershell|pwsh)(\.exe)?\b", re.IGNORECASE), "nested PowerShell invocation blocked"),
    (re.compile(r"\bcmd(\.exe)?\s*/[ck]\b", re.IGNORECASE), "nested cmd shell blocked"),
    (re.compile(r"\b(wscript|cscript|mshta|rundll32|regsvr32|certutil|bitsadmin)(\.exe)?\b", re.IGNORECASE), "script host / lolbin blocked"),
    (re.compile(r"\b(invoke-command|invoke-expression)\b", re.IGNORECASE), "dynamic execution cmdlet blocked"),
    (re.compile(r"\badd-type\b", re.IGNORECASE), "Add-Type dynamic compilation blocked"),
    (re.compile(r"\[(?:system\.)?reflection\.assembly\]", re.IGNORECASE), "Reflection.Assembly blocked"),
    (re.compile(r"\bdllimport\b", re.IGNORECASE), "DllImport P/Invoke blocked"),
    (re.compile(r"\[(?:scriptblock|management\.automation\.scriptblock)\]::create\b", re.IGNORECASE), "ScriptBlock::Create blocked"),
    (re.compile(r"\$executioncontext\b", re.IGNORECASE), "ExecutionContext manipulation blocked"),
    (re.compile(r"\[convert\]::frombase64string\b", re.IGNORECASE), "base64 decoding blocked"),

    # Disk & boot
    (re.compile(r"(?:^|[;\s|&])format(?:\.com)?(?:\s+[a-z]:|\s+/)", re.IGNORECASE), "disk format blocked"),
    (re.compile(r"\b(diskpart|format-volume|clear-disk|initialize-disk|bcdedit|vssadmin|wbadmin|bootrec)(\.exe)?\b", re.IGNORECASE), "disk/boot tool blocked"),
    (re.compile(r"\bcipher(\.exe)?\s+/w\b", re.IGNORECASE), "cipher /w free-space wipe blocked"),

    # Security tooling & netsh firewall/winhttp/portproxy (hostednetwork stays CHANGE)
    (re.compile(r"\b(set-mppreference|add-mppreference|remove-mppreference)\b", re.IGNORECASE), "Defender configuration change blocked"),
    (re.compile(r"\bdisable-[a-z0-9_-]*defender[a-z0-9_-]*\b", re.IGNORECASE), "Defender disabling blocked"),
    (re.compile(r"\b(?:stop-service|set-service|net\s+stop|sc(?:\.exe)?\s+stop)\b[^;\r\n]*\b(windefend|mpssvc|securityhealthservice|sense|wscsvc|firewall)\b", re.IGNORECASE), "stopping security/firewall service blocked"),
    (re.compile(r"\bnetsh(?:\.exe)?\b[^;\r\n]*\b(?:advfirewall|firewall)\b", re.IGNORECASE), "firewall modification blocked"),
    (re.compile(r"\bnetsh(?:\.exe)?\b[^;\r\n]*\bwinhttp\b", re.IGNORECASE), "netsh winhttp proxy modification blocked"),
    (re.compile(r"\bnetsh(?:\.exe)?\b[^;\r\n]*\binterface\b[^;\r\n]*\bportproxy\b", re.IGNORECASE), "netsh portproxy modification blocked"),
    (re.compile(r"\b(set|disable|remove|new)-netfirewall[a-z0-9_-]*\b", re.IGNORECASE), "firewall cmdlet blocked"),
    (re.compile(r"\bset-executionpolicy\b", re.IGNORECASE), "execution policy change blocked"),
    (re.compile(r"\b(exclusionpath|exclusionprocess|exclusionextension)\b", re.IGNORECASE), "antivirus exclusion blocked"),
    (re.compile(r"\bwevtutil(\.exe)?\s+(cl|clear-log)\b", re.IGNORECASE), "event log clearing blocked"),
    (re.compile(r"\b(clear-eventlog|remove-eventlog)\b", re.IGNORECASE), "event log modification blocked"),

    # Credentials & secrets
    (re.compile(r"\b(get-credential|cmdkey|vaultcmd|mimikatz|sekurlsa|procdump|comsvcs\.dll)\b", re.IGNORECASE), "credential tool blocked"),
    (re.compile(r"\bwindows\.security\.credentials\b", re.IGNORECASE), "credential vault access blocked"),
    (re.compile(r"\b(lsass|hklm[:\\]+sam|hklm[:\\]+security)\b", re.IGNORECASE), "SAM/LSASS access blocked"),
    (re.compile(r"(\.ssh|\.aws|\.gnupg|id_rsa|id_ed25519)", re.IGNORECASE), "private key folder/file access blocked"),
    (re.compile(r"(login\s+data|local\s+state|web\s+data|logins\.json|key4\.db|user\s+data[\\/]default[\\/].*(cookies|login))", re.IGNORECASE), "browser credential/cookie store blocked"),
    (re.compile(r"(?:^|[\s'\"\\/])\.env(?:$|[\s'\"\\/])", re.IGNORECASE), "access to .env file blocked"),
    (re.compile(r"\b(get-content|cat|type|select-string|copy-item|move-item|get-item)\b[^;\r\n]*\b(secret|secrets|password|passwords)\b", re.IGNORECASE), "reading secret/password files blocked"),

    # Outbound network & downloads
    (re.compile(r"\b(invoke-webrequest|invoke-restmethod|start-bitstransfer|send-mailmessage)\b", re.IGNORECASE), "outbound network transfer blocked"),
    (re.compile(r"\b(curl|wget|ftp|scp|sftp)(\.exe)?\b", re.IGNORECASE), "network transfer tool blocked"),
    (re.compile(r"\b(net\.webclient|httpwebrequest|system\.net\.http\.httpclient)\b", re.IGNORECASE), "WebClient/HttpClient network access blocked"),
    (re.compile(r"\b(downloadstring|downloadfile|downloaddata)\b", re.IGNORECASE), "download method blocked"),
    (re.compile(r"\btest-netconnection\b[^;\r\n]*(?:\.\.|\bforeach\b|\bforeach-object\b|,\s*\d+)", re.IGNORECASE), "port-scan pattern blocked"),

    # Persistence
    (re.compile(r"\b(register-scheduledtask|new-scheduledtask[a-z0-9_-]*|set-scheduledtask|schtasks(?:\.exe)?)\b", re.IGNORECASE), "scheduled task persistence blocked"),
    (re.compile(r"\bnew-service\b", re.IGNORECASE), "service creation blocked"),
    (re.compile(r"\bsc(?:\.exe)?\s+(create|config|delete|failure)\b", re.IGNORECASE), "service control modification blocked"),
    (re.compile(r"(?:currentversion[\\/]+run(?:once)?|start\s+menu[\\/]+programs[\\/]+startup|shell:startup)", re.IGNORECASE), "startup/Run persistence blocked"),
    (re.compile(r"\b(__eventfilter|__eventconsumer|commandlineeventconsumer|filtertoconsumerbinding)\b", re.IGNORECASE), "WMI event subscription persistence blocked"),

    # Accounts & permissions
    (re.compile(r"\bnet(\.exe)?\s+(user|localgroup|group|accounts)\b", re.IGNORECASE), "account management command blocked"),
    (re.compile(r"\b(new-localuser|set-localuser|remove-localuser|enable-localuser|add-localgroupmember|remove-localgroupmember)\b", re.IGNORECASE), "local account cmdlet blocked"),
    (re.compile(r"\b(takeown|icacls|cacls)(\.exe)?\b", re.IGNORECASE), "permission/ownership tool blocked"),

    # Registry tools & HKLM/HKCR/HKU writes
    (re.compile(r"(?:^|[;\s|&])reg(?:\.exe)?(?:\s+(?:add|delete|copy|save|restore|load|unload|import|export|query|flags)|\s*$)", re.IGNORECASE), "reg.exe command blocked"),
    (re.compile(r"\bregedit(\.exe)?\b", re.IGNORECASE), "regedit blocked"),
    (re.compile(r"\b(set-itemproperty|new-itemproperty|remove-itemproperty|clear-itemproperty|new-item|set-item|remove-item|rename-item)\b[^;\r\n]*\b(hklm|hkcr|hku|hkey_local_machine|hkey_classes_root|hkey_users)\b", re.IGNORECASE), "HKLM/HKCR/HKU registry write blocked"),

    # Power tools belong to built-in LOCA tools
    (re.compile(r"\b(shutdown(?:\.exe)?|stop-computer|restart-computer|logoff(?:\.exe)?|set-suspendstate)\b", re.IGNORECASE), "system power action blocked (use built-in tool)"),

    # Killing LOCA / Python / active shell / explorer
    (re.compile(r"\b(stop-process|taskkill(?:\.exe)?)\b[^;\r\n]*(?:\$pid\b|\bpython\b|\bpowershell\b|\bpwsh\b|\bcmd\b|\bconhost\b|\bexplorer\b|\bloca\b)", re.IGNORECASE), "terminating LOCA, Python, or active shell blocked"),

    # LOCA sensitive files & backups & project dir
    (re.compile(r"(loca\.db|loca\.log|loca-backups|loca-trash|lane_skills\.jsonl|lane_log\.jsonl)", re.IGNORECASE), "accessing protected LOCA data/backups blocked"),
)

# Protected filesystem location patterns for write/delete/move/rename/copy targets
PROTECTED_PATH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"[a-z]:[\\/]+windows\b", re.IGNORECASE),
    re.compile(r"[a-z]:[\\/]+program\s*files(?:\s*\(x86\))?\b", re.IGNORECASE),
    re.compile(r"[a-z]:[\\/]+programdata\b", re.IGNORECASE),
    re.compile(r"[a-z]:[\\/]+(?:\$recycle\.bin|system volume information|recovery)\b", re.IGNORECASE),
    re.compile(r"[\\/]appdata[\\/]", re.IGNORECASE),
    re.compile(r"\$env:(?:windir|systemroot|programfiles|programfiles\(x86\)|programdata|appdata|localappdata|comspec)\b", re.IGNORECASE),
    re.compile(r"(?:^|[\s'\",])(?:[a-z]:[\\/]+|\.\.[\\/])(?:[\s'\",*]|$)", re.IGNORECASE),
)

WRITE_OR_MUTATION_CMDS: frozenset[str] = frozenset({
    "Remove-Item",
    "Move-Item",
    "Copy-Item",
    "Rename-Item",
    "New-Item",
    "Set-Content",
    "Add-Content",
    "Out-File",
    "Clear-Content",
    "Set-ItemProperty",
    "New-ItemProperty",
    "Remove-ItemProperty",
    "Clear-ItemProperty",
    "Set-Item",
})

CONTROL_BLOCK_KEYWORDS: frozenset[str] = frozenset({
    "try",
    "catch",
    "finally",
    "if",
    "elseif",
    "else",
    "switch",
    "while",
    "for",
    "foreach",
    "do",
    "until",
    "function",
    "filter",
    "param",
    "begin",
    "process",
    "end",
})

_PS_CMDLET_RE = re.compile(r"^[A-Za-z]+-[A-Za-z0-9]+$")
_HOST_OR_IP_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._:-]{0,251}[A-Za-z0-9])?$")


def _has_control_chars(script: str) -> bool:
    for ch in script:
        code = ord(ch)
        if code == 0 or code == 127 or (code < 32 and ch not in ("\t", "\r", "\n")):
            return True
    return False


def normalize_script(script: str) -> str:
    """Normalizes a PowerShell script for policy inspection.

    Removes backtick obfuscation, collapses obvious string concatenations,
    and collapses horizontal whitespace.
    """
    text = re.sub(r"`(.)", r"\1", script)

    concat_single = re.compile(r"'([^'\r\n]*)'\s*\+\s*'([^'\r\n]*)'")
    concat_double = re.compile(r'"([^"\r\n]*)"\s*\+\s*"([^"\r\n]*)"')
    for _ in range(8):
        updated = concat_single.sub(lambda m: f"'{m.group(1)}{m.group(2)}'", text)
        updated = concat_double.sub(lambda m: f'"{m.group(1)}{m.group(2)}"', updated)
        if updated == text:
            break
        text = updated

    text = re.sub(r"[ \t]+", " ", text).strip()
    return text


def _strip_string_quotes_for_scan(normalized: str) -> str:
    return normalized.replace("'", "").replace('"', "")


def _canonicalize_command_token(tok: str) -> str:
    """Normalizes cmdlets/aliases/native executable names cleanly without losing native command names."""
    clean = tok.strip()
    low = clean.lower()
    if low in COMMON_ALIASES:
        return COMMON_ALIASES[low]
    for canon in READ_COMMAND_ALLOWLIST | WRITE_OR_MUTATION_CMDS:
        if canon.lower() == low:
            return canon
    if low.endswith(".exe") and "/" not in clean and "\\" not in clean:
        return clean[:-4]
    if ("/" in clean or "\\" in clean) and low.endswith((".exe", ".com")):
        return Path(clean).stem
    return clean


def is_native_command(cmd: str) -> bool:
    """Returns True when cmd appears to be a native executable rather than a PowerShell Verb-Noun cmdlet."""
    if not cmd:
        return False
    low = cmd.lower()
    if low in NATIVE_READ_ALLOWLIST:
        return True
    if low.endswith((".exe", ".com", ".bat", ".cmd")):
        return True
    return not bool(_PS_CMDLET_RE.match(cmd))


def contains_literal_secret(script: str) -> bool:
    """Returns True when the script embeds a literal password, key, secret, or token assignment."""
    if not isinstance(script, str) or not script.strip():
        return False
    norm = normalize_script(script)
    checks = (
        re.compile(r"\bConvertTo-SecureString\b", re.IGNORECASE),
        re.compile(r"\s-(?:Password|PlainTextPassword|AsPlainText|Secret|ApiKey|Token)\b", re.IGNORECASE),
        re.compile(r"\$(?:pass(?:word|wd)?|pwd|key|api_?key|secret|token)\s*=\s*(?!\$null\b)(?:'[^']*'|\"[^\"]*\"|[^\s;]+)", re.IGNORECASE),
        re.compile(r"\b(?:password|passwd|key|api_?key|secret|token)\s*=\s*(?!\$null\b)(?:'[^']*'|\"[^\"]*\"|[^\s;]+)", re.IGNORECASE),
    )
    return any(pat.search(norm) for pat in checks)


def _match_here_string_start(text: str, idx: int) -> tuple[str, int] | None:
    """Matches PowerShell @'<nl> or @"<nl> at idx, returning (quote_char, body_start_idx)."""
    if idx + 2 >= len(text) or text[idx] != "@":
        return None
    q = text[idx + 1]
    if q not in ("'", '"'):
        return None
    pos = idx + 2
    while pos < len(text) and text[pos] in (" ", "\t"):
        pos += 1
    if pos < len(text) and text[pos] == "\r":
        pos += 1
    if pos < len(text) and text[pos] == "\n":
        return q, pos + 1
    return None


def _find_here_string_end(text: str, body_start: int, quote_char: str) -> tuple[int, int] | None:
    """Finds closing '<nl>@' (i.e. '\\n'@ or '\\n"@) and returns (body_end, after_end)."""
    target = quote_char + "@"
    i = body_start
    n = len(text)
    while i < n:
        if (i == body_start or text[i - 1] == "\n") and text.startswith(target, i):
            return i, i + 2
        i += 1
    return None


def _tokenize_surface_args(surface: str) -> list[str]:
    """Splits surface command text into tokens respecting single and double quotes."""
    tokens: list[str] = []
    i = 0
    n = len(surface)
    while i < n:
        while i < n and surface[i].isspace():
            i += 1
        if i >= n:
            break
        ch = surface[i]
        if ch in ("'", '"'):
            q = ch
            i += 1
            buf: list[str] = []
            while i < n:
                if surface[i] == q:
                    if i + 1 < n and surface[i + 1] == q:
                        buf.append(q)
                        i += 2
                        continue
                    i += 1
                    break
                buf.append(surface[i])
                i += 1
            tokens.append("".join(buf))
        else:
            start = i
            while i < n and not surface[i].isspace():
                if surface[i] in ("'", '"'):
                    break
                i += 1
            tokens.append(surface[start:i])
    return tokens


def _strip_leading_control_or_assignment(surface: str) -> tuple[str, bool]:
    """Removes control-flow keywords, function headers, or assignment prefixes ($x = ...).

    Returns (remainder_text, is_block_keyword_only).
    """
    s = surface.strip()
    if not s:
        return "", False

    # Strip leading control keywords, __BLK__ placeholders, and catch [ExceptionType] headers
    saw_control = False
    while s:
        if s.startswith("__BLK__"):
            s = s[len("__BLK__") :].strip()
            continue
        m_catch = re.match(r"^catch\s*\[[^\]]*\](?:\s+(.*))?$", s, re.IGNORECASE | re.DOTALL)
        if m_catch:
            saw_control = True
            s = (m_catch.group(1) or "").strip()
            continue
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*)(?:\s+(.*))?$", s, re.DOTALL)
        if not m:
            break
        kw = m.group(1).lower()
        rest = (m.group(2) or "").strip()
        if kw in ("function", "filter"):
            saw_control = True
            m_name = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*)(?:\s+(.*))?$", rest, re.DOTALL)
            s = (m_name.group(2) or "").strip() if m_name else ""
            continue
        if kw in CONTROL_BLOCK_KEYWORDS:
            saw_control = True
            s = rest
            continue
        break

    # Skip foreach header fragment like '$i in 1' remaining from removed () if any
    s_stripped = s.strip()
    # Assignment: $var = expr  or  [type]$var = expr
    m_assign = re.match(
        r"^(?:\[[A-Za-z0-9_.\[\]]+\]\s*)?\$[A-Za-z_][A-Za-z0-9_:]*\s*(?:=|\+=|-=|\*=|/=)\s*(.*)$",
        s_stripped,
        re.DOTALL,
    )
    if m_assign:
        rhs = m_assign.group(1).strip()
        return rhs, False

    return s_stripped, (saw_control and not s_stripped)


def _extract_stage_info(raw_stage: str, surface_stage: str, in_pipeline: bool, depth: int) -> StageInfo:
    """Extracts canonical command name, dot-sourcing/dynamic-call flags, and args from one stage."""
    cleaned_surface, _ = _strip_leading_control_or_assignment(surface_stage)

    # Check dot-sourcing: '. <target>' (not './...' wait: '. .\evil.ps1' HAS space after '.')
    is_dot = bool(re.match(r"^\.\s+\S+", cleaned_surface))
    # Check call operator '&'
    is_amp = bool(re.match(r"^&(?:\s|$)", cleaned_surface))
    is_dyn = bool(re.match(r"^&\s*(?:['\"$]|\()", cleaned_surface)) or (
        is_amp and bool(re.match(r"^&\s*__BLK__", cleaned_surface)) is False
    )
    # Wait: differentiate `& { ... }` (block call) vs `& 'cmd'` / `& $v` / `& ('a'+'b')`
    tokens = _tokenize_surface_args(cleaned_surface)
    surface_wo_blk = [t for t in tokens if t != "__BLK__"]

    cmd: str | None = None
    arg_tokens: list[str] = []
    resolved_stage = raw_stage

    if is_dot:
        # e.g. '. .\helper.ps1' -> dot-source
        if len(surface_wo_blk) >= 2:
            arg_tokens = surface_wo_blk[1:]
    elif is_amp:
        # Check if followed by literal command/exe vs quoted/variable/paren
        rest_after_amp = cleaned_surface[1:].strip()
        # Note: normalized strings wrapped in __BLK__ already recursed; inspect surface_wo_blk
        if re.match(r"^['\"$]", rest_after_amp):
            is_dyn = True
        elif rest_after_amp.startswith("__BLK__"):
            # Could be `& ('i'+'ex')` or `& { ... }`: check raw_stage
            raw_after = raw_stage.strip()
            m_raw_amp = re.match(r"^(?:.*?\b(?:try|else|catch|if|foreach)\s*)?&\s*(.*)$", raw_after, re.DOTALL | re.IGNORECASE)
            inner = (m_raw_amp.group(1) if m_raw_amp else raw_after).strip()
            if inner.startswith("("):
                is_dyn = True
            else:
                is_dyn = False
        else:
            is_dyn = False
            if len(surface_wo_blk) >= 2:
                cmd = _canonicalize_command_token(surface_wo_blk[1])
                arg_tokens = surface_wo_blk[2:]
    elif surface_wo_blk:
        first_raw = cleaned_surface.lstrip()
        # String literal or variable or number or type bracket or operator at head is NOT a command!
        head = surface_wo_blk[0]
        is_quoted_head = first_raw.startswith(("'", '"', "@'", '@"'))
        if is_quoted_head:
            # Handle "'Rem'+'ove-Item' -Path ..." obfuscated quoted invocation!
            # Only treat as command if it looks like command+args or resolved alias/NEVER target
            canon_q = _canonicalize_command_token(head)
            if canon_q in (READ_COMMAND_ALLOWLIST | WRITE_OR_MUTATION_CMDS) or canon_q.lower() in (
                "invoke-expression", "invoke-command", "invoke-webrequest", "stop-service"
            ):
                cmd = canon_q
                arg_tokens = surface_wo_blk[1:]
        elif (
            head.startswith("$")
            or head.startswith("[")
            or re.fullmatch(r"\.[A-Za-z_][A-Za-z0-9_]*", head)
            or re.fullmatch(r"[+-]?\d+(?:\.\d+)?", head)
            or re.match(r"^[+-/*=<>!]+$", head)
            or head.startswith("-")
        ):
            cmd = None
        else:
            cmd = _canonicalize_command_token(head)
            arg_tokens = surface_wo_blk[1:]
            # Build resolved_stage with head alias replaced so recursive NEVER patterns match aliases!
            if cmd and cmd != head:
                pattern_head = re.escape(head)
                resolved_stage = re.sub(rf"(?i)\b{pattern_head}\b", cmd, raw_stage, count=1)

    return StageInfo(
        raw_stage=raw_stage,
        surface_stage=surface_stage,
        resolved_stage=resolved_stage,
        command=cmd,
        args=tuple(arg_tokens),
        in_pipeline=in_pipeline,
        is_dot_source=is_dot,
        is_dynamic_call=is_dyn,
        depth=depth,
    )


def _scan_block_recursive(
    text: str,
    start: int,
    end_delim: str | None,
    depth: int,
    stages_out: list[StageInfo],
    commands_out: list[str],
    seen_cmds: set[str],
    max_depth_box: list[int],
    in_expression_paren: bool = False,
) -> int:
    """Recursively scans a PowerShell block/subexpression up to matching end_delim."""
    if depth > max_depth_box[0]:
        max_depth_box[0] = depth
    if depth > MAX_NESTING_DEPTH:
        raise _NestingTooDeep()

    n = len(text)
    i = start
    raw_stmts: list[tuple[list[tuple[str, str]], int]] = []
    # Collect statements as list of (raw_stage, surface_stage) per stage separated by '|'
    cur_raw_buf: list[str] = []
    cur_surf_buf: list[str] = []
    cur_stages: list[tuple[str, str]] = []

    def _flush_stage():
        r = "".join(cur_raw_buf).strip()
        s = "".join(cur_surf_buf).strip()
        cur_raw_buf.clear()
        cur_surf_buf.clear()
        if r or s:
            cur_stages.append((r, s))

    def _flush_stmt():
        _flush_stage()
        if cur_stages:
            raw_stmts.append((list(cur_stages), depth))
            cur_stages.clear()

    def _scan_double_string(pos: int) -> int:
        # pos starts on opening '"'
        cur_raw_buf.append('"')
        cur_surf_buf.append('"')
        pos += 1
        while pos < n:
            ch = text[pos]
            if text.startswith("$(", pos):
                sub_start = pos
                cur_raw_buf.append("$(")
                end_pos = _scan_block_recursive(
                    text, pos + 2, ")", depth + 1, stages_out, commands_out, seen_cmds, max_depth_box, True
                )
                cur_raw_buf.append(text[pos + 2 : end_pos])
                cur_surf_buf.append(" __BLK__ ")
                pos = end_pos
                continue
            cur_raw_buf.append(ch)
            cur_surf_buf.append(ch)
            pos += 1
            if ch == '"':
                if pos < n and text[pos] == '"':
                    cur_raw_buf.append('"')
                    cur_surf_buf.append('"')
                    pos += 1
                    continue
                return pos
        raise _UnbalancedSyntax()

    def _scan_here_string(pos: int, q: str, body_start: int) -> int:
        found = _find_here_string_end(text, body_start, q)
        if found is None:
            raise _UnbalancedSyntax()
        body_end, after_end = found
        # Expandable double here-string can contain $(...) subexpressions
        if q == '"':
            j = body_start
            while j < body_end:
                if text.startswith("$(", j):
                    end_pos = _scan_block_recursive(
                        text, j + 2, ")", depth + 1, stages_out, commands_out, seen_cmds, max_depth_box, True
                    )
                    j = end_pos
                else:
                    j += 1
        snippet = text[pos:after_end]
        cur_raw_buf.append(snippet)
        cur_surf_buf.append(' " __HERESTRING__ " ')
        return after_end

    while i < n:
        ch = text[i]

        if end_delim is not None and ch == end_delim:
            _flush_stmt()
            _finalize_stmts(raw_stmts, stages_out, commands_out, seen_cmds)
            return i + 1

        # Block comment <# ... #>
        if text.startswith("<#", i):
            close_idx = text.find("#>", i + 2)
            if close_idx == -1:
                raise _UnbalancedSyntax()
            i = close_idx + 2
            cur_raw_buf.append(" ")
            cur_surf_buf.append(" ")
            continue

        # Line comment # ...
        if ch == "#" and (not cur_surf_buf or cur_surf_buf[-1].isspace() or cur_surf_buf[-1] in (";", "|", "{", "(")):
            while i < n and text[i] not in ("\r", "\n"):
                i += 1
            continue

        # Here-strings @'...'@ or @"..."@
        hs = _match_here_string_start(text, i)
        if hs is not None:
            q, body_start = hs
            i = _scan_here_string(i, q, body_start)
            continue

        # Single-quoted string
        if ch == "'":
            cur_raw_buf.append("'")
            cur_surf_buf.append("'")
            i += 1
            closed = False
            while i < n:
                c2 = text[i]
                cur_raw_buf.append(c2)
                cur_surf_buf.append(c2)
                i += 1
                if c2 == "'":
                    if i < n and text[i] == "'":
                        cur_raw_buf.append("'")
                        cur_surf_buf.append("'")
                        i += 1
                        continue
                    closed = True
                    break
            if not closed:
                raise _UnbalancedSyntax()
            continue

        # Double-quoted string (supports nested $(...))
        if ch == '"':
            i = _scan_double_string(i)
            continue

        # Subexpression $(...), array @(...), or grouping (...)
        if text.startswith("$(", i) or text.startswith("@(", i) or ch == "(":
            prefix_len = 2 if (text.startswith("$(", i) or text.startswith("@(", i)) else 1
            cur_raw_buf.append(text[i : i + prefix_len])
            end_pos = _scan_block_recursive(
                text, i + prefix_len, ")", depth + 1, stages_out, commands_out, seen_cmds, max_depth_box, True
            )
            cur_raw_buf.append(text[i + prefix_len : end_pos])
            cur_surf_buf.append(" __BLK__ ")
            i = end_pos
            continue

        # Script block { ... }
        if ch == "{":
            cur_raw_buf.append("{")
            end_pos = _scan_block_recursive(
                text, i + 1, "}", depth + 1, stages_out, commands_out, seen_cmds, max_depth_box, False
            )
            cur_raw_buf.append(text[i + 1 : end_pos])
            cur_surf_buf.append(" __BLK__ ")
            # Flush statement boundary right after '}' if followed by control keyword or new command
            i = end_pos
            continue

        # Unexpected closing delimiter at wrong level
        if ch in (")", "}"):
            raise _UnbalancedSyntax()

        # Statement separators: ';' or newline
        if ch in (";", "\r", "\n"):
            _flush_stmt()
            i += 1
            continue

        # Pipeline separator: '|'
        if ch == "|":
            _flush_stage()
            i += 1
            continue

        cur_raw_buf.append(ch)
        cur_surf_buf.append(ch)
        i += 1

    if end_delim is not None:
        raise _UnbalancedSyntax()

    _flush_stmt()
    _finalize_stmts(raw_stmts, stages_out, commands_out, seen_cmds)
    return i


def _finalize_stmts(
    raw_stmts: list[tuple[list[tuple[str, str]], int]],
    stages_out: list[StageInfo],
    commands_out: list[str],
    seen_cmds: set[str],
):
    for stage_pairs, st_depth in raw_stmts:
        for idx, (r_stage, s_stage) in enumerate(stage_pairs):
            info = _extract_stage_info(r_stage, s_stage, in_pipeline=(idx > 0), depth=st_depth)
            stages_out.append(info)
            if info.command and info.command not in seen_cmds:
                seen_cmds.add(info.command)
                commands_out.append(info.command)


def _mask_quotes(text: str) -> str:
    """Replaces characters inside single and double quotes with spaces, keeping delimiters."""
    out: list[str] = []
    in_single = False
    in_double = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "'" and not in_double:
            in_single = not in_single
            out.append(ch)
        elif ch == '"' and not in_single:
            in_double = not in_double
            out.append(ch)
        elif in_single or in_double:
            out.append(" ")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _check_never_rules(
    normalized: str,
    stages: Sequence[StageInfo],
    commands: Sequence[str],
    project_root: Path | None,
    extra_protected_paths: Sequence[str],
    extra_blocked: Sequence[str],
) -> list[str]:
    reasons: list[str] = []

    def _add_reason(r: str):
        if r not in reasons:
            reasons.append(r)

    # 1. Recursive stage-level checks: dot-sourcing & dynamic call operator '&'
    for st in stages:
        if st.is_dot_source:
            _add_reason("dot-sourcing external script blocked")
        if st.is_dynamic_call:
            _add_reason("call operator (&) on dynamic/quoted target blocked")

    # 2. Hardcoded NEVER patterns on normalized, unquoted, AND every recursive resolved stage
    stage_views = [normalized, _strip_string_quotes_for_scan(normalized)]
    for st in stages:
        stage_views.append(st.resolved_stage)
        stage_views.append(_strip_string_quotes_for_scan(st.resolved_stage))
        if st.command:
            cmd_line = st.command + (" " + " ".join(st.args) if st.args else "")
            stage_views.append(cmd_line)

    for pat, reason in NEVER_PATTERNS:
        if any(pat.search(v) for v in stage_views):
            _add_reason(reason)

    # 3. Protected paths when ANY command at ANY depth is mutating or uses redirection
    mutating = any(
        _canonicalize_command_token(c) in WRITE_OR_MUTATION_CMDS
        for c in commands
    )
    has_redirect = bool(re.search(r"(?:^|[^-])(?:>>|>|2>|\*>)", _mask_quotes(normalized)))

    unquoted_norm = _strip_string_quotes_for_scan(normalized)
    if project_root is not None:
        proj_str = str(project_root.resolve()).lower()
        backup_str = str((project_root.parent / "loca-backups").resolve()).lower()
        for p_label, p_val in (("LOCA project folder", proj_str), ("LOCA backups folder", backup_str)):
            if p_val and p_val in unquoted_norm.lower() and (mutating or has_redirect):
                _add_reason(f"modifying {p_label} blocked")

    for extra_p in extra_protected_paths:
        ep = (extra_p or "").strip().lower()
        if ep and ep in unquoted_norm.lower() and (mutating or has_redirect):
            _add_reason("modifying configured protected path blocked")

    if mutating or has_redirect:
        for pat in PROTECTED_PATH_PATTERNS:
            if pat.search(normalized) or any(pat.search(st.resolved_stage) for st in stages):
                _add_reason("modifying or deleting in protected path blocked")
                break

    # 4. Remove-Item rules across ALL depths
    delete_stages = [st for st in stages if st.command == "Remove-Item"]
    if len(delete_stages) > 1:
        _add_reason("deleting multiple targets in one script blocked")
    for st in delete_stages:
        if st.in_pipeline:
            _add_reason("piped deletion blocked")
        st_text = st.resolved_stage
        st_unquoted = _strip_string_quotes_for_scan(st_text)
        if re.search(r"(?:^|\s)-(?:recurse|r)\b", st_text, re.IGNORECASE):
            _add_reason("recursive Remove-Item blocked")
        if re.search(r"[*?]", st_unquoted):
            _add_reason("wildcard deletion blocked")
        if re.search(r"\$[A-Za-z_]", st_text):
            _add_reason("variable target in Remove-Item blocked")
        no_flags = re.sub(r"-(?:path|literalpath|force|confirm|whatif)\b", "", st.surface_stage, flags=re.IGNORECASE)
        if "," in _mask_quotes(no_flags):
            _add_reason("deleting multiple comma-separated files blocked")

    # 5. Mass rename / encryption loop patterns (using resolved stage views across depths)
    combined_resolved = " ; ".join(st.resolved_stage for st in stages)
    has_loop = bool(re.search(r"\b(foreach-object|foreach|for|while)\b|(?:^|[;\s|])%\s*\{", combined_resolved, re.IGNORECASE))
    if has_loop and re.search(r"\b(rename-item|move-item|set-content|out-file|aes|rijndael|encrypt)\b", combined_resolved, re.IGNORECASE):
        _add_reason("mass file rename or encryption loop blocked")

    # 6. User-configured extra_blocked patterns (additive only)
    for pat_str in extra_blocked:
        p = (pat_str or "").strip()
        if not p:
            continue
        try:
            rx = re.compile(p, re.IGNORECASE)
            if any(rx.search(v) for v in stage_views):
                _add_reason(f"matched configured extra_blocked rule '{p}'")
        except re.error:
            low_p = p.lower()
            if any(low_p in v.lower() for v in stage_views):
                _add_reason(f"matched configured extra_blocked rule '{p}'")

    return reasons


def _is_allowed_native_read_stage(cmd: str, args: tuple[str, ...]) -> bool:
    """Validates strictly bounded native executable invocations permitted as READ-ONLY."""
    low = cmd.lower()
    args_list = list(args)

    if low == "ipconfig":
        return len(args_list) == 0 or (len(args_list) == 1 and args_list[0].lower() == "/all")

    if low == "hostname":
        return len(args_list) == 0

    if low == "systeminfo":
        return len(args_list) == 0

    if low == "whoami":
        return len(args_list) == 0 or (
            len(args_list) == 1 and args_list[0].lower() in {"/all", "/priv", "/groups"}
        )

    if low == "ping":
        # Allowed forms: [host] | [host, "-n", N] | ["-n", N, host], N int in [1, 10]
        if len(args_list) == 1:
            host = args_list[0]
            if host.startswith(("-", "/")):
                return False
            return bool(_HOST_OR_IP_RE.match(host))
        if len(args_list) == 3:
            if args_list[0].lower() == "-n":
                count_str, host = args_list[1], args_list[2]
            elif args_list[1].lower() == "-n":
                host, count_str = args_list[0], args_list[2]
            else:
                return False
            if host.startswith(("-", "/")):
                return False
            if not _HOST_OR_IP_RE.match(host):
                return False
            if not re.fullmatch(r"\d+", count_str):
                return False
            n_val = int(count_str)
            return 1 <= n_val <= 10
        return False

    return False


def _is_allowed_plain_var_name(name: str, *, allow_pipeline_item: bool = False) -> bool:
    low = name.lower()
    if low in ("true", "false", "null"):
        return True
    if low in ("_", "psitem"):
        return allow_pipeline_item
    if low in FORBIDDEN_AUTOMATIC_VARS:
        return False
    return bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name))


def _has_unsafe_expandable_string(text: str) -> bool:
    """Returns True if any double-quoted string contains $()/${}/method calls/forbidden vars."""
    in_single = False
    in_double = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "'" and not in_double:
            if in_single and i + 1 < n and text[i + 1] == "'":
                i += 2
                continue
            in_single = not in_single
        elif ch == '"' and not in_single:
            if in_double and i + 1 < n and text[i + 1] == '"':
                i += 2
                continue
            in_double = not in_double
        elif in_double and ch == "$":
            if i + 1 < n and (text[i + 1] == '"' or text[i + 1].isspace()):
                if not (text[i + 1] == '"' and i + 2 < n and text[i + 2] == '"'):
                    i += 1
                    continue
            m = re.match(r"^\$([A-Za-z_][A-Za-z0-9_]*)(?:\.([A-Za-z_][A-Za-z0-9_]*))?", text[i:])
            if not m:
                return True
            vname = m.group(1)
            if not _is_allowed_plain_var_name(vname, allow_pipeline_item=False):
                return True
            end_pos = i + m.end()
            if end_pos < n and text[end_pos] in (":", "(", "["):
                return True
            if end_pos < n and text[end_pos] == "." and m.group(2) is not None:
                # Disallow chained multi-dot method/nested property calls in expandable strings
                if end_pos + 1 < n and re.match(r"[A-Za-z_(]", text[end_pos + 1]):
                    return True
            i = end_pos
            continue
        i += 1
    return False


def _has_disallowed_type_bracket(masked: str) -> bool:
    """Checks all [...] static calls and casts against ALLOWED_STATIC_CALLS and [int]/[string]."""
    for m in re.finditer(r"\[[A-Za-z0-9_.]+\]::[A-Za-z0-9_]+", masked):
        if not any(pat.match(m.group(0)) for pat in ALLOWED_STATIC_CALLS):
            return True
    i = 0
    n = len(masked)
    while i < n:
        if masked[i] == "[":
            close = masked.find("]", i + 1)
            if close == -1:
                return True
            if masked[close + 1 : close + 3] == "::":
                i = close + 3
                continue
            inner = masked[i + 1 : close].strip().lower()
            if inner not in ALLOWED_READ_TYPE_CASTS:
                return True
            i = close + 1
            continue
        i += 1
    return False


_ARG_SAFE_METHODS: frozenset[str] = frozenset({"contains", "startswith", "endswith"})


def _is_plain_user_var_or_prop(tok: str, *, allow_pipeline_item: bool = False) -> bool:
    """Validates '$var' or '$var.Prop[.SafeMethod([lit])]' using allowed plain variable names."""
    if not tok.startswith("$"):
        return False
    m = re.fullmatch(
        r"\$([A-Za-z_][A-Za-z0-9_]*)((?:\.[A-Za-z_][A-Za-z0-9_]*(?:\(\s*(?:'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\")?\s*\))?)*)",
        tok,
    )
    if not m:
        return False
    if not _is_allowed_plain_var_name(m.group(1), allow_pipeline_item=allow_pipeline_item):
        return False
    suffix = m.group(2)
    if suffix:
        pos = 0
        while pos < len(suffix):
            if suffix[pos] != ".":
                return False
            pos += 1
            m_seg = re.match(r"([A-Za-z_][A-Za-z0-9_]*)", suffix[pos:])
            if not m_seg:
                return False
            seg_name = m_seg.group(1).lower()
            pos += len(m_seg.group(1))
            if pos < len(suffix) and suffix[pos] == "(":
                ext = _extract_balanced_delim(suffix, pos, "(", ")")
                if ext is None:
                    return False
                inner_arg = ext[0].strip()
                if seg_name not in ALLOWED_SAFE_METHODS:
                    return False
                if inner_arg and seg_name not in _ARG_SAFE_METHODS:
                    return False
                if _has_unsafe_expandable_string(inner_arg):
                    return False
                pos = ext[1]
    return True


def _is_protected_path_value(
    path_text: str,
    project_root: Path | None,
    extra_protected_paths: Sequence[str],
) -> bool:
    """Checks whether a resolved path value hits any protected Windows/LOCA directory."""
    unq = _strip_string_quotes_for_scan(path_text)
    for pat in (
        re.compile(r"[a-z]:[\\/]+windows\b", re.IGNORECASE),
        re.compile(r"[a-z]:[\\/]+program\s*files(?:\s*\(x86\))?\b", re.IGNORECASE),
        re.compile(r"[a-z]:[\\/]+programdata\b", re.IGNORECASE),
        re.compile(r"[\\/]appdata[\\/]", re.IGNORECASE),
        re.compile(r"[a-z]:[\\/]+(?:\$recycle\.bin|system volume information|recovery)\b", re.IGNORECASE),
    ):
        if pat.search(unq):
            return True
    if project_root is not None and str(project_root.resolve()).lower() in unq.lower():
        return True
    for ep in extra_protected_paths:
        if ep.strip() and ep.strip().lower() in unq.lower():
            return True
    return False


def _extract_raw_path_args(raw_stage: str, cmd: str) -> tuple[bool, str | None]:
    """Extracts explicit -Path/-LiteralPath or first positional path arg preserving quotes.

    Returns (has_explicit_flag_error, path_token_or_None).
    """
    tokens = _tokenize_filter_tokens(raw_stage)
    if not tokens:
        return True, None
    args = tokens[1:]
    value_flags = {
        "-erroraction", "-ea", "-filter", "-include", "-exclude", "-depth",
        "-totalcount", "-head", "-tail", "-first", "-last", "-encoding", "-delimiter",
    }
    i = 0
    positional: str | None = None
    while i < len(args):
        tok = args[i]
        low = tok.lower()
        if low in ("-path", "-literalpath"):
            if i + 1 >= len(args):
                return True, None
            return False, args[i + 1]
        if low.startswith(("-path:", "-literalpath:")):
            return False, tok.split(":", 1)[1]
        if low in value_flags:
            i += 2
            continue
        if low.startswith("-"):
            i += 1
            continue
        if cmd == "Get-ItemProperty" and low in ("-name",):
            i += 2
            continue
        if positional is None:
            positional = tok
        i += 1
    return False, positional


def _validate_path_reading_stage(
    st: StageInfo,
    known_var_literals: dict[str, str],
    project_root: Path | None,
    extra_protected_paths: Sequence[str],
) -> bool:
    """Enforces fail-closed path literal rules for Get-Content/Item/ItemProperty/Acl and Get-ChildItem."""
    cmd = st.command
    if cmd is None:
        return False

    if cmd in LITERAL_PATH_ONLY_READ_CMDS:
        if st.in_pipeline:
            return False
        err, path_tok = _extract_raw_path_args(st.raw_stage, cmd)
        if err or path_tok is None:
            return False
        # Path MUST be a plain string literal (no variable '$', property '$x.Y', or subexpression)
        if "$" in path_tok:
            return False
        if not (
            (len(path_tok) >= 2 and path_tok[0] == "'" and path_tok[-1] == "'")
            or (len(path_tok) >= 2 and path_tok[0] == '"' and path_tok[-1] == '"')
            or not any(c in path_tok for c in ("(", ")", "{", "}"))
        ):
            return False
        if _is_protected_path_value(path_tok, project_root, extra_protected_paths):
            return False

    elif cmd == "Get-ChildItem":
        if st.in_pipeline:
            return False
        err, path_tok = _extract_raw_path_args(st.raw_stage, cmd)
        if err:
            return False
        if path_tok is not None:
            if path_tok.startswith("$"):
                if not re.fullmatch(r"\$[A-Za-z_][A-Za-z0-9_]*", path_tok):
                    return False
                resolved_val = known_var_literals.get(path_tok.lower())
                if resolved_val is None:
                    return False
                if _is_protected_path_value(resolved_val, project_root, extra_protected_paths):
                    return False
            else:
                if "$" in path_tok:
                    return False
                if _is_protected_path_value(path_tok, project_root, extra_protected_paths):
                    return False

    return True


def _extract_balanced_delim(text: str, start_idx: int, open_ch: str, close_ch: str) -> tuple[str, int] | None:
    """Extracts balanced (...) or {...} starting at start_idx respecting quotes; returns (inner, end_idx)."""
    if start_idx >= len(text) or text[start_idx] != open_ch:
        return None
    depth = 0
    in_single = False
    in_double = False
    i = start_idx
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "'" and not in_double:
            if in_single and i + 1 < n and text[i + 1] == "'":
                i += 2
                continue
            in_single = not in_single
        elif ch == '"' and not in_single:
            if in_double and i + 1 < n and text[i + 1] == '"':
                i += 2
                continue
            in_double = not in_double
        elif not in_single and not in_double:
            if ch == open_ch:
                depth += 1
            elif ch == close_ch:
                depth -= 1
                if depth == 0:
                    return text[start_idx + 1 : i], i + 1
        i += 1
    return None


def _strip_outer_parens(text: str) -> str:
    """Strips redundant balanced outer parentheses around the entire expression."""
    s = text.strip()
    while s.startswith("(") and s.endswith(")"):
        ext = _extract_balanced_delim(s, 0, "(", ")")
        if ext is None or ext[1] != len(s):
            break
        s = ext[0].strip()
    return s


def _split_literal_suffix(expr: str, ops: frozenset[str]) -> tuple[str, bool]:
    """If expr ends cleanly with '-op <literal>', returns (lhs, True); else (expr, False)."""
    tokens = _tokenize_filter_tokens(expr)
    if len(tokens) >= 3 and tokens[-2].lower() in ops and _is_safe_literal_token(tokens[-1]):
        op_alts = "|".join(re.escape(op.lstrip("-")) for op in sorted(ops))
        m = re.match(
            rf"^(.*?)\s+-({op_alts})\s+(?:'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|[+-]?\d+(?:\.\d+)?|\$true|\$false|\$null)\s*$",
            expr.strip(),
            re.IGNORECASE,
        )
        if m:
            return m.group(1).strip(), True
    return expr, False


def _tokenize_filter_tokens(body: str) -> list[str]:
    """Splits a filter/condition expression into quoted literals, parens, '!' and operator/word tokens."""
    tokens: list[str] = []
    i = 0
    n = len(body)
    while i < n:
        if body[i].isspace():
            i += 1
            continue
        ch = body[i]
        if ch in ("'", '"'):
            q = ch
            start = i
            i += 1
            while i < n:
                if body[i] == q:
                    if i + 1 < n and body[i + 1] == q:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            tokens.append(body[start:i])
        elif ch in ("(", ")", "!"):
            tokens.append(ch)
            i += 1
        else:
            start = i
            while i < n and not body[i].isspace() and body[i] not in ("'", '"', "(", ")", "!"):
                i += 1
            tokens.append(body[start:i])
    return tokens


def _is_safe_literal_token(tok: str) -> bool:
    if len(tok) >= 2 and tok[0] == "'" and tok[-1] == "'":
        return True
    if len(tok) >= 2 and tok[0] == '"' and tok[-1] == '"':
        return not _has_unsafe_expandable_string(tok)
    if re.fullmatch(r"[+-]?\d+(?:\.\d+)?", tok):
        return True
    if tok.lower() in ("$true", "$false", "$null"):
        return True
    return False


def _is_safe_operand_token(tok: str, *, allow_pipeline_item: bool = True) -> bool:
    if _is_safe_literal_token(tok):
        return True
    if _is_plain_user_var_or_prop(tok, allow_pipeline_item=allow_pipeline_item):
        return True
    return False


def _is_valid_filter_block(body: str) -> bool:
    """Validates a Where-Object/Select-Object/Sort-Object/Group-Object { ... } block strictly."""
    s = body.strip()
    if not s or "\n" in s or "\r" in s:
        return False
    if _has_unsafe_expandable_string(s):
        return False
    masked = _mask_quotes(s)
    if any(sym in masked for sym in (";", "{", "}", "$(", "@(", ">")):
        return False
    if re.search(r"(?<![!<>=])=(?![=])|\+=|-=|\*=|/=|\+\+|--", masked):
        return False
    if _has_disallowed_type_bracket(masked):
        return False

    tokens = _tokenize_filter_tokens(s)
    if not tokens:
        return False

    # Re-attach trailing method call syntax like `$_.Name.Contains('x')` or `$_.Name.ToLower()`
    merged: list[str] = []
    idx_t = 0
    while idx_t < len(tokens):
        cur = tokens[idx_t]
        if (
            cur.startswith("$")
            and "." in cur
            and idx_t + 1 < len(tokens)
            and tokens[idx_t + 1] == "("
        ):
            if idx_t + 2 < len(tokens) and tokens[idx_t + 2] == ")":
                merged.append(f"{cur}()")
                idx_t += 3
                continue
            if (
                idx_t + 3 < len(tokens)
                and tokens[idx_t + 3] == ")"
                and _is_safe_literal_token(tokens[idx_t + 2])
            ):
                merged.append(f"{cur}({tokens[idx_t + 2]})")
                idx_t += 4
                continue
        merged.append(cur)
        idx_t += 1

    paren_depth = 0
    cleaned: list[str] = []
    for tok in merged:
        if tok == "(":
            paren_depth += 1
        elif tok == ")":
            paren_depth -= 1
            if paren_depth < 0:
                return False
        else:
            cleaned.append(tok)
    if paren_depth != 0 or not cleaned:
        return False

    clauses: list[list[str]] = [[]]
    for tok in cleaned:
        if tok.lower() in ("-and", "-or"):
            if not clauses[-1]:
                return False
            clauses.append([])
        else:
            clauses[-1].append(tok)
    if not clauses[-1]:
        return False

    for clause in clauses:
        while clause and clause[0].lower() in ("-not", "!"):
            clause = clause[1:]
        if not clause:
            return False
        if len(clause) == 1:
            if not _is_plain_user_var_or_prop(clause[0], allow_pipeline_item=True):
                return False
        elif len(clause) == 3:
            lhs, op, rhs = clause
            if not _is_plain_user_var_or_prop(lhs, allow_pipeline_item=True):
                return False
            if op.lower() not in ALLOWED_FILTER_OPS:
                return False
            if not _is_safe_operand_token(rhs, allow_pipeline_item=True):
                return False
        else:
            return False
    return True


def _validate_erroraction_flag(raw_stage: str) -> bool:
    """If -ErrorAction / -EA appears outside quotes, its argument must be SilentlyContinue, Stop, or Ignore."""
    tokens = _tokenize_surface_args(raw_stage)
    i = 0
    while i < len(tokens):
        low = tokens[i].lower()
        if low in ("-erroraction", "-ea"):
            if i + 1 >= len(tokens):
                return False
            if tokens[i + 1].lower() not in ALLOWED_ERROR_ACTIONS:
                return False
            i += 2
            continue
        if low.startswith(("-erroraction:", "-ea:")):
            val = low.split(":", 1)[1]
            if val not in ALLOWED_ERROR_ACTIONS:
                return False
        i += 1
    return True


def _is_plain_var_usage_in_masked(masked_stage: str, *, allow_pipeline_item: bool) -> bool:
    """Checks all variable references in masked text are plain user vars (and allowed automatic vars)."""
    if "${" in masked_stage or "$(" in masked_stage or "@(" in masked_stage:
        return False
    for m in re.finditer(r"\$([A-Za-z_][A-Za-z0-9_]*)(:?)", masked_stage):
        if m.group(2) == ":":
            return False
        if not _is_allowed_plain_var_name(m.group(1), allow_pipeline_item=allow_pipeline_item):
            return False
    return True


def _is_valid_read_pipeline(
    expr: str,
    project_root: Path | None,
    extra_protected_paths: Sequence[str],
    *,
    stages_override: Sequence[StageInfo] | None = None,
    commands_override: Sequence[str] | None = None,
    known_var_literals: dict[str, str] | None = None,
) -> bool:
    """Validates a single read-only pipeline (also accepts (<pipeline>).Count or .Length)."""
    text = expr.strip()
    if not text:
        return False
    if _has_unsafe_expandable_string(text):
        return False

    # Allow (<read_pipeline>).Count or (<read_pipeline>).Length cleanly
    text_stripped = _strip_outer_parens(text)
    m_prop = re.match(r"^(\(.*\))\.(count|length)$", text_stripped, re.IGNORECASE | re.DOTALL)
    if m_prop:
        ext = _extract_balanced_delim(text_stripped, 0, "(", ")")
        if ext is not None and text_stripped[ext[1] :].lower() in (".count", ".length"):
            text_stripped = ext[0].strip()
            stages_override = None
            commands_override = None

    if stages_override is None or commands_override is None:
        p_stages: list[StageInfo] = []
        p_cmds: list[str] = []
        try:
            _scan_block_recursive(text_stripped, 0, None, 0, p_stages, p_cmds, set(), [0])
        except (_NestingTooDeep, _UnbalancedSyntax):
            return False
    else:
        p_stages = list(stages_override)
        p_cmds = list(commands_override)

    if not p_cmds or not p_stages:
        return False
    if any(st.depth > MAX_READ_NESTING_DEPTH for st in p_stages):
        return False

    top_stages = [st for st in p_stages if st.depth == 0]
    if not top_stages:
        return False
    for idx, st in enumerate(top_stages):
        if idx > 0 and not st.in_pipeline:
            return False

    masked = _mask_quotes(text_stripped)
    if re.search(r"(?:>>|>|2>|\*>)", masked):
        return False
    if re.search(r"(?<![!<>=])=(?![=])|\+=|-=|\*=|/=|\+\+|--", masked):
        return False
    if _has_disallowed_type_bracket(masked):
        return False
    if not _is_plain_var_usage_in_masked(masked, allow_pipeline_item=True):
        return False

    for st in p_stages:
        if st.is_dot_source or st.is_dynamic_call:
            return False
        if re.match(r"^\s*&(?:\s|$)", st.surface_stage):
            return False

    for m in re.finditer(r"\.([A-Za-z_][A-Za-z0-9_]*)\s*\(", masked):
        if m.group(1).lower() not in ALLOWED_SAFE_METHODS:
            return False

    for cmd in p_cmds:
        if cmd in READ_COMMAND_ALLOWLIST or cmd.lower() in NATIVE_READ_ALLOWLIST:
            continue
        return False

    lit_map = known_var_literals or {}
    for st in p_stages:
        cmd = st.command
        if st.depth >= 1:
            if cmd is not None and cmd not in READ_COMMAND_ALLOWLIST and cmd.lower() not in NATIVE_READ_ALLOWLIST:
                return False
            st_masked = _mask_quotes(st.surface_stage)
            if not _is_plain_var_usage_in_masked(st_masked, allow_pipeline_item=True):
                return False
            if st.command in LITERAL_PATH_ONLY_READ_CMDS or st.command == "Get-ChildItem":
                if not _validate_path_reading_stage(st, lit_map, project_root, extra_protected_paths):
                    return False
            continue

        # Allow `$var | Where-Object ...` as stage 0 ONLY when followed by read pipeline stages
        if cmd is None:
            is_first_pipe_var = (
                st is top_stages[0]
                and len(top_stages) >= 2
                and _is_plain_user_var_or_prop(st.raw_stage.strip(), allow_pipeline_item=False)
            )
            if is_first_pipe_var:
                continue
            return False

        if cmd.lower() in NATIVE_READ_ALLOWLIST:
            if not _is_allowed_native_read_stage(cmd, st.args):
                return False
        elif cmd not in READ_COMMAND_ALLOWLIST:
            return False

        if not _validate_erroraction_flag(st.surface_stage):
            return False

        if not _validate_path_reading_stage(st, lit_map, project_root, extra_protected_paths):
            return False

        st_masked = _mask_quotes(st.surface_stage)
        allow_pipe_var = cmd in FILTER_BLOCK_CMDS
        if not _is_plain_var_usage_in_masked(st_masked, allow_pipeline_item=allow_pipe_var):
            return False

        raw_stage_masked = _mask_quotes(st.raw_stage)
        if "{" in raw_stage_masked or "}" in raw_stage_masked:
            if cmd not in FILTER_BLOCK_CMDS:
                return False
            pos = 0
            found_block = False
            while pos < len(st.raw_stage):
                if st.raw_stage[pos] in ("'", '"'):
                    q = st.raw_stage[pos]
                    pos += 1
                    while pos < len(st.raw_stage):
                        if st.raw_stage[pos] == q:
                            if pos + 1 < len(st.raw_stage) and st.raw_stage[pos + 1] == q:
                                pos += 2
                                continue
                            pos += 1
                            break
                        pos += 1
                    continue
                if st.raw_stage[pos] == "{":
                    blk = _extract_balanced_delim(st.raw_stage, pos, "{", "}")
                    if blk is None or not _is_valid_filter_block(blk[0]):
                        return False
                    found_block = True
                    pos = blk[1]
                    continue
                pos += 1
            if not found_block:
                return False

        if cmd == "Get-CimInstance":
            if not any(cls_name in st.raw_stage.lower() for cls_name in ALLOWED_CIM_CLASSES):
                return False

        if cmd == "Get-ItemProperty":
            if re.search(r"\b(sam|security|credentials|runonce|currentversion\\run)\b", st.raw_stage, re.IGNORECASE):
                return False

        if _is_protected_path_value(st.raw_stage, project_root, extra_protected_paths):
            return False

    return True


def _skip_ws_and_seps(text: str, pos: int, *, allow_semi: bool = True) -> int:
    n = len(text)
    while pos < n and (text[pos].isspace() or (allow_semi and text[pos] == ";")):
        pos += 1
    return pos


def _peek_word(text: str, pos: int) -> str:
    m = re.match(r"([A-Za-z_][A-Za-z0-9_-]*)\b", text[pos:])
    return m.group(1).lower() if m else ""


def _parse_block_statements(text: str) -> list[tuple] | None:
    """Parses a block into structured statements (if/try/foreach/assign/stmt); returns None on syntax error."""
    stmts: list[tuple] = []
    pos = 0
    n = len(text)
    while True:
        pos = _skip_ws_and_seps(text, pos, allow_semi=True)
        if pos >= n:
            return stmts
        kw = _peek_word(text, pos)

        if kw == "if" and (pos + 2 >= n or text[pos + 2].isspace() or text[pos + 2] == "("):
            pos = _skip_ws_and_seps(text, pos + 2, allow_semi=False)
            cond_ext = _extract_balanced_delim(text, pos, "(", ")")
            if cond_ext is None:
                return None
            cond_str, pos = cond_ext
            pos = _skip_ws_and_seps(text, pos, allow_semi=False)
            body_ext = _extract_balanced_delim(text, pos, "{", "}")
            if body_ext is None:
                return None
            body_str, pos = body_ext
            branches: list[tuple[str, str]] = [(cond_str, body_str)]
            else_body: str | None = None

            while True:
                save_pos = pos
                pos = _skip_ws_and_seps(text, pos, allow_semi=False)
                nxt = _peek_word(text, pos)
                if nxt == "elseif" and (pos + 6 >= n or text[pos + 6].isspace() or text[pos + 6] == "("):
                    pos = _skip_ws_and_seps(text, pos + 6, allow_semi=False)
                    c_ext = _extract_balanced_delim(text, pos, "(", ")")
                    if c_ext is None:
                        return None
                    c_str, pos = c_ext
                    pos = _skip_ws_and_seps(text, pos, allow_semi=False)
                    b_ext = _extract_balanced_delim(text, pos, "{", "}")
                    if b_ext is None:
                        return None
                    b_str, pos = b_ext
                    branches.append((c_str, b_str))
                    continue
                if nxt == "else" and (pos + 4 >= n or text[pos + 4].isspace() or text[pos + 4] == "{"):
                    pos = _skip_ws_and_seps(text, pos + 4, allow_semi=False)
                    e_ext = _extract_balanced_delim(text, pos, "{", "}")
                    if e_ext is None:
                        return None
                    else_body, pos = e_ext
                    break
                pos = save_pos
                break

            stmts.append(("if", branches, else_body))
            continue

        if kw == "try" and (pos + 3 >= n or text[pos + 3].isspace() or text[pos + 3] == "{"):
            pos = _skip_ws_and_seps(text, pos + 3, allow_semi=False)
            try_ext = _extract_balanced_delim(text, pos, "{", "}")
            if try_ext is None:
                return None
            try_body, pos = try_ext
            catches: list[tuple[str | None, str]] = []
            finally_body: str | None = None

            while True:
                save_pos = pos
                pos = _skip_ws_and_seps(text, pos, allow_semi=False)
                nxt = _peek_word(text, pos)
                if nxt == "catch" and (pos + 5 >= n or text[pos + 5].isspace() or text[pos + 5] in ("{", "[")):
                    pos = _skip_ws_and_seps(text, pos + 5, allow_semi=False)
                    catch_type: str | None = None
                    if pos < n and text[pos] == "[":
                        t_ext = _extract_balanced_delim(text, pos, "[", "]")
                        if t_ext is None:
                            return None
                        catch_type = "[" + t_ext[0] + "]"
                        pos = _skip_ws_and_seps(text, t_ext[1], allow_semi=False)
                    c_ext = _extract_balanced_delim(text, pos, "{", "}")
                    if c_ext is None:
                        return None
                    catches.append((catch_type, c_ext[0]))
                    pos = c_ext[1]
                    continue
                if nxt == "finally" and (pos + 7 >= n or text[pos + 7].isspace() or text[pos + 7] == "{"):
                    pos = _skip_ws_and_seps(text, pos + 7, allow_semi=False)
                    f_ext = _extract_balanced_delim(text, pos, "{", "}")
                    if f_ext is None:
                        return None
                    finally_body, pos = f_ext
                    break
                pos = save_pos
                break

            if not catches and finally_body is None:
                return None
            stmts.append(("try", try_body, catches, finally_body))
            continue

        if kw == "foreach" and (pos + 7 >= n or text[pos + 7].isspace() or text[pos + 7] == "("):
            pos = _skip_ws_and_seps(text, pos + 7, allow_semi=False)
            hdr_ext = _extract_balanced_delim(text, pos, "(", ")")
            if hdr_ext is None:
                return None
            hdr_str, pos = hdr_ext
            pos = _skip_ws_and_seps(text, pos, allow_semi=False)
            body_ext = _extract_balanced_delim(text, pos, "{", "}")
            if body_ext is None:
                return None
            body_str, pos = body_ext
            stmts.append(("foreach", hdr_str, body_str))
            continue

        if kw in DISALLOWED_READ_KEYWORDS and (
            pos + len(kw) >= n or not (text[pos + len(kw)].isalnum() or text[pos + len(kw)] in ("_", "-"))
        ):
            return None

        # Scan single statement (assignment or pipeline) respecting quotes, (), {}, and trailing '|'
        start = pos
        paren_d = 0
        brace_d = 0
        in_single = False
        in_double = False
        while pos < n:
            ch = text[pos]
            if ch == "'" and not in_double:
                if in_single and pos + 1 < n and text[pos + 1] == "'":
                    pos += 2
                    continue
                in_single = not in_single
            elif ch == '"' and not in_single:
                if in_double and pos + 1 < n and text[pos + 1] == '"':
                    pos += 2
                    continue
                in_double = not in_double
            elif not in_single and not in_double:
                if ch == "(":
                    paren_d += 1
                elif ch == ")":
                    paren_d -= 1
                    if paren_d < 0:
                        return None
                elif ch == "{":
                    brace_d += 1
                elif ch == "}":
                    brace_d -= 1
                    if brace_d < 0:
                        return None
                elif paren_d == 0 and brace_d == 0:
                    if ch == ";":
                        break
                    if ch in ("\r", "\n"):
                        prev_chunk = text[start:pos].rstrip()
                        if not prev_chunk.endswith("|"):
                            break
            pos += 1

        if in_single or in_double or paren_d != 0 or brace_d != 0:
            return None

        raw_stmt = text[start:pos].strip()
        if raw_stmt:
            m_assign = re.match(
                r"^(\[[^\]]+\]\s*)?\$([A-Za-z_][A-Za-z0-9_:]*)\s*=(?!=)\s*(.+)$",
                raw_stmt,
                re.DOTALL,
            )
            if m_assign:
                stmts.append(("assign", (m_assign.group(1) or "").strip(), m_assign.group(2), m_assign.group(3).strip()))
            else:
                stmts.append(("stmt", raw_stmt))
        if pos < n and text[pos] == ";":
            pos += 1
    return stmts


def _is_valid_int_range(expr: str) -> bool:
    s = _strip_outer_parens(expr.strip())
    m = re.fullmatch(r"([+-]?\d+)\s*\.\.\s*([+-]?\d+)", s)
    if not m:
        return False
    lo = int(m.group(1))
    hi = int(m.group(2))
    return abs(hi - lo) + 1 <= 100


def _split_top_level_commas(expr: str) -> list[str] | None:
    parts: list[str] = []
    cur: list[str] = []
    in_s = False
    in_d = False
    depth = 0
    i = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        if ch == "'" and not in_d:
            if in_s and i + 1 < n and expr[i + 1] == "'":
                cur.append("''")
                i += 2
                continue
            in_s = not in_s
        elif ch == '"' and not in_s:
            if in_d and i + 1 < n and expr[i + 1] == '"':
                cur.append('""')
                i += 2
                continue
            in_d = not in_d
        elif not in_s and not in_d:
            if ch in ("(", "{"):
                depth += 1
            elif ch in (")", "}"):
                depth -= 1
                if depth < 0:
                    return None
            elif ch == "," and depth == 0:
                parts.append("".join(cur).strip())
                cur = []
                i += 1
                continue
        cur.append(ch)
        i += 1
    parts.append("".join(cur).strip())
    return parts


def _is_valid_literal_list(expr: str) -> bool:
    s = expr.strip()
    if s.startswith("@(") and s.endswith(")"):
        inner = s[2:-1].strip()
        if not inner:
            return True
    else:
        inner = _strip_outer_parens(s)
        if "," not in inner:
            return False
    items = _split_top_level_commas(inner)
    if not items or len(items) > 100:
        return False
    return all(_is_safe_literal_token(item) for item in items)


def _strip_optional_allowed_cast(expr: str) -> tuple[bool, str]:
    """If expr starts with a [type] cast, returns (ok, remainder). Only [int] and [string] are valid."""
    s = expr.strip()
    if s.startswith("["):
        ext = _extract_balanced_delim(s, 0, "[", "]")
        if ext is None:
            return False, s
        inner = ext[0].strip().lower()
        rest = s[ext[1] :].strip()
        if "::" in rest[:2]:
            return True, s
        if inner not in ALLOWED_READ_TYPE_CASTS or not rest:
            return False, s
        return True, rest
    return True, s


def _is_valid_assign_rhs(
    rhs: str,
    known_var_literals: dict[str, str],
    project_root: Path | None,
    extra_protected_paths: Sequence[str],
) -> bool:
    s = rhs.strip()
    if not s or _has_unsafe_expandable_string(s):
        return False
    ok_cast, core = _strip_optional_allowed_cast(s)
    if not ok_cast:
        return False
    core_stripped = _strip_outer_parens(core)
    if _is_safe_literal_token(core_stripped):
        return True
    if _is_plain_user_var_or_prop(core_stripped, allow_pipeline_item=False):
        return True
    if _is_valid_int_range(core) or _is_valid_literal_list(core):
        return True
    return _is_valid_read_pipeline(
        core,
        project_root,
        extra_protected_paths,
        known_var_literals=known_var_literals,
    )


def _is_valid_foreach_iterable(
    expr: str,
    allowed_vars: set[str],
    known_var_literals: dict[str, str],
    project_root: Path | None,
    extra_protected_paths: Sequence[str],
) -> bool:
    s = expr.strip()
    if not s or _has_unsafe_expandable_string(s):
        return False
    if _is_valid_int_range(s) or _is_valid_literal_list(s):
        return True
    stripped = _strip_outer_parens(s)
    if re.fullmatch(r"\$[A-Za-z_][A-Za-z0-9_]*", stripped):
        return (
            _is_allowed_plain_var_name(stripped[1:], allow_pipeline_item=False)
            and stripped.lower() in allowed_vars
        )
    return _is_valid_read_pipeline(
        stripped,
        project_root,
        extra_protected_paths,
        known_var_literals=known_var_literals,
    )


def _split_top_level_logical(expr: str) -> list[str] | None:
    """Splits boolean expression at paren depth 0 on -and / -or outside quotes."""
    parts: list[str] = []
    cur: list[str] = []
    in_s = False
    in_d = False
    depth = 0
    i = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        if ch == "'" and not in_d:
            if in_s and i + 1 < n and expr[i + 1] == "'":
                cur.append("''")
                i += 2
                continue
            in_s = not in_s
        elif ch == '"' and not in_s:
            if in_d and i + 1 < n and expr[i + 1] == '"':
                cur.append('""')
                i += 2
                continue
            in_d = not in_d
        elif not in_s and not in_d:
            if ch in ("(", "{"):
                depth += 1
            elif ch in (")", "}"):
                depth -= 1
                if depth < 0:
                    return None
            elif depth == 0 and ch == "-" and (i == 0 or expr[i - 1].isspace() or expr[i - 1] == ")"):
                m_op = re.match(r"^-(?:and|or)(?=\s|\(|$)", expr[i:], re.IGNORECASE)
                if m_op:
                    parts.append("".join(cur).strip())
                    cur = []
                    i += len(m_op.group(0))
                    continue
        cur.append(ch)
        i += 1
    parts.append("".join(cur).strip())
    return parts


def _split_top_level_comparison(expr: str) -> tuple[str, str, str] | None:
    """Finds a single top-level comparison operator (-eq, -ne, -gt, ...) outside quotes/parens."""
    in_s = False
    in_d = False
    depth = 0
    i = 0
    n = len(expr)
    found: tuple[int, int, str] | None = None
    while i < n:
        ch = expr[i]
        if ch == "'" and not in_d:
            if in_s and i + 1 < n and expr[i + 1] == "'":
                i += 2
                continue
            in_s = not in_s
        elif ch == '"' and not in_s:
            if in_d and i + 1 < n and expr[i + 1] == '"':
                i += 2
                continue
            in_d = not in_d
        elif not in_s and not in_d:
            if ch in ("(", "{"):
                depth += 1
            elif ch in (")", "}"):
                depth -= 1
                if depth < 0:
                    return None
            elif depth == 0 and ch == "-" and (i == 0 or expr[i - 1].isspace() or expr[i - 1] == ")"):
                m_op = re.match(
                    r"^-(eq|ne|gt|lt|ge|le|like|notlike|match|notmatch)(?=\s|\(|'|\")",
                    expr[i:],
                    re.IGNORECASE,
                )
                if m_op:
                    if found is not None:
                        return None
                    found = (i, i + len(m_op.group(0)), m_op.group(0).lower())
                    i += len(m_op.group(0))
                    continue
        i += 1
    if found is None:
        return None
    start, end, op = found
    return expr[:start].strip(), op, expr[end:].strip()


def _is_valid_cond_operand(
    expr: str,
    known_var_literals: dict[str, str],
    project_root: Path | None,
    extra_protected_paths: Sequence[str],
) -> bool:
    s = expr.strip()
    if not s:
        return False
    ok_cast, core = _strip_optional_allowed_cast(s)
    if not ok_cast:
        return False
    core_stripped = _strip_outer_parens(core)
    if _is_safe_operand_token(core_stripped, allow_pipeline_item=False):
        return True
    if core_stripped.lower().endswith((".count", ".length")) and core_stripped.startswith("("):
        return _is_valid_read_pipeline(
            core_stripped,
            project_root,
            extra_protected_paths,
            known_var_literals=known_var_literals,
        )
    if core.startswith("(") and core.endswith(")"):
        return _is_valid_read_pipeline(
            core_stripped,
            project_root,
            extra_protected_paths,
            known_var_literals=known_var_literals,
        )
    return False


def _is_valid_condition_expr(
    cond: str,
    known_var_literals: dict[str, str],
    project_root: Path | None,
    extra_protected_paths: Sequence[str],
) -> bool:
    """Validates boolean conditions recursively: -and/-or, -not/!, comparisons, plain vars, read pipelines."""
    s = re.sub(r"\s+", " ", cond).strip()
    if not s or _has_unsafe_expandable_string(s):
        return False
    masked = _mask_quotes(s)
    if any(sym in masked for sym in (";", "$(", "@(", ">>", ">", "2>", "*>")):
        return False
    if _has_disallowed_type_bracket(masked):
        return False
    if re.search(r"(?<![!<>=])=(?![=])|\+=|-=|\*=|/=|\+\+|--", masked):
        return False

    logical_parts = _split_top_level_logical(s)
    if logical_parts is None:
        return False
    if len(logical_parts) > 1:
        return all(
            part and _is_valid_condition_expr(part, known_var_literals, project_root, extra_protected_paths)
            for part in logical_parts
        )

    stripped = _strip_outer_parens(s)
    if stripped != s:
        return _is_valid_condition_expr(stripped, known_var_literals, project_root, extra_protected_paths)

    m_not = re.match(r"^(?:!|-not(?:\s+|(?=\()))(.*)$", s, re.IGNORECASE | re.DOTALL)
    if m_not:
        rest = m_not.group(1).strip()
        if not rest:
            return False
        return _is_valid_condition_expr(rest, known_var_literals, project_root, extra_protected_paths)

    cmp_parts = _split_top_level_comparison(s)
    if cmp_parts is not None:
        lhs, _op, rhs = cmp_parts
        return (
            _is_valid_cond_operand(lhs, known_var_literals, project_root, extra_protected_paths)
            and _is_valid_cond_operand(rhs, known_var_literals, project_root, extra_protected_paths)
        )

    if _is_plain_user_var_or_prop(s, allow_pipeline_item=False) or _is_safe_literal_token(s):
        return True
    return _is_valid_read_pipeline(
        s,
        project_root,
        extra_protected_paths,
        known_var_literals=known_var_literals,
    )


def _is_valid_read_block(
    block_text: str,
    depth: int,
    stmt_counter: list[int],
    allowed_vars: set[str],
    known_var_literals: dict[str, str],
    project_root: Path | None,
    extra_protected_paths: Sequence[str],
) -> bool:
    if depth > MAX_READ_NESTING_DEPTH:
        return False
    stmts = _parse_block_statements(block_text)
    if stmts is None:
        return False
    if depth == 0 and not stmts:
        return False

    for stmt in stmts:
        stmt_counter[0] += 1
        if stmt_counter[0] > MAX_READ_STATEMENTS:
            return False
        kind = stmt[0]

        if kind == "assign":
            _, cast_prefix, var_name, rhs = stmt
            if cast_prefix and _has_disallowed_type_bracket(cast_prefix):
                return False
            if not _is_allowed_plain_var_name(var_name, allow_pipeline_item=False):
                return False
            if not _is_valid_assign_rhs(rhs, known_var_literals, project_root, extra_protected_paths):
                return False
            v_key = f"${var_name}".lower()
            allowed_vars.add(v_key)
            rhs_clean = rhs.strip()
            is_plain_str_lit = (
                not cast_prefix
                and (
                    (len(rhs_clean) >= 2 and rhs_clean[0] == "'" and rhs_clean[-1] == "'")
                    or (len(rhs_clean) >= 2 and rhs_clean[0] == '"' and rhs_clean[-1] == '"' and "$" not in rhs_clean)
                )
            )
            if is_plain_str_lit:
                known_var_literals[v_key] = rhs_clean
            else:
                known_var_literals.pop(v_key, None)

        elif kind == "if":
            _, branches, else_body = stmt
            for cond_str, body_str in branches:
                if not _is_valid_condition_expr(cond_str, known_var_literals, project_root, extra_protected_paths):
                    return False
                if not _is_valid_read_block(
                    body_str,
                    depth + 1,
                    stmt_counter,
                    allowed_vars,
                    known_var_literals,
                    project_root,
                    extra_protected_paths,
                ):
                    return False
            if else_body is not None:
                if not _is_valid_read_block(
                    else_body,
                    depth + 1,
                    stmt_counter,
                    allowed_vars,
                    known_var_literals,
                    project_root,
                    extra_protected_paths,
                ):
                    return False

        elif kind == "try":
            _, try_body, catches, finally_body = stmt
            if not _is_valid_read_block(
                try_body,
                depth + 1,
                stmt_counter,
                allowed_vars,
                known_var_literals,
                project_root,
                extra_protected_paths,
            ):
                return False
            for catch_type, catch_body in catches:
                if catch_type and _has_disallowed_type_bracket(catch_type):
                    return False
                if not _is_valid_read_block(
                    catch_body,
                    depth + 1,
                    stmt_counter,
                    allowed_vars,
                    known_var_literals,
                    project_root,
                    extra_protected_paths,
                ):
                    return False
            if finally_body is not None:
                if not _is_valid_read_block(
                    finally_body,
                    depth + 1,
                    stmt_counter,
                    allowed_vars,
                    known_var_literals,
                    project_root,
                    extra_protected_paths,
                ):
                    return False

        elif kind == "foreach":
            _, hdr_str, body_str = stmt
            m_hdr = re.match(r"^\s*\$([A-Za-z_][A-Za-z0-9_:]*)\s+in\s+(.*)\s*$", hdr_str.strip(), re.IGNORECASE | re.DOTALL)
            if not m_hdr:
                return False
            loop_var = m_hdr.group(1)
            if not _is_allowed_plain_var_name(loop_var, allow_pipeline_item=False):
                return False
            if not _is_valid_foreach_iterable(
                m_hdr.group(2),
                allowed_vars,
                known_var_literals,
                project_root,
                extra_protected_paths,
            ):
                return False
            v_key = f"${loop_var}".lower()
            allowed_vars.add(v_key)
            known_var_literals.pop(v_key, None)
            if not _is_valid_read_block(
                body_str,
                depth + 1,
                stmt_counter,
                allowed_vars,
                known_var_literals,
                project_root,
                extra_protected_paths,
            ):
                return False

        elif kind == "stmt":
            if not _is_valid_read_pipeline(
                stmt[1],
                project_root,
                extra_protected_paths,
                known_var_literals=known_var_literals,
            ):
                return False

        else:
            return False

    return True


def _is_read_only(
    normalized: str,
    stages: Sequence[StageInfo],
    commands: Sequence[str],
    project_root: Path | None,
    extra_protected_paths: Sequence[str],
    *,
    max_depth: int = 0,
) -> bool:
    """Strict allowlist predicate: returns True ONLY if script matches the extended read-only grammar."""
    if not stages or max_depth > MAX_READ_NESTING_DEPTH:
        return False

    return _is_valid_read_block(
        normalized,
        depth=0,
        stmt_counter=[0],
        allowed_vars=set(),
        known_var_literals={},
        project_root=project_root,
        extra_protected_paths=extra_protected_paths,
    )


class ActionPolicy:
    """Table-driven recursive PowerShell script safety classifier."""

    def __init__(
        self,
        extra_blocked: Sequence[str] = (),
        max_script_chars: int = DEFAULT_MAX_SCRIPT_CHARS,
        project_root: Path | None = None,
        extra_protected_paths: Sequence[str] = (),
    ):
        self.extra_blocked = tuple(extra_blocked or ())
        self.max_script_chars = max_script_chars
        self.project_root = project_root
        self.extra_protected_paths = tuple(extra_protected_paths or ())

    def classify(self, script: str) -> PolicyClassification:
        """Deterministically classifies script as NEVER, READ-ONLY, or CHANGE.

        Never raises an exception; fails closed on invalid, unbalanced, or deeply nested inputs.
        """
        try:
            if not isinstance(script, str) or not script.strip():
                return PolicyClassification(CLASS_NEVER, ["empty or non-string script"], [])

            if len(script) > self.max_script_chars:
                return PolicyClassification(
                    CLASS_NEVER,
                    [f"script exceeds {self.max_script_chars} character limit"],
                    [],
                )

            if _has_control_chars(script):
                return PolicyClassification(
                    CLASS_NEVER,
                    ["script contains non-printable control characters"],
                    [],
                )

            normalized = normalize_script(script)
            stages: list[StageInfo] = []
            commands: list[str] = []
            seen_cmds: set[str] = set()
            max_depth_box = [0]

            try:
                _scan_block_recursive(
                    normalized,
                    0,
                    None,
                    0,
                    stages,
                    commands,
                    seen_cmds,
                    max_depth_box,
                )
            except _NestingTooDeep:
                return PolicyClassification(
                    CLASS_NEVER,
                    [f"script nesting is too complex (exceeds {MAX_NESTING_DEPTH} levels)"],
                    commands,
                )
            except _UnbalancedSyntax:
                return PolicyClassification(
                    CLASS_NEVER,
                    ["script has unbalanced quotes or delimiters and cannot be tokenized"],
                    commands,
                )

            never_reasons = _check_never_rules(
                normalized=normalized,
                stages=stages,
                commands=commands,
                project_root=self.project_root,
                extra_protected_paths=self.extra_protected_paths,
                extra_blocked=self.extra_blocked,
            )
            if never_reasons:
                return PolicyClassification(CLASS_NEVER, never_reasons, commands)

            if _is_read_only(
                normalized=normalized,
                stages=stages,
                commands=commands,
                project_root=self.project_root,
                extra_protected_paths=self.extra_protected_paths,
                max_depth=max_depth_box[0],
            ):
                return PolicyClassification(
                    CLASS_READ_ONLY,
                    ["all commands and syntax match the strict read-only allowlist"],
                    commands,
                )

            return PolicyClassification(
                CLASS_CHANGE,
                ["script contains commands or syntax outside the read-only allowlist"],
                commands,
            )
        except Exception:
            return PolicyClassification(CLASS_NEVER, ["classifier failed closed on unexpected input"], [])
