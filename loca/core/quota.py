"""Quota guard and token/call budget management for LOCA AI brain.

Manages sliding-window per-minute limits and persistent per-day limits
stored in data/brain_usage.json with atomic commits and crash recovery.
Built in Prompt 9A.
"""

from collections import deque
from datetime import datetime
import json
import logging
import math
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable, Sequence

logger = logging.getLogger("loca")


class QuotaGuard:
    """Enforces token and call budgets for LLM provider invocations."""

    def __init__(
        self,
        max_calls_per_minute: int = 8,
        max_calls_per_day: int = 150,
        max_tokens_per_minute: int = 7500,
        max_tokens_per_day: int = 190000,
        usage_file: Path | None = None,
        clock_fn: Callable[[], datetime] | None = None,
        mono_fn: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ):
        self.max_calls_per_minute = max_calls_per_minute
        self.max_calls_per_day = max_calls_per_day
        self.max_tokens_per_minute = max_tokens_per_minute
        self.max_tokens_per_day = max_tokens_per_day
        self.sleep_fn = sleep_fn or time.sleep

        if usage_file is not None:
            self.usage_file = Path(usage_file)
        else:
            root = Path(__file__).resolve().parent.parent.parent
            self.usage_file = root / "data" / "brain_usage.json"

        self.clock_fn = clock_fn or (lambda: datetime.now().astimezone())
        self.mono_fn = mono_fn or time.monotonic
        self._lock = threading.Lock()

        # Sliding window for per-minute tracking: deque of (monotonic_timestamp, token_count)
        self._minute_calls: deque[tuple[float, int]] = deque()

        # Day tracking state
        self._current_date: str = ""
        self._calls_today: int = 0
        self._tokens_today: int = 0
        self._last_prompt_tokens: int | None = None

        self._load_usage()

    def _now(self) -> datetime:
        return self.clock_fn()

    def _today_str(self) -> str:
        return self._now().strftime("%Y-%m-%d")

    def _load_usage(self):
        """Loads day usage from file or resets if date rolled over or file corrupt."""
        today = self._today_str()
        self._current_date = today
        self._calls_today = 0
        self._tokens_today = 0

        if not self.usage_file.exists():
            return

        try:
            with open(self.usage_file, "r", encoding="utf-8") as f:
                data = json.load(f)

            if isinstance(data, dict):
                saved_date = data.get("date", "")
                if saved_date == today:
                    self._calls_today = int(data.get("calls_today", 0))
                    self._tokens_today = int(data.get("tokens_today", 0))
                else:
                    # Date rolled over: start fresh today
                    self._save_usage()
            else:
                self._handle_corrupt_file()
        except Exception as e:
            logger.warning("Corrupt or unreadable brain_usage.json: %s", e)
            self._handle_corrupt_file()

    def _handle_corrupt_file(self):
        """Renames corrupt usage file to usage.corrupt-<timestamp>.json and resets."""
        try:
            ts = int(time.time())
            corrupt_path = self.usage_file.parent / f"usage.corrupt-{ts}.json"
            if self.usage_file.exists():
                os.replace(self.usage_file, corrupt_path)
                logger.info("Renamed corrupt usage file to %s", corrupt_path)
        except Exception as e:
            logger.error("Error renaming corrupt usage file: %s", e)

        self._current_date = self._today_str()
        self._calls_today = 0
        self._tokens_today = 0
        self._save_usage()

    def _save_usage(self):
        """Atomically saves current day usage to JSON file."""
        try:
            self.usage_file.parent.mkdir(parents=True, exist_ok=True)
            tmp_file = self.usage_file.parent / f"usage.tmp.{os.getpid()}.{time.time_ns()}"
            payload = {
                "date": self._current_date,
                "calls_today": self._calls_today,
                "tokens_today": self._tokens_today,
            }
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
            os.replace(tmp_file, self.usage_file)
        except Exception as e:
            logger.error("Failed to atomically write brain_usage.json: %s", e)

    def _prune_minute_calls(self, current_mono: float):
        """Removes calls older than 60.0s from sliding window."""
        cutoff = current_mono - 60.0
        while self._minute_calls and self._minute_calls[0][0] < cutoff:
            self._minute_calls.popleft()

    def _check_day_rollover(self):
        """Resets day usage if local date changed."""
        today = self._today_str()
        if self._current_date != today:
            self._current_date = today
            self._calls_today = 0
            self._tokens_today = 0
            self._save_usage()

    @property
    def today_calls(self) -> int:
        with self._lock:
            self._check_day_rollover()
            return self._calls_today

    @property
    def today_tokens(self) -> int:
        with self._lock:
            self._check_day_rollover()
            return self._tokens_today

    def get_minute_call_count(self) -> int:
        with self._lock:
            self._prune_minute_calls(self.mono_fn())
            return len(self._minute_calls)

    def get_minute_token_count(self) -> int:
        with self._lock:
            self._prune_minute_calls(self.mono_fn())
            return sum(tokens for _, tokens in self._minute_calls)

    def get_minute_wait_seconds(self) -> int:
        """Returns seconds until the next call can be made under minute limits, or 0 if now."""
        with self._lock:
            now_mono = self.mono_fn()
            self._prune_minute_calls(now_mono)
            calls_minute = len(self._minute_calls)
            tokens_minute = sum(tokens for _, tokens in self._minute_calls)

            wait_s = 0

            # 1. If call limit is reached
            if calls_minute >= self.max_calls_per_minute and self._minute_calls:
                needed_drop = calls_minute + 1 - self.max_calls_per_minute
                idx = max(0, min(needed_drop - 1, len(self._minute_calls) - 1))
                call_wait = max(1, math.ceil((self._minute_calls[idx][0] + 60.0) - now_mono))
                wait_s = max(wait_s, call_wait)

            # 2. If token limit is reached
            if tokens_minute >= self.max_tokens_per_minute and self._minute_calls:
                dropped = 0
                tok_wait = 1
                for t_mono, tok in self._minute_calls:
                    dropped += tok
                    if (tokens_minute - dropped) < self.max_tokens_per_minute:
                        tok_wait = max(1, math.ceil((t_mono + 60.0) - now_mono))
                        break
                wait_s = max(wait_s, tok_wait)

            return wait_s

    def get_status(self) -> dict[str, int]:
        """Returns current usage counters."""
        with self._lock:
            now_mono = self.mono_fn()
            self._prune_minute_calls(now_mono)
            self._check_day_rollover()
            calls_minute = len(self._minute_calls)
            tokens_minute = sum(tokens for _, tokens in self._minute_calls)
            return {
                "calls_today": self._calls_today,
                "max_calls_today": self.max_calls_per_day,
                "tokens_today": self._tokens_today,
                "max_tokens_today": self.max_tokens_per_day,
                "calls_minute": calls_minute,
                "max_calls_minute": self.max_calls_per_minute,
                "tokens_minute": tokens_minute,
                "max_tokens_minute": self.max_tokens_per_minute,
            }

    def estimate_tokens(*args, **kwargs) -> int:
        """Estimates token count: characters divided by 4 plus 300, calibrated after first call."""
        if args and isinstance(args[0], QuotaGuard):
            self = args[0]
            args = args[1:]
            last_p = getattr(self, "_last_prompt_tokens", None)
        else:
            last_p = kwargs.get("last_prompt_tokens")

        system_instruction = args[0] if len(args) > 0 else kwargs.get("system_instruction", "")
        declarations = args[1] if len(args) > 1 else kwargs.get("declarations", [])
        sentence = args[2] if len(args) > 2 else kwargs.get("sentence", "")
        context = args[3] if len(args) > 3 else kwargs.get("context", None)
        if "last_prompt_tokens" in kwargs:
            last_p = kwargs["last_prompt_tokens"]

        total_chars = len(system_instruction or "") + len(sentence or "")
        try:
            total_chars += len(json.dumps(declarations))
        except Exception:
            total_chars += 4000
        if context:
            try:
                total_chars += len(json.dumps(context))
            except Exception:
                pass
        raw_est = total_chars // 4
        if last_p is not None and last_p > 0:
            prompt_est = int(max(last_p, raw_est / 1.25))
        else:
            prompt_est = raw_est
        return prompt_est + 300

    def can_fit(self, estimated_tokens: int) -> tuple[bool, int, str]:
        """Read-only check whether estimated_tokens fits now without reserving.

        Returns (fits, wait_seconds, message).
        """
        with self._lock:
            now_mono = self.mono_fn()
            self._prune_minute_calls(now_mono)
            self._check_day_rollover()

            calls_minute = len(self._minute_calls)
            tokens_minute = sum(tokens for _, tokens in self._minute_calls)

            if estimated_tokens > self.max_tokens_per_minute:
                return False, 0, "This request is too large for the AI token limit."
            if (tokens_minute + estimated_tokens) > self.max_tokens_per_minute:
                dropped = 0
                wait_mono = now_mono
                for t_mono, tok in self._minute_calls:
                    dropped += tok
                    if (tokens_minute - dropped + estimated_tokens) <= self.max_tokens_per_minute:
                        wait_mono = t_mono
                        break
                wait_s = max(1, math.ceil((wait_mono + 60.0) - now_mono))
                return False, wait_s, f"AI budget used up; retry in {wait_s} s"
            if (calls_minute + 1) > self.max_calls_per_minute:
                needed_drop = calls_minute + 1 - self.max_calls_per_minute
                idx = max(0, min(needed_drop - 1, len(self._minute_calls) - 1))
                wait_mono = self._minute_calls[idx][0] if self._minute_calls else now_mono
                wait_s = max(1, math.ceil((wait_mono + 60.0) - now_mono))
                return False, wait_s, f"AI budget used up; retry in {wait_s} s"
            if (self._tokens_today + estimated_tokens) > self.max_tokens_per_day:
                return False, 0, "AI daily token budget used up; resets at midnight."
            if (self._calls_today + 1) > self.max_calls_per_day:
                return False, 0, "AI daily call budget used up; resets at midnight."
            return True, 0, ""

    def check_and_reserve(self, estimated_tokens: int) -> tuple[bool, str | None]:
        """Validates quota caps; if allowed, reserves count & tokens BEFORE sending."""
        with self._lock:
            now_mono = self.mono_fn()
            self._prune_minute_calls(now_mono)
            self._check_day_rollover()

            calls_minute = len(self._minute_calls)
            tokens_minute = sum(tokens for _, tokens in self._minute_calls)

            # 1. Check if single estimate exceeds minute limit
            if estimated_tokens > self.max_tokens_per_minute:
                return (
                    False,
                    "This request is too large for the AI token limit.",
                )

            # 2. Check minute tokens cap
            if (tokens_minute + estimated_tokens) > self.max_tokens_per_minute:
                dropped = 0
                wait_mono = now_mono
                for t_mono, tok in self._minute_calls:
                    dropped += tok
                    if (tokens_minute - dropped + estimated_tokens) <= self.max_tokens_per_minute:
                        wait_mono = t_mono
                        break
                wait_s = max(1, math.ceil((wait_mono + 60.0) - now_mono))
                if tokens_minute >= self.max_tokens_per_minute:
                    return (
                        False,
                        f"AI minute limit reached ({tokens_minute} of {self.max_tokens_per_minute} tokens in the last minute). Try again in about {wait_s} s. Rules and learned phrases still work.",
                    )
                return (
                    False,
                    f"AI minute budget waiting: the next call is estimated to exceed the limit ({tokens_minute} used of {self.max_tokens_per_minute} tokens in the last minute, next call ~{estimated_tokens}). Try again in about {wait_s} s. Rules and learned phrases still work.",
                )

            # 3. Check minute calls cap
            if (calls_minute + 1) > self.max_calls_per_minute:
                needed_drop = calls_minute + 1 - self.max_calls_per_minute
                idx = max(0, min(needed_drop - 1, len(self._minute_calls) - 1))
                wait_mono = self._minute_calls[idx][0] if self._minute_calls else now_mono
                wait_s = max(1, math.ceil((wait_mono + 60.0) - now_mono))
                return (
                    False,
                    f"AI minute limit reached ({calls_minute} of {self.max_calls_per_minute} calls in the last minute). Try again in about {wait_s} s. Rules and learned phrases still work.",
                )

            # 4. Check day tokens cap
            if (self._tokens_today + estimated_tokens) > self.max_tokens_per_day:
                return (
                    False,
                    f"AI daily limit reached ({self._tokens_today} of {self.max_tokens_per_day} tokens today). It resets at midnight. Rules and learned phrases still work.",
                )

            # 5. Check day calls cap
            if (self._calls_today + 1) > self.max_calls_per_day:
                return (
                    False,
                    f"AI daily limit reached ({self._calls_today} of {self.max_calls_per_day} calls today). It resets at midnight. Rules and learned phrases still work.",
                )

            # Reserve before sending (failed calls still count)
            self._minute_calls.append((now_mono, estimated_tokens))
            self._calls_today += 1
            self._tokens_today += estimated_tokens
            self._save_usage()

            return (True, None)

    def record_actual_usage(
        self,
        actual_tokens: int,
        estimated_tokens: int,
        prompt_tokens: int | None = None,
    ):
        """Replaces the estimated tokens with the actual total_tokens from provider and saves prompt tokens."""
        if actual_tokens <= 0:
            return

        with self._lock:
            if prompt_tokens is not None and prompt_tokens > 0:
                self._last_prompt_tokens = prompt_tokens
            else:
                self._last_prompt_tokens = actual_tokens

            delta = actual_tokens - estimated_tokens
            self._tokens_today = max(0, self._tokens_today + delta)

            if self._minute_calls:
                last_mono, _ = self._minute_calls[-1]
                self._minute_calls[-1] = (last_mono, max(0, actual_tokens))

            self._save_usage()

    def wait_and_reserve(
        self,
        estimated_tokens: int,
        *,
        stop_flag: Any = None,
        output_fn: Callable[[str], None] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        max_wait_seconds: int = 60,
    ) -> tuple[bool, str | None]:
        """Reserves quota; if a minute wait <= max_wait_seconds is needed, waits and retries.

        Raises Cancelled immediately if stop_flag is set during waiting.
        """
        import re as _re
        from loca.safety.stop import Cancelled

        # Never wait for a minute window if the daily cap is already exhausted.
        with self._lock:
            self._check_day_rollover()
            if (self._tokens_today + estimated_tokens) > self.max_tokens_per_day:
                return (
                    False,
                    f"AI daily limit reached ({self._tokens_today} of {self.max_tokens_per_day} tokens today). It resets at midnight. Rules and learned phrases still work.",
                )
            if (self._calls_today + 1) > self.max_calls_per_day:
                return (
                    False,
                    f"AI daily limit reached ({self._calls_today} of {self.max_calls_per_day} calls today). It resets at midnight. Rules and learned phrases still work.",
                )

        allowed, msg = self.check_and_reserve(estimated_tokens)
        if allowed:
            return True, None
        if not msg or "Try again in about " not in msg:
            return False, msg

        m = _re.search(r"Try again in about (\d+) s", msg)
        if not m:
            return False, msg
        wait_needed = int(m.group(1))
        if wait_needed > max_wait_seconds:
            return False, msg

        pauser = sleep_fn or self.sleep_fn
        deadline = self.mono_fn() + float(max_wait_seconds) + 1.0
        emit = output_fn or (lambda _s: None)
        last_printed = -1
        while True:
            if stop_flag is not None and getattr(stop_flag, "is_set", None) and stop_flag.is_set():
                raise Cancelled("Operation stopped by user.")
            remaining = max(0, math.ceil(deadline - self.mono_fn()))
            cur_wait = self.get_minute_wait_seconds()
            display_wait = max(1, min(cur_wait if cur_wait > 0 else wait_needed, remaining if remaining > 0 else wait_needed))
            if display_wait != last_printed:
                emit(f"Waiting {display_wait}s for the AI budget (type stop to cancel)")
                last_printed = display_wait
            if self.mono_fn() > deadline:
                break
            pauser(1.0)
            if stop_flag is not None and getattr(stop_flag, "is_set", None) and stop_flag.is_set():
                raise Cancelled("Operation stopped by user.")
            allowed, msg = self.check_and_reserve(estimated_tokens)
            if allowed:
                return True, None
            if not msg or "Try again in about " not in msg:
                return False, msg
        return False, msg


