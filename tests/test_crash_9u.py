"""Prompt 9U crash regression, opaque Result.data, all-62-tools, and console safety-net tests (fakes only)."""

import logging
from pathlib import Path
from types import SimpleNamespace
import pytest

from loca.agents.action_agent import ActionAgent
from loca.agents.app_agent import AppAgent
from loca.agents.file_agent import FileAgent, LastResultEntry
from loca.agents.file_search import FileMatch, ScanResult
from loca.agents.network_agent import NetworkAgent
from loca.agents.network_backend import AdapterInfo, SiteCheckResult, WifiInfo
from loca.agents.power_agent import PowerAgent
from loca.agents.system_agent import SystemAgent
from loca.agents.system_windows import SystemWindowsAgent
from loca.agents.trash import TrashItem
from loca.core.brain import Brain
from loca.core.builtin_agent import CoreAgent
from loca.core.llm_client import BrainResult, FakeProvider, ToolCallProposal
from loca.core.models import Agent, Decision, GateDecision, Level, ParamSpec, Result, ToolSpec
from loca.core.orchestrator import Orchestrator
from loca.core.parser import RuleParser
from loca.core.quota import QuotaGuard
from loca.core.registry import Registry
from loca.safety.action_policy import ActionPolicy
from loca.safety.permissions import PermissionPolicy
from loca.safety.stop import StopFlag
from loca.storage.db import Database
from loca.ui.console import Console
from loca.utils.config import BrainConfig, DEFAULT_ANSWER_TOOLS, LaneConfig, NetworkConfig, Settings
from tests.test_action_agent import FakeActionRunner
from tests.test_app_agent import FAKE_START_APPS_JSON
from tests.test_audio_display import FakeAudioBackend, FakeDisplayBackend
from tests.test_system_agent import FakeProcess, FakePsutil


def _make_top_process_orch(
    tmp_path: Path,
    *,
    answer_from_results: bool = True,
    proc_count: int = 2,
    answer_max_output_chars: int = 3000,
    provider: FakeProvider | None = None,
):
    procs = [
        FakeProcess(pid=100 + i, name=f"proc_{i}.exe", cpu=float(20 - i), mem_rss=(200 + i) * 1024 * 1024)
        for i in range(proc_count)
    ]
    fake_psutil = FakePsutil(procs=procs)
    sf = StopFlag()
    reg = Registry()
    settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(
            enabled=True,
            answer_from_results=answer_from_results,
            answer_max_output_chars=answer_max_output_chars,
            answer_tools=DEFAULT_ANSWER_TOOLS,
        ),
        network=NetworkConfig(offline_ok=True),
        provider_keys={"groq": "gsk_fake_key_000"},
    )
    reg.register_agent(CoreAgent(settings=settings, registry=reg, stop_flag=sf))
    reg.register_agent(SystemAgent(stop_flag=sf, psutil_api=fake_psutil, sleep=lambda _s: None))

    prov = provider or FakeProvider(
        responses=[
            BrainResult(
                ok=True,
                calls=[ToolCallProposal("top_processes", {"count": min(10, max(5, proc_count)), "sort": "cpu"})],
                tokens_used=40,
            ),
        ],
        answer_responses=[
            BrainResult(
                ok=True,
                text="No, Microsoft Edge does not appear in the top processes.",
                tokens_used=20,
            ),
        ],
    )
    quota = QuotaGuard(usage_file=tmp_path / "brain_usage.json")
    brain = Brain(
        registry=reg,
        provider=prov,
        quota_guard=quota,
        enabled=True,
        examples_file=tmp_path / "brain_examples.jsonl",
        online_check_fn=lambda: True,
        answer_from_results=answer_from_results,
        answer_max_output_chars=answer_max_output_chars,
    )
    db = Database(tmp_path / "hist.db")
    orch = Orchestrator(
        registry=reg,
        policy=PermissionPolicy(),
        history=db,
        stop_flag=sf,
        parser=RuleParser(reg),
        brain=brain,
    )
    return orch, prov, db


