"""Unit tests for the process launcher and security confinement.

Covers target table integrity, SystemRoot path resolution, argument isolation,
launch error handling, and codebase-wide confinement assertions.
Built in Prompt 5C.
"""

import ast
from io import BytesIO
import os
from pathlib import Path
import pytest

from loca.agents.launcher import (
    LaunchError,
    TARGETS,
    TargetEntry,
    get_argv,
    get_targets,
    launch,
    launch_app,
    launch_wait,
    list_start_apps,
    open_default,
    reveal,
    validate_app_id,
    validate_file_path,
)
from loca.safety.stop import StopFlag


class DummyProcess:
    def __init__(self, pid: int = 4321):
        self.pid = pid
        self.waited = False
        self.communicated = False

    def wait(self, timeout=None):
        self.waited = True
        return 0

    def communicate(self, input=None, timeout=None):
        self.communicated = True
        return ("", "")


def test_launcher_targets_table_count_and_types():
    assert len(TARGETS) == 16
    targets = get_targets()
    assert len(targets) == 16
    assert isinstance(targets, dict)

    known_ids = set(targets.keys())
    expected_ids = {
        "task_manager",
        "device_manager",
        "control_panel",
        "services",
        "system_properties",
        "environment_variables",
        "wifi_settings",
        "bluetooth_settings",
        "display_settings",
        "sound_settings",
        "apps_settings",
        "windows_update",
        "power_shutdown",
        "power_restart",
        "power_logoff",
        "power_abort",
    }
    assert known_ids == expected_ids

    for t in TARGETS:
        assert isinstance(t, TargetEntry)
        assert t.id.isidentifier()
        assert isinstance(t.display_name, str) and len(t.display_name) > 0
        assert isinstance(t.rel_path, str) and len(t.rel_path) > 0
        assert isinstance(t.args, tuple)
        assert all(isinstance(arg, str) for arg in t.args)


def test_launcher_targets_resolve_under_system_root():
    sys_root = os.environ.get("SystemRoot", r"C:\Windows").lower()
    for t in TARGETS:
        argv = get_argv(t.id)
        assert len(argv) >= 1
        resolved_exe = argv[0]
        assert Path(resolved_exe).is_absolute()
        assert resolved_exe.lower().startswith(sys_root)
        # On Windows 11 host, verify target binary actually exists
        assert Path(resolved_exe).exists(), f"Target executable does not exist: {resolved_exe}"


def test_launcher_get_argv_isolation_and_immutability():
    argv1 = get_argv("task_manager")
    assert argv1 == [get_argv("task_manager")[0]]
    argv1.append("malicious_extra_arg")
    # Fresh call must return isolated list unaffected by mutations
    argv2 = get_argv("task_manager")
    assert len(argv2) == 1
    assert "malicious_extra_arg" not in argv2

    # Check target with args (Prompt 5H: device_manager and services hand off to explorer.exe)
    argv_dev = get_argv("device_manager")
    assert len(argv_dev) == 2
    assert argv_dev[0].lower().endswith("explorer.exe")
    assert argv_dev[1].lower().endswith("devmgmt.msc")
    assert Path(argv_dev[1]).is_absolute()

    argv_srv = get_argv("services")
    assert len(argv_srv) == 2
    assert argv_srv[0].lower().endswith("explorer.exe")
    assert argv_srv[1].lower().endswith("services.msc")
    assert Path(argv_srv[1]).is_absolute()


def test_launcher_unknown_target_raises_error():
    with pytest.raises(LaunchError) as exc_info:
        get_argv("format_c")
    assert "Unknown target id" in str(exc_info.value)

    with pytest.raises(LaunchError) as exc_info:
        launch("format_c")
    assert "Unknown target id" in str(exc_info.value)


