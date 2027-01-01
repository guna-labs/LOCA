"""Unit tests for loca.agents.action_runner (Prompt 9B, fake popen only)."""

import io
from pathlib import Path
import time
import pytest

from loca.agents.action_runner import (
    ActionRunner,
    MAX_OUTPUT_BYTES,
    build_minimal_env,
    decode_bytes_defensively,
)
from loca.safety.stop import Cancelled, StopFlag


class FakeStdin:
    def __init__(self):
        self.written: bytes = b""
        self.closed = False

    def write(self, data: bytes):
        self.written += data

    def flush(self):
        pass

    def close(self):
        self.closed = True


class FakePopenProcess:
    def __init__(
        self,
        stdout_bytes: bytes = b"",
        stderr_bytes: bytes = b"",
        returncode: int = 0,
        polls_before_exit: int = 1,
        pid: int = 4242,
    ):
        self.stdin = FakeStdin()
        self.stdout = io.BytesIO(stdout_bytes)
        self.stderr = io.BytesIO(stderr_bytes)
        self._polls_left = polls_before_exit
        self._rc = returncode
        self.returncode = None
        self.pid = pid
        self.killed = False

    def poll(self):
        if self.killed:
            self.returncode = -9
            return self.returncode
        if self._polls_left > 0:
            self._polls_left -= 1
            return None
        self.returncode = self._rc
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9


def test_action_runner_static_source_no_shell_true_and_exact_argv():
    root = Path(__file__).resolve().parent.parent
    runner_src = (root / "loca" / "agents" / "action_runner.py").read_text(encoding="utf-8")
    assert "shell=True" not in runner_src
    assert '"-NoProfile", "-NonInteractive", "-File"' in runner_src
    assert '"-Command", "-"' not in runner_src
    assert "Bypass" not in runner_src


