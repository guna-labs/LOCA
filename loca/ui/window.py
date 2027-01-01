"""Compact tkinter front-end window sharing Console's line-handling pipeline.

tkinter is confined strictly to this module across the codebase.
The window never confirms actions on its own and only passes typed user lines
to the shared FrontEnd contract.
Built in Prompt 10.
"""

import logging
import math
import queue
import threading
import tkinter as tk
from typing import Any, Callable

from loca.ui.console import FrontEnd

MAX_OUTPUT_CHARS = 20_000
MAX_OUTPUT_LINES = 500
STATUS_REFRESH_MS = 5000
BANNER_REFRESH_MS = 500
QUEUE_POLL_MS = 50
DEFAULT_GEOMETRY = "720x460"
PLAIN_ERROR_MESSAGE = (
    "Something went wrong and the command may not have completed. Details were written to the log."
)


def truncate_output_text(text: str, max_chars: int = MAX_OUTPUT_CHARS) -> str:
    """Truncates a single output chunk longer than max_chars with a plain note."""
    if len(text) <= max_chars:
        return text
    note = f"\n[Output truncated to {max_chars:,} characters.]"
    keep = max(0, max_chars - len(note))
    return text[:keep].rstrip() + note


def cap_output_lines(text: str, max_lines: int = MAX_OUTPUT_LINES) -> str:
    """Retains at most the last max_lines lines of text."""
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return "\n".join(lines)
    return "\n".join(lines[-max_lines:])


def _log_message_to_file_only(level: int, message: str, *, exc_info: bool = False) -> None:
    """Logs messages/tracebacks exclusively to file handlers, never console or GUI."""
    loca_logger = logging.getLogger("loca")
    stream_handlers = [
        (h, h.level)
        for h in loca_logger.handlers
        if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
    ]
    for h, _ in stream_handlers:
        h.setLevel(logging.CRITICAL + 1)
    try:
        loca_logger.log(level, message, exc_info=exc_info)
    finally:
        for h, old_level in stream_handlers:
            h.setLevel(old_level)


def _log_exception_to_file_only(message: str) -> None:
    """Logs exception tracebacks exclusively to file handlers, never console or GUI."""
    _log_message_to_file_only(logging.ERROR, message, exc_info=True)


