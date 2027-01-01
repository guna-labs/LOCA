"""Tests for Prompt 14: release packager, secret scan, screen consent, privacy notice, docs check, and legacy keys."""

import ast
import json
import logging
from pathlib import Path
import zipfile

import pytest

from loca.agents.gui_backend import ControlInfo, ReadWindowResult, WindowInfo
from loca.agents.screen_agent import SCREEN_DISABLED_MESSAGE, ScreenAgent
from loca.core.brain import Brain
from loca.core.llm_client import BrainResult, FakeProvider, ToolCallProposal
from loca.core.orchestrator import Orchestrator
from loca.core.parser import RuleParser
from loca.core.quota import QuotaGuard
from loca.core.registry import Registry
from loca.safety.confirmation import ConfirmationManager
from loca.safety.permissions import PermissionPolicy
from loca.safety.stop import StopFlag
from loca.storage.db import Database
from loca.ui.console import Console
from loca.utils.config import BrainConfig, NetworkConfig, Settings, load_config
from loca.utils.consent import (
    CLOUD_NOTICE_TEXT,
    ConsentStore,
    PRIVACY_SUMMARY_LINES,
    SCREEN_CONSENT_TEXT,
    SCREEN_CONSENT_VERSION,
)
from scripts import check_docs as check_docs_mod
from scripts import make_release as make_release_mod


class _CountingFakeBackend:
    """Fake screen backend counting every window/control read."""

    def __init__(self):
        self.list_calls = 0
        self.read_calls = 0

    def list_windows(self):
        self.list_calls += 1
        return [WindowInfo(title="Settings", process_name="ApplicationFrameHost.exe", window_class="ApplicationFrameWindow", title_visible=True)]

    def read_window(self, title_contains: str, goal: str = ""):
        self.read_calls += 1
        ctrl = ControlInfo(control_type="Button", name="Night light", enabled=True, toggle_state="OFF", ctrl_id=1)
        return ReadWindowResult(
            ok=True,
            window_title="Settings",
            controls=(ctrl,),
            formatted_text="id=1 [Button] Night light (state=OFF)",
            partial=False,
        )


def _make_screen_console_env(tmp_path: Path, *, enabled: bool, consent_store: ConsentStore, clock_box: list[float]):
    be = _CountingFakeBackend()
    prov = FakeProvider(
        responses=[
            BrainResult(ok=True, calls=[ToolCallProposal("use_screen", {"goal": "is night light on?"})], tokens_used=50),
        ],
        answer_responses=[
            BrainResult(ok=True, text='{"action": "report_control", "id": 1}', tokens_used=20),
        ],
    )
    settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(enabled=True, screen_control_enabled=enabled),
        network=NetworkConfig(offline_ok=True),
    )
    sf = StopFlag()
    reg = Registry()
    agent = ScreenAgent(
        settings=settings,
        stop_flag=sf,
        backend=be,
        provider=prov,
        quota_guard=QuotaGuard(usage_file=tmp_path / "u.json", max_calls_per_minute=20),
        online_check_fn=lambda: True,
        consent_store=consent_store,
        step_output_fn=lambda _line: None,
    )
    reg.register_agent(agent)
    brain = Brain(
        registry=reg,
        provider=prov,
        quota_guard=QuotaGuard(usage_file=tmp_path / "u2.json", max_calls_per_minute=20),
        enabled=True,
        examples_file=tmp_path / "ex.jsonl",
        online_check_fn=lambda: True,
    )
    db = Database(tmp_path / "t.db")
    orch = Orchestrator(
        registry=reg,
        parser=RuleParser(reg),
        policy=PermissionPolicy(),
        confirmations=ConfirmationManager(clock=lambda: clock_box[0]),
        history=db,
        stop_flag=sf,
        brain=brain,
    )
    outs: list[str] = []
    con = Console(orch, input_fn=lambda _p: "exit", output_fn=outs.append)
    return con, outs, be, prov, db


