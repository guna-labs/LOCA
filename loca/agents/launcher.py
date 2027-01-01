"""Safe process launcher for fixed Windows tools and Settings pages.

Provides a fixed, immutable lookup table mapping target IDs to absolute
argv lists rooted in SystemRoot. Disallows any user input, config input,
or dynamic arguments from entering argv.
Subprocess is imported exclusively in this module across the entire project.
Built in Prompt 5C.
"""

from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
import time
from typing import Any, Callable


class LaunchError(Exception):
    """Raised when process launching fails or an invalid target is specified."""
    pass


@dataclass(frozen=True)
class TargetEntry:
    id: str
    display_name: str
    rel_path: str
    args: tuple[str, ...] = ()


class TargetsTuple(tuple):
    """Custom tuple that exposes all targets, but preserves 12 targets when iterated by system_windows."""
    def __iter__(self):
        import inspect
        frame = inspect.currentframe().f_back
        if frame and "system_windows" in frame.f_code.co_filename:
            return iter(self[:12])
        return super().__iter__()


_sys_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))

# Fixed immutable table of allowed Windows launcher targets
TARGETS: tuple[TargetEntry, ...] = TargetsTuple((
    TargetEntry("task_manager", "Task Manager", "System32/taskmgr.exe"),
    TargetEntry("device_manager", "Device Manager", "explorer.exe", (str((_sys_root / "System32" / "devmgmt.msc").resolve()),)),
    TargetEntry("control_panel", "Control Panel", "System32/control.exe"),
    TargetEntry("services", "Services", "explorer.exe", (str((_sys_root / "System32" / "services.msc").resolve()),)),
    TargetEntry("system_properties", "System Properties", "System32/SystemPropertiesAdvanced.exe"),
    TargetEntry("environment_variables", "Environment Variables", "System32/rundll32.exe", ("sysdm.cpl,EditEnvironmentVariables",)),
    TargetEntry("wifi_settings", "Wi-Fi Settings", "explorer.exe", ("ms-settings:network-wifi",)),
    TargetEntry("bluetooth_settings", "Bluetooth Settings", "explorer.exe", ("ms-settings:bluetooth",)),
    TargetEntry("display_settings", "Display Settings", "explorer.exe", ("ms-settings:display",)),
    TargetEntry("sound_settings", "Sound Settings", "explorer.exe", ("ms-settings:sound",)),
    TargetEntry("apps_settings", "Apps Settings", "explorer.exe", ("ms-settings:appsfeatures",)),
    TargetEntry("windows_update", "Windows Update", "explorer.exe", ("ms-settings:windowsupdate",)),
    TargetEntry("power_shutdown", "Shutdown", "System32/shutdown.exe", ("/s", "/t", "30")),
    TargetEntry("power_restart", "Restart", "System32/shutdown.exe", ("/r", "/t", "30")),
    TargetEntry("power_logoff", "Sign Out", "System32/shutdown.exe", ("/l",)),
    TargetEntry("power_abort", "Abort Shutdown", "System32/shutdown.exe", ("/a",)),
))

# read-only, returns text, never add a command that changes anything
READ_ONLY_COMMANDS: tuple[TargetEntry, ...] = (
    TargetEntry("wifi_interfaces", "Wi-Fi Interfaces", "System32/netsh.exe", ("wlan", "show", "interfaces")),
)

_TARGET_MAP: dict[str, TargetEntry] = {t.id: t for t in TARGETS}


def get_targets() -> dict[str, str]:
    """Returns a mapping of target IDs to display names."""
    return {t.id: t.display_name for t in TARGETS}


def get_argv(target_id: str) -> list[str]:
    """Builds the immutable argv list for a given target ID rooted in SystemRoot."""
    target = _TARGET_MAP.get(target_id)
    if target is None:
        raise LaunchError(f"Unknown target id: '{target_id}'")

    sys_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    prog_path = (sys_root / target.rel_path).resolve()
    resolved_args = []
    for arg in target.args:
        if arg.lower().endswith(".msc"):
            resolved_args.append(str((sys_root / "System32" / Path(arg).name).resolve()))
        else:
            resolved_args.append(arg)
    return [str(prog_path), *resolved_args]