def test_top_processes_is_edge_opened_end_to_end(tmp_path: Path):
    """Drives real SystemAgent (fake psutil) -> Orchestrator -> Brain(answer_from_results=True and False) + details."""
    # 1. answer_from_results=True
    orch_on, prov_on, db_on = _make_top_process_orch(tmp_path / "on", answer_from_results=True, proc_count=2)
    (tmp_path / "on").mkdir(exist_ok=True)
    results, skipped = orch_on.handle_text("is edge opened")
    assert skipped == 0
    assert len(results) == 1
    assert results[0].ok is True
    assert "(AI answer) No, Microsoft Edge does not appear in the top processes." in results[0].message
    assert isinstance(results[0].data, list)
    assert len(results[0].data) == 2
    assert len(results[0].data[0]) == 5  # 5-key dict row untouched
    assert len(prov_on.answer_history) == 1
    db_on.close()

    # 2. answer_from_results=False
    (tmp_path / "off").mkdir(exist_ok=True)
    orch_off, prov_off, db_off = _make_top_process_orch(tmp_path / "off", answer_from_results=False, proc_count=2)
    res_off, skipped_off = orch_off.handle_text("is edge opened")
    assert skipped_off == 0
    assert res_off[0].ok is True
    assert "(AI) I understood: top_processes" in res_off[0].message
    assert "(AI answer)" not in res_off[0].message
    assert isinstance(res_off[0].data, list)
    assert len(res_off[0].data) == 2
    assert len(prov_off.answer_history) == 0
    db_off.close()

    # 3. Console 'details' command STILL shows raw output even when Result.data is a list (>10 lines)
    (tmp_path / "cons").mkdir(exist_ok=True)
    orch_c, _, db_c = _make_top_process_orch(
        tmp_path / "cons",
        answer_from_results=True,
        proc_count=10,
        answer_max_output_chars=180,
    )
    outputs: list[str] = []
    it = iter(["is edge opened", "details", "exit"])
    Console(orch_c, input_fn=lambda _: next(it), output_fn=outputs.append).start()
    assert outputs[0] == "(AI answer) No, Microsoft Edge does not appear in the top processes."
    assert outputs[1] == "(model calls used: 2)"
    assert "Top 10 by CPU:" in outputs[2]
    assert "[truncated]" in outputs[2]
    assert len(outputs[2]) <= 180
    db_c.close()


