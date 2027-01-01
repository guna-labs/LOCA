"""Unit and integration tests for audio and display tools, backends, and phrase integration.

Built in Prompt 5B.
"""

from pathlib import Path
import pytest

from loca.agents.audio_backend import BackendError as AudioBackendError
from loca.agents.display_backend import BackendError as DisplayBackendError
from loca.agents.system_agent import SystemAgent
from loca.core.builtin_agent import CoreAgent
from loca.core.models import Level, Result
from loca.core.orchestrator import Orchestrator
from loca.core.parser import RuleParser
from loca.core.registry import Registry
from loca.safety.permissions import PermissionPolicy
from loca.utils.config import BrainConfig, NetworkConfig, Settings


class FakeAudioBackend:
    def __init__(self, volume: int = 50, muted: bool = False, device: str = "Test Speakers", fail: str | None = None, read_back_offset: int = 0):
        self._volume = volume
        self._muted = muted
        self._device = device
        self._fail = fail
        self._read_back_offset = read_back_offset
        self.calls = []

    def get_volume(self) -> int:
        self.calls.append("get_volume")
        if self._fail == "get_volume":
            raise AudioBackendError("Failed to read volume from hardware.")
        return max(0, min(100, self._volume + self._read_back_offset))

    def set_volume(self, level: int) -> None:
        self.calls.append(("set_volume", level))
        if self._fail == "set_volume":
            raise AudioBackendError("Failed to set volume on hardware.")
        self._volume = max(0, min(100, int(level)))

    def get_mute(self) -> bool:
        self.calls.append("get_mute")
        if self._fail == "get_mute":
            raise AudioBackendError("Failed to read mute state from hardware.")
        return self._muted

    def set_mute(self, muted: bool) -> None:
        self.calls.append(("set_mute", muted))
        if self._fail == "set_mute":
            raise AudioBackendError("Failed to set mute state on hardware.")
        self._muted = bool(muted)

    def device_name(self) -> str:
        self.calls.append("device_name")
        if self._fail == "device_name":
            raise AudioBackendError("No audio device available.")
        return self._device


class FakeDisplayBackend:
    def __init__(self, brightness: int = 50, fail: str | None = None, read_back_offset: int = 0):
        self._brightness = brightness
        self._fail = fail
        self._read_back_offset = read_back_offset
        self.calls = []

    def get_brightness(self) -> int:
        self.calls.append("get_brightness")
        if self._fail == "get_brightness":
            raise DisplayBackendError("Failed to read brightness from display.")
        return max(0, min(100, self._brightness + self._read_back_offset))

    def set_brightness(self, level: int) -> None:
        self.calls.append(("set_brightness", level))
        if self._fail == "set_brightness":
            raise DisplayBackendError("Failed to set brightness on display.")
        self._brightness = max(5, min(100, int(level)))


def no_op_sleep(d: float) -> None:
    pass


# =========================================================================
# Audio Tools Tests
# =========================================================================

def test_audio_status_normal():
    audio = FakeAudioBackend(volume=35, muted=False, device="Realtek Speakers")
    agent = SystemAgent(audio_backend=audio, sleep=no_op_sleep)
    res = agent._handle_audio_status()

    assert res.ok is True
    assert "Output device: Realtek Speakers. Volume 35%. Muted: no." in res.message
    assert "Volume and mute look normal." in res.message
    assert res.data == {"device": "Realtek Speakers", "volume": 35, "muted": False}
    assert res.verified is True
    assert res.needs_device_check is False


def test_audio_status_muted_hint():
    audio = FakeAudioBackend(volume=35, muted=True)
    agent = SystemAgent(audio_backend=audio, sleep=no_op_sleep)
    res = agent._handle_audio_status()

    assert res.ok is True
    assert "Muted: yes." in res.message
    assert "Sound is muted. Say 'unmute'." in res.message


def test_audio_status_zero_volume_hint():
    audio = FakeAudioBackend(volume=0, muted=False)
    agent = SystemAgent(audio_backend=audio, sleep=no_op_sleep)
    res = agent._handle_audio_status()

    assert res.ok is True
    assert "Volume 0%." in res.message
    assert "Volume is 0%. Say 'set volume to 30'." in res.message