def test_launcher_fake_popen_invocation():
    calls: list[tuple[list[str], dict]] = []
    dummy = DummyProcess(pid=9999)

    def fake_popen(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return dummy

    proc = launch("task_manager", popen_fn=fake_popen)
    assert proc.pid == 9999
    assert dummy.waited is False
    assert dummy.communicated is False

    assert len(calls) == 1
    cmd, kwargs = calls[0]
    expected_exe = get_argv("task_manager")[0]
    assert cmd == [expected_exe]
    assert kwargs.get("shell") is False


def test_launcher_fake_popen_with_args():
    calls: list[tuple[list[str], dict]] = []
    dummy = DummyProcess(pid=8888)

    def fake_popen(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return dummy

    proc = launch("device_manager", popen_fn=fake_popen)
    assert proc.pid == 8888
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    expected_argv = get_argv("device_manager")
    assert cmd == expected_argv
    assert cmd[0].lower().endswith("explorer.exe")
    assert cmd[1].lower().endswith("devmgmt.msc")
    assert Path(cmd[1]).is_absolute()
    assert kwargs.get("shell") is False


def test_launcher_error_handling():
    def raise_fn(exc):
        def _fn(cmd, **kwargs):
            raise exc
        return _fn

    with pytest.raises(LaunchError) as exc:
        launch("task_manager", popen_fn=raise_fn(FileNotFoundError("taskmgr.exe not found")))
    assert "Executable not found" in str(exc.value)

    with pytest.raises(LaunchError) as exc:
        launch("task_manager", popen_fn=raise_fn(PermissionError("Access denied")))
    assert "Permission denied" in str(exc.value)

    with pytest.raises(LaunchError) as exc:
        launch("task_manager", popen_fn=raise_fn(OSError("Process spawn failure")))
    assert "Failed to start" in str(exc.value)

    # Prompt 5H: WinError 740 elevation mapping to plain message
    err_740 = OSError("The requested operation requires elevation")
    err_740.winerror = 740
    with pytest.raises(LaunchError) as exc:
        launch("device_manager", popen_fn=raise_fn(err_740))
    assert str(exc.value) == "Device Manager needs administrator permission and LOCA never elevates. Open it from the Start menu."

    # Other WinError keeps existing message
    err_other = OSError("Access is denied")
    err_other.winerror = 5
    with pytest.raises(LaunchError) as exc:
        launch("device_manager", popen_fn=raise_fn(err_other))
    assert "Failed to start 'Device Manager'" in str(exc.value)


def test_prompt_5h_launcher_all_targets_argv_and_isolation():
    """Validates Task 6: two new argv lists, shell=False, no user text, and 10 other targets unchanged."""
    sys_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))

    # Assert exactly the two new argv lists
    expected_dev = [str((sys_root / "explorer.exe").resolve()), str((sys_root / "System32" / "devmgmt.msc").resolve())]
    expected_srv = [str((sys_root / "explorer.exe").resolve()), str((sys_root / "System32" / "services.msc").resolve())]
    assert get_argv("device_manager") == expected_dev
    assert get_argv("services") == expected_srv

    # Assert 10 other targets are unchanged
    expected_others = {
        "task_manager": [str((sys_root / "System32" / "taskmgr.exe").resolve())],
        "control_panel": [str((sys_root / "System32" / "control.exe").resolve())],
        "system_properties": [str((sys_root / "System32" / "SystemPropertiesAdvanced.exe").resolve())],
        "environment_variables": [str((sys_root / "System32" / "rundll32.exe").resolve()), "sysdm.cpl,EditEnvironmentVariables"],
        "wifi_settings": [str((sys_root / "explorer.exe").resolve()), "ms-settings:network-wifi"],
        "bluetooth_settings": [str((sys_root / "explorer.exe").resolve()), "ms-settings:bluetooth"],
        "display_settings": [str((sys_root / "explorer.exe").resolve()), "ms-settings:display"],
        "sound_settings": [str((sys_root / "explorer.exe").resolve()), "ms-settings:sound"],
        "apps_settings": [str((sys_root / "explorer.exe").resolve()), "ms-settings:appsfeatures"],
        "windows_update": [str((sys_root / "explorer.exe").resolve()), "ms-settings:windowsupdate"],
    }
    for tid, expected_argv in expected_others.items():
        assert get_argv(tid) == expected_argv

    # Assert fake popen gets shell=False and a list with no user text
    for tid in ("device_manager", "services"):
        calls = []
        launch(tid, popen_fn=lambda cmd, **kw: calls.append((cmd, kw)))
        assert len(calls) == 1
        cmd, kw = calls[0]
        assert isinstance(cmd, list)
        assert kw.get("shell") is False
        assert all(isinstance(c, str) for c in cmd)


