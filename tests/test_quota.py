"""Unit tests for loca.core.quota (QuotaGuard).

Tests sliding-window minute limits, persistent day limits, midnight rollover,
atomic persistence, corrupt file recovery, and token estimation.
Built in Prompt 9A.
"""

from datetime import datetime, timezone
import json
from pathlib import Path
import time
import pytest

from loca.core.quota import QuotaGuard


def test_token_estimate_formula():
    system = "You are a helpful assistant."
    decls = [{"type": "function", "function": {"name": "ping", "description": "ping"}}]
    sentence = "ping"
    est = QuotaGuard.estimate_tokens(system, decls, sentence)
    expected_chars = len(system) + len(sentence) + len(json.dumps(decls))
    assert est == (expected_chars // 4) + 300


def test_calls_per_minute_sliding_window(tmp_path: Path):
    usage_file = tmp_path / "brain_usage.json"
    guard = QuotaGuard(
        max_calls_per_minute=2,
        max_calls_per_day=10,
        max_tokens_per_minute=6000,
        max_tokens_per_day=10000,
        usage_file=usage_file,
    )

    # 1. First call passes
    ok1, err1 = guard.check_and_reserve(100)
    assert ok1 is True
    assert err1 is None

    # 2. Second call passes
    ok2, err2 = guard.check_and_reserve(100)
    assert ok2 is True
    assert err2 is None

    # 3. Third call within minute window is refused
    ok3, err3 = guard.check_and_reserve(100)
    assert ok3 is False
    assert "AI minute limit reached (2 of 2 calls in the last minute)" in err3
    assert "Try again in about" in err3

    # Fast-forward sliding window
    # Prune old calls by manipulating timestamps
    from collections import deque
    old_time = time.monotonic() - 65.0
    guard._minute_calls = deque([(old_time, 100), (old_time, 100)])

    # 4. Now passes again
    ok4, err4 = guard.check_and_reserve(100)
    assert ok4 is True


def test_tokens_per_minute_sliding_window(tmp_path: Path):
    usage_file = tmp_path / "brain_usage.json"
    guard = QuotaGuard(
        max_calls_per_minute=10,
        max_calls_per_day=50,
        max_tokens_per_minute=1000,
        max_tokens_per_day=10000,
        usage_file=usage_file,
    )

    # 1. 800 tokens passes
    ok1, err1 = guard.check_and_reserve(800)
    assert ok1 is True

    # 2. Another 300 tokens exceeds 1000 limit (800+300=1100 > 1000), but 800 < 1000 -> waiting message
    ok2, err2 = guard.check_and_reserve(300)
    assert ok2 is False
    assert "waiting: the next call is estimated to exceed the limit" in err2
    assert "800 used of 1000" in err2
    assert "Try again in about" in err2


def test_calls_per_day_limit(tmp_path: Path):
    usage_file = tmp_path / "brain_usage.json"
    guard = QuotaGuard(
        max_calls_per_minute=100,
        max_calls_per_day=2,
        max_tokens_per_minute=100000,
        max_tokens_per_day=100000,
        usage_file=usage_file,
    )

    ok1, _ = guard.check_and_reserve(50)
    assert ok1 is True
    ok2, _ = guard.check_and_reserve(50)
    assert ok2 is True

    # 3rd call today refused
    ok3, err3 = guard.check_and_reserve(50)
    assert ok3 is False
    assert "AI daily limit reached (2 of 2 calls today). It resets at midnight." in err3


def test_tokens_per_day_limit(tmp_path: Path):
    usage_file = tmp_path / "brain_usage.json"
    guard = QuotaGuard(
        max_calls_per_minute=100,
        max_calls_per_day=50,
        max_tokens_per_minute=100000,
        max_tokens_per_day=1000,
        usage_file=usage_file,
    )

    ok1, _ = guard.check_and_reserve(900)
    assert ok1 is True

    # Next call exceeds 1000 limit
    ok2, err2 = guard.check_and_reserve(200)
    assert ok2 is False
    assert "AI daily limit reached (900 of 1000 tokens today). It resets at midnight." in err2


def test_pre_reservation_and_actual_token_adjustment(tmp_path: Path):
    usage_file = tmp_path / "brain_usage.json"
    guard = QuotaGuard(
        max_calls_per_minute=10,
        max_calls_per_day=20,
        max_tokens_per_minute=10000,
        max_tokens_per_day=50000,
        usage_file=usage_file,
    )

    # Reserve 1500 estimated tokens
    ok, _ = guard.check_and_reserve(1500)
    assert ok is True
    assert guard.today_calls == 1
    assert guard.today_tokens == 1500

    # Actual usage was 1200 tokens
    guard.record_actual_usage(actual_tokens=1200, estimated_tokens=1500)
    assert guard.today_calls == 1
    assert guard.today_tokens == 1200

    # Even if provider call failed, pre-reserved call count remains 1
    assert guard.today_calls == 1


def test_midnight_rollover(tmp_path: Path):
    usage_file = tmp_path / "brain_usage.json"
    current_dt = datetime(2026, 11, 28, 23, 59, 50)

    guard = QuotaGuard(
        max_calls_per_minute=10,
        max_calls_per_day=2,
        max_tokens_per_minute=10000,
        max_tokens_per_day=10000,
        usage_file=usage_file,
        clock_fn=lambda: current_dt,
    )

    ok1, _ = guard.check_and_reserve(100)
    ok2, _ = guard.check_and_reserve(100)
    assert ok1 and ok2
    # Cap reached on Day 1
    ok3, _ = guard.check_and_reserve(100)
    assert ok3 is False

    # Advance clock across midnight
    current_dt = datetime(2026, 11, 29, 0, 0, 15)

    # Counters must rollover to 0
    assert guard.today_calls == 0
    assert guard.today_tokens == 0

    # New calls allowed on Day 2
    ok_day2, _ = guard.check_and_reserve(100)
    assert ok_day2 is True
    assert guard.today_calls == 1


def test_persistence_survives_app_restart(tmp_path: Path):
    usage_file = tmp_path / "brain_usage.json"
    guard1 = QuotaGuard(usage_file=usage_file)
    guard1.check_and_reserve(450)
    assert guard1.today_calls == 1
    assert guard1.today_tokens == 450

    # Restart app with new QuotaGuard instance pointing to same file
    guard2 = QuotaGuard(usage_file=usage_file)
    assert guard2.today_calls == 1
    assert guard2.today_tokens == 450


def test_corrupt_usage_file_renamed_safely(tmp_path: Path):
    usage_file = tmp_path / "brain_usage.json"
    usage_file.write_text("corrupted invalid json content {{{", encoding="utf-8")

    guard = QuotaGuard(usage_file=usage_file)

    # Initialized cleanly despite corruption
    assert guard.today_calls == 0
    assert guard.today_tokens == 0

    # Corrupt file must have been renamed with timestamp prefix
    corrupt_files = list(tmp_path.glob("usage.corrupt-*.json"))
    assert len(corrupt_files) == 1
    assert "corrupted invalid json" in corrupt_files[0].read_text(encoding="utf-8")


def test_request_too_large_message(tmp_path: Path):
    usage_file = tmp_path / "brain_usage.json"
    guard = QuotaGuard(
        max_tokens_per_minute=7000,
        usage_file=usage_file,
    )
    ok, err = guard.check_and_reserve(7001)
    assert ok is False
    assert err == "This request is too large for the AI token limit."
    assert guard.today_calls == 0
    assert guard.today_tokens == 0


def test_each_limit_type_message_and_wait_with_fake_clock(tmp_path: Path):
    usage_file = tmp_path / "brain_usage.json"
    fake_mono = 1000.0

    def get_mono():
        return fake_mono

    guard = QuotaGuard(
        max_calls_per_minute=2,
        max_calls_per_day=5,
        max_tokens_per_minute=7000,
        max_tokens_per_day=50000,
        usage_file=usage_file,
        mono_fn=get_mono,
    )

    # 1. Minute tokens limit: call 1 at 1000.0 (2638 tokens), call 2 at 1020.0 (2638 tokens)
    ok1, _ = guard.check_and_reserve(2638)
    assert ok1 is True

    fake_mono = 1020.0
    ok2, _ = guard.check_and_reserve(2638)
    assert ok2 is True

    # Call 3 at 1020.0 with 2638 tokens: total tokens in min = 5276 + 2638 = 7914 > 7000 (5276 < 7000).
    # Earliest call is at 1000.0, expires at 1060.0. Wait = ceil(1060 - 1020) = 40 s.
    ok3, err3 = guard.check_and_reserve(2638)
    assert ok3 is False
    assert err3 == "AI minute budget waiting: the next call is estimated to exceed the limit (5276 used of 7000 tokens in the last minute, next call ~2638). Try again in about 40 s. Rules and learned phrases still work."

    # 2. Minute calls limit with smaller tokens:
    guard2 = QuotaGuard(
        max_calls_per_minute=2,
        max_calls_per_day=10,
        max_tokens_per_minute=7000,
        max_tokens_per_day=50000,
        usage_file=tmp_path / "u2.json",
        mono_fn=get_mono,
    )
    fake_mono = 1000.0
    guard2.check_and_reserve(100)
    fake_mono = 1025.0
    guard2.check_and_reserve(100)
    # Third call has tokens 200 + 100 = 300 <= 7000, but calls 2 + 1 = 3 > 2.
    # Earliest call at 1000.0 expires at 1060.0. Wait = ceil(1060 - 1025) = 35 s.
    ok_call, err_call = guard2.check_and_reserve(100)
    assert ok_call is False
    assert err_call == "AI minute limit reached (2 of 2 calls in the last minute). Try again in about 35 s. Rules and learned phrases still work."

    # 3. Daily call limit message
    guard_day_call = QuotaGuard(
        max_calls_per_minute=100,
        max_calls_per_day=2,
        max_tokens_per_minute=100000,
        max_tokens_per_day=100000,
        usage_file=tmp_path / "u3.json",
    )
    guard_day_call.check_and_reserve(50)
    guard_day_call.check_and_reserve(50)
    ok_dc, err_dc = guard_day_call.check_and_reserve(50)
    assert ok_dc is False
    assert err_dc == "AI daily limit reached (2 of 2 calls today). It resets at midnight. Rules and learned phrases still work."

    # 4. Daily token limit message
    guard_day_tok = QuotaGuard(
        max_calls_per_minute=100,
        max_calls_per_day=50,
        max_tokens_per_minute=100000,
        max_tokens_per_day=1000,
        usage_file=tmp_path / "u4.json",
    )
    guard_day_tok.check_and_reserve(900)
    ok_dt, err_dt = guard_day_tok.check_and_reserve(200)
    assert ok_dt is False
    assert err_dt == "AI daily limit reached (900 of 1000 tokens today). It resets at midnight. Rules and learned phrases still work."


def test_third_call_in_one_minute_waits_and_goes_through_after_wait(tmp_path: Path):
    usage_file = tmp_path / "brain_usage.json"
    fake_mono = 100.0

    def get_mono():
        return fake_mono

    guard = QuotaGuard(
        max_calls_per_minute=5,
        max_calls_per_day=30,
        max_tokens_per_minute=7000,
        max_tokens_per_day=150000,
        usage_file=usage_file,
        mono_fn=get_mono,
    )

    # Call 1 at t=100 (2640 tokens)
    ok1, _ = guard.check_and_reserve(2640)
    assert ok1 is True

    # Call 2 at t=120 (2640 tokens)
    fake_mono = 120.0
    ok2, _ = guard.check_and_reserve(2640)
    assert ok2 is True

    # Call 3 at t=130 (2640 tokens): 5280 + 2640 = 7920 > 7000. Wait = ceil(160 - 130) = 30s.
    fake_mono = 130.0
    ok3, err3 = guard.check_and_reserve(2640)
    assert ok3 is False
    assert "Try again in about 30 s" in err3

    # Fast forward fake clock past call 1 expiration (t=160.1)
    fake_mono = 160.1
    ok3_retry, err3_retry = guard.check_and_reserve(2640)
    assert ok3_retry is True
    assert err3_retry is None


def test_blocked_attempt_does_not_change_counters(tmp_path: Path):
    usage_file = tmp_path / "brain_usage.json"
    guard = QuotaGuard(
        max_calls_per_minute=2,
        max_calls_per_day=2,
        max_tokens_per_minute=1000,
        max_tokens_per_day=2000,
        usage_file=usage_file,
    )
    guard.check_and_reserve(500)
    guard.check_and_reserve(400)
    assert guard.today_calls == 2
    assert guard.today_tokens == 900

    # Blocked by minute tokens
    ok, _ = guard.check_and_reserve(200)
    assert ok is False
    assert guard.today_calls == 2
    assert guard.today_tokens == 900
    assert guard.get_minute_call_count() == 2
    assert guard.get_minute_token_count() == 900


def test_calibrated_estimate_and_two_calls_fit_under_7000(tmp_path: Path):
    usage_file = tmp_path / "brain_usage.json"
    fake_mono = 50.0

    guard = QuotaGuard(
        max_calls_per_minute=5,
        max_calls_per_day=30,
        max_tokens_per_minute=7000,
        max_tokens_per_day=150000,
        usage_file=usage_file,
        mono_fn=lambda: fake_mono,
    )

    # Initial call with estimate 4751
    ok1, _ = guard.check_and_reserve(4751)
    assert ok1 is True
    # Real cost recorded is 2640 (prompt tokens 2340 + 300 response)
    guard.record_actual_usage(actual_tokens=2640, estimated_tokens=4751, prompt_tokens=2340)

    # Next call: estimate calibrated using max(2340, raw_est/1.25) + 300 = 2340 + 300 = 2640
    calibrated_est = guard.estimate_tokens("sys", [{"name": "tool"}], "sentence")
    # Under calibrated estimate (2640 tokens), call 2 fits under 7000: 2640 + 2640 = 5280 <= 7000
    ok2, err2 = guard.check_and_reserve(calibrated_est)
    assert ok2 is True
    guard.record_actual_usage(actual_tokens=2640, estimated_tokens=calibrated_est, prompt_tokens=2340)

    # Call 3: minute usage is now 5280. 5280 + 2640 = 7920 > 7000. Must wait!
    ok3, err3 = guard.check_and_reserve(calibrated_est)
    assert ok3 is False
    assert "waiting: the next call is estimated to exceed the limit (5280 used of 7000 tokens in the last minute" in err3

    # Realistic 17,805-char declarations case:
    # Uncalibrated est1 = (17805 // 4) + 300 = 4451 + 300 = 4751.
    # Call 1 real cost = 2640 (prompt=2340). Next estimate = max(2340, 4451 / 1.25) + 300 = 3560 + 300 = 3860.
    # Call 2 fits under 7000: 2640 + 3860 = 6500 <= 7000 -> ALLOWED!
    # Call 3 after second real cost 2640 (minute=5280): 5280 + 3860 = 9140 > 7000 -> BLOCKED with wait!
    guard_real = QuotaGuard(
        max_calls_per_minute=5,
        max_calls_per_day=30,
        max_tokens_per_minute=7000,
        max_tokens_per_day=150000,
        usage_file=tmp_path / "brain_usage_realistic.json",
        mono_fn=lambda: fake_mono,
    )
    big_decl = [{"d": "x" * 17750}]
    est1 = guard_real.estimate_tokens("sys", big_decl, "find apps above 50mb")
    assert est1 > 4700
    assert guard_real.check_and_reserve(est1)[0] is True
    guard_real.record_actual_usage(actual_tokens=2640, estimated_tokens=est1, prompt_tokens=2340)

    est2 = guard_real.estimate_tokens("sys", big_decl, "find apps above 50mb")
    assert est2 < 4000
    assert 2640 + est2 <= 7000
    assert guard_real.check_and_reserve(est2)[0] is True
    guard_real.record_actual_usage(actual_tokens=2640, estimated_tokens=est2, prompt_tokens=2340)

    est3 = guard_real.estimate_tokens("sys", big_decl, "find apps above 50mb")
    ok3_real, err3_real = guard_real.check_and_reserve(est3)
    assert ok3_real is False
    assert "AI minute budget waiting: the next call is estimated to exceed the limit (5280 used of 7000 tokens in the last minute" in err3_real


def test_get_minute_wait_seconds(tmp_path: Path):
    usage_file = tmp_path / "brain_usage.json"
    fake_mono = 100.0

    guard = QuotaGuard(
        max_calls_per_minute=2,
        max_tokens_per_minute=7000,
        usage_file=usage_file,
        mono_fn=lambda: fake_mono,
    )
    assert guard.get_minute_wait_seconds() == 0

    guard.check_and_reserve(2640)
    assert guard.get_minute_wait_seconds() == 0

    fake_mono = 120.0
    guard.check_and_reserve(2640)
    # Now calls_minute == 2 == max_calls_per_minute! Must wait for call 1 at 100.0 (expires at 160.0)
    # Wait is ceil(160.0 - 120.0) = 40 s
    assert guard.get_minute_wait_seconds() == 40


def test_second_call_real_text_estimate_and_preserves_first_call_calibration(tmp_path: Path):
    usage_file = tmp_path / "brain_usage.json"
    guard = QuotaGuard(
        max_calls_per_minute=2,
        max_calls_per_day=30,
        max_tokens_per_minute=7000,
        max_tokens_per_day=150000,
        usage_file=usage_file,
    )

    # Call 1: large declaration call (~2640 real tokens, prompt=2340)
    big_decl = [{"d": "x" * 17750}]
    est1 = guard.estimate_tokens("sys", big_decl, "is Edge opened")
    assert guard.check_and_reserve(est1)[0] is True
    guard.record_actual_usage(actual_tokens=2640, estimated_tokens=est1, prompt_tokens=2340)

    # Call 2: text-only answer call uses last_prompt_tokens=None (real text length only, NO 2340 floor!)
    ans_user_msg = "User question: is Edge opened\n\nData: Top 5 CPU: chrome.exe"
    est2 = QuotaGuard.estimate_tokens("Answer concisely.", [], ans_user_msg, last_prompt_tokens=None)
    assert est2 < 500
    # Passing guard.estimate_tokens with last_prompt_tokens=None computes from real text even on same guard
    assert guard.estimate_tokens("Answer concisely.", [], ans_user_msg, last_prompt_tokens=None) == est2
    assert guard.check_and_reserve(est2)[0] is True
    guard.record_actual_usage(actual_tokens=420, estimated_tokens=est2)

    # Minute and day counters reflect BOTH calls
    assert guard.today_calls == 2
    assert guard.today_tokens == 2640 + 420


def test_minute_limit_reached_vs_waiting_distinction(tmp_path: Path):
    guard = QuotaGuard(
        max_calls_per_minute=10,
        max_calls_per_day=50,
        max_tokens_per_minute=7000,
        max_tokens_per_day=150000,
        usage_file=tmp_path / "u_wait_vs_reached.json",
    )
    assert guard.check_and_reserve(3008)[0] is True
    # 3008 used < 7000, next estimate 4110 would cross 7000 -> waiting message
    ok_wait, msg_wait = guard.check_and_reserve(4110)
    assert ok_wait is False
    assert "waiting: the next call is estimated to exceed the limit" in msg_wait
    assert "3008 used of 7000" in msg_wait
    assert "4110" in msg_wait

    # If budget actually reached (>= 7000), says limit reached
    assert guard.check_and_reserve(3992)[0] is True
    ok_reached, msg_reached = guard.check_and_reserve(100)
    assert ok_reached is False
    assert "AI minute limit reached (7000 of 7000 tokens in the last minute)" in msg_reached
    assert guard.get_minute_call_count() == 2