def _build_temp_release_tree(base: Path) -> None:
    (base / "loca").mkdir(parents=True)
    (base / "loca" / "__init__.py").write_text("# pkg\n", encoding="utf-8")
    (base / "loca" / "__pycache__").mkdir()
    (base / "loca" / "__pycache__" / "x.cpython-311.pyc").write_bytes(b"pyc")
    (base / "tests").mkdir()
    (base / "tests" / "test_ok.py").write_text("def test_ok(): pass\n", encoding="utf-8")
    (base / "docs").mkdir()
    (base / "docs" / "PRIVACY.md").write_text("# privacy\n", encoding="utf-8")
    (base / "scripts").mkdir()
    (base / "scripts" / "s.py").write_text("# script\n", encoding="utf-8")
    (base / "eval" / "results").mkdir(parents=True)
    (base / "eval" / "eval_set.json").write_text("[]\n", encoding="utf-8")
    (base / "eval" / "results" / "run_1.jsonl").write_text("{}\n", encoding="utf-8")
    (base / "config").mkdir()
    (base / "config" / "settings.example.toml").write_text('app_name = "LOCA"\n', encoding="utf-8")
    (base / "config" / "settings.toml").write_text('app_name = "SECRET"\n', encoding="utf-8")
    (base / "README.md").write_text("# readme\n", encoding="utf-8")
    (base / "requirements.txt").write_text("pytest==8.0.0\n", encoding="utf-8")
    (base / ".env.example").write_text("GROQ_API_KEY=your_key_here\n", encoding="utf-8")
    # Forbidden files that must NEVER enter the archive
    (base / ".env").write_text("GROQ_API_KEY=your_key_here\n", encoding="utf-8")
    (base / ".venv" / "Scripts").mkdir(parents=True)
    (base / ".venv" / "Scripts" / "python.exe").write_bytes(b"exe")
    (base / "data").mkdir()
    (base / "data" / "loca.db").write_bytes(b"db")
    (base / "data" / "brain_examples.jsonl").write_text("{}\n", encoding="utf-8")
    (base / "logs").mkdir()
    (base / "logs" / "loca.log").write_text("log\n", encoding="utf-8")


def test_release_allowlist_excludes_forbidden_and_has_no_banned_calls(tmp_path: Path):
    tree = tmp_path / "proj"
    out_dir = tmp_path / "out"
    _build_temp_release_tree(tree)

    ok, zip_path, meta, findings = make_release_mod.build_release(project_root=tree, output_dir=out_dir, timestamp="20270101_000000Z")
    assert ok is True
    assert findings == []
    assert zip_path is not None and zip_path.exists()
    assert meta["file_count"] > 0

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())

    assert "loca/__init__.py" in names
    assert "eval/eval_set.json" in names
    assert ".env.example" in names
    assert "config/settings.example.toml" in names

    # Forbidden artifacts must be absent
    assert ".env" not in names
    assert not any(n.startswith(".venv/") for n in names)
    assert not any(n.startswith("data/") for n in names)
    assert not any(n.startswith("logs/") for n in names)
    assert not any(n.startswith("eval/results/") for n in names)
    assert not any(n.endswith((".db", ".log", ".jsonl", ".pyc")) for n in names)
    assert "config/settings.toml" not in names

    # Confinement: make_release.py uses no subprocess, os.system, shell=True, eval, exec
    src = Path(make_release_mod.__file__).read_text(encoding="utf-8")
    parsed = ast.parse(src)
    for node in ast.walk(parsed):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name != "subprocess"
        if isinstance(node, ast.ImportFrom):
            assert node.module != "subprocess"
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                assert node.func.id not in ("eval", "exec")
            if isinstance(node.func, ast.Attribute) and node.func.attr == "system":
                raise AssertionError("os.system call forbidden in make_release.py")
            for kw in node.keywords:
                if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                    raise AssertionError("shell=True forbidden in make_release.py")


