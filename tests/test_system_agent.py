"""Unit and integration tests for SystemAgent (hardware monitoring and diagnostics).

Built in Prompt 5A.
"""

from collections import namedtuple
import os
from pathlib import Path
import pytest

from loca.agents.system_agent import (
    BATTERY_LOW_PCT,
    CPU_BUSY_THRESHOLD_PCT,
    DISK_LOW_FREE_GB,
    DISK_LOW_FREE_PCT,
    RAM_USED_THRESHOLD_PCT,
    SystemAgent,
)
from loca.core.builtin_agent import CoreAgent
from loca.core.models import Level
from loca.core.orchestrator import Orchestrator
from loca.core.parser import RuleParser
from loca.core.registry import Registry
from loca.safety.permissions import PermissionPolicy
from loca.safety.stop import Cancelled, StopFlag
from loca.utils.config import BrainConfig, NetworkConfig, Settings

# Fake data structures for mocking psutil
VMem = namedtuple("VMem", ["total", "used", "available", "percent"])
DiskUsage = namedtuple("DiskUsage", ["total", "used", "free", "percent"])
Battery = namedtuple("Battery", ["percent", "power_plugged", "secsleft"])


class FakeProcess:
    def __init__(self, pid: int, name: str, cpu: float = 0.0, mem_rss: int = 0, fail: str | None = None):
        self.pid = pid
        self._name = name
        self.cpu = cpu
        self.mem_rss = mem_rss
        self.fail = fail

    def name(self):
        return self._name

    def cpu_percent(self, interval=None):
        if self.fail == "access":
            raise FakePsutil.AccessDenied()
        if self.fail == "no_proc":
            raise FakePsutil.NoSuchProcess(self.pid)
        return self.cpu

    def memory_info(self):
        if self.fail == "access":
            raise FakePsutil.AccessDenied()
        MemInfo = namedtuple("MemInfo", ["rss"])
        return MemInfo(rss=self.mem_rss)


class FakePsutil:
    class AccessDenied(Exception):
        pass

    class NoSuchProcess(Exception):
        def __init__(self, pid=0):
            super().__init__(f"No process with pid {pid}")

    class ZombieProcess(Exception):
        pass

    POWER_TIME_UNLIMITED = -2
    POWER_TIME_UNKNOWN = -1

    def __init__(
        self,
        cpu_pct: float = 15.0,
        cores: int = 4,
        vmem: VMem | None = None,
        disk: DiskUsage | None = None,
        battery: Battery | None = None,
        procs: list[FakeProcess] | None = None,
    ):
        self._cpu_pct = cpu_pct
        self._cores = cores
        self._vmem = vmem or VMem(
            total=16 * (1024**3),
            used=8 * (1024**3),
            available=8 * (1024**3),
            percent=50.0,
        )
        self._disk = disk or DiskUsage(
            total=500 * (1024**3),
            used=200 * (1024**3),
            free=300 * (1024**3),
            percent=40.0,
        )
        self._battery = battery or Battery(percent=85.0, power_plugged=True, secsleft=-2)
        self._procs = procs or []

    def cpu_percent(self, interval=None):
        return self._cpu_pct

    def cpu_count(self, logical=True):
        return self._cores

    def virtual_memory(self):
        return self._vmem

    def disk_usage(self, path):
        return self._disk

    def sensors_battery(self):
        return self._battery

    def process_iter(self, attrs=None):
        return iter(self._procs)


def no_op_sleep(seconds: float) -> None:
    pass


# =========================================================================
# SystemAgent Specification & Basic Tool Tests
# =========================================================================

def test_system_agent_tool_specifications():
    agent = SystemAgent()
    tools = agent.tools()
    assert len(tools) == 16
    names = {t.name for t in tools}
    expected_names = {
        "cpu_status",
        "ram_status",
        "disk_status",
        "battery_status",
        "top_processes",
        "why_slow",
        "audio_status",
        "volume_set",
        "volume_up",
        "volume_down",
        "volume_mute",
        "volume_unmute",
        "brightness_get",
        "brightness_set",
        "brightness_up",
        "brightness_down",
    }
    assert names == expected_names
    safe_names = {
        "cpu_status",
        "ram_status",
        "disk_status",
        "battery_status",
        "top_processes",
        "why_slow",
        "audio_status",
        "brightness_get",
    }
    for t in tools:
        assert t.agent == "system"
        assert t.needs_admin is False
        if t.name in safe_names:
            assert t.level == Level.SAFE
        else:
            assert t.level == Level.CONTROLLED


