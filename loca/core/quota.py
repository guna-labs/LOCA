"""Quota guard and per-model budget management for LOCA AI brain.

Manages sliding-window per-minute limits and persistent per-day limits
stored in data/brain_usage.json with atomic commits and crash recovery.
Upgraded in Prompt 18G with:
- Real Groq Free plan defaults (8/min, 90/day, 7500 tok/min, 190000 tok/day)
- Pre-send reservation release() so unsent calls are never counted
- Whitelisted provider rate-limit header tracking (clamp down only, never raise)
- Per-(provider, model) buckets with ordered fallback & 429 exhaustion handling
- Agent preflight check (>=2 calls left before touching GUI backend)
"""

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
import json
import logging
import math
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Sequence

logger = logging.getLogger("loca")

RATE_LIMIT_HEADER_KEYS: frozenset[str] = frozenset({
    "x-ratelimit-limit-requests",
    "x-ratelimit-remaining-requests",
    "x-ratelimit-reset-requests",
    "x-ratelimit-limit-tokens",
    "x-ratelimit-remaining-tokens",
    "x-ratelimit-reset-tokens",
    "retry-after",
})


def parse_reset_duration_seconds(raw: str | None) -> float | None:
    """Parses Groq reset/retry-after durations like '1m30s', '7.66s', '500ms', '120'."""
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip().lower()
    if not s:
        return None
    try:
        val = float(s)
        if math.isfinite(val) and val >= 0:
            return val
    except ValueError:
        pass
    total = 0.0
    matched = False
    for num_s, unit in re.findall(r"(\d+(?:\.\d+)?)\s*(ms|h|m|s)", s):
        matched = True
        n = float(num_s)
        if unit == "ms":
            total += n / 1000.0
        elif unit == "h":
            total += n * 3600.0
        elif unit == "m":
            total += n * 60.0
        elif unit == "s":
            total += n
    if matched and total >= 0:
        return total
    return None


def _parse_nonneg_int(raw: Any) -> int | None:
    if raw is None:
        return None
    try:
        v = int(str(raw).strip())
        return v if v >= 0 else None
    except Exception:
        return None


@dataclass
class _ModelBucket:
    provider: str
    model: str
    max_calls_per_minute: int
    max_calls_per_day: int
    max_tokens_per_minute: int
    max_tokens_per_day: int
    minute_calls: deque[tuple[float, int]] = field(default_factory=deque)
    calls_today: int = 0
    tokens_today: int = 0
    last_prompt_tokens: int | None = None
    # Provider-reported rate-limit numbers (in memory only, whitelisted headers only)
    provider_limit_requests: int | None = None
    provider_remaining_requests: int | None = None
    provider_reset_requests: str | None = None
    provider_limit_tokens: int | None = None
    provider_remaining_tokens: int | None = None
    provider_reset_tokens: str | None = None
    provider_as_of: str | None = None
    exhausted_until_mono: float = 0.0
    day_exhausted_until_ts: float = 0.0