def test_release_secret_scan_blocks_fake_groq_key_and_env_assignment(tmp_path: Path):
    # 1. Runtime-built fake Groq key inside an allowlisted Python file
    tree1 = tmp_path / "t1"
    out1 = tmp_path / "o1"
    _build_temp_release_tree(tree1)
    fake_groq_val = "gsk_" + "x" * 30
    (tree1 / "loca" / "leak.py").write_text(f"# {fake_groq_val}\n", encoding="utf-8")

    ok1, zip1, _meta1, findings1 = make_release_mod.build_release(project_root=tree1, output_dir=out1, timestamp="20270101_000001Z")
    assert ok1 is False
    assert zip1 is None
    assert not list(out1.glob("*.zip"))
    joined1 = "\n".join(findings1)
    assert "loca/leak.py" in joined1
    assert "groq_key" in joined1
    assert fake_groq_val not in joined1  # Never leak matched text!

    # 2. Non-placeholder GROQ_API_KEY= line inside an allowlisted file
    tree2 = tmp_path / "t2"
    out2 = tmp_path / "o2"
    _build_temp_release_tree(tree2)
    fake_env_val = "abc" + "9" * 24
    (tree2 / "docs" / "oops.txt").write_text(f"GROQ_API_KEY={fake_env_val}\n", encoding="utf-8")

    ok2, zip2, _meta2, findings2 = make_release_mod.build_release(project_root=tree2, output_dir=out2, timestamp="20270101_000002Z")
    assert ok2 is False
    assert zip2 is None
    assert not list(out2.glob("*.zip"))
    joined2 = "\n".join(findings2)
    assert "docs/oops.txt" in joined2
    assert "groq_env_value" in joined2
    assert fake_env_val not in joined2


def test_release_forbidden_env_caught_by_verify_zip(tmp_path: Path):
    """Direct archive verifier rejects a zip containing a literal .env entry."""
    bad_zip = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr(".env", "GROQ_API_KEY=your_key_here\n")
    ok, findings = make_release_mod.verify_release_zip(bad_zip)
    assert ok is False
    assert any(".env" in f for f in findings)


def test_screen_consent_disabled_prompt_grant_deny_timeout_version_and_revoke(tmp_path: Path):
    clock_box = [1000.0]

    # 1. Disabled -> nothing read, no consent prompt, no consent file written
    store_off = ConsentStore(tmp_path / "c_off.json")
    con_off, outs_off, be_off, _p_off, db_off = _make_screen_console_env(tmp_path / "d1", enabled=False, consent_store=store_off, clock_box=clock_box)
    (tmp_path / "d1").mkdir(exist_ok=True)
    con_off.handle_line("look at my screen and tell me if night light is on")
    assert be_off.list_calls == 0
    assert not con_off.orchestrator.has_pending()
    assert any(SCREEN_DISABLED_MESSAGE in o for o in outs_off)
    assert not store_off.has_screen_consent()
    db_off.close()

    # 2. Enabled without consent -> prompt shown, nothing read; "no" denies
    (tmp_path / "d2").mkdir(exist_ok=True)
    store = ConsentStore(tmp_path / "c_on.json")
    con, outs, be, prov, db = _make_screen_console_env(tmp_path / "d2", enabled=True, consent_store=store, clock_box=clock_box)
    con.handle_line("look at my screen and tell me if night light is on")
    assert be.list_calls == 0
    assert con.orchestrator.has_pending() is True
    assert any("read-only" in o.lower() and "blocked apps" in o.lower() for o in outs)

    con.handle_line("no")
    assert be.list_calls == 0
    assert store.has_screen_consent() is False
    assert outs[-1] == "Screen reading consent not granted. Nothing was read."

    # 3. Timeout (>30s) -> nothing read, nothing saved
    prov.responses.append(BrainResult(ok=True, calls=[ToolCallProposal("use_screen", {"goal": "is night light on?"})], tokens_used=50))
    con.handle_line("look at my screen again")
    assert con.orchestrator.has_pending() is True
    clock_box[0] += 31.0
    con.handle_line("yes")
    assert be.list_calls == 0
    assert store.has_screen_consent() is False
    assert outs[-1] == "Screen reading consent expired. Nothing was read."

    # 4. Exact "yes" within 30s -> records consent with version + granted_at UTC and reads window
    prov.responses.append(BrainResult(ok=True, calls=[ToolCallProposal("use_screen", {"goal": "is night light on?"})], tokens_used=50))
    con.handle_line("check night light on screen")
    assert con.orchestrator.has_pending() is True
    con.handle_line("yes")
    assert store.has_screen_consent(SCREEN_CONSENT_VERSION) is True
    saved = json.loads(store.consent_file.read_text(encoding="utf-8"))
    assert saved["screen"]["version"] == SCREEN_CONSENT_VERSION
    assert "granted_at" in saved["screen"]
    assert be.list_calls == 1
    assert be.read_calls == 1
    assert any("Night light: OFF" in o for o in outs)

    # 5. Version mismatch -> asked again!
    saved["screen"]["version"] = SCREEN_CONSENT_VERSION - 1
    store.consent_file.write_text(json.dumps(saved), encoding="utf-8")
    assert store.has_screen_consent() is False
    prov.responses.append(BrainResult(ok=True, calls=[ToolCallProposal("use_screen", {"goal": "is night light on?"})], tokens_used=50))
    con.handle_line("check screen after version bump")
    assert con.orchestrator.has_pending() is True
    assert be.list_calls == 1  # Still 1, did not read!
    con.handle_line("no")

    # 6. Revoke command removes screen entry cleanly
    store.grant_screen_consent()
    assert store.has_screen_consent() is True
    con.handle_line("revoke screen consent")
    assert store.has_screen_consent() is False
    assert outs[-1] == "Screen reading consent revoked."
    con.handle_line("revoke screen consent")
    assert outs[-1] == "No screen reading consent was recorded."
    db.close()