def test_cpu_status_success():
    fake = FakePsutil(cpu_pct=25.4, cores=8)
    agent = SystemAgent(psutil_api=fake, sleep=no_op_sleep)
    res = agent._handle_cpu_status()
    assert res.ok is True
    assert "25.4%" in res.message
    assert "8 logical cores" in res.message
    assert res.data["percent"] == 25.4
    assert res.data["logical_cores"] == 8
    assert res.verified is True
    assert res.needs_device_check is False


def test_cpu_status_error_handling():
    class BrokenPsutil(FakePsutil):
        def cpu_percent(self, interval=None):
            raise OSError("CPU counter error")

    agent = SystemAgent(psutil_api=BrokenPsutil(), sleep=no_op_sleep)
    res = agent._handle_cpu_status()
    assert res.ok is False
    assert "Could not read CPU status" in res.message


def test_ram_status_success():
    fake = FakePsutil(
        vmem=VMem(
            total=16 * (1024**3),
            used=10 * (1024**3),
            available=6 * (1024**3),
            percent=62.5,
        )
    )
    agent = SystemAgent(psutil_api=fake, sleep=no_op_sleep)
    res = agent._handle_ram_status()
    assert res.ok is True
    assert "RAM: 10.0 GB used of 16.0 GB (62.5%), 6.0 GB available." in res.message
    assert res.data["percent"] == 62.5
    assert res.data["total"] == 16 * (1024**3)
    assert res.data["used"] == 10 * (1024**3)
    assert res.data["available"] == 6 * (1024**3)
    assert res.verified is True


def test_ram_status_error_handling():
    class BrokenPsutil(FakePsutil):
        def virtual_memory(self):
            raise OSError("RAM counter error")

    agent = SystemAgent(psutil_api=BrokenPsutil(), sleep=no_op_sleep)
    res = agent._handle_ram_status()
    assert res.ok is False
    assert "Could not read RAM status" in res.message


def test_disk_status_default_drive():
    fake = FakePsutil(
        disk=DiskUsage(
            total=256 * (1024**3),
            used=128 * (1024**3),
            free=128 * (1024**3),
            percent=50.0,
        )
    )
    agent = SystemAgent(psutil_api=fake, sleep=no_op_sleep, system_drive="C:")
    res = agent._handle_disk_status()
    assert res.ok is True
    assert "Disk C: 128.0 GB free of 256.0 GB (50.0% used)" in res.message
    assert res.data["drive"] == "C:"
    assert res.data["low"] is False


def test_disk_status_custom_drives():
    fake = FakePsutil()
    agent = SystemAgent(psutil_api=fake, sleep=no_op_sleep)
    for valid_drive in ["d", "D", "d:", "D:\\", "D:"]:
        res = agent._handle_disk_status(drive=valid_drive)
        assert res.ok is True
        assert res.data["drive"] == "D:"


def test_disk_status_invalid_drives():
    fake = FakePsutil()
    agent = SystemAgent(psutil_api=fake, sleep=no_op_sleep)
    for bad_drive in ["zzz", r"C:\Windows", "..", "", "   ", "CD", "1:"]:
        res = agent._handle_disk_status(drive=bad_drive)
        if not bad_drive.strip():
            # Empty drive defaults to system_drive
            assert res.ok is True
        else:
            assert res.ok is False
            assert "Drive must be a single letter such as C or C:." in res.message


def test_disk_status_drive_not_found():
    class MissingDrivePsutil(FakePsutil):
        def disk_usage(self, path):
            raise FileNotFoundError("Drive not mounted")

    agent = SystemAgent(psutil_api=MissingDrivePsutil(), sleep=no_op_sleep)
    res = agent._handle_disk_status(drive="Z")
    assert res.ok is False
    assert "Drive Z: was not found." in res.message