class QuotaGuard:
    """Enforces per-(provider, model) token and call budgets for LLM invocations."""

    def __init__(
        self,
        max_calls_per_minute: int = 8,
        max_calls_per_day: int = 90,
        max_tokens_per_minute: int = 7500,
        max_tokens_per_day: int = 190000,
        usage_file: Path | None = None,
        clock_fn: Callable[[], datetime] | None = None,
        mono_fn: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        provider_name: str = "groq",
        models: Sequence[str] = (),
        model_limits: dict[str, dict[str, int]] | None = None,
        allow_model_fallback: bool = True,
    ):
        self.max_calls_per_minute = max_calls_per_minute
        self.max_calls_per_day = max_calls_per_day
        self.max_tokens_per_minute = max_tokens_per_minute
        self.max_tokens_per_day = max_tokens_per_day
        self.sleep_fn = sleep_fn or time.sleep
        self.provider_name = (provider_name or "groq").strip().lower()
        self.allow_model_fallback = bool(allow_model_fallback)

        clean_models = [str(m).strip() for m in (models or ()) if str(m).strip()]
        if not clean_models:
            clean_models = ["default"]
        self.models: tuple[str, ...] = tuple(dict.fromkeys(clean_models))
        self.primary_model: str = self.models[0]
        self._model_limits: dict[str, dict[str, int]] = dict(model_limits or {})

        if usage_file is not None:
            self.usage_file = Path(usage_file)
        else:
            root = Path(__file__).resolve().parent.parent.parent
            self.usage_file = root / "data" / "brain_usage.json"

        self.clock_fn = clock_fn or (lambda: datetime.now().astimezone())
        self.mono_fn = mono_fn or time.monotonic
        self._lock = threading.Lock()
        self._current_date: str = ""
        self._buckets: dict[tuple[str, str], _ModelBucket] = {}
        for m in self.models:
            self._buckets[(self.provider_name, m)] = self._new_bucket(m)
        self._load_usage()

    def _new_bucket(self, model: str) -> _ModelBucket:
        ov = self._model_limits.get(model, {})
        return _ModelBucket(
            provider=self.provider_name,
            model=model,
            max_calls_per_minute=int(ov.get("max_calls_per_minute", self.max_calls_per_minute)),
            max_calls_per_day=int(ov.get("max_calls_per_day", self.max_calls_per_day)),
            max_tokens_per_minute=int(ov.get("max_tokens_per_minute", self.max_tokens_per_minute)),
            max_tokens_per_day=int(ov.get("max_tokens_per_day", self.max_tokens_per_day)),
        )

    def _bucket(self, model: str | None = None) -> _ModelBucket:
        m = (model or self.primary_model).strip() or self.primary_model
        key = (self.provider_name, m)
        if key not in self._buckets:
            self._buckets[key] = self._new_bucket(m)
        return self._buckets[key]

    # Backward-compatible primary bucket aliases
    @property
    def _minute_calls(self) -> deque[tuple[float, int]]:
        return self._bucket().minute_calls

    @_minute_calls.setter
    def _minute_calls(self, val: deque[tuple[float, int]]) -> None:
        self._bucket().minute_calls = val

    @property
    def _calls_today(self) -> int:
        return self._bucket().calls_today

    @_calls_today.setter
    def _calls_today(self, val: int) -> None:
        self._bucket().calls_today = int(val)

    @property
    def _tokens_today(self) -> int:
        return self._bucket().tokens_today

    @_tokens_today.setter
    def _tokens_today(self, val: int) -> None:
        self._bucket().tokens_today = int(val)

    @property
    def _last_prompt_tokens(self) -> int | None:
        return self._bucket().last_prompt_tokens

    @_last_prompt_tokens.setter
    def _last_prompt_tokens(self, val: int | None) -> None:
        self._bucket().last_prompt_tokens = val

    def _now(self) -> datetime:
        return self.clock_fn()

    def _today_str(self) -> str:
        return self._now().strftime("%Y-%m-%d")

    def _load_usage(self) -> None:
        """Loads day usage from file or resets if date rolled over or file corrupt."""
        today = self._today_str()
        self._current_date = today
        for b in self._buckets.values():
            b.calls_today = 0
            b.tokens_today = 0

        if not self.usage_file.exists():
            return

        try:
            with open(self.usage_file, "r", encoding="utf-8") as f:
                data = json.load(f)

            if isinstance(data, dict):
                saved_date = data.get("date", "")
                if saved_date == today:
                    pb = self._bucket()
                    pb.calls_today = int(data.get("calls_today", 0))
                    pb.tokens_today = int(data.get("tokens_today", 0))
                    per_model = data.get("models")
                    if isinstance(per_model, dict):
                        for mname, mdata in per_model.items():
                            if isinstance(mdata, dict):
                                b = self._bucket(str(mname))
                                b.calls_today = int(mdata.get("calls_today", b.calls_today))
                                b.tokens_today = int(mdata.get("tokens_today", b.tokens_today))
                else:
                    self._save_usage()
            else:
                self._handle_corrupt_file()
        except Exception as e:
            logger.warning("Corrupt or unreadable brain_usage.json: %s", e)
            self._handle_corrupt_file()

    def _handle_corrupt_file(self) -> None:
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
        for b in self._buckets.values():
            b.calls_today = 0
            b.tokens_today = 0
        self._save_usage()

    def _save_usage(self) -> None:
        """Atomically saves current day usage to JSON file."""
        try:
            self.usage_file.parent.mkdir(parents=True, exist_ok=True)
            tmp_file = self.usage_file.parent / f"usage.tmp.{os.getpid()}.{time.time_ns()}"
            pb = self._bucket()
            payload = {
                "date": self._current_date,
                "calls_today": pb.calls_today,
                "tokens_today": pb.tokens_today,
                "models": {
                    b.model: {"calls_today": b.calls_today, "tokens_today": b.tokens_today}
                    for b in self._buckets.values()
                },
            }
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
            os.replace(tmp_file, self.usage_file)
        except Exception as e:
            logger.error("Failed to atomically write brain_usage.json: %s", e)

    def _prune_minute_calls(self, current_mono: float, bucket: _ModelBucket | None = None) -> None:
        b = bucket or self._bucket()
        cutoff = current_mono - 60.0
        while b.minute_calls and b.minute_calls[0][0] < cutoff:
            b.minute_calls.popleft()

    def _check_day_rollover(self) -> None:
        """Resets day usage if local date changed."""
        today = self._today_str()
        if self._current_date != today:
            self._current_date = today
            for b in self._buckets.values():
                b.calls_today = 0
                b.tokens_today = 0
                b.day_exhausted_until_ts = 0.0
            self._save_usage()

    @property
    def today_calls(self) -> int:
        with self._lock:
            self._check_day_rollover()
            return self._bucket().calls_today

    @property
    def today_tokens(self) -> int:
        with self._lock:
            self._check_day_rollover()
            return self._bucket().tokens_today

    def get_minute_call_count(self, model: str | None = None) -> int:
        with self._lock:
            b = self._bucket(model)
            self._prune_minute_calls(self.mono_fn(), b)
            return len(b.minute_calls)

    def get_minute_token_count(self, model: str | None = None) -> int:
        with self._lock:
            b = self._bucket(model)
            self._prune_minute_calls(self.mono_fn(), b)
            return sum(tokens for _, tokens in b.minute_calls)

    def _bucket_wait_seconds(self, b: _ModelBucket, now_mono: float) -> int:
        self._prune_minute_calls(now_mono, b)
        calls_minute = len(b.minute_calls)
        tokens_minute = sum(tokens for _, tokens in b.minute_calls)
        wait_s = 0
        if b.exhausted_until_mono > now_mono:
            wait_s = max(wait_s, max(1, math.ceil(b.exhausted_until_mono - now_mono)))
        if calls_minute >= b.max_calls_per_minute and b.minute_calls:
            needed_drop = calls_minute + 1 - b.max_calls_per_minute
            idx = max(0, min(needed_drop - 1, len(b.minute_calls) - 1))
            call_wait = max(1, math.ceil((b.minute_calls[idx][0] + 60.0) - now_mono))
            wait_s = max(wait_s, call_wait)
        if tokens_minute >= b.max_tokens_per_minute and b.minute_calls:
            dropped = 0
            tok_wait = 1
            for t_mono, tok in b.minute_calls:
                dropped += tok
                if (tokens_minute - dropped) < b.max_tokens_per_minute:
                    tok_wait = max(1, math.ceil((t_mono + 60.0) - now_mono))
                    break
            wait_s = max(wait_s, tok_wait)
        return wait_s

    def get_minute_wait_seconds(self, model: str | None = None) -> int:
        with self._lock:
            b = self._bucket(model)
            return self._bucket_wait_seconds(b, self.mono_fn())

    def get_status(self, model: str | None = None) -> dict[str, Any]:
        """Returns current usage counters for the primary (or named) model."""
        with self._lock:
            b = self._bucket(model)
            now_mono = self.mono_fn()
            self._prune_minute_calls(now_mono, b)
            self._check_day_rollover()
            calls_minute = len(b.minute_calls)
            tokens_minute = sum(tokens for _, tokens in b.minute_calls)
            return {
                "provider": b.provider,
                "model": b.model,
                "calls_today": b.calls_today,
                "max_calls_today": b.max_calls_per_day,
                "tokens_today": b.tokens_today,
                "max_tokens_today": b.max_tokens_per_day,
                "calls_minute": calls_minute,
                "max_calls_minute": b.max_calls_per_minute,
                "tokens_minute": tokens_minute,
                "max_tokens_minute": b.max_tokens_per_minute,
                "provider_remaining_requests": b.provider_remaining_requests,
                "provider_reset_requests": b.provider_reset_requests,
                "provider_remaining_tokens": b.provider_remaining_tokens,
                "provider_reset_tokens": b.provider_reset_tokens,
                "provider_as_of": b.provider_as_of,
            }

    def get_all_model_statuses(self) -> list[dict[str, Any]]:
        """Returns one status dict per configured model (no quota consumed)."""
        with self._lock:
            now_mono = self.mono_fn()
            self._check_day_rollover()
            out: list[dict[str, Any]] = []
            for m in self.models:
                b = self._bucket(m)
                self._prune_minute_calls(now_mono, b)
                out.append({
                    "provider": b.provider,
                    "model": b.model,
                    "calls_today": b.calls_today,
                    "max_calls_today": b.max_calls_per_day,
                    "tokens_today": b.tokens_today,
                    "max_tokens_today": b.max_tokens_per_day,
                    "calls_minute": len(b.minute_calls),
                    "max_calls_minute": b.max_calls_per_minute,
                    "tokens_minute": sum(tokens for _, tokens in b.minute_calls),
                    "max_tokens_minute": b.max_tokens_per_minute,
                    "provider_remaining_requests": b.provider_remaining_requests,
                    "provider_reset_requests": b.provider_reset_requests,
                    "provider_remaining_tokens": b.provider_remaining_tokens,
                    "provider_reset_tokens": b.provider_reset_tokens,
                    "provider_as_of": b.provider_as_of,
                })
            return out

    def record_provider_headers(
        self,
        headers: dict[str, str] | None,
        *,
        http_status: int | None = None,
        model: str | None = None,
    ) -> None:
        """Applies ONLY whitelisted rate-limit headers (clamp down only; never raises bucket)."""
        with self._lock:
            b = self._bucket(model)
            now_mono = self.mono_fn()
            now_dt = self._now()
            now_ts = now_dt.timestamp()
            clean: dict[str, str] = {}
            if isinstance(headers, dict):
                for k, v in headers.items():
                    kl = str(k).strip().lower()
                    if kl in RATE_LIMIT_HEADER_KEYS and v is not None:
                        vs = str(v).strip()
                        if vs:
                            clean[kl] = vs

            if clean:
                b.provider_as_of = now_dt.strftime("%H:%M:%S")
                lim_req = _parse_nonneg_int(clean.get("x-ratelimit-limit-requests"))
                if lim_req is not None:
                    b.provider_limit_requests = lim_req
                rem_req = _parse_nonneg_int(clean.get("x-ratelimit-remaining-requests"))
                if rem_req is not None:
                    b.provider_remaining_requests = rem_req
                    # CLAMP DOWN ONLY: lower local remaining if provider reports fewer.
                    local_rem_req = b.max_calls_per_day - b.calls_today
                    if rem_req < local_rem_req:
                        b.calls_today = max(b.calls_today, b.max_calls_per_day - rem_req)
                        self._save_usage()
                if "x-ratelimit-reset-requests" in clean:
                    b.provider_reset_requests = clean["x-ratelimit-reset-requests"]

                lim_tok = _parse_nonneg_int(clean.get("x-ratelimit-limit-tokens"))
                if lim_tok is not None:
                    b.provider_limit_tokens = lim_tok
                rem_tok = _parse_nonneg_int(clean.get("x-ratelimit-remaining-tokens"))
                if rem_tok is not None:
                    b.provider_remaining_tokens = rem_tok
                    self._prune_minute_calls(now_mono, b)
                    used_min_tok = sum(t for _, t in b.minute_calls)
                    local_rem_tok = b.max_tokens_per_minute - used_min_tok
                    if rem_tok < local_rem_tok:
                        deficit = local_rem_tok - rem_tok
                        b.minute_calls.append((now_mono, deficit))
                if "x-ratelimit-reset-tokens" in clean:
                    b.provider_reset_tokens = clean["x-ratelimit-reset-tokens"]

            if http_status == 429:
                retry_s = parse_reset_duration_seconds(clean.get("retry-after"))
                reset_tok_s = parse_reset_duration_seconds(clean.get("x-ratelimit-reset-tokens"))
                reset_req_s = parse_reset_duration_seconds(clean.get("x-ratelimit-reset-requests"))
                rem_req_val = _parse_nonneg_int(clean.get("x-ratelimit-remaining-requests"))
                if rem_req_val == 0:
                    dur = reset_req_s or retry_s or 3600.0
                    b.day_exhausted_until_ts = max(b.day_exhausted_until_ts, now_ts + dur)
                else:
                    dur = retry_s or reset_tok_s or float(max(1, self._bucket_wait_seconds(b, now_mono) or 60))
                    b.exhausted_until_mono = max(b.exhausted_until_mono, now_mono + dur)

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

    def _can_bucket_fit(self, b: _ModelBucket, estimated_tokens: int, now_mono: float, now_ts: float) -> tuple[bool, int, str]:
        self._prune_minute_calls(now_mono, b)
        if b.day_exhausted_until_ts > now_ts:
            rst = b.provider_reset_requests or "unknown"
            return False, 0, f"AI daily call budget used up (reset: {rst})."
        if b.exhausted_until_mono > now_mono:
            wait_s = max(1, math.ceil(b.exhausted_until_mono - now_mono))
            return False, wait_s, f"AI budget used up; retry in {wait_s} s"
        calls_minute = len(b.minute_calls)
        tokens_minute = sum(tokens for _, tokens in b.minute_calls)
        if estimated_tokens > b.max_tokens_per_minute:
            return False, 0, "This request is too large for the AI token limit."
        if (tokens_minute + estimated_tokens) > b.max_tokens_per_minute:
            dropped = 0
            wait_mono = now_mono
            for t_mono, tok in b.minute_calls:
                dropped += tok
                if (tokens_minute - dropped + estimated_tokens) <= b.max_tokens_per_minute:
                    wait_mono = t_mono
                    break
            wait_s = max(1, math.ceil((wait_mono + 60.0) - now_mono))
            return False, wait_s, f"AI budget used up; retry in {wait_s} s"
        if (calls_minute + 1) > b.max_calls_per_minute:
            needed_drop = calls_minute + 1 - b.max_calls_per_minute
            idx = max(0, min(needed_drop - 1, len(b.minute_calls) - 1))
            wait_mono = b.minute_calls[idx][0] if b.minute_calls else now_mono
            wait_s = max(1, math.ceil((wait_mono + 60.0) - now_mono))
            return False, wait_s, f"AI budget used up; retry in {wait_s} s"
        if (b.tokens_today + estimated_tokens) > b.max_tokens_per_day:
            rst = b.provider_reset_requests or "midnight"
            return False, 0, f"AI daily token budget used up; resets at {rst}."
        if (b.calls_today + 1) > b.max_calls_per_day:
            rst = b.provider_reset_requests or "midnight"
            return False, 0, f"AI daily call budget used up; resets at {rst}."
        return True, 0, ""

    def can_fit(self, estimated_tokens: int, *, model: str | None = None) -> tuple[bool, int, str]:
        """Read-only check whether estimated_tokens fits now without reserving."""
        with self._lock:
            self._check_day_rollover()
            b = self._bucket(model)
            return self._can_bucket_fit(b, estimated_tokens, self.mono_fn(), self._now().timestamp())

    def select_model(
        self,
        estimated_tokens: int,
        *,
        allow_fallback: bool | None = None,
        exclude_models: Sequence[str] = (),
    ) -> tuple[str | None, bool, str]:
        """Selects the first allowed model that can fit estimated_tokens.

        Returns (model_or_none, switched_from_primary, reason_message).
        """
        eff_fb = self.allow_model_fallback if allow_fallback is None else bool(allow_fallback)
        excluded = {str(m).strip() for m in exclude_models}
        candidates = list(self.models) if eff_fb else [self.primary_model]
        with self._lock:
            self._check_day_rollover()
            now_mono = self.mono_fn()
            now_ts = self._now().timestamp()
            earliest_wait: int | None = None
            last_msg = "AI budget used up."
            for m in candidates:
                if m in excluded:
                    continue
                b = self._bucket(m)
                ok, wait_s, msg = self._can_bucket_fit(b, estimated_tokens, now_mono, now_ts)
                if ok:
                    return m, (m != self.primary_model), ""
                last_msg = msg
                if wait_s > 0:
                    earliest_wait = wait_s if earliest_wait is None else min(earliest_wait, wait_s)
            if earliest_wait is not None:
                return None, False, f"AI budget used up; retry in {earliest_wait} s"
            return None, False, last_msg

    def check_agent_preflight(
        self,
        *,
        min_calls: int = 2,
        min_tokens: int = 500,
        allow_fallback: bool | None = None,
    ) -> tuple[bool, str | None]:
        """Requires >= min_calls calls and min_tokens available for some allowed model."""
        eff_fb = self.allow_model_fallback if allow_fallback is None else bool(allow_fallback)
        candidates = list(self.models) if eff_fb else [self.primary_model]
        with self._lock:
            self._check_day_rollover()
            now_mono = self.mono_fn()
            now_ts = self._now().timestamp()
            best_left = 0
            reset_info = "reset: unknown"
            for m in candidates:
                b = self._bucket(m)
                self._prune_minute_calls(now_mono, b)
                rem_day = max(0, b.max_calls_per_day - b.calls_today)
                if b.day_exhausted_until_ts > now_ts:
                    rem_day = 0
                if b.provider_remaining_requests is not None:
                    rem_day = min(rem_day, b.provider_remaining_requests)
                rem_tok_day = max(0, b.max_tokens_per_day - b.tokens_today)
                if rem_day > best_left:
                    best_left = rem_day
                    reset_info = f"reset: {b.provider_reset_requests}" if b.provider_reset_requests else "reset: unknown"
                if rem_day >= min_calls and rem_tok_day >= min_tokens and b.max_tokens_per_minute >= min_tokens:
                    return True, None
            return False, f"Not enough AI budget for a task: {best_left} calls left today ({reset_info})"

    def check_and_reserve(self, estimated_tokens: int, *, model: str | None = None) -> tuple[bool, str | None]:
        """Validates quota caps; if allowed, reserves count & tokens (call release() if not sent)."""
        with self._lock:
            now_mono = self.mono_fn()
            now_ts = self._now().timestamp()
            self._check_day_rollover()
            b = self._bucket(model)
            self._prune_minute_calls(now_mono, b)

            calls_minute = len(b.minute_calls)
            tokens_minute = sum(tokens for _, tokens in b.minute_calls)

            if b.day_exhausted_until_ts > now_ts:
                rst = b.provider_reset_requests or "unknown"
                return False, f"AI daily limit reached ({b.calls_today} of {b.max_calls_per_day} calls today). Reset: {rst}. Rules and learned phrases still work."

            if b.exhausted_until_mono > now_mono:
                wait_s = max(1, math.ceil(b.exhausted_until_mono - now_mono))
                return False, f"AI minute limit reached (provider 429). Try again in about {wait_s} s. Rules and learned phrases still work."

            if estimated_tokens > b.max_tokens_per_minute:
                return False, "This request is too large for the AI token limit."

            if (tokens_minute + estimated_tokens) > b.max_tokens_per_minute:
                dropped = 0
                wait_mono = now_mono
                for t_mono, tok in b.minute_calls:
                    dropped += tok
                    if (tokens_minute - dropped + estimated_tokens) <= b.max_tokens_per_minute:
                        wait_mono = t_mono
                        break
                wait_s = max(1, math.ceil((wait_mono + 60.0) - now_mono))
                if tokens_minute >= b.max_tokens_per_minute:
                    return False, f"AI minute limit reached ({tokens_minute} of {b.max_tokens_per_minute} tokens in the last minute). Try again in about {wait_s} s. Rules and learned phrases still work."
                return False, f"AI minute budget waiting: the next call is estimated to exceed the limit ({tokens_minute} used of {b.max_tokens_per_minute} tokens in the last minute, next call ~{estimated_tokens}). Try again in about {wait_s} s. Rules and learned phrases still work."

            if (calls_minute + 1) > b.max_calls_per_minute:
                needed_drop = calls_minute + 1 - b.max_calls_per_minute
                idx = max(0, min(needed_drop - 1, len(b.minute_calls) - 1))
                wait_mono = b.minute_calls[idx][0] if b.minute_calls else now_mono
                wait_s = max(1, math.ceil((wait_mono + 60.0) - now_mono))
                return False, f"AI minute limit reached ({calls_minute} of {b.max_calls_per_minute} calls in the last minute). Try again in about {wait_s} s. Rules and learned phrases still work."

            if (b.tokens_today + estimated_tokens) > b.max_tokens_per_day:
                return False, f"AI daily limit reached ({b.tokens_today} of {b.max_tokens_per_day} tokens today). It resets at midnight. Rules and learned phrases still work."

            if (b.calls_today + 1) > b.max_calls_per_day:
                return False, f"AI daily limit reached ({b.calls_today} of {b.max_calls_per_day} calls today). It resets at midnight. Rules and learned phrases still work."

            # Reserve before sending; callers MUST call release() if the HTTP request was not sent.
            b.minute_calls.append((now_mono, estimated_tokens))
            b.calls_today += 1
            b.tokens_today += estimated_tokens
            self._save_usage()
            return True, None

    def release(self, estimated_tokens: int, *, model: str | None = None) -> None:
        """Releases a reservation when a call failed/rejected BEFORE the HTTP request was sent."""
        with self._lock:
            b = self._bucket(model)
            b.calls_today = max(0, b.calls_today - 1)
            b.tokens_today = max(0, b.tokens_today - max(0, int(estimated_tokens)))
            if b.minute_calls:
                b.minute_calls.pop()
            self._save_usage()

    def record_actual_usage(
        self,
        actual_tokens: int,
        estimated_tokens: int,
        prompt_tokens: int | None = None,
        *,
        model: str | None = None,
    ) -> None:
        """Replaces the estimated tokens with the actual total_tokens from provider and saves prompt tokens."""
        if actual_tokens <= 0:
            return
        with self._lock:
            b = self._bucket(model)
            if prompt_tokens is not None and prompt_tokens > 0:
                b.last_prompt_tokens = prompt_tokens
            else:
                b.last_prompt_tokens = actual_tokens

            delta = actual_tokens - estimated_tokens
            b.tokens_today = max(0, b.tokens_today + delta)
            if b.minute_calls:
                last_mono, _ = b.minute_calls[-1]
                b.minute_calls[-1] = (last_mono, max(0, actual_tokens))
            self._save_usage()

    def wait_and_reserve(
        self,
        estimated_tokens: int,
        *,
        stop_flag: Any = None,
        output_fn: Callable[[str], None] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        max_wait_seconds: int = 60,
        model: str | None = None,
    ) -> tuple[bool, str | None]:
        """Reserves quota; if a minute wait <= max_wait_seconds is needed, waits and retries."""
        import re as _re
        from loca.safety.stop import Cancelled

        with self._lock:
            self._check_day_rollover()
            b = self._bucket(model)
            if (b.tokens_today + estimated_tokens) > b.max_tokens_per_day:
                return False, f"AI daily limit reached ({b.tokens_today} of {b.max_tokens_per_day} tokens today). It resets at midnight. Rules and learned phrases still work."
            if (b.calls_today + 1) > b.max_calls_per_day:
                return False, f"AI daily limit reached ({b.calls_today} of {b.max_calls_per_day} calls today). It resets at midnight. Rules and learned phrases still work."

        allowed, msg = self.check_and_reserve(estimated_tokens, model=model)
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
            cur_wait = self.get_minute_wait_seconds(model=model)
            display_wait = max(1, min(cur_wait if cur_wait > 0 else wait_needed, remaining if remaining > 0 else wait_needed))
            if display_wait != last_printed:
                emit(f"Waiting {display_wait}s for the AI budget (type stop to cancel)")
                last_printed = display_wait
            if self.mono_fn() > deadline:
                break
            pauser(1.0)
            if stop_flag is not None and getattr(stop_flag, "is_set", None) and stop_flag.is_set():
                raise Cancelled("Operation stopped by user.")
            allowed, msg = self.check_and_reserve(estimated_tokens, model=model)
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
    """Single shared factory building (provider, QuotaGuard) from Settings for BOTH brain and --agent-demo."""
    brain_cfg = getattr(settings, "brain", None)
    provider_name = str(getattr(brain_cfg, "provider", "groq") or "groq").strip().lower()
    providers_map = getattr(brain_cfg, "providers", None) or {}
    prov_cfg = providers_map.get(provider_name) if hasattr(providers_map, "get") else None
    keys_map = getattr(settings, "provider_keys", None) or {}
    api_key_val = keys_map.get(provider_name) if hasattr(keys_map, "get") else None
    timeout_s = float(getattr(brain_cfg, "timeout_seconds", 15.0) or 15.0)
    allow_fb = bool(getattr(brain_cfg, "allow_model_fallback", True))

    models_list: tuple[str, ...] = ()
    model_limits_map: dict[str, dict[str, int]] = {}
    if prov_cfg is not None:
        raw_models = tuple(getattr(prov_cfg, "models", ()) or ())
        if raw_models:
            models_list = raw_models
        elif getattr(prov_cfg, "model", ""):
            models_list = (str(prov_cfg.model).strip(),)
        model_limits_map = dict(getattr(prov_cfg, "model_limits", {}) or {})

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
        max_calls_per_day=prov_cfg.max_calls_per_day if prov_cfg else 90,
        max_tokens_per_minute=prov_cfg.max_tokens_per_minute if prov_cfg else 7500,
        max_tokens_per_day=prov_cfg.max_tokens_per_day if prov_cfg else 190000,
        usage_file=usage_file,
        provider_name=provider_name,
        models=models_list,
        model_limits=model_limits_map,
        allow_model_fallback=allow_fb,
    )
    return provider, quota_guard