def test_audio_backend_error_plain_message():
    audio = FakeAudioBackend(fail="device_name")
    agent = SystemAgent(audio_backend=audio, sleep=no_op_sleep)
    res = agent._handle_audio_status()

    assert res.ok is False
    assert "No audio device available." in res.message


def test_volume_set_success_and_read_back():
    audio = FakeAudioBackend(volume=20)
    agent = SystemAgent(audio_backend=audio, sleep=no_op_sleep)
    res = agent._handle_volume_set(level=45)

    assert res.ok is True
    assert "Volume set to 45% (needs verification on your device)." in res.message
    assert res.data == {"before": 20, "after": 45, "target": 45}
    assert res.verified is True
    assert res.needs_device_check is True
    assert audio._volume == 45


def test_volume_set_read_back_mismatch():
    audio = FakeAudioBackend(volume=20)
    agent = SystemAgent(audio_backend=audio, sleep=no_op_sleep)
    audio._read_back_offset = 5
    res = agent._handle_volume_set(level=45)

    assert res.ok is False
    assert "Volume did not change as expected (now 50%)." in res.message
    assert res.data == {"before": 25, "after": 50, "target": 45}


def test_volume_up_normal_and_clamp():
    # Normal increase
    audio = FakeAudioBackend(volume=50)
    agent = SystemAgent(audio_backend=audio, sleep=no_op_sleep)
    res = agent._handle_volume_up(amount=15)
    assert res.ok is True
    assert "Volume increased to 65% (needs verification on your device)." in res.message
    assert audio._volume == 65

    # Clamp at 100
    res_clamp = agent._handle_volume_up(amount=50)
    assert res_clamp.ok is True
    assert "Volume increased to 100% (needs verification on your device)." in res_clamp.message
    assert audio._volume == 100

    # Idempotent message when already at 100
    res_limit = agent._handle_volume_up(amount=10)
    assert res_limit.ok is True
    assert "Volume is already at 100% (needs verification on your device)." in res_limit.message


def test_volume_down_normal_and_clamp():
    # Normal decrease
    audio = FakeAudioBackend(volume=50)
    agent = SystemAgent(audio_backend=audio, sleep=no_op_sleep)
    res = agent._handle_volume_down(amount=15)
    assert res.ok is True
    assert "Volume decreased to 35% (needs verification on your device)." in res.message
    assert audio._volume == 35

    # Clamp at 0
    res_clamp = agent._handle_volume_down(amount=40)
    assert res_clamp.ok is True
    assert "Volume decreased to 0% (needs verification on your device)." in res_clamp.message
    assert audio._volume == 0

    # Idempotent message when already at 0
    res_limit = agent._handle_volume_down(amount=10)
    assert res_limit.ok is True
    assert "Volume is already at 0% (needs verification on your device)." in res_limit.message


def test_volume_mute_and_unmute_idempotent():
    audio = FakeAudioBackend(muted=False)
    agent = SystemAgent(audio_backend=audio, sleep=no_op_sleep)

    # First mute
    res_mute = agent._handle_volume_mute()
    assert res_mute.ok is True
    assert "Sound is muted (needs verification on your device)." in res_mute.message
    assert audio._muted is True

    # Second mute (idempotent)
    res_mute2 = agent._handle_volume_mute()
    assert res_mute2.ok is True
    assert "Sound is already muted (needs verification on your device)." in res_mute2.message

    # First unmute
    res_unmute = agent._handle_volume_unmute()
    assert res_unmute.ok is True
    assert "Sound is unmuted (needs verification on your device)." in res_unmute.message
    assert audio._muted is False

    # Second unmute (idempotent)
    res_unmute2 = agent._handle_volume_unmute()
    assert res_unmute2.ok is True
    assert "Sound is already unmuted (needs verification on your device)." in res_unmute2.message


# =========================================================================
# Display Tools Tests
# =========================================================================