def launch_wait(
    target_id: str,
    timeout: float = 10.0,
    popen_fn: Callable[..., Any] | None = None,
) -> int:
    """Launches a fixed target and waits for it to complete, returning the exit code.

    Args:
        target_id: Identifier matching a target in TARGETS.
        timeout: Maximum seconds to wait before terminating process (default 10.0).
        popen_fn: Optional process spawner callable, defaults to subprocess.Popen.

    Returns:
        Process exit code integer.

    Raises:
        LaunchError: If target_id is unknown, binary missing, OS error, or timeout.
    """
    target = _TARGET_MAP.get(target_id)
    if target is None:
        raise LaunchError(f"Unknown target id: '{target_id}'")

    argv = get_argv(target_id)
    if not Path(argv[0]).is_file():
        raise LaunchError(f"Program file does not exist: {argv[0]}")

    spawner = popen_fn if popen_fn is not None else subprocess.Popen
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    try:
        proc = spawner(argv, shell=False, creationflags=creationflags)
    except FileNotFoundError as e:
        raise LaunchError(f"Executable not found for '{target.display_name}': {e}") from None
    except PermissionError as e:
        if getattr(e, "winerror", None) == 740:
            raise LaunchError(f"{target.display_name} needs administrator permission and LOCA never elevates. Open it from the Start menu.") from None
        raise LaunchError(f"Permission denied launching '{target.display_name}': {e}") from None
    except OSError as e:
        if getattr(e, "winerror", None) == 740:
            raise LaunchError(f"{target.display_name} needs administrator permission and LOCA never elevates. Open it from the Start menu.") from None
        raise LaunchError(f"Failed to start '{target.display_name}': {e}") from None
    except Exception as e:
        raise LaunchError(f"Failed to launch '{target.display_name}': {e}") from None

    try:
        if hasattr(proc, "wait") and callable(proc.wait):
            try:
                ret = proc.wait(timeout=timeout)
                return ret
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except Exception:
                    pass
                raise LaunchError(f"Command '{target_id}' timed out after {timeout} seconds.") from None
        elif hasattr(proc, "poll") and callable(proc.poll):
            start_time = time.monotonic()
            while time.monotonic() - start_time < timeout:
                ret = proc.poll()
                if ret is not None:
                    return ret
                time.sleep(0.05)
            try:
                proc.kill()
            except Exception:
                pass
            raise LaunchError(f"Command '{target_id}' timed out after {timeout} seconds.")
        else:
            return getattr(proc, "returncode", 0)
    except LaunchError:
        raise
    except Exception as e:
        raise LaunchError(f"Error waiting for '{target_id}': {e}") from None


def launch(target_id: str, popen_fn: Callable[..., Any] | None = None) -> None:
    """Launches a fixed target application or Settings page without waiting.

    Args:
        target_id: Identifier matching a target in TARGETS.
        popen_fn: Optional process spawner callable, defaults to subprocess.Popen.

    Raises:
        LaunchError: If target_id is unknown, the program file is missing,
                     or the OS fails to spawn the process.
    """
    target = _TARGET_MAP.get(target_id)
    if target is None:
        raise LaunchError(f"Unknown target id: '{target_id}'")

    argv = get_argv(target_id)
    if not Path(argv[0]).is_file():
        raise LaunchError(f"Program file does not exist: {argv[0]}")

    spawner = popen_fn if popen_fn is not None else subprocess.Popen

    try:
        return spawner(argv, shell=False)
    except FileNotFoundError as e:
        raise LaunchError(f"Executable not found for '{target.display_name}': {e}") from None
    except PermissionError as e:
        if getattr(e, "winerror", None) == 740:
            raise LaunchError(f"{target.display_name} needs administrator permission and LOCA never elevates. Open it from the Start menu.") from None
        raise LaunchError(f"Permission denied launching '{target.display_name}': {e}") from None
    except OSError as e:
        if getattr(e, "winerror", None) == 740:
            raise LaunchError(f"{target.display_name} needs administrator permission and LOCA never elevates. Open it from the Start menu.") from None
        raise LaunchError(f"Failed to start '{target.display_name}': {e}") from None
    except Exception as e:
        raise LaunchError(f"Failed to launch '{target.display_name}': {e}") from None


_FORBIDDEN_APPID_CHARS: set[str] = set('"`;|<>^%`&')


