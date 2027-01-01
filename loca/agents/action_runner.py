"""PowerShell execution runner for LOCA's on-the-spot action lane.

Runs validated PowerShell scripts via SystemRoot powershell.exe using
fixed flags, temporary UTF-8-with-BOM script files in data/lane_work, minimal
environment, bounded output, and cooperative timeout/stop tree termination. Built in Prompt 9B.
"""

from dataclasses import dataclass
import locale
import os
from pathlib import Path
import subprocess
import threading
import time
from typing import Any, Callable, Mapping
import uuid

from loca.safety.stop import Cancelled

MAX_OUTPUT_BYTES = 64 * 1024
DEFAULT_TIMEOUT_SECONDS = 30.0
MAX_TIMEOUT_SECONDS = 60.0
SECRET_ENV_SUBSTRINGS = ("KEY", "TOKEN", "SECRET", "PASSWORD")
UTF8_PROLOGUE = (
    "[Console]::InputEncoding = [Console]::OutputEncoding = "
    "$OutputEncoding = [System.Text.Encoding]::UTF8\r\n"
)


def build_script_file_bytes(script: str) -> bytes:
    """Encodes script as UTF-8 with BOM and UTF-8 console prologue for PowerShell -File."""
    normalized = (script or "").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
    full_script = UTF8_PROLOGUE + normalized + "\r\n"
    return b"\xef\xbb\xbf" + full_script.encode("utf-8")


@dataclass(frozen=True)
class ActionRunResult:
    """Result returned by ActionRunner.run()."""

    ok: bool
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int
    truncated: bool = False
    error: str | None = None