def test_disk_status_low_space_warning():
    # Low space by GB (< 10 GB free)
    fake_low_gb = FakePsutil(
        disk=DiskUsage(
            total=500 * (1024**3),
            used=492 * (1024**3),
            free=8 * (1024**3),
            percent=98.4,
        )
    )
    agent = SystemAgent(psutil_api=fake_low_gb, sleep=no_op_sleep)
    res = agent._handle_disk_status()
    assert res.ok is True
    assert "Low disk space." in res.message
    assert res.data["low"] is True

    # Low space by percent (< 10% free)
    fake_low_pct = FakePsutil(
        disk=DiskUsage(
            total=50 * (1024**3),
            used=46 * (1024**3),
            free=4 * (1024**3),
            percent=92.0,
        )
    )
    agent_pct = SystemAgent(psutil_api=fake_low_pct, sleep=no_op_sleep)
    res_pct = agent_pct._handle_disk_status()
    assert res_pct.ok is True
    assert "Low disk space." in res_pct.message
    assert res_pct.data["low"] is True


def test_battery_status_plugged_and_charging():
    fake = FakePsutil(battery=Battery(percent=92.0, power_plugged=True, secsleft=-2))
    agent = SystemAgent(psutil_api=fake, sleep=no_op_sleep)
    res = agent._handle_battery_status()
    assert res.ok is True
    assert "Battery: 92%, plugged in" in res.message
    assert res.data["plugged"] is True
    assert res.data["percent"] == 92.0


def test_battery_status_discharging():
    # 7200 seconds = 2 hours
    fake = FakePsutil(battery=Battery(percent=50.0, power_plugged=False, secsleft=7200))
    agent = SystemAgent(psutil_api=fake, sleep=no_op_sleep)
    res = agent._handle_battery_status()
    assert res.ok is True
    assert "Battery: 50%, on battery, about 2 h 0 min left" in res.message
    assert res.data["plugged"] is False


def test_battery_status_unknown_time():
    fake = FakePsutil(battery=Battery(percent=75.0, power_plugged=False, secsleft=-1))
    agent = SystemAgent(psutil_api=fake, sleep=no_op_sleep)
    res = agent._handle_battery_status()
    assert res.ok is True
    assert "Battery: 75%, on battery" in res.message
    assert res.data["seconds_left"] is None


def test_battery_status_no_battery():
    class NoBatteryPsutil(FakePsutil):
        def sensors_battery(self):
            return None

    agent = SystemAgent(psutil_api=NoBatteryPsutil(), sleep=no_op_sleep)
    res = agent._handle_battery_status()
    assert res.ok is True
    assert "No battery detected." in res.message
    assert res.data["percent"] is None
    assert res.data["plugged"] is None


def test_battery_status_error_handling():
    class BrokenBatteryPsutil(FakePsutil):
        def sensors_battery(self):
            raise OSError("WMI power error")

    agent = SystemAgent(psutil_api=BrokenBatteryPsutil(), sleep=no_op_sleep)
    res = agent._handle_battery_status()
    assert res.ok is False
    assert "Could not read battery status" in res.message


# =========================================================================
# top_processes Tests (Grouping, Sorting, Logical Cores, Pid 0, Permissions)
# =========================================================================

def test_top_processes_grouping_and_memory_sort():
    procs = [
        # Pid 0 - should be excluded
        FakeProcess(pid=0, name="System Idle Process", cpu=300.0, mem_rss=0),
        # chrome.exe across two processes: pid 101 (100MB, cpu 20%) and pid 102 (200MB, cpu 10%)
        # total mem = 300MB, total raw cpu = 30% -> on 4 cores = 7.5%
        FakeProcess(pid=101, name="chrome.exe", cpu=20.0, mem_rss=100 * 1024 * 1024),
        FakeProcess(pid=102, name="Chrome.exe", cpu=10.0, mem_rss=200 * 1024 * 1024),
        # code.exe: pid 201 (500MB, cpu 8% -> 2.0% on 4 cores)
        FakeProcess(pid=201, name="code.exe", cpu=8.0, mem_rss=500 * 1024 * 1024),
        # python.exe: pid 301 (50MB, cpu 40% -> 10.0% on 4 cores)
        FakeProcess(pid=301, name="python.exe", cpu=40.0, mem_rss=50 * 1024 * 1024),
        # unreadable process (access denied)
        FakeProcess(pid=999, name="secure.exe", fail="access"),
    ]

    fake = FakePsutil(cores=4, procs=procs)
    agent = SystemAgent(psutil_api=fake, sleep=no_op_sleep)
    res = agent._handle_top_processes(count=5, sort="memory")

    assert res.ok is True
    # Verify header line and unreadable process count noted per Task 10 and Task 12
    assert "Top 3 by memory:" in res.message
    assert "(1 processes could not be read)" in res.message
    assert "(LOCA's own process is not counted.)" in res.message

    data = res.data
    assert len(data) == 3  # chrome.exe, code.exe, python.exe (pid 0 excluded, secure.exe skipped)

    # Sorted by memory:
    # 1. code.exe: 500 MB
    # 2. chrome.exe: 300 MB (count=2)
    # 3. python.exe: 50 MB
    assert data[0]["name"] == "code.exe"
    assert data[0]["memory_bytes"] == 500 * 1024 * 1024
    assert data[0]["cpu_percent"] == 2.0  # 8.0 / 4

    assert data[1]["name"] == "chrome.exe"
    assert data[1]["count"] == 2
    assert data[1]["memory_bytes"] == 300 * 1024 * 1024
    assert data[1]["cpu_percent"] == 7.5  # 30.0 / 4

    assert data[2]["name"] == "python.exe"
    assert data[2]["memory_bytes"] == 50 * 1024 * 1024
    assert data[2]["cpu_percent"] == 10.0  # 40.0 / 4