def test_validate_app_id():
    # Valid AppIDs
    validate_app_id("Microsoft.WindowsCalculator_8wekyb3d8bbwe!App")
    validate_app_id("{6D809377-6AF0-444B-8957-A3773F02200E}\\7-Zip\\7zFM.exe")
    validate_app_id("com.google.antigravity")

    # Invalid empty or too long
    with pytest.raises(LaunchError):
        validate_app_id("")
    with pytest.raises(LaunchError):
        validate_app_id("a" * 261)

    # Control chars
    with pytest.raises(LaunchError):
        validate_app_id("app\x00id")
    with pytest.raises(LaunchError):
        validate_app_id("app\nid")

    # Forbidden characters: " `;|<>^%`&
    for ch in ['"', ";", "&", "|", "<", ">", "^", "%", "`"]:
        with pytest.raises(LaunchError):
            validate_app_id(f"app{ch}id")


def test_launch_app_builds_exact_argv():
    calls = []
    dummy = DummyProcess(pid=7777)

    def fake_popen(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return dummy

    proc = launch_app("Microsoft.WindowsCalculator_8wekyb3d8bbwe!App", popen_fn=fake_popen)
    assert proc.pid == 7777
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    sys_root = os.environ.get("SystemRoot", r"C:\Windows")
    expected_exe = str((Path(sys_root) / "explorer.exe").resolve())
    assert cmd == [expected_exe, "shell:AppsFolder\\Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"]
    assert kwargs.get("shell") is False


def test_list_start_apps_invocation_and_stop():
    class FakeProcess:
        def __init__(self, stdout_data=b'[{"Name": "Test", "AppID": "TestID"}]', poll_returns=0):
            self.stdout = BytesIO(stdout_data)
            self.stderr = BytesIO(b"")
            self.returncode = 0
            self._poll_returns = poll_returns
            self.killed = False

        def poll(self):
            return self._poll_returns

        def kill(self):
            self.killed = True

    calls = []

    def fake_popen(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return FakeProcess()

    res = list_start_apps(popen_fn=fake_popen)
    assert '{"Name": "Test", "AppID": "TestID"}' in res
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert "-NoProfile" in cmd
    assert "-NonInteractive" in cmd
    assert "-Command" in cmd
    assert kwargs.get("shell") is False

    # Test stop flag cancellation
    stop = StopFlag()
    stop.set()
    fake_slow = FakeProcess(poll_returns=None)
    with pytest.raises(LaunchError) as exc:
        list_start_apps(popen_fn=lambda *a, **kw: fake_slow, stop_flag=stop)
    assert "cancelled by user" in str(exc.value)
    assert fake_slow.killed is True


def test_security_confinement_scan():
    """Verifies architectural confinement across the entire loca package.

    1. subprocess is ONLY imported in loca/agents/launcher.py and loca/agents/action_runner.py.
    2. os.system, os.startfile, eval(, exec(, shell=True, and winreg do not appear anywhere in loca/.
    """
    root = Path(__file__).resolve().parent.parent / "loca"
    py_files = list(root.rglob("*.py"))
    assert len(py_files) > 0

    launcher_path = (root / "agents" / "launcher.py").resolve()
    action_runner_path = (root / "agents" / "action_runner.py").resolve()
    subprocess_allowed = {launcher_path, action_runner_path}

    for py_file in py_files:
        code = py_file.read_text(encoding="utf-8")
        tree = ast.parse(code, filename=str(py_file))

        # Check imports
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "subprocess":
                        assert py_file.resolve() in subprocess_allowed, (
                            f"subprocess imported outside launcher/action_runner: {py_file}"
                        )
                    assert alias.name != "winreg", f"winreg imported in {py_file}"
            elif isinstance(node, ast.ImportFrom):
                if node.module and ("subprocess" in node.module or node.module == "subprocess"):
                    assert py_file.resolve() in subprocess_allowed, (
                        f"subprocess imported outside launcher/action_runner: {py_file}"
                    )
                if node.module:
                    assert "winreg" not in node.module, f"winreg imported in {py_file}"

        # String search for forbidden patterns
        rel_path = py_file.relative_to(root)
        lines = code.splitlines()
        for idx, line in enumerate(lines, 1):
            stripped = line.strip()
            # Ignore comments and docstrings where possible
            if stripped.startswith("#"):
                continue

            assert "os.system" not in stripped, f"os.system found in {rel_path}:{idx}: {line}"
            assert "os.startfile" not in stripped, f"os.startfile found in {rel_path}:{idx}: {line}"
            assert "winreg" not in stripped, f"winreg found in {rel_path}:{idx}: {line}"

            if "shell=True" in stripped:
                assert False, f"shell=True found in {rel_path}:{idx}: {line}"

        # Check for eval() and exec() function calls via AST to avoid false positives in comments/words
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {"eval", "exec"}, (
                    f"eval/exec called in {rel_path} at line {node.lineno}"
                )


def test_launch_wait_invocation_and_timeout():
    class FakeWaitProcess:
        def __init__(self, ret=0, timeout_exc=False):
            self.ret = ret
            self.timeout_exc = timeout_exc
            self.killed = False

        def wait(self, timeout=None):
            if self.timeout_exc:
                import subprocess
                raise subprocess.TimeoutExpired(cmd=["test"], timeout=timeout)
            return self.ret

        def kill(self):
            self.killed = True

    calls = []
    def fake_popen(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return FakeWaitProcess(ret=0)

    # Success returns exit code
    exit_code = launch_wait("power_shutdown", timeout=5.0, popen_fn=fake_popen)
    assert exit_code == 0
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert cmd[0].lower().endswith("shutdown.exe")
    assert cmd[1:] == ["/s", "/t", "30"]
    assert kwargs.get("shell") is False

    # Timeout raises LaunchError and kills process
    fake_slow = FakeWaitProcess(timeout_exc=True)
    with pytest.raises(LaunchError) as exc:
        launch_wait("power_abort", timeout=1.0, popen_fn=lambda *a, **kw: fake_slow)
    assert "timed out" in str(exc.value)
    assert fake_slow.killed is True


def test_launcher_reveal_and_open_default(tmp_path):
    sample_file = tmp_path / "sample file.txt"
    sample_file.write_text("dummy", encoding="utf-8")
    sample_path = str(sample_file.resolve())

    calls = []
    def fake_popen(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return DummyProcess()

    # reveal
    proc = reveal(sample_path, popen_fn=fake_popen)
    assert isinstance(proc, DummyProcess)
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert isinstance(argv, list)
    assert kwargs.get("shell") is False
    assert argv[0].lower().endswith("explorer.exe")
    assert argv[1] == f"/select,{sample_path}"

    # open_default
    calls.clear()
    proc2 = open_default(sample_path, popen_fn=fake_popen)
    assert isinstance(proc2, DummyProcess)
    assert len(calls) == 1
    argv2, kwargs2 = calls[0]
    assert isinstance(argv2, list)
    assert kwargs2.get("shell") is False
    assert argv2[0].lower().endswith("explorer.exe")
    assert argv2[1] == sample_path

    # Validation failures
    with pytest.raises(LaunchError, match="cannot be empty"):
        validate_file_path("")

    with pytest.raises(LaunchError, match="control characters"):
        validate_file_path("C:\\folder\x01\\file.txt")

    for bad in ['"', '<', '>', '|', '*', '?']:
        with pytest.raises(LaunchError, match="forbidden character"):
            validate_file_path(f"C:\\folder\\file{bad}.txt")

    with pytest.raises(LaunchError, match="absolute fixed-drive path"):
        validate_file_path("relative/path.txt")

    with pytest.raises(LaunchError, match="does not exist"):
        validate_file_path("C:\\nonexistent_test_folder_12345\\file.txt")