def resolve_powershell_path() -> Path:
    """Resolves the absolute path to Windows PowerShell 5.1 under SystemRoot."""
    sys_root = os.environ.get("SystemRoot", r"C:\Windows")
    ps_path = Path(sys_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return ps_path


def build_minimal_env(source_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Copies environment variables excluding any variable whose name contains KEY, TOKEN, SECRET, or PASSWORD."""
    env_in = source_env if source_env is not None else os.environ
    cleaned: dict[str, str] = {}
    for k, v in env_in.items():
        upper_k = k.upper()
        if any(s in upper_k for s in SECRET_ENV_SUBSTRINGS):
            continue
        cleaned[k] = v
    return cleaned


def decode_bytes_defensively(raw: bytes) -> str:
    """Decodes process output defensively trying UTF-8 then OEM/console code page."""
    if not raw:
        return ""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    oem_enc = locale.getpreferredencoding(False) or "cp437"
    return raw.decode(oem_enc, errors="replace")


def _read_stream_capped(stream: Any, bucket: dict[str, Any], limit_bytes: int):
    """Reads up to limit_bytes + 1 from stream to detect truncation without unbounded memory."""
    if stream is None:
        bucket["data"] = b""
        bucket["truncated"] = False
        return
    try:
        chunks: list[bytes] = []
        total = 0
        truncated = False
        while True:
            chunk = stream.read(4096)
            if not chunk:
                break
            if isinstance(chunk, str):
                chunk = chunk.encode("utf-8", errors="replace")
            if total < limit_bytes:
                take = min(len(chunk), limit_bytes - total)
                chunks.append(chunk[:take])
                total += take
                if take < len(chunk):
                    truncated = True
            else:
                truncated = True
        bucket["data"] = b"".join(chunks)
        bucket["truncated"] = truncated
    except Exception:
        bucket["data"] = b""
        bucket["truncated"] = False
    finally:
        try:
            stream.close()
        except Exception:
            pass


def _kill_process_tree(proc: Any, use_taskkill: bool):
    """Terminates the process and its Windows child process tree cleanly."""
    try:
        proc.kill()
    except Exception:
        pass
    if use_taskkill and getattr(proc, "pid", None):
        try:
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creation_flags,
                timeout=3.0,
            )
        except Exception:
            pass


class ActionRunner:
    """Executes PowerShell scripts via stdin with strict isolation and safety limits."""

    def __init__(
        self,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        work_dir: Path | None = None,
        popen_fn: Callable[..., Any] | None = None,
        ps_path_fn: Callable[[], Path] | None = None,
        clock_fn: Callable[[], float] | None = None,
    ):
        clamped_timeout = max(1.0, min(float(timeout_seconds), MAX_TIMEOUT_SECONDS))
        self.timeout_seconds = clamped_timeout
        if work_dir is not None:
            self.work_dir = Path(work_dir)
        else:
            root = Path(__file__).resolve().parent.parent.parent
            self.work_dir = root / "data" / "lane_work"
        self.popen_fn = popen_fn
        self.ps_path_fn = ps_path_fn or resolve_powershell_path
        self.clock_fn = clock_fn or time.monotonic

    def run(self, script: str, stop_flag: Any | None = None) -> ActionRunResult:
        """Runs script via a unique UTF-8-with-BOM temp .ps1 file with fixed PowerShell flags."""
        start_time = self.clock_fn()

        ps_path = self.ps_path_fn()
        if not ps_path.exists():
            return ActionRunResult(
                ok=False,
                exit_code=-1,
                stdout="",
                stderr="",
                duration_ms=0,
                error="Windows PowerShell executable was not found.",
            )

        try:
            self.work_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            return ActionRunResult(
                ok=False,
                exit_code=-1,
                stdout="",
                stderr="",
                duration_ms=0,
                error="Could not prepare action working directory.",
            )

        script_file = self.work_dir / f"loca_run_{uuid.uuid4().hex}.ps1"
        try:
            script_file.write_bytes(build_script_file_bytes(script))
        except Exception:
            return ActionRunResult(
                ok=False,
                exit_code=-1,
                stdout="",
                stderr="",
                duration_ms=0,
                error="Could not prepare action script file.",
            )

        argv = [str(ps_path), "-NoProfile", "-NonInteractive", "-File", str(script_file)]
        minimal_env = build_minimal_env()
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        use_real_popen = self.popen_fn is None
        spawner = self.popen_fn or subprocess.Popen

        try:
            try:
                proc = spawner(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    cwd=str(self.work_dir),
                    env=minimal_env,
                    creationflags=creation_flags,
                )
            except OSError as e:
                if getattr(e, "winerror", None) == 740:
                    msg = "This action needs administrator permission and LOCA never elevates."
                else:
                    msg = "Could not start PowerShell process."
                return ActionRunResult(
                    ok=False,
                    exit_code=-1,
                    stdout="",
                    stderr="",
                    duration_ms=int((self.clock_fn() - start_time) * 1000),
                    error=msg,
                )
            except Exception:
                return ActionRunResult(
                    ok=False,
                    exit_code=-1,
                    stdout="",
                    stderr="",
                    duration_ms=int((self.clock_fn() - start_time) * 1000),
                    error="Could not start PowerShell process.",
                )

            out_bucket: dict[str, Any] = {}
            err_bucket: dict[str, Any] = {}
            t_out = threading.Thread(
                target=_read_stream_capped,
                args=(getattr(proc, "stdout", None), out_bucket, MAX_OUTPUT_BYTES),
                daemon=True,
            )
            t_err = threading.Thread(
                target=_read_stream_capped,
                args=(getattr(proc, "stderr", None), err_bucket, MAX_OUTPUT_BYTES),
                daemon=True,
            )
            t_out.start()
            t_err.start()

            timed_out = False
            stopped = False

            while proc.poll() is None:
                if stop_flag is not None and getattr(stop_flag, "is_set", None) and stop_flag.is_set():
                    stopped = True
                    _kill_process_tree(proc, use_taskkill=use_real_popen)
                    break
                if (self.clock_fn() - start_time) >= self.timeout_seconds:
                    timed_out = True
                    _kill_process_tree(proc, use_taskkill=use_real_popen)
                    break
                time.sleep(0.05)

            t_out.join(timeout=1.0)
            t_err.join(timeout=1.0)
        finally:
            try:
                if script_file.exists():
                    script_file.unlink()
            except OSError:
                pass

        duration_ms = max(0, int((self.clock_fn() - start_time) * 1000))

        if stopped:
            raise Cancelled("Action stopped by user.")

        raw_out = out_bucket.get("data", b"")
        raw_err = err_bucket.get("data", b"")
        out_trunc = bool(out_bucket.get("truncated", False))
        err_trunc = bool(err_bucket.get("truncated", False))

        # Apply combined 64 KB cap across stdout + stderr
        combined_len = len(raw_out) + len(raw_err)
        truncated = out_trunc or err_trunc or (combined_len > MAX_OUTPUT_BYTES)
        if combined_len > MAX_OUTPUT_BYTES:
            keep_out = min(len(raw_out), MAX_OUTPUT_BYTES)
            raw_out = raw_out[:keep_out]
            rem = MAX_OUTPUT_BYTES - keep_out
            raw_err = raw_err[:rem]

        stdout_text = decode_bytes_defensively(raw_out).strip()
        stderr_text = decode_bytes_defensively(raw_err).strip()

        if timed_out:
            return ActionRunResult(
                ok=False,
                exit_code=-1,
                stdout=stdout_text,
                stderr=stderr_text,
                duration_ms=duration_ms,
                truncated=truncated,
                error=f"Action timed out after {int(self.timeout_seconds)} seconds.",
            )

        rc = proc.returncode
        if rc is None:
            rc = -1

        if rc != 0:
            err_line = stderr_text.splitlines()[0].strip() if stderr_text else f"PowerShell exited with code {rc}."
            if len(err_line) > 300:
                err_line = err_line[:297] + "..."
            return ActionRunResult(
                ok=False,
                exit_code=rc,
                stdout=stdout_text,
                stderr=stderr_text,
                duration_ms=duration_ms,
                truncated=truncated,
                error=f"Action failed (exit code {rc}): {err_line}",
            )

        if stderr_text:
            err_line = stderr_text.splitlines()[0].strip()
            if len(err_line) > 300:
                err_line = err_line[:297] + "..."
            return ActionRunResult(
                ok=False,
                exit_code=0,
                stdout=stdout_text,
                stderr=stderr_text,
                duration_ms=duration_ms,
                truncated=truncated,
                error=f"Script wrote to stderr (exit code 0): {err_line}",
            )

        return ActionRunResult(
            ok=True,
            exit_code=0,
            stdout=stdout_text,
            stderr=stderr_text,
            duration_ms=duration_ms,
            truncated=truncated,
        )