def test_top_processes_sort_by_cpu():
    procs = [
        FakeProcess(pid=101, name="chrome.exe", cpu=20.0, mem_rss=100 * 1024 * 1024),
        FakeProcess(pid=102, name="chrome.exe", cpu=10.0, mem_rss=200 * 1024 * 1024),
        FakeProcess(pid=201, name="code.exe", cpu=8.0, mem_rss=500 * 1024 * 1024),
        FakeProcess(pid=301, name="python.exe", cpu=40.0, mem_rss=50 * 1024 * 1024),
    ]

    fake = FakePsutil(cores=4, procs=procs)
    agent = SystemAgent(psutil_api=fake, sleep=no_op_sleep)
    res = agent._handle_top_processes(count=5, sort="cpu")

    assert res.ok is True
    assert "Top 3 by CPU:" in res.message
    assert "(LOCA's own process is not counted.)" in res.message
    data = res.data
    # Sorted by CPU:
    # 1. python.exe: 10.0%
    # 2. chrome.exe: 7.5%
    # 3. code.exe: 2.0%
    assert data[0]["name"] == "python.exe"
    assert data[0]["cpu_percent"] == 10.0

    assert data[1]["name"] == "chrome.exe"
    assert data[1]["cpu_percent"] == 7.5

    assert data[2]["name"] == "code.exe"
    assert data[2]["cpu_percent"] == 2.0


def test_top_processes_count_boundaries():
    procs = [
        FakeProcess(pid=i, name=f"app{i}.exe", cpu=1.0, mem_rss=10 * 1024 * 1024)
        for i in range(1, 15)
    ]
    fake = FakePsutil(cores=1, procs=procs)
    agent = SystemAgent(psutil_api=fake, sleep=no_op_sleep)

    # count=1 boundary
    res1 = agent._handle_top_processes(count=1)
    assert res1.ok is True
    assert len(res1.data) == 1

    # count=10 boundary
    res10 = agent._handle_top_processes(count=10)
    assert res10.ok is True
    assert len(res10.data) == 10


def test_top_processes_excludes_own_and_parent_process():
    my_pid = os.getpid()
    parent_pid = os.getppid()
    procs = [
        FakeProcess(pid=my_pid, name="python.exe", cpu=50.0, mem_rss=100 * 1024 * 1024),
        FakeProcess(pid=parent_pid, name="python.exe", cpu=50.0, mem_rss=100 * 1024 * 1024),
        FakeProcess(pid=12345, name="other.exe", cpu=10.0, mem_rss=50 * 1024 * 1024),
    ]
    fake = FakePsutil(cores=1, procs=procs)
    agent = SystemAgent(psutil_api=fake, sleep=no_op_sleep)
    res = agent._handle_top_processes(count=5)
    assert res.ok is True
    assert len(res.data) == 1
    assert res.data[0]["name"] == "other.exe"
    assert "(LOCA's own process is not counted.)" in res.message


# =========================================================================
# why_slow Diagnostic Rules & Threshold Boundaries
# =========================================================================