def test_runner_argv_stdin_cwd_and_minimal_env(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_super_secret")
    monkeypatch.setenv("MY_APP_TOKEN", "tok_123")
    monkeypatch.setenv("DB_PASSWORD", "pw_123")
    monkeypatch.setenv("CLIENT_SECRET", "sec_123")
    monkeypatch.setenv("LOCA_SAFE_VAR", "ok_value")

    fake_ps = tmp_path / "powershell.exe"
    fake_ps.write_text("dummy", encoding="utf-8")
    work_dir = tmp_path / "lane_work"

    captured = {}

    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        script_path = Path(argv[-1])
        captured["file_exists_during_run"] = script_path.exists()
        captured["file_bytes_during_run"] = script_path.read_bytes()
        proc = FakePopenProcess(stdout_bytes=b"hello from ps\r\n", returncode=0)
        captured["proc"] = proc
        return proc

    runner = ActionRunner(
        timeout_seconds=15.0,
        work_dir=work_dir,
        popen_fn=fake_popen,
        ps_path_fn=lambda: fake_ps,
    )
    res = runner.run("Get-Date")

    assert res.ok is True
    assert res.exit_code == 0
    assert res.stdout == "hello from ps"
    argv = captured["argv"]
    assert argv[:4] == [str(fake_ps), "-NoProfile", "-NonInteractive", "-File"]
    script_path = Path(argv[4])
    assert script_path.parent == work_dir
    assert script_path.suffix == ".ps1"
    assert captured["file_exists_during_run"] is True
    assert captured["file_bytes_during_run"].startswith(b"\xef\xbb\xbf")
    assert b"Get-Date" in captured["file_bytes_during_run"]
    assert not script_path.exists()
    assert captured["kwargs"]["cwd"] == str(work_dir)
    assert work_dir.exists()

    env = captured["kwargs"]["env"]
    assert "GROQ_API_KEY" not in env
    assert "MY_APP_TOKEN" not in env
    assert "DB_PASSWORD" not in env
    assert "CLIENT_SECRET" not in env
    assert env["LOCA_SAFE_VAR"] == "ok_value"


def test_runner_timeout_kills_process(tmp_path: Path):
    fake_ps = tmp_path / "powershell.exe"
    fake_ps.write_text("dummy", encoding="utf-8")

    fake_ticks = [0.0, 0.1, 100.0]

    def fake_clock():
        return fake_ticks.pop(0) if len(fake_ticks) > 1 else fake_ticks[-1]

    proc_holder = {}

    def fake_popen(argv, **kwargs):
        p = FakePopenProcess(polls_before_exit=100)
        proc_holder["proc"] = p
        return p

    runner = ActionRunner(
        timeout_seconds=30.0,
        work_dir=tmp_path / "work",
        popen_fn=fake_popen,
        ps_path_fn=lambda: fake_ps,
        clock_fn=fake_clock,
    )
    res = runner.run("Start-Sleep 90")
    assert res.ok is False
    assert proc_holder["proc"].killed is True
    assert "timed out" in res.error.lower()


def test_runner_stop_flag_kills_process_and_raises_cancelled(tmp_path: Path):
    fake_ps = tmp_path / "powershell.exe"
    fake_ps.write_text("dummy", encoding="utf-8")

    stop = StopFlag()
    stop.set()
    proc_holder = {}

    def fake_popen(argv, **kwargs):
        p = FakePopenProcess(polls_before_exit=100)
        proc_holder["proc"] = p
        return p

    runner = ActionRunner(
        timeout_seconds=30.0,
        work_dir=tmp_path / "work",
        popen_fn=fake_popen,
        ps_path_fn=lambda: fake_ps,
    )
    with pytest.raises(Cancelled):
        runner.run("Get-ChildItem", stop_flag=stop)
    assert proc_holder["proc"].killed is True


def test_runner_output_capped_at_64kb_and_defensive_decode(tmp_path: Path):
    fake_ps = tmp_path / "powershell.exe"
    fake_ps.write_text("dummy", encoding="utf-8")

    oversized = b"A" * (MAX_OUTPUT_BYTES + 5000)

    def fake_popen(argv, **kwargs):
        return FakePopenProcess(stdout_bytes=oversized, returncode=0)

    runner = ActionRunner(
        work_dir=tmp_path / "work",
        popen_fn=fake_popen,
        ps_path_fn=lambda: fake_ps,
    )
    res = runner.run("Get-ChildItem")
    assert res.ok is True
    assert res.truncated is True
    assert len(res.stdout.encode("utf-8")) <= MAX_OUTPUT_BYTES

    # Defensive decode on malformed UTF-8 bytes never raises
    decoded = decode_bytes_defensively(b"ok-\xff\xfe-done")
    assert "ok-" in decoded and "-done" in decoded


def test_runner_non_zero_exit_and_elevation_error_no_traceback(tmp_path: Path):
    fake_ps = tmp_path / "powershell.exe"
    fake_ps.write_text("dummy", encoding="utf-8")

    def err_popen(argv, **kwargs):
        return FakePopenProcess(stderr_bytes=b"Item not found\r\nAt line:1 char:1", returncode=1)

    runner = ActionRunner(work_dir=tmp_path / "work", popen_fn=err_popen, ps_path_fn=lambda: fake_ps)
    res = runner.run("Get-Item C:\\missing")
    assert res.ok is False
    assert res.exit_code == 1
    assert "exit code 1" in res.error
    assert "Traceback" not in res.error

    def elev_popen(argv, **kwargs):
        e = OSError("Elevation required")
        e.winerror = 740
        raise e

    runner2 = ActionRunner(work_dir=tmp_path / "work", popen_fn=elev_popen, ps_path_fn=lambda: fake_ps)
    res2 = runner2.run("Get-Date")
    assert res2.ok is False
    assert "never elevates" in res2.error
    assert "Traceback" not in res2.error


def test_timeout_clamped_to_max_60s(tmp_path: Path):
    runner = ActionRunner(timeout_seconds=999.0, work_dir=tmp_path / "work", popen_fn=lambda *a, **k: FakePopenProcess())
    assert runner.timeout_seconds == 60.0


def test_runner_exit_zero_with_stderr_is_treated_as_problem(tmp_path: Path):
    fake_ps = tmp_path / "powershell.exe"
    fake_ps.write_text("dummy", encoding="utf-8")

    def stderr_popen(argv, **kwargs):
        return FakePopenProcess(stdout_bytes=b"partial\n", stderr_bytes=b"Write-Error failure\n", returncode=0)

    runner = ActionRunner(work_dir=tmp_path / "work", popen_fn=stderr_popen, ps_path_fn=lambda: fake_ps)
    res = runner.run("Write-Error 'failure'")
    assert res.ok is False
    assert res.exit_code == 0
    assert "Write-Error failure" in res.stderr
    assert res.stdout == "partial"


def test_runner_multiline_non_ascii_utf8_bom_file_bytes_and_cleanup_on_failure(tmp_path: Path):
    fake_ps = tmp_path / "powershell.exe"
    fake_ps.write_text("dummy", encoding="utf-8")
    work_dir = tmp_path / "work"

    u2011 = "\u2011"
    script = (
        '$content = @"\n'
        f'Rain falls upward, nurturing sky{u2011}flowers.\n'
        '"@\n'
        '$items = @("one", "two")\n'
        'foreach ($i in $items) {\n'
        '    if ($i -eq "two") { Write-Output $content }\n'
        '}'
    )
    seen_files: list[Path] = []
    seen_bytes: list[bytes] = []

    def inspect_popen(argv, **kwargs):
        ps_file = Path(argv[4])
        seen_files.append(ps_file)
        seen_bytes.append(ps_file.read_bytes())
        return FakePopenProcess(
            stdout_bytes=f"Rain falls upward, nurturing sky{u2011}flowers.\r\n".encode("utf-8"),
            returncode=0,
        )

    runner = ActionRunner(work_dir=work_dir, popen_fn=inspect_popen, ps_path_fn=lambda: fake_ps)
    res = runner.run(script)

    assert res.ok is True
    assert u2011 in res.stdout
    raw = seen_bytes[0]
    assert raw.startswith(b"\xef\xbb\xbf")
    text = raw[3:].decode("utf-8")
    assert "[System.Text.Encoding]::UTF8" in text
    normalized_body = script.replace("\n", "\r\n")
    assert normalized_body in text
    assert u2011.encode("utf-8") in raw
    assert not seen_files[0].exists()

    # Temp .ps1 is still cleaned up if popen raises
    def broken_popen(argv, **kwargs):
        seen_files.append(Path(argv[4]))
        raise RuntimeError("spawn fail")

    runner_fail = ActionRunner(work_dir=work_dir, popen_fn=broken_popen, ps_path_fn=lambda: fake_ps)
    res_fail = runner_fail.run("Get-Date")
    assert res_fail.ok is False
    assert not seen_files[-1].exists()