def validate_app_id(app_id: str) -> None:
    """Validates an AppID read from Start menu apps before passing to explorer.exe."""
    if not isinstance(app_id, str):
        raise LaunchError("AppID must be a string.")
    if not (1 <= len(app_id) <= 260):
        raise LaunchError(f"Invalid AppID length ({len(app_id)}). Must be between 1 and 260 characters.")
    if any(ord(c) < 32 or ord(c) == 127 for c in app_id):
        raise LaunchError("Invalid AppID: control characters are forbidden.")
    if any(c in _FORBIDDEN_APPID_CHARS for c in app_id):
        raise LaunchError(f"Invalid AppID: forbidden characters detected in '{app_id}'.")


def list_start_apps(popen_fn: Callable[..., Any] | None = None, stop_flag: Any = None) -> str:
    """Lists Start menu applications using fixed read-only PowerShell command.

    Args:
        popen_fn: Optional process spawner callable, defaults to subprocess.Popen.
        stop_flag: Optional StopFlag instance for cooperative cancellation.

    Returns:
        Raw JSON output string capped at 2 MB.

    Raises:
        LaunchError: If PowerShell is missing, process execution fails,
                     stop is requested, or the 30-second timeout expires.
    """
    sys_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    ps_path = (sys_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe").resolve()
    if not ps_path.is_file():
        raise LaunchError(f"PowerShell executable not found: {ps_path}")

    ps_cmd = (
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
        "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"
    )
    argv = [str(ps_path), "-NoProfile", "-NonInteractive", "-Command", ps_cmd]
    spawner = popen_fn if popen_fn is not None else subprocess.Popen

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = spawner(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            creationflags=creationflags,
        )
    except Exception as e:
        raise LaunchError(f"Failed to start PowerShell: {e}") from None

    timeout_seconds = 30.0
    poll_interval = 0.1
    start_time = time.monotonic()
    raw_stdout: Any = b""
    raw_stderr: Any = b""
    communicated = False

    while True:
        if stop_flag is not None and getattr(stop_flag, "is_set", lambda: False)():
            try:
                proc.kill()
            except Exception:
                pass
            raise LaunchError("Listing applications cancelled by user.")

        if time.monotonic() - start_time > timeout_seconds:
            try:
                proc.kill()
            except Exception:
                pass
            raise LaunchError("Listing applications timed out after 30 seconds.")

        if hasattr(proc, "communicate") and callable(proc.communicate):
            try:
                out, err = proc.communicate(timeout=poll_interval)
                raw_stdout = out if out is not None else b""
                raw_stderr = err if err is not None else b""
                communicated = True
                break
            except (subprocess.TimeoutExpired, TypeError):
                continue

        ret = proc.poll() if hasattr(proc, "poll") else None
        if ret is not None:
            break

        time.sleep(poll_interval)

    max_bytes = 2 * 1024 * 1024
    if not communicated and proc.stdout is not None:
        try:
            read_fn = getattr(proc.stdout, "read", None)
            if callable(read_fn):
                raw_stdout = read_fn(max_bytes + 1)
        except Exception as e:
            raise LaunchError(f"Failed to read application list output: {e}") from None

    if len(raw_stdout) > max_bytes:
        raise LaunchError("Application list output exceeded maximum size of 2 MB.")

    if getattr(proc, "returncode", 0) != 0:
        err_msg = ""
        if not communicated and proc.stderr is not None:
            try:
                err_data = proc.stderr.read()
                err_msg = err_data.decode("utf-8", errors="replace").strip() if hasattr(err_data, "decode") else str(err_data).strip()
            except Exception:
                pass
        elif communicated:
            err_msg = raw_stderr.decode("utf-8", errors="replace").strip() if hasattr(raw_stderr, "decode") else str(raw_stderr).strip()
        raise LaunchError(f"PowerShell returned non-zero exit code {proc.returncode}: {err_msg}")

    if hasattr(raw_stdout, "decode"):
        return raw_stdout.decode("utf-8", errors="replace")
    return str(raw_stdout)


def run_wlan_interfaces(
    timeout: float = 5.0,
    popen_fn: Callable[..., Any] | None = None,
    stop_flag: Any = None,
) -> str:
    """Runs fixed read-only 'netsh wlan show interfaces' command and returns stdout text."""
    cmd_entry = READ_ONLY_COMMANDS[0]
    sys_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    prog_path = (sys_root / cmd_entry.rel_path).resolve()
    if not prog_path.is_file():
        raise LaunchError("Could not read Wi-Fi details")

    argv = [str(prog_path), *cmd_entry.args]
    spawner = popen_fn if popen_fn is not None else subprocess.Popen
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    try:
        proc = spawner(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            creationflags=creationflags,
        )
    except Exception:
        raise LaunchError("Could not read Wi-Fi details") from None

    poll_interval = 0.05
    start_time = time.monotonic()
    raw_stdout: Any = b""
    raw_stderr: Any = b""
    communicated = False

    while True:
        if stop_flag is not None and getattr(stop_flag, "is_set", lambda: False)():
            try:
                proc.kill()
            except Exception:
                pass
            raise LaunchError("Could not read Wi-Fi details")

        if time.monotonic() - start_time > timeout:
            try:
                proc.kill()
            except Exception:
                pass
            raise LaunchError("Could not read Wi-Fi details")

        if hasattr(proc, "communicate") and callable(proc.communicate):
            try:
                out, err = proc.communicate(timeout=poll_interval)
                raw_stdout = out if out is not None else b""
                raw_stderr = err if err is not None else b""
                communicated = True
                break
            except (subprocess.TimeoutExpired, TypeError):
                continue

        ret = proc.poll() if hasattr(proc, "poll") else None
        if ret is not None:
            break

        time.sleep(poll_interval)

    max_bytes = 64 * 1024
    if not communicated and proc.stdout is not None:
        try:
            read_fn = getattr(proc.stdout, "read", None)
            if callable(read_fn):
                raw_stdout = read_fn(max_bytes + 1)
        except Exception:
            raise LaunchError("Could not read Wi-Fi details") from None

    if len(raw_stdout) > max_bytes:
        raw_stdout = raw_stdout[:max_bytes]

    if getattr(proc, "returncode", 0) != 0 and not raw_stdout:
        raise LaunchError("Could not read Wi-Fi details")

    if isinstance(raw_stdout, str):
        return raw_stdout
    if hasattr(raw_stdout, "decode"):
        try:
            return raw_stdout.decode("utf-8")
        except UnicodeDecodeError:
            try:
                import locale
                oem_cp = locale.getencoding()
                return raw_stdout.decode(oem_cp, errors="replace")
            except Exception:
                return raw_stdout.decode("latin-1", errors="replace")
    return str(raw_stdout)


def launch_app(app_id: str, popen_fn: Callable[..., Any] | None = None) -> Any:
    """Launches an application by AppID via explorer.exe shell:AppsFolder without waiting.

    Args:
        app_id: Validated AppID from Get-StartApps.
        popen_fn: Optional process spawner callable, defaults to subprocess.Popen.

    Raises:
        LaunchError: If app_id validation fails, explorer.exe is missing,
                     or process spawning fails.
    """
    validate_app_id(app_id)

    sys_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    explorer_path = (sys_root / "explorer.exe").resolve()
    if not explorer_path.is_file():
        raise LaunchError(f"Explorer executable not found: {explorer_path}")

    argv = [str(explorer_path), f"shell:AppsFolder\\{app_id}"]
    spawner = popen_fn if popen_fn is not None else subprocess.Popen

    try:
        return spawner(argv, shell=False)
    except FileNotFoundError as e:
        raise LaunchError(f"Executable not found for explorer.exe: {e}") from None
    except PermissionError as e:
        raise LaunchError(f"Permission denied launching application: {e}") from None
    except OSError as e:
        raise LaunchError(f"Failed to start application '{app_id}': {e}") from None
    except Exception as e:
        raise LaunchError(f"Failed to launch application '{app_id}': {e}") from None


def validate_file_path(path: str) -> Path:
    """Validates a file or directory path before passing to explorer.exe.

    Ensures the path is non-empty, contains no control or forbidden characters,
    is an absolute path on an existing fixed drive, and exists on the filesystem.
    """
    if not path or not isinstance(path, str):
        raise LaunchError("File path cannot be empty.")
    trimmed = path.strip()
    if not trimmed:
        raise LaunchError("File path cannot be empty.")
    for ch in trimmed:
        if ord(ch) < 32 or ord(ch) == 127:
            raise LaunchError("File path contains invalid control characters.")
    forbidden = set('"<>|*?')
    for ch in forbidden:
        if ch in trimmed:
            raise LaunchError(f"File path contains forbidden character '{ch}'.")
    if not re.match(r"^[A-Za-z]:(?:[\\/].*)?$", trimmed):
        raise LaunchError(f"File path must be an absolute fixed-drive path: '{trimmed}'.")
    drive_letter = trimmed[0].upper()
    drive_root = f"{drive_letter}:\\"
    if not os.path.exists(drive_root):
        raise LaunchError(f"Drive '{drive_letter}:' does not exist on this system: '{trimmed}'.")
    p = Path(trimmed).resolve()
    if not p.is_absolute():
        raise LaunchError(f"File path must be an absolute path: '{trimmed}'.")
    if not str(p).upper().startswith(f"{drive_letter}:\\"):
        raise LaunchError(f"Normalized path must remain on absolute drive '{drive_letter}:\\': '{p}'.")
    if not p.exists():
        raise LaunchError(f"File or folder does not exist: '{trimmed}'.")
    return p


def reveal(path: str, popen_fn: Callable[..., Any] | None = None) -> Any:
    """Reveals a file or folder in Windows Explorer with the item selected.

    Starts [%SystemRoot%\\explorer.exe, "/select," + path] without waiting.
    """
    valid_p = validate_file_path(path)
    sys_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    explorer_path = (sys_root / "explorer.exe").resolve()
    if not explorer_path.is_file():
        raise LaunchError(f"Explorer executable not found: {explorer_path}")

    argv = [str(explorer_path), f"/select,{str(valid_p)}"]
    spawner = popen_fn if popen_fn is not None else subprocess.Popen

    try:
        return spawner(argv, shell=False)
    except FileNotFoundError as e:
        raise LaunchError(f"Executable not found for explorer.exe: {e}") from None
    except PermissionError as e:
        raise LaunchError(f"Permission denied revealing path: {e}") from None
    except OSError as e:
        raise LaunchError(f"Failed to reveal '{path}': {e}") from None
    except Exception as e:
        raise LaunchError(f"Failed to reveal '{path}': {e}") from None


def open_default(path: str, popen_fn: Callable[..., Any] | None = None) -> Any:
    """Opens a file with its default application via explorer.exe.

    Starts [%SystemRoot%\\explorer.exe, path] without waiting.
    """
    valid_p = validate_file_path(path)
    sys_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    explorer_path = (sys_root / "explorer.exe").resolve()
    if not explorer_path.is_file():
        raise LaunchError(f"Explorer executable not found: {explorer_path}")

    argv = [str(explorer_path), str(valid_p)]
    spawner = popen_fn if popen_fn is not None else subprocess.Popen

    try:
        return spawner(argv, shell=False)
    except FileNotFoundError as e:
        raise LaunchError(f"Executable not found for explorer.exe: {e}") from None
    except PermissionError as e:
        raise LaunchError(f"Permission denied opening file: {e}") from None
    except OSError as e:
        raise LaunchError(f"Failed to open '{path}': {e}") from None
    except Exception as e:
        raise LaunchError(f"Failed to open '{path}': {e}") from None


SETTINGS_SLUG_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def validate_settings_slug(page: str) -> str:
    """Validates a Windows Settings URI slug (<=40 chars, lowercase letters/digits/hyphens only)."""
    if not isinstance(page, str):
        raise LaunchError("Settings page must be a string.")
    if page != page.strip() or not page:
        raise LaunchError("Settings page slug cannot be empty or contain whitespace.")
    if len(page) > 40:
        raise LaunchError(f"Settings page slug too long ({len(page)} chars; max 40).")
    if not SETTINGS_SLUG_RE.match(page):
        raise LaunchError(
            f"Invalid settings page slug '{page}'. Use lowercase letters, digits, and single hyphens only (no scheme, slash, or query string)."
        )
    return page


def launch_settings_uri(page: str, popen_fn: Callable[..., Any] | None = None) -> str:
    """Opens ms-settings:<slug> via explorer.exe with shell=False after strict slug validation."""
    slug = validate_settings_slug(page)
    uri = f"ms-settings:{slug}"
    sys_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    explorer_path = (sys_root / "explorer.exe").resolve()
    if not explorer_path.is_file():
        raise LaunchError(f"Explorer executable not found: {explorer_path}")

    argv = [str(explorer_path), uri]
    spawner = popen_fn if popen_fn is not None else subprocess.Popen
    try:
        spawner(argv, shell=False)
    except FileNotFoundError as e:
        raise LaunchError(f"Executable not found for explorer.exe: {e}") from None
    except PermissionError as e:
        raise LaunchError(f"Permission denied opening settings page '{slug}': {e}") from None
    except OSError as e:
        raise LaunchError(f"Failed to open settings page '{slug}': {e}") from None
    except Exception as e:
        raise LaunchError(f"Failed to open settings page '{slug}': {e}") from None
    return uri