def test_brightness_get_success():
    display = FakeDisplayBackend(brightness=75)
    agent = SystemAgent(display_backend=display, sleep=no_op_sleep)
    res = agent._handle_brightness_get()

    assert res.ok is True
    assert "Brightness: 75%." in res.message
    assert res.data == {"brightness": 75}
    assert res.verified is True
    assert res.needs_device_check is False


def test_brightness_set_success_and_read_back():
    display = FakeDisplayBackend(brightness=50)
    agent = SystemAgent(display_backend=display, sleep=no_op_sleep)
    res = agent._handle_brightness_set(level=80)

    assert res.ok is True
    assert "Brightness set to 80% (needs verification on your device)." in res.message
    assert res.data == {"before": 50, "after": 80, "target": 80}
    assert res.verified is True
    assert res.needs_device_check is True
    assert display._brightness == 80


def test_brightness_set_read_back_mismatch():
    display = FakeDisplayBackend(brightness=50, read_back_offset=10)
    agent = SystemAgent(display_backend=display, sleep=no_op_sleep)
    res = agent._handle_brightness_set(level=80)

    assert res.ok is False
    assert "Brightness did not change as expected (now 90%)." in res.message


def test_brightness_up_normal_and_clamp():
    display = FakeDisplayBackend(brightness=80)
    agent = SystemAgent(display_backend=display, sleep=no_op_sleep)

    # Increase
    res = agent._handle_brightness_up(amount=15)
    assert res.ok is True
    assert "Brightness increased to 95% (needs verification on your device)." in res.message
    assert display._brightness == 95

    # Clamp at 100
    res_clamp = agent._handle_brightness_up(amount=10)
    assert res_clamp.ok is True
    assert "Brightness increased to 100% (needs verification on your device)." in res_clamp.message
    assert display._brightness == 100

    # Idempotent at 100
    res_limit = agent._handle_brightness_up(amount=5)
    assert res_limit.ok is True
    assert "Brightness is already at 100% (needs verification on your device)." in res_limit.message


def test_brightness_down_normal_and_minimum_clamp():
    display = FakeDisplayBackend(brightness=20)
    agent = SystemAgent(display_backend=display, sleep=no_op_sleep)

    # Decrease
    res = agent._handle_brightness_down(amount=10)
    assert res.ok is True
    assert "Brightness decreased to 10% (needs verification on your device)." in res.message
    assert display._brightness == 10

    # Clamp at minimum 5 (never black screen)
    res_clamp = agent._handle_brightness_down(amount=10)
    assert res_clamp.ok is True
    assert "Brightness decreased to 5% (needs verification on your device)." in res_clamp.message
    assert display._brightness == 5

    # Idempotent at 5
    res_limit = agent._handle_brightness_down(amount=5)
    assert res_limit.ok is True
    assert "Brightness is already at 5% (needs verification on your device)." in res_limit.message


# =========================================================================
# Orchestrator & Safety Gate Execution (CONTROLLED without confirmation)
# =========================================================================

def test_controlled_tools_execute_without_confirmation():
    audio = FakeAudioBackend(volume=40)
    display = FakeDisplayBackend(brightness=60)
    agent = SystemAgent(audio_backend=audio, display_backend=display, sleep=no_op_sleep)

    reg = Registry()
    reg.register_agent(agent)
    parser = RuleParser(reg)
    policy = PermissionPolicy(confirm_controlled=False)
    orch = Orchestrator(registry=reg, policy=policy, parser=parser)

    # 1. volume_set runs immediately with no confirmation
    res_vol = orch.handle_text("set volume to 55")
    assert res_vol[1] == 0
    assert len(res_vol[0]) == 1
    assert res_vol[0][0].ok is True
    assert "Volume set to 55%" in res_vol[0][0].message
    assert orch.has_pending() is False
    assert audio._volume == 55

    # 2. brightness_set runs immediately with no confirmation
    res_bright = orch.handle_text("set brightness to 75%")
    assert res_bright[1] == 0
    assert len(res_bright[0]) == 1
    assert res_bright[0][0].ok is True
    assert "Brightness set to 75%" in res_bright[0][0].message
    assert orch.has_pending() is False
    assert display._brightness == 75