def test_why_slow_healthy():
    fake = FakePsutil(
        cpu_pct=30.0,
        vmem=VMem(
            total=16 * (1024**3),
            used=8 * (1024**3),
            available=8 * (1024**3),
            percent=50.0,
        ),
        disk=DiskUsage(
            total=500 * (1024**3),
            used=200 * (1024**3),
            free=300 * (1024**3),
            percent=40.0,
        ),
        battery=Battery(percent=80.0, power_plugged=True, secsleft=-2),
    )
    agent = SystemAgent(psutil_api=fake, sleep=no_op_sleep)
    res = agent._handle_why_slow()
    assert res.ok is True
    assert "No single obvious cause." in res.message
    assert "(LOCA's own process is not counted.)" in res.message
    assert res.data["fired_rules"] == []


def test_why_slow_cpu_threshold_boundary():
    # 84.9% -> healthy
    fake_sub = FakePsutil(cpu_pct=84.9)
    agent_sub = SystemAgent(psutil_api=fake_sub, sleep=no_op_sleep)
    res_sub = agent_sub._handle_why_slow()
    assert res_sub.ok is True
    assert "No single obvious cause." in res_sub.message

    # 85.0% -> finding
    procs = [FakeProcess(pid=10, name="heavy.exe", cpu=85.0, mem_rss=100 * 1024 * 1024)]
    fake_hit = FakePsutil(cpu_pct=85.0, cores=1, procs=procs)
    agent_hit = SystemAgent(psutil_api=fake_hit, sleep=no_op_sleep)
    res_hit = agent_hit._handle_why_slow()
    assert res_hit.ok is True
    assert "CPU is heavily loaded (85.0% busy)." in res_hit.message


def test_why_slow_ram_threshold_boundary():
    # 84.9% -> healthy
    fake_sub = FakePsutil(
        vmem=VMem(
            total=100 * (1024**3),
            used=84.9 * (1024**3),
            available=15.1 * (1024**3),
            percent=84.9,
        )
    )
    agent_sub = SystemAgent(psutil_api=fake_sub, sleep=no_op_sleep)
    res_sub = agent_sub._handle_why_slow()
    assert res_sub.ok is True
    assert "No single obvious cause." in res_sub.message

    # 85.0% -> finding
    procs = [FakeProcess(pid=20, name="hog.exe", cpu=1.0, mem_rss=5000 * 1024 * 1024)]
    fake_hit = FakePsutil(
        vmem=VMem(
            total=100 * (1024**3),
            used=85.0 * (1024**3),
            available=15.0 * (1024**3),
            percent=85.0,
        ),
        procs=procs,
    )
    agent_hit = SystemAgent(psutil_api=fake_hit, sleep=no_op_sleep)
    res_hit = agent_hit._handle_why_slow()
    assert res_hit.ok is True
    assert "RAM usage is critical (85.0% used" in res_hit.message


def test_why_slow_disk_threshold_boundary():
    # 10.0 GB free and 10.0% free -> healthy
    fake_healthy = FakePsutil(
        disk=DiskUsage(
            total=100 * (1024**3),
            used=90 * (1024**3),
            free=10 * (1024**3),
            percent=90.0,
        )
    )
    agent_healthy = SystemAgent(psutil_api=fake_healthy, sleep=no_op_sleep)
    res_healthy = agent_healthy._handle_why_slow()
    assert res_healthy.ok is True
    assert "No single obvious cause." in res_healthy.message

    # 9.9 GB free (< 10 GB) -> finding
    fake_low_gb = FakePsutil(
        disk=DiskUsage(
            total=100 * (1024**3),
            used=90.1 * (1024**3),
            free=9.9 * (1024**3),
            percent=90.1,
        )
    )
    agent_low_gb = SystemAgent(psutil_api=fake_low_gb, sleep=no_op_sleep)
    res_low_gb = agent_low_gb._handle_why_slow()
    assert res_low_gb.ok is True
    assert "low on free disk space" in res_low_gb.message

    # 9.9% free (< 10%) on a 500GB disk (49.5 GB free) -> finding
    fake_low_pct = FakePsutil(
        disk=DiskUsage(
            total=500 * (1024**3),
            used=450.5 * (1024**3),
            free=49.5 * (1024**3),
            percent=90.1,
        )
    )
    agent_low_pct = SystemAgent(psutil_api=fake_low_pct, sleep=no_op_sleep)
    res_low_pct = agent_low_pct._handle_why_slow()
    assert res_low_pct.ok is True
    assert "low on free disk space" in res_low_pct.message