@pytest.mark.parametrize(
    "sample_data",
    [
        None,
        {},
        {"percent": 42, "existing": True},
        [("a", 1, 2, 3, 4), ("b", 5, 6, 7, 8)],
        [{"name": "edge", "count": 1, "memory_bytes": 100, "memory_gb": 0.1, "cpu_percent": 1.0}],
        ("x", "y", "z"),
        "plain string payload",
        42,
        SimpleNamespace(custom="opaque"),
    ],
)
def test_opaque_result_data_shapes_and_no_mutation(tmp_path: Path, sample_data):
    """Any Result.data shape passes cleanly through 9C callback without coercion or in-place mutation."""
    returned_res = Result(ok=True, message="Raw telemetry output line 1\n" + "\n".join(f"row {i}" for i in range(15)), data=sample_data)

    class _ShapeAgent(Agent):
        def __init__(self):
            super().__init__(name="shape_agent", description="Shape test agent")

        def tools(self):
            return [ToolSpec("cpu_status", "Shape probe tool.", (), Level.SAFE, lambda: returned_res, self.name)]

    sf = StopFlag()
    reg = Registry()
    settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(enabled=True, answer_from_results=True, answer_tools=DEFAULT_ANSWER_TOOLS),
        network=NetworkConfig(offline_ok=True),
        provider_keys={"groq": "gsk_fake_key_000"},
    )
    reg.register_agent(CoreAgent(settings=settings, registry=reg, stop_flag=sf))
    reg.register_agent(_ShapeAgent())
    prov = FakeProvider(
        responses=[BrainResult(ok=True, calls=[ToolCallProposal("cpu_status", {})], tokens_used=20)],
        answer_responses=[BrainResult(ok=True, text="Concise answer.", tokens_used=15)],
    )
    brain = Brain(
        registry=reg,
        provider=prov,
        quota_guard=QuotaGuard(usage_file=tmp_path / "u.json"),
        enabled=True,
        examples_file=tmp_path / "ex.jsonl",
        online_check_fn=lambda: True,
        answer_from_results=True,
    )
    orch = Orchestrator(
        registry=reg,
        policy=PermissionPolicy(),
        history=Database(tmp_path / "d.db"),
        stop_flag=sf,
        parser=RuleParser(reg),
        brain=brain,
    )

    outputs: list[str] = []
    it = iter(["check cpu please", "details", "exit"])
    Console(orch, input_fn=lambda _: next(it), output_fn=outputs.append).start()

    assert outputs[0] == "(AI answer) Concise answer."
    assert outputs[1] == "(model calls used: 2)"
    assert "Raw telemetry output line 1" in outputs[2]
    assert returned_res.message.startswith("Raw telemetry output line 1")
    if isinstance(sample_data, dict):
        assert "raw_output" not in sample_data  # Original dict never mutated in place
    else:
        assert returned_res.data is sample_data

    # Also test custom on_brain_result callback with same non-mutating guarantee
    prov2 = FakeProvider(responses=[BrainResult(ok=True, calls=[ToolCallProposal("cpu_status", {})], tokens_used=20)])
    orch.brain = Brain(
        registry=reg,
        provider=prov2,
        quota_guard=QuotaGuard(usage_file=tmp_path / "u2.json"),
        enabled=True,
        examples_file=tmp_path / "ex2.jsonl",
        online_check_fn=lambda: True,
    )
    orch.on_brain_result = lambda _q, _t, _ok, _raw: "Custom callback answer"
    res_list, _ = orch.handle_text("custom callback probe")
    assert res_list[0].message == "Custom callback answer"
    if isinstance(sample_data, dict):
        assert isinstance(res_list[0].data, dict)
        assert "raw_output" in res_list[0].data
        assert "raw_output" not in sample_data
    else:
        assert res_list[0].data is sample_data
    orch.database.close()


class _FakeTrashManager:
    def __init__(self, tmp_path: Path):
        self.root = tmp_path / "fake_trash"
        self.root.mkdir(parents=True, exist_ok=True)
        self.deleted_file = self.root / "trash_1__doc.txt"
        self.deleted_file.write_text("deleted content", encoding="utf-8")
        self.item = TrashItem(
            id="id1",
            original_path=str(tmp_path / "work" / "doc.txt"),
            trash_name="trash_1__doc.txt",
            size=15,
            mtime_ns=12345,
            deleted_at="2026-12-03T00:00:00",
            status="stored",
            trash_root=self.root,
        )

    def move_to_trash(self, path: Path) -> str:
        return f"Moved {path.name} to trash."

    def list_items(self):
        return [self.item]

    def restore(self, item: TrashItem, to: str | None = None) -> str:
        return f"Restored {item.name}."

    def empty(self, item: TrashItem | None = None, stop_flag=None):
        return 1, 15, []