def test_argument_validation_bounds_and_handler_never_called():
    audio = FakeAudioBackend(volume=40)
    display = FakeDisplayBackend(brightness=60)
    agent = SystemAgent(audio_backend=audio, display_backend=display, sleep=no_op_sleep)

    reg = Registry()
    reg.register_agent(agent)
    parser = RuleParser(reg)
    policy = PermissionPolicy()
    orch = Orchestrator(registry=reg, policy=policy, parser=parser)

    from loca.core.models import ToolCall

    # volume_set 101 refused
    res_vol = orch.execute(ToolCall("volume_set", {"level": "101"}))
    assert res_vol.ok is False
    assert "exceeds maximum 100" in res_vol.message
    assert len(audio.calls) == 0

    # volume_set -1 refused
    res_vol_neg = orch.execute(ToolCall("volume_set", {"level": "-1"}))
    assert res_vol_neg.ok is False
    assert "below minimum 0" in res_vol_neg.message
    assert len(audio.calls) == 0

    # brightness_set 4 refused (handler never called)
    res_b4 = orch.execute(ToolCall("brightness_set", {"level": "4"}))
    assert res_b4.ok is False
    assert "below minimum 5" in res_b4.message
    assert len(display.calls) == 0

    # brightness_set 0 refused
    res_b0 = orch.execute(ToolCall("brightness_set", {"level": "0"}))
    assert res_b0.ok is False
    assert "below minimum 5" in res_b0.message
    assert len(display.calls) == 0

    # brightness_set 101 refused
    res_b101 = orch.execute(ToolCall("brightness_set", {"level": "101"}))
    assert res_b101.ok is False
    assert "exceeds maximum 100" in res_b101.message
    assert len(display.calls) == 0

    # Natural language phrases with bounds checks
    res_p_vol, _ = orch.handle_text("set volume to 101")
    assert res_p_vol[0].ok is False
    assert "exceeds maximum 100" in res_p_vol[0].message

    res_p_b, _ = orch.handle_text("set brightness to 4%")
    assert res_p_b[0].ok is False
    assert "below minimum 5" in res_p_b[0].message


# =========================================================================
# Phrase Integration & Round-Trip Tests
# =========================================================================

def test_audio_display_phrase_round_trips():
    audio = FakeAudioBackend(volume=40, muted=False)
    display = FakeDisplayBackend(brightness=60)
    reg = Registry()
    settings = Settings("LOCA", "INFO", BrainConfig(), NetworkConfig(True))
    reg.register_agent(CoreAgent(settings=settings, registry=reg))
    reg.register_agent(SystemAgent(audio_backend=audio, display_backend=display, sleep=no_op_sleep))

    parser = RuleParser(reg)

    round_trips = [
        ("set brightness to 70%", "brightness_set", {"level": "70"}),
        ("set volume to 40 percent", "volume_set", {"level": "40"}),
        ("my screen is too bright", "brightness_down", {}),
        ("it is too loud", "volume_down", {}),
        ("i cannot hear anything", "audio_status", {}),
        ("i can not hear anything", "audio_status", {}),
        ("no sound", "audio_status", {}),
        ("volume 80", "volume_set", {"level": "80"}),
        ("volume up by 15", "volume_up", {"amount": "15"}),
        ("volume down by 20", "volume_down", {"amount": "20"}),
        ("mute", "volume_mute", {}),
        ("unmute", "volume_unmute", {}),
        ("brightness", "brightness_get", {}),
        ("brightness 90", "brightness_set", {"level": "90"}),
        ("brightness up by 25", "brightness_up", {"amount": "25"}),
        ("brightness down by 30", "brightness_down", {"amount": "30"}),
        ("brighter", "brightness_up", {}),
        ("dimmer", "brightness_down", {}),
        ("louder", "volume_up", {}),
        ("quieter", "volume_down", {}),
    ]

    for phrase, expected_tool, expected_args in round_trips:
        calls = parser.parse(phrase)
        assert calls is not None, f"Failed to parse phrase '{phrase}'"
        assert len(calls) == 1, f"Expected 1 call for '{phrase}', got {len(calls)}"
        assert calls[0].tool == expected_tool, f"Wrong tool for '{phrase}': {calls[0].tool}"
        assert calls[0].args == expected_args, f"Wrong args for '{phrase}': {calls[0].args}"