def test_why_slow_battery_threshold_boundary():
    # 21.0% on battery -> healthy
    fake_sub = FakePsutil(battery=Battery(percent=21.0, power_plugged=False, secsleft=3600))
    agent_sub = SystemAgent(psutil_api=fake_sub, sleep=no_op_sleep)
    res_sub = agent_sub._handle_why_slow()
    assert res_sub.ok is True
    assert "No single obvious cause." in res_sub.message

    # 20.0% on battery -> finding (low battery throttle)
    fake_hit = FakePsutil(battery=Battery(percent=20.0, power_plugged=False, secsleft=1800))
    agent_hit = SystemAgent(psutil_api=fake_hit, sleep=no_op_sleep)
    res_hit = agent_hit._handle_why_slow()
    assert res_hit.ok is True
    assert "Battery is low (20%) and not plugged in" in res_hit.message

    # 20.0% but plugged in -> healthy (not throttling)
    fake_plugged = FakePsutil(battery=Battery(percent=20.0, power_plugged=True, secsleft=-2))
    agent_plugged = SystemAgent(psutil_api=fake_plugged, sleep=no_op_sleep)
    res_plugged = agent_plugged._handle_why_slow()
    assert res_plugged.ok is True
    assert "No single obvious cause." in res_plugged.message


def test_why_slow_multiple_findings():
    procs = [
        FakeProcess(pid=1, name="hog1.exe", cpu=50.0, mem_rss=5000 * 1024 * 1024),
        FakeProcess(pid=2, name="hog2.exe", cpu=40.0, mem_rss=4000 * 1024 * 1024),
    ]
    fake = FakePsutil(
        cpu_pct=95.0,
        cores=1,
        vmem=VMem(
            total=10 * (1024**3),
            used=9.5 * (1024**3),
            available=0.5 * (1024**3),
            percent=95.0,
        ),
        disk=DiskUsage(
            total=100 * (1024**3),
            used=95 * (1024**3),
            free=5 * (1024**3),
            percent=95.0,
        ),
        battery=Battery(percent=15.0, power_plugged=False, secsleft=900),
        procs=procs,
    )
    agent = SystemAgent(psutil_api=fake, sleep=no_op_sleep)
    res = agent._handle_why_slow()
    assert res.ok is True
    assert "CPU is heavily loaded" in res.message
    assert "RAM usage is critical" in res.message
    assert "low on free disk space" in res.message
    assert "Battery is low" in res.message
    assert len(res.data["fired_rules"]) == 4


# =========================================================================
# Stop Flag Sampling & Cancellation
# =========================================================================

def test_stop_flag_aborts_sampling_loop():
    stop = StopFlag()
    stop.set()

    agent = SystemAgent(stop_flag=stop, sleep=no_op_sleep)
    with pytest.raises(Cancelled):
        agent._sample_window(1.0)


# =========================================================================
# Forbidden Words Source Code Audit
# =========================================================================

def test_source_code_audit_for_forbidden_terms():
    root = Path(__file__).resolve().parent.parent
    agent_path = root / "loca" / "agents" / "system_agent.py"
    assert agent_path.exists()
    content = agent_path.read_text(encoding="utf-8")

    forbidden = [
        "terminate",
        "kill",
        "suspend",
        "resume",
        "nice",
        "subprocess",
        "os.system",
        "os.startfile",
        "eval",
        "exec",
        "shutil",
        "winreg",
        "ctypes",
        "cmdline",
        "username",
    ]

    for term in forbidden:
        assert term not in content, f"Forbidden term '{term}' found in {agent_path}"

    # Only allowed use of os.environ is SystemDrive
    environ_matches = [line.strip() for line in content.splitlines() if "environ" in line]
    for line in environ_matches:
        assert 'os.environ.get("SystemDrive"' in line or 'os.environ.get(\'SystemDrive\'' in line, (
            f"Unauthorized os.environ access in {agent_path}: {line}"
        )


# =========================================================================
# ONE Real psutil Smoke Test
# =========================================================================