class LocaWindow:
    """Compact tkinter window front end routed through LOCA's shared FrontEnd."""

    def __init__(
        self,
        frontend: FrontEnd,
        *,
        cached_online_fn: Callable[[], bool | None] | None = None,
        status_agent: Any | None = None,
        clock_fn: Callable[[], float] | None = None,
        tk_mod: Any | None = None,
        tray_controller: Any | None = None,
        smoke_seconds: float | None = None,
        start_hidden: bool = False,
        print_fn: Callable[[str], None] = print,
    ):
        self.frontend = frontend
        self._cached_online_fn = cached_online_fn
        self._status_agent = status_agent
        self._tk = tk_mod if tk_mod is not None else tk
        self.tray_controller = tray_controller
        self.smoke_seconds = smoke_seconds
        self.start_hidden = start_hidden
        self._print_fn = print_fn

        confirmations = getattr(frontend.orchestrator, "confirmations", None)
        if clock_fn is not None:
            self._clock = clock_fn
        elif confirmations is not None and hasattr(confirmations, "clock"):
            self._clock = confirmations.clock
        else:
            import time

            self._clock = time.monotonic

        self._ui_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._work_queue: queue.Queue[str | None] = queue.Queue()
        self._worker_thread: threading.Thread | None = None
        self._quitting = False
        self._visible = False
        self._status_sampling = False
        self._last_status_error_time: float = -120.0
        self._lines: list[str] = []

        self.root: Any | None = None
        self._status_label: Any | None = None
        self._banner_label: Any | None = None
        self._output_text: Any | None = None
        self._prompt_label: Any | None = None
        self._entry: Any | None = None
        self._stop_button: Any | None = None

    def emit_output(self, text: str) -> None:
        """Thread-safe callback passed to Console/FrontEnd output_fn."""
        if self._quitting:
            return
        self._ui_queue.put(("output", str(text)))

    def _log_status_error_rate_limited(self, detail: str) -> None:
        """Logs status-strip errors to file log at most once per 60 seconds; never shows in UI."""
        now = float(self._clock())
        if (now - self._last_status_error_time) < 60.0:
            return
        self._last_status_error_time = now
        _log_message_to_file_only(logging.WARNING, f"Status strip read failed: {detail}")

    def collect_status_snapshot(self) -> tuple[dict[str, Any], str]:
        """Collects cached online/brain/token/learned/CPU/RAM status independently of orchestrator/stop/history."""
        orch = self.frontend.orchestrator
        brain = getattr(orch, "brain", None)

        cached_val: bool | None = None
        if self._cached_online_fn is not None:
            try:
                cached_val = self._cached_online_fn()
            except Exception as e:
                self._log_status_error_rate_limited(f"online check: {e}")
                cached_val = None
        online_label = "Online" if cached_val is True else "Offline"

        brain_enabled = bool(getattr(brain, "enabled", False)) if brain is not None else False
        quota = getattr(brain, "quota", None) if brain is not None else None
        today_tokens = int(getattr(quota, "today_tokens", 0) or 0) if quota is not None else 0
        max_tokens = int(getattr(quota, "max_tokens_per_day", 0) or 0) if quota is not None else 0

        learned_total = 0
        if brain is not None:
            if hasattr(brain, "count_all_learned"):
                try:
                    s_cnt, e_cnt = brain.count_all_learned()
                    learned_total = int(s_cnt) + int(e_cnt)
                except Exception as e:
                    self._log_status_error_rate_limited(f"learned count: {e}")
                    learned_total = 0
            elif hasattr(brain, "get_learned_count"):
                try:
                    learned_total = int(brain.get_learned_count())
                except Exception as e:
                    self._log_status_error_rate_limited(f"learned count: {e}")
                    learned_total = 0

        cpu_pct: float | None = None
        ram_pct: float | None = None
        # Strictly use injected independent SystemAgent (stop_flag=None) — never orchestrator/stop_flag/history
        sys_agent = self._status_agent
        if sys_agent is not None:
            try:
                ram_res = sys_agent._handle_ram_status()
                if getattr(ram_res, "ok", False) and isinstance(getattr(ram_res, "data", None), dict):
                    ram_pct = float(ram_res.data["percent"])
                elif not getattr(ram_res, "ok", True):
                    self._log_status_error_rate_limited(f"RAM read returned not ok: {getattr(ram_res, 'message', '')}")
            except Exception as e:
                self._log_status_error_rate_limited(f"RAM read: {e}")
                ram_pct = None
            try:
                cpu_res = sys_agent._handle_cpu_status()
                if getattr(cpu_res, "ok", False) and isinstance(getattr(cpu_res, "data", None), dict):
                    cpu_pct = float(cpu_res.data["percent"])
                elif not getattr(cpu_res, "ok", True):
                    self._log_status_error_rate_limited(f"CPU read returned not ok: {getattr(cpu_res, 'message', '')}")
            except Exception as e:
                self._log_status_error_rate_limited(f"CPU read: {e}")
                cpu_pct = None

        cpu_text = f"{cpu_pct:.0f}%" if cpu_pct is not None else "n/a"
        ram_text = f"{ram_pct:.0f}%" if ram_pct is not None else "n/a"
        brain_text = "ON" if brain_enabled else "OFF"

        summary = (
            f"{online_label} | Brain: {brain_text} | Groq tokens: {today_tokens}/{max_tokens} "
            f"| Learned: {learned_total} | CPU: {cpu_text} | RAM: {ram_text}"
        )
        data = {
            "online": cached_val is True,
            "brain_enabled": brain_enabled,
            "today_tokens": today_tokens,
            "max_tokens_per_day": max_tokens,
            "learned_entries": learned_total,
            "cpu_percent": cpu_pct,
            "ram_percent": ram_pct,
        }
        return data, summary

    def get_confirmation_banner_text(self) -> str:
        """Returns banner text showing remaining confirmation seconds, or empty string if none pending."""
        confirmations = getattr(self.frontend.orchestrator, "confirmations", None)
        pending = confirmations.get_pending() if confirmations is not None else None
        if pending is None:
            return ""
        ttl = float(getattr(confirmations, "ttl_seconds", 30.0))
        elapsed = max(0.0, float(self._clock()) - float(pending.created_at))
        remaining = max(0, int(math.ceil(ttl - elapsed)))
        prompt = self.frontend.get_prompt().strip()
        if remaining <= 0:
            return f"Confirmation expired (0s remaining): {prompt} Submit any text to clear."
        return f"Confirmation pending ({remaining}s remaining): {prompt} Type exact response below."

    def build_ui(self) -> Any:
        """Builds the compact tkinter widgets on the main thread without starting mainloop."""
        root = self._tk.Tk()
        root.title("LOCA")
        root.geometry(DEFAULT_GEOMETRY)
        root.minsize(560, 360)
        root.protocol("WM_DELETE_WINDOW", self.hide)

        status_label = self._tk.Label(
            root,
            text="Ready",
            anchor="w",
            relief="sunken",
            padx=8,
            pady=4,
        )
        status_label.pack(side="bottom", fill="x")

        input_frame = self._tk.Frame(root)
        input_frame.pack(side="bottom", fill="x", padx=8, pady=(4, 6))

        prompt_label = self._tk.Label(input_frame, text=self.frontend.get_prompt())
        prompt_label.pack(side="left", padx=(0, 4))

        entry = self._tk.Entry(input_frame)
        entry.pack(side="left", fill="x", expand=True)
        entry.bind("<Return>", lambda _evt=None: self._submit_from_entry())

        send_button = self._tk.Button(
            input_frame,
            text="Send",
            command=self._submit_from_entry,
        )
        send_button.pack(side="left", padx=(6, 4))

        stop_button = self._tk.Button(
            input_frame,
            text="Stop",
            command=self.stop_current_action,
        )
        stop_button.pack(side="left")

        banner_label = self._tk.Label(
            root,
            text="",
            anchor="w",
            padx=8,
            pady=2,
        )
        banner_label.pack(side="bottom", fill="x")

        output_frame = self._tk.Frame(root)
        output_frame.pack(side="top", fill="both", expand=True, padx=8, pady=(8, 4))

        scrollbar = self._tk.Scrollbar(output_frame)
        scrollbar.pack(side="right", fill="y")

        output_text = self._tk.Text(
            output_frame,
            wrap="word",
            font=("Consolas", 10),
            state="disabled",
            yscrollcommand=scrollbar.set,
        )
        output_text.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=output_text.yview)

        self.root = root
        self._status_label = status_label
        self._banner_label = banner_label
        self._output_text = output_text
        self._prompt_label = prompt_label
        self._entry = entry
        self._stop_button = stop_button

        if self.start_hidden:
            self.hide()
        else:
            self._visible = True
            entry.focus_set()

        self._refresh_status_strip(schedule_next=True)
        self._refresh_banner(schedule_next=True)
        self._poll_ui_queue(schedule_next=True)
        return root

    def _ensure_worker_started(self) -> None:
        if self._worker_thread is not None and self._worker_thread.is_alive():
            return
        self._worker_thread = threading.Thread(
            target=self._worker_loop,
            name="LocaWindowWorker",
            daemon=True,
        )
        self._worker_thread.start()

    def _worker_loop(self) -> None:
        while not self._quitting:
            item = self._work_queue.get()
            if item is None or self._quitting:
                break
            try:
                should_hide = self.frontend.handle_line(item)
            except Exception:
                _log_exception_to_file_only("Unhandled exception in window command worker.")
                try:
                    self.frontend.cancel_pending()
                except Exception:
                    pass
                self._ui_queue.put(("output", PLAIN_ERROR_MESSAGE))
                should_hide = False
            if self._quitting:
                break
            self._ui_queue.put(("prompt", self.frontend.get_prompt()))
            self._ui_queue.put(("status_now", None))
            if should_hide:
                self._ui_queue.put(("hide", None))

    def _submit_from_entry(self) -> None:
        if self._entry is None:
            return
        typed = self._entry.get()
        self._entry.delete(0, "end")
        self.submit_line(typed)

    def submit_line(self, line: str) -> None:
        """Queues one typed line onto the background worker (same FrontEnd as console)."""
        if self._quitting:
            return
        self._ensure_worker_started()
        self._work_queue.put(str(line))

    def stop_current_action(self) -> None:
        """Signals StopFlag through the shared FrontEnd contract."""
        msg = self.frontend.request_stop()
        if msg:
            self.emit_output(msg)

    def show(self) -> None:
        """Shows and focuses the window (thread-safe when called via queue or main thread)."""
        self._visible = True
        if self.root is not None:
            try:
                self.root.deiconify()
                self.root.lift()
                if self._entry is not None:
                    self._entry.focus_set()
            except Exception:
                pass

    def hide(self) -> None:
        """Hides the window to the system tray."""
        self._visible = False
        if self.root is not None:
            try:
                self.root.withdraw()
            except Exception:
                pass

    def request_open_from_tray(self) -> None:
        """Schedules showing the window safely onto the tkinter main thread."""
        self._ui_queue.put(("show", None))

    def request_status_from_tray(self) -> None:
        """Schedules showing status safely onto the tkinter main thread."""
        self._ui_queue.put(("show_status", None))

    def request_quit_from_tray(self) -> None:
        """Schedules full application shutdown cleanly onto the tkinter main thread."""
        self._ui_queue.put(("quit", None))

    def append_output(self, message: str) -> None:
        """Appends message to the output view with 20,000-char truncation and 500-line cap."""
        bounded = truncate_output_text(message, MAX_OUTPUT_CHARS)
        new_lines = bounded.splitlines() if bounded else [""]
        self._lines.extend(new_lines)
        if len(self._lines) > MAX_OUTPUT_LINES:
            self._lines = self._lines[-MAX_OUTPUT_LINES:]

        if self._output_text is not None:
            full_text = "\n".join(self._lines)
            self._output_text.configure(state="normal")
            self._output_text.delete("1.0", "end")
            if full_text:
                self._output_text.insert("1.0", full_text + "\n")
            self._output_text.see("end")
            self._output_text.configure(state="disabled")

    def drain_ui_queue(self) -> None:
        """Processes all queued UI events on the main thread."""
        while True:
            try:
                kind, payload = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "output":
                self.append_output(str(payload))
            elif kind == "prompt":
                if self._prompt_label is not None:
                    self._prompt_label.configure(text=str(payload))
                self._refresh_banner(schedule_next=False)
            elif kind == "status_now":
                self._refresh_status_strip(schedule_next=False)
            elif kind == "status_text":
                if self._status_label is not None:
                    self._status_label.configure(text=str(payload))
            elif kind == "show":
                self.show()
            elif kind == "hide":
                self.hide()
            elif kind == "show_status":
                self._refresh_status_strip(schedule_next=False)
                _, summary = self.collect_status_snapshot()
                self.append_output(summary)
                self.show()
            elif kind == "quit":
                self.quit()
                break

    def _poll_ui_queue(self, schedule_next: bool = True) -> None:
        self.drain_ui_queue()
        if schedule_next and not self._quitting and self.root is not None:
            self.root.after(QUEUE_POLL_MS, lambda: self._poll_ui_queue(True))

    def _refresh_status_strip(self, schedule_next: bool = True) -> None:
        if not self._status_sampling and not self._quitting:
            self._status_sampling = True

            def _bg_sample():
                try:
                    _, summary = self.collect_status_snapshot()
                    if not self._quitting:
                        self._ui_queue.put(("status_text", summary))
                finally:
                    self._status_sampling = False

            threading.Thread(target=_bg_sample, name="LocaStatusSampler", daemon=True).start()
        if schedule_next and not self._quitting and self.root is not None:
            self.root.after(STATUS_REFRESH_MS, lambda: self._refresh_status_strip(True))

    def _refresh_banner(self, schedule_next: bool = True) -> None:
        banner = self.get_confirmation_banner_text()
        if self._banner_label is not None:
            self._banner_label.configure(text=banner)
        if self._prompt_label is not None:
            self._prompt_label.configure(text=self.frontend.get_prompt())
        if schedule_next and not self._quitting and self.root is not None:
            self.root.after(BANNER_REFRESH_MS, lambda: self._refresh_banner(True))

    def quit(self) -> None:
        """Cancels pending confirmations, stops worker (<= 5s), flushes logs, stops tray, destroys UI."""
        if self._quitting:
            return
        self._quitting = True

        try:
            self.frontend.cancel_pending()
        except Exception:
            pass
        try:
            self.frontend.request_stop()
        except Exception:
            pass

        self._work_queue.put(None)
        if self._worker_thread is not None and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=5.0)

        loca_logger = logging.getLogger("loca")
        for handler in list(loca_logger.handlers):
            try:
                handler.flush()
            except Exception:
                pass

        if self.tray_controller is not None:
            try:
                self.tray_controller.stop()
            except Exception:
                pass

        if self.root is not None:
            try:
                self.root.destroy()
            except Exception:
                pass

    def start(self) -> None:
        """Builds the UI, starts tray icon detached (if configured), and runs tkinter mainloop."""
        try:
            root = self.build_ui()
            if self.tray_controller is not None:
                self.tray_controller.start_detached()
            if self.smoke_seconds is not None and self.smoke_seconds > 0:
                root.after(int(self.smoke_seconds * 1000), self.quit)
            root.mainloop()
        except KeyboardInterrupt:
            self.quit()
            self._print_fn("LOCA stopped.")
        finally:
            if not self._quitting:
                self.quit()