def test_rule_parser_self_check_clean_with_all_21_tools():
    reg = Registry()
    settings = Settings("LOCA", "INFO", BrainConfig(), NetworkConfig(True))
    reg.register_agent(CoreAgent(settings=settings, registry=reg))
    reg.register_agent(SystemAgent())
    assert len(reg.tools()) == 21

    parser = RuleParser(reg)
    conflicts = parser.self_check()
    assert conflicts == []


# =========================================================================
# Library Confinement & Banned Functions Audit
# =========================================================================

def test_library_import_confinement():
    root = Path(__file__).resolve().parent.parent
    loca_dir = root / "loca"

    for py_file in loca_dir.rglob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        rel_path = str(py_file.relative_to(root)).replace("\\", "/")

        if "comtypes" in content and rel_path != "loca/agents/audio_backend.py":
            pytest.fail(f"comtypes imported outside audio_backend.py: {rel_path}")
        if "pycaw" in content and rel_path != "loca/agents/audio_backend.py":
            pytest.fail(f"pycaw imported outside audio_backend.py: {rel_path}")
        if "screen_brightness_control" in content and rel_path != "loca/agents/display_backend.py":
            pytest.fail(f"screen_brightness_control imported outside display_backend.py: {rel_path}")
        if "psutil" in content and rel_path not in ("loca/agents/system_agent.py", "loca/agents/network_backend.py"):
            pytest.fail(f"psutil imported outside system_agent.py or network_backend.py: {rel_path}")
        if ("import socket" in content or "from socket import" in content) and rel_path != "loca/agents/network_backend.py":
            pytest.fail(f"socket imported outside network_backend.py: {rel_path}")
        if "urllib" in content and rel_path != "loca/core/llm_client.py":
            pytest.fail(f"urllib imported outside llm_client.py: {rel_path}")
        if "rapidfuzz" in content and rel_path not in ("loca/core/parser.py", "loca/agents/app_index.py", "loca/core/shortlist.py", "loca/core/settings_pages.py"):
            pytest.fail(f"rapidfuzz imported outside parser.py, app_index.py, shortlist.py, and settings_pages.py: {rel_path}")
        if "pythoncom" in content and rel_path != "loca/agents/display_backend.py":
            pytest.fail(f"pythoncom imported outside display_backend.py: {rel_path}")
        if "pywintypes" in content:
            pytest.fail(f"pywintypes found in {rel_path}")
        if "import wmi" in content or "from wmi " in content:
            pytest.fail(f"wmi imported in {rel_path}")
        if "subprocess" in content and rel_path not in ("loca/agents/launcher.py", "loca/agents/action_runner.py"):
            pytest.fail(f"subprocess imported outside launcher.py and action_runner.py: {rel_path}")
        if "uiautomation" in content and rel_path != "loca/agents/gui_backend.py":
            pytest.fail(f"uiautomation imported outside gui_backend.py: {rel_path}")


def test_backend_files_contain_no_banned_functions():
    root = Path(__file__).resolve().parent.parent
    audio_path = root / "loca" / "agents" / "audio_backend.py"
    display_path = root / "loca" / "agents" / "display_backend.py"

    banned = ["subprocess", "os.system", "os.startfile", "eval(", "exec(", "shell=True", "winreg"]

    for path in (audio_path, display_path):
        assert path.exists(), f"Backend file missing: {path}"
        content = path.read_text(encoding="utf-8")
        for term in banned:
            assert term not in content, f"Banned term '{term}' found in {path}"


# =========================================================================
# Real READ-ONLY Smoke Tests (Task 16)
# =========================================================================

def test_real_audio_backend_read_only_smoke():
    """Real read-only smoke test against Windows audio endpoint (no writes)."""
    try:
        from loca.agents.audio_backend import AudioBackend
        backend = AudioBackend()
        vol = backend.get_volume()
        assert isinstance(vol, int)
        assert 0 <= vol <= 100

        muted = backend.get_mute()
        assert isinstance(muted, bool)

        dev_name = backend.device_name()
        assert isinstance(dev_name, str)
        assert len(dev_name) > 0
    except AudioBackendError as e:
        pytest.skip(f"Audio device unavailable on host: {e}")