def _build_all_62_tools_harness(tmp_path: Path):
    work_dir = tmp_path / "work"
    work_dir.mkdir(parents=True, exist_ok=True)
    sample_file = work_dir / "sample.txt"
    sample_file.write_text("hello loca", encoding="utf-8")
    dest_dir = work_dir / "dest"
    dest_dir.mkdir(exist_ok=True)

    sf = StopFlag()
    reg = Registry()
    settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(enabled=True, answer_from_results=True, answer_tools=DEFAULT_ANSWER_TOOLS),
        network=NetworkConfig(offline_ok=True),
        lane=LaneConfig(enabled=True),
        provider_keys={"groq": "gsk_fake_key_000"},
    )

    reg.register_agent(CoreAgent(settings=settings, registry=reg, stop_flag=sf))
    reg.register_agent(
        SystemAgent(
            stop_flag=sf,
            psutil_api=FakePsutil(
                procs=[
                    FakeProcess(pid=201, name="chrome.exe", cpu=10.0, mem_rss=300 * 1024 * 1024),
                    FakeProcess(pid=202, name="Code.exe", cpu=5.0, mem_rss=200 * 1024 * 1024),
                ]
            ),
            sleep=lambda _s: None,
            system_drive="C:",
            audio_backend=FakeAudioBackend(),
            display_backend=FakeDisplayBackend(),
        )
    )
    reg.register_agent(SystemWindowsAgent(launcher_fn=lambda target: f"Opened {target}"))
    reg.register_agent(
        AppAgent(
            launcher_fn=lambda target: f"Launched {target}",
            list_apps_fn=lambda stop_flag=None: FAKE_START_APPS_JSON,
            stop_flag=sf,
            settings=settings,
        )
    )
    reg.register_agent(
        PowerAgent(
            lock_fn=lambda: True,
            suspend_fn=lambda: True,
            launch_wait_fn=lambda *_a, **_k: 0,
        )
    )

    fake_trash = _FakeTrashManager(tmp_path)
    fake_match = FileMatch(path=str(sample_file), size=sample_file.stat().st_size, mtime=sample_file.stat().st_mtime)
    file_agent = FileAgent(
        scanner=lambda **_kw: ScanResult(matches=[fake_match], files_scanned=1, skipped_dirs=0, timed_out=False, duration_ms=1),
        launcher_reveal=lambda _p: None,
        launcher_open=lambda _p: None,
        settings=settings,
        stop_flag=sf,
        trash_manager=fake_trash,
    )
    file_agent._last_results = [LastResultEntry(path=sample_file, size=10, mtime_ns=12345, is_dir=False)]
    file_agent._last_trash_items = [fake_trash.item]
    reg.register_agent(file_agent)

    reg.register_agent(
        NetworkAgent(
            stop_flag=sf,
            internet_status_fn=lambda: ("Online", 15),
            adapters_fn=lambda: [AdapterInfo("Wi-Fi", True, "192.168.1.10", 866, False, "Wi-Fi")],
            wifi_info_fn=lambda **_k: WifiInfo(True, "connected", "TestNet", 90, "5 GHz", "802.11ax"),
            check_site_fn=lambda host: SiteCheckResult(host=host, reachable=True, port=443, latency_ms=20, ip="93.184.216.34"),
        )
    )
    policy = ActionPolicy(project_root=tmp_path / "proj")
    reg.register_agent(ActionAgent(policy=policy, runner=FakeActionRunner(stdout="OK", ok=True), stop_flag=sf))
    from loca.agents.screen_agent import ScreenAgent
    reg.register_agent(ScreenAgent(settings=settings, stop_flag=sf, backend=object()))  # type: ignore[arg-type]

    tool_args = {
        "brightness_set": {"level": 50},
        "check_site": {"host": "example.com"},
        "copy_result": {"n": 1, "to": str(dest_dir)},
        "create_folder": {"where": str(work_dir), "name": "created_sub"},
        "delete_result": {"n": 1},
        "empty_trash": {"n": 1},
        "file_info": {"path": str(sample_file)},
        "find_app": {"app": "Chrome"},
        "find_files": {"where": str(work_dir)},
        "list_folder": {"path": str(work_dir)},
        "move_result": {"n": 1, "to": str(dest_dir)},
        "open_app": {"app": "Chrome"},
        "open_protected_app": {"app": "Command Prompt"},
        "open_result": {"n": 1},
        "open_settings_page": {"page": "personalization"},
        "rename_result": {"n": 1, "new_name": "renamed.txt"},
        "restore_trash_item": {"n": 1, "to": str(dest_dir)},
        "reveal_result": {"n": 1},
        "run_change_action": {"script": "Set-ItemProperty HKCU:\\Software\\Test -Name k -Value 1", "purpose": "test"},
        "run_read_action": {"script": "Get-Date", "purpose": "time"},
        "use_screen": {"goal": "what windows are open"},
        "volume_set": {"level": 40},
        "wait": {"seconds": 1},
    }
    return reg, sf, policy, tool_args