def build_provider_and_quota(
    settings: Any,
    *,
    usage_file: Path | None = None,
) -> tuple[Any | None, QuotaGuard]:
    """Single shared factory building (provider, QuotaGuard) from Settings for BOTH brain and --agent-demo.

    Reads limits, model, base_url, and key strictly from settings.brain.providers[provider] and settings.provider_keys.
    """
    brain_cfg = getattr(settings, "brain", None)
    provider_name = str(getattr(brain_cfg, "provider", "groq") or "groq").strip().lower()
    providers_map = getattr(brain_cfg, "providers", None) or {}
    prov_cfg = providers_map.get(provider_name) if hasattr(providers_map, "get") else None
    keys_map = getattr(settings, "provider_keys", None) or {}
    api_key_val = keys_map.get(provider_name) if hasattr(keys_map, "get") else None
    timeout_s = float(getattr(brain_cfg, "timeout_seconds", 15.0) or 15.0)

    provider = None
    if prov_cfg is not None:
        from loca.core.llm_client import build_provider

        provider = build_provider(
            provider_name,
            api_key=api_key_val or "",
            model=prov_cfg.model,
            base_url=prov_cfg.base_url,
            timeout_seconds=timeout_s,
        )

    quota_guard = QuotaGuard(
        max_calls_per_minute=prov_cfg.max_calls_per_minute if prov_cfg else 8,
        max_calls_per_day=prov_cfg.max_calls_per_day if prov_cfg else 150,
        max_tokens_per_minute=prov_cfg.max_tokens_per_minute if prov_cfg else 7500,
        max_tokens_per_day=prov_cfg.max_tokens_per_day if prov_cfg else 190000,
        usage_file=usage_file,
    )
    return provider, quota_guard