def test_real_display_backend_read_only_smoke():
    """Real read-only smoke test against Windows laptop panel via WMI (no writes)."""
    try:
        from loca.agents.display_backend import DisplayBackend
        backend = DisplayBackend()
        b = backend.get_brightness()
        assert isinstance(b, int)
        assert 0 <= b <= 100
    except DisplayBackendError as e:
        pytest.skip(f"WMI display brightness unavailable on host: {e}")


# =========================================================================
# COM Lifecycle and Release Order Test (Prompt 5D / 5E Task 2)
# =========================================================================

def test_com_release_and_collection_order(monkeypatch):
    """Verify real DisplayBackend get_brightness and set_brightness call order in worker thread.

    In worker threads:
    - CoInitialize must happen before sbc calls.
    - gc.collect must happen before CoUninitialize.
    - CoUninitialize must be the last COM lifecycle event.
    - All events must execute on the same worker thread.
    Uses monkeypatch to inject fake sbc and pythoncom so no real hardware is read/written.
    """
    import sys
    import types
    import threading
    import loca.agents.display_backend as db_mod
    from loca.agents.display_backend import DisplayBackend

    events = []

    def fake_co_init():
        events.append(("CoInitialize", threading.get_ident()))

    def fake_co_uninit():
        events.append(("CoUninitialize", threading.get_ident()))

    def fake_gc_collect():
        events.append(("gc.collect", threading.get_ident()))

    class FakeWMI:
        @classmethod
        def get_brightness(cls):
            events.append(("sbc_call", threading.get_ident()))
            return [50]

        @classmethod
        def set_brightness(cls, val):
            events.append(("sbc_call", threading.get_ident()))

    fake_sbc = types.ModuleType("screen_brightness_control")
    fake_sbc_windows = types.ModuleType("screen_brightness_control.windows")
    fake_sbc_windows.WMI = FakeWMI
    fake_sbc.windows = fake_sbc_windows

    monkeypatch.setitem(sys.modules, "screen_brightness_control", fake_sbc)
    if db_mod.pythoncom is None:
        fake_pycom = types.ModuleType("pythoncom")
        fake_pycom.CoInitialize = fake_co_init
        fake_pycom.CoUninitialize = fake_co_uninit
        monkeypatch.setattr(db_mod, "pythoncom", fake_pycom)
    else:
        monkeypatch.setattr(db_mod.pythoncom, "CoInitialize", fake_co_init)
        monkeypatch.setattr(db_mod.pythoncom, "CoUninitialize", fake_co_uninit)
    monkeypatch.setattr(db_mod.gc, "collect", fake_gc_collect)

    backend = DisplayBackend()
    worker_tid = []

    def worker():
        worker_tid.append(threading.get_ident())
        b = backend.get_brightness()
        assert b == 50
        backend.set_brightness(50)

    t = threading.Thread(target=worker)
    t.start()
    t.join()

    assert len(worker_tid) == 1
    tid = worker_tid[0]

    get_events = events[:4]
    set_events = events[4:]

    for name, seq in [("get_brightness", get_events), ("set_brightness", set_events)]:
        types_seq = [op for op, _ in seq]
        assert "CoInitialize" in types_seq, f"{name}: CoInitialize missing"
        assert "sbc_call" in types_seq, f"{name}: sbc_call missing"
        assert "gc.collect" in types_seq, f"{name}: gc.collect missing"
        assert "CoUninitialize" in types_seq, f"{name}: CoUninitialize missing"
        assert types_seq.index("CoInitialize") < types_seq.index("sbc_call"), (
            f"{name}: CoInitialize must happen before sbc call"
        )
        assert types_seq.index("gc.collect") < types_seq.index("CoUninitialize"), (
            f"{name}: gc.collect must happen before CoUninitialize"
        )
        assert types_seq[-1] == "CoUninitialize", f"{name}: CoUninitialize must be last"
        assert all(t == tid for _, t in seq), f"{name}: all operations must run on same worker thread"