def _discover_tool_names() -> list[str]:
    from loca.__main__ import build_app
    orch, *_ = build_app(
        settings=Settings(app_name="LOCA", log_level="INFO", brain=BrainConfig(), network=NetworkConfig(offline_ok=True)),
        db=None,
    )
    return [t.name for t in orch.registry.tools()]


ALL_REGISTERED_TOOL_NAMES = _discover_tool_names()


@pytest.mark.parametrize("tool_name", ALL_REGISTERED_TOOL_NAMES)
def test_every_registered_tool_real_data_shape_through_brain_and_9c_callback(tmp_path: Path, monkeypatch, tool_name: str):
    """Drives all 63 registered tools using real agents + fake backends through Orchestrator + 9C callback."""
    import time as _time
    monkeypatch.setattr(_time, "sleep", lambda _s: None)
    assert len(ALL_REGISTERED_TOOL_NAMES) == 64
    reg, sf, policy, tool_args = _build_all_62_tools_harness(tmp_path)
    args = tool_args.get(tool_name, {})
    proposed_tool = "run_action" if tool_name in ("run_read_action", "run_change_action") else tool_name

    prov = FakeProvider(
        responses=[BrainResult(ok=True, calls=[ToolCallProposal(proposed_tool, args)], tokens_used=25)],
        answer_responses=[BrainResult(ok=True, text=f"Answer for {tool_name}.", tokens_used=15)],
    )
    brain = Brain(
        registry=reg,
        provider=prov,
        quota_guard=QuotaGuard(usage_file=tmp_path / "quota.json"),
        enabled=True,
        examples_file=tmp_path / "examples.jsonl",
        online_check_fn=lambda: True,
        action_policy=policy,
        lane_enabled=True,
        answer_from_results=True,
        tool_shortlist_enabled=False,
    )

    callback_calls: list[tuple[str, bool]] = []
    # Run with direct answer_from_result first; if tool does not qualify (e.g. non-answer tool), verify callback path too
    orch = Orchestrator(
        registry=reg,
        policy=PermissionPolicy(),
        gate=lambda _spec, _call: GateDecision(Decision.ALLOW, "test-all-tools"),
        history=Database(tmp_path / "hist.db"),
        stop_flag=sf,
        parser=RuleParser(reg),
        brain=brain,
        on_brain_result=lambda q, t, ok, raw: (callback_calls.append((t, ok)), brain.answer_from_result(q, t, ok, raw) or f"(CB) {raw}")[1],
    )

    results, skipped = orch.handle_text(f"trigger tool {tool_name} unmatched phrase")
    assert skipped == 0
    assert len(results) == 1
    if tool_name in ("critical_demo", "ping", "wait"):
        assert results[0].ok is False
        assert f"Unknown tool '{tool_name}'" in results[0].message
        orch.database.close()
        return
    assert callback_calls == [(tool_name, results[0].ok)]
    if tool_name == "top_processes":
        assert isinstance(results[0].data, list)
    orch.database.close()