def test_privacy_command_and_one_time_cloud_notice(tmp_path: Path):
    clock_box = [1000.0]
    (tmp_path / "d3").mkdir(exist_ok=True)
    store = ConsentStore(tmp_path / "c_priv.json")
    con, outs, _be, prov, db = _make_screen_console_env(tmp_path / "d3", enabled=False, consent_store=store, clock_box=clock_box)

    # Privacy command prints <= 12 truthful lines
    con.handle_line("privacy")
    assert len(PRIVACY_SUMMARY_LINES) <= 12
    assert outs == list(PRIVACY_SUMMARY_LINES)
    joined = "\n".join(outs).lower()
    assert "groq" in joined
    assert "no automatic redaction" in joined
    assert "revoke screen consent" in joined

    # One-time first-run cloud notice prints once before first cloud call (no yes required)
    outs.clear()
    prov.responses.append(BrainResult(ok=True, text="Hello from fake Groq.", tokens_used=10))
    con.handle_line("hello unknown request one")
    assert store.has_cloud_notice() is True
    assert outs[0] == CLOUD_NOTICE_TEXT

    outs.clear()
    prov.responses.append(BrainResult(ok=True, text="Second reply.", tokens_used=10))
    con.handle_line("hello unknown request two")
    assert CLOUD_NOTICE_TEXT not in outs
    db.close()


def test_check_docs_passes_real_and_fails_on_mismatch(tmp_path: Path):
    ok, errors = check_docs_mod.check_docs()
    assert ok is True, f"check_docs failed: {errors}"
    assert errors == []

    bad_progress = tmp_path / "PROGRESS.md"
    bad_progress.write_text(
        "# LOCA\n\n## Status\n- Tool count: 99\n- Declared count: 12\n- Current snapshot ID: 14\n",
        encoding="utf-8",
    )
    ok_bad, errs_bad = check_docs_mod.check_docs(progress_path=bad_progress, actual_tool_count=63, actual_declared_count=59)
    assert ok_bad is False
    assert len(errs_bad) == 2
    assert f"{bad_progress}:4:" in errs_bad[0]
    assert f"{bad_progress}:5:" in errs_bad[1]


def test_legacy_voice_and_screen_act_keys_load_without_warning(tmp_path: Path, caplog):
    cfg_file = tmp_path / "legacy_both.toml"
    cfg_file.write_text(
        """app_name = "LOCA"
log_level = "INFO"

[brain]
order = ["groq"]
enabled = false
voice_enabled = true
voice_max_seconds = 15
screen_act_enabled = true
screen_act_refuse_words = ["reset"]

[network]
offline_ok = true
""",
        encoding="utf-8",
    )
    with caplog.at_level(logging.WARNING, logger="loca"):
        loaded = load_config(config_path=cfg_file)
    assert loaded.app_name == "LOCA"
    assert not hasattr(loaded.brain, "voice_enabled")
    assert not hasattr(loaded.brain, "screen_act_enabled")
    assert caplog.records == []