def test_real_psutil_smoke_test():
    """Runs with the real psutil library on the real Windows machine."""
    agent = SystemAgent()

    # 1. CPU
    res_cpu = agent._handle_cpu_status()
    assert res_cpu.ok is True
    assert 0.0 <= res_cpu.data["percent"] <= 100.0

    # 2. RAM
    res_ram = agent._handle_ram_status()
    assert res_ram.ok is True
    assert res_ram.data["total"] > 0
    assert 0.0 <= res_ram.data["percent"] <= 100.0

    # 3. Disk
    res_disk = agent._handle_disk_status()
    assert res_disk.ok is True
    assert res_disk.data["total"] > 0

    # 4. Battery (either battery present or desktop)
    res_batt = agent._handle_battery_status()
    assert res_batt.ok is True

    # 5. Top processes
    res_proc = agent._handle_top_processes(count=1)
    assert res_proc.ok is True
    assert len(res_proc.data) >= 1


# =========================================================================
# Phrase Integration Tests (Registry & RuleParser)
# =========================================================================

def test_rule_parser_self_check_clean_with_system_agent():
    reg = Registry()
    settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(),
        network=NetworkConfig(offline_ok=True),
    )
    reg.register_agent(CoreAgent(settings=settings, registry=reg))
    reg.register_agent(SystemAgent())
    assert len(reg.tools()) == 21

    parser = RuleParser(reg)
    conflicts = parser.self_check()
    assert conflicts == []


def test_phrase_parsing_to_system_tools():
    reg = Registry()
    settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(),
        network=NetworkConfig(offline_ok=True),
    )
    reg.register_agent(CoreAgent(settings=settings, registry=reg))
    reg.register_agent(SystemAgent())
    parser = RuleParser(reg)

    test_cases = [
        ("cpu usage", "cpu_status", {}),
        ("cpu status", "cpu_status", {}),
        ("check cpu", "cpu_status", {}),
        ("how busy is my cpu", "cpu_status", {}),
        ("ram usage", "ram_status", {}),
        ("memory usage", "ram_status", {}),
        ("check ram", "ram_status", {}),
        ("how much ram is free", "ram_status", {}),
        ("disk space", "disk_status", {}),
        ("check disk", "disk_status", {}),
        ("how much disk space do i have", "disk_status", {}),
        ("disk space on c", "disk_status", {"drive": "c"}),
        ("battery", "battery_status", {}),
        ("battery status", "battery_status", {}),
        ("battery level", "battery_status", {}),
        ("how much battery is left", "battery_status", {}),
        ("top processes", "top_processes", {}),
        ("top 3 processes", "top_processes", {"count": "3"}),
        ("what is using my cpu", "top_processes", {"sort": "cpu"}),
        ("what is using my ram", "top_processes", {"sort": "ram"}),
        ("why is my laptop slow", "why_slow", {}),
        ("why is my computer slow", "why_slow", {}),
        ("why is my pc slow", "why_slow", {}),
    ]

    for phrase, expected_tool, expected_args in test_cases:
        calls = parser.parse(phrase)
        assert calls is not None, f"Failed to parse phrase '{phrase}'"
        assert len(calls) == 1, f"Expected 1 call for '{phrase}', got {len(calls)}"
        assert calls[0].tool == expected_tool, f"Wrong tool for '{phrase}': {calls[0].tool}"
        assert calls[0].args == expected_args, f"Wrong args for '{phrase}': {calls[0].args}"


def test_parser_and_orchestrator_invalid_arguments_refused():
    reg = Registry()
    settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(),
        network=NetworkConfig(offline_ok=True),
    )
    reg.register_agent(CoreAgent(settings=settings, registry=reg))
    reg.register_agent(SystemAgent())
    parser = RuleParser(reg)
    orch = Orchestrator(registry=reg, policy=PermissionPolicy(), parser=parser)

    # 1. top 50 processes -> count exceeds max 10
    res_list, code = orch.handle_text("top 50 processes")
    assert len(res_list) == 1
    assert res_list[0].ok is False
    assert "count" in res_list[0].message
    assert "exceeds maximum" in res_list[0].message

    # 2. disk space on zzz -> invalid drive letter
    res_list_disk, code_disk = orch.handle_text("disk space on zzz")
    assert len(res_list_disk) == 1
    assert res_list_disk[0].ok is False
    assert "Drive must be a single letter" in res_list_disk[0].message