def test_console_catchall_safety_net_logs_only_to_file_and_cancels_pending(tmp_path: Path, capsys):
    """Console.start catch-all prevents crashes, writes traceback ONLY to loca.log, keeps loop alive, preserves Ctrl+C."""
    sf = StopFlag()
    reg = Registry()
    settings = Settings(app_name="LOCA", log_level="INFO", brain=BrainConfig(), network=NetworkConfig(offline_ok=True))
    reg.register_agent(CoreAgent(settings=settings, registry=reg, stop_flag=sf))
    orch = Orchestrator(
        registry=reg,
        policy=PermissionPolicy(),
        history=Database(tmp_path / "hist.db"),
        stop_flag=sf,
        parser=RuleParser(reg),
    )

    # Track calls to handle_text and prove no retry + pending cancellation + second command works
    seen_inputs: list[str] = []
    critical_spec = ToolSpec("danger_op", "Critical op", (), Level.CRITICAL, lambda: Result(ok=True, message="MUST NOT RUN"), "test")
    orch.confirmations.request(
        tool_spec=critical_spec,
        tool_call=SimpleNamespace(tool="danger_op", args={}, source="direct", raw_text="danger"),
        gate=GateDecision(Decision.CONFIRM, "Need yes"),
    )
    assert orch.has_pending() is True

    orig_handle_text = orch.handle_text

    def flaky_handle_text(txt: str):
        seen_inputs.append(txt)
        if txt == "trigger boom":
            # Also leave a pending confirmation active to prove catch-all cancels it
            orch.confirmations.request(
                tool_spec=critical_spec,
                tool_call=SimpleNamespace(tool="danger_op", args={}, source="direct", raw_text="danger"),
                gate=GateDecision(Decision.CONFIRM, "Need yes"),
            )
            raise RuntimeError("secret-crash-detail-do-not-print")
        if txt == "ctrl c me":
            raise KeyboardInterrupt()
        return orig_handle_text(txt)

    orch.handle_text = flaky_handle_text  # type: ignore[method-assign]

    # Case 1: Unexpected exception in resolve_confirmation cancels pending & stays alive
    # First simulate exception during pending 'yes', then recover cleanly with 'ping', then trigger handle_text crash, Ctrl+C, then 'ping'
    orig_resolve = orch.resolve_confirmation

    def flaky_resolve(reply: str):
        if reply == "yes":
            raise RuntimeError("confirm-resolve-secret-boom")
        return orig_resolve(reply)

    orch.resolve_confirmation = flaky_resolve  # type: ignore[method-assign]

    outputs: list[str] = []
    inputs = iter(["yes", "trigger boom", "ctrl c me", "ping", "exit"])
    Console(orch, input_fn=lambda _: next(inputs), output_fn=outputs.append).start()
    captured = capsys.readouterr()

    # Catch-all printed EXACT plain message twice (once for flaky_resolve, once for flaky_handle_text)
    expected_msg = "Something went wrong and the command may not have completed. Details were written to the log."
    assert outputs.count(expected_msg) == 2
    assert "Stopped by user." in outputs
    assert "pong" in outputs
    assert orch.has_pending() is False
    assert "MUST NOT RUN" not in "\n".join(outputs)

    # No retry occurred for "trigger boom"
    assert seen_inputs.count("trigger boom") == 1

    # No traceback or raw exception text printed to console output or stderr/stdout
    combined_console = "\n".join(outputs) + "\n" + captured.out + "\n" + captured.err
    assert "Traceback (most recent call last)" not in combined_console
    assert "secret-crash-detail-do-not-print" not in combined_console
    assert "confirm-resolve-secret-boom" not in combined_console

    # Full traceback WAS written to isolated loca.log file handler
    file_handlers = [h for h in logging.getLogger("loca").handlers if isinstance(h, logging.FileHandler)]
    assert len(file_handlers) == 1
    log_text = Path(file_handlers[0].baseFilename).read_text(encoding="utf-8")
    assert "Traceback (most recent call last)" in log_text
    assert "RuntimeError: secret-crash-detail-do-not-print" in log_text
    assert "RuntimeError: confirm-resolve-secret-boom" in log_text
    orch.database.close()
