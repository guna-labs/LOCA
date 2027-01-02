"""Tests for Prompt 18G: real Groq defaults, whitelisted headers, per-model budgets, fallback, preflight, ai_usage."""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace
import urllib.error

import loca.__main__ as main_mod
from loca.agents.gui_actions import GuiActionExecutor
from loca.agents.gui_backend import FakeGuiBackend, WindowInfo
from loca.agents.system_windows import SystemWindowsAgent
from loca.core.gui_loop import run_gui_loop
from loca.core.llm_client import BrainResult, GroqProvider, extract_rate_limit_headers
from loca.core.models import Level
from loca.core.quota import QuotaGuard, parse_reset_duration_seconds
from loca.safety.stop import StopFlag
from loca.utils.config import BrainConfig, ProviderConfig, load_config


def _fake_key() -> str:
    return "gsk_" + "t" * 32


class _FakeResp:
    def __init__(self, body: dict, headers: dict[str, str], status: int = 200) -> None:
        self._raw = json.dumps(body).encode("utf-8")
        self.headers = headers
        self.status = status

    def read(self) -> bytes:
        return self._raw


class _FakeConsent:
    def has_screen_consent(self) -> bool:
        return True

    def has_gui_consent(self) -> bool:
        return True


def test_counting_release_unsent_and_count_sent_and_429_once(tmp_path: Path) -> None:
    qg = QuotaGuard(max_calls_per_minute=8, max_calls_per_day=90, usage_file=tmp_path / "u.json")
    ok, _ = qg.check_and_reserve(400)
    assert ok is True
    assert qg.today_calls == 1
    # Unsent call released -> 0 counted
    qg.release(400)
    assert qg.today_calls == 0
    assert qg.get_minute_call_count() == 0

    # Sent call counts once (including 429)
    ok, _ = qg.check_and_reserve(400)
    assert ok is True
    qg.record_provider_headers({"x-ratelimit-remaining-tokens": "5000"}, http_status=429)
    assert qg.today_calls == 1


def test_whitelisted_headers_clamp_down_only_and_drop_non_whitelisted(tmp_path: Path) -> None:
    raw = {
        "X-RateLimit-Limit-Requests": "100",
        "X-RateLimit-Remaining-Requests": "42",
        "X-RateLimit-Reset-Requests": "2m30s",
        "x-ratelimit-limit-tokens": "8000",
        "x-ratelimit-remaining-tokens": "3000",
        "x-ratelimit-reset-tokens": "12.5s",
        "Retry-After": "10",
        "Set-Cookie": "secret=abc",
        "Authorization": "Bearer " + _fake_key(),
    }
    clean = extract_rate_limit_headers(raw)
    assert "x-ratelimit-remaining-requests" in clean
    assert "set-cookie" not in clean
    assert "authorization" not in clean
    assert parse_reset_duration_seconds("2m30s") == 150.0
    assert parse_reset_duration_seconds("bad") is None

    # Clamp down lowers local remaining; larger provider value NEVER raises bucket
    qg = QuotaGuard(max_calls_per_minute=8, max_calls_per_day=90, usage_file=tmp_path / "u.json")
    qg.record_provider_headers({"x-ratelimit-remaining-requests": "10", "set-cookie": "x"})
    assert qg.today_calls == 80  # 90 - 10
    st = qg.get_status()
    assert st["provider_remaining_requests"] == 10
    assert "set-cookie" not in json.dumps(st).lower()

    # Provider reports 85 left (> 10 local left) -> local MUST stay at 80 calls used!
    qg.record_provider_headers({"x-ratelimit-remaining-requests": "85"})
    assert qg.today_calls == 80

    # GroqProvider extracts only whitelisted headers and marks was_sent properly
    prov = GroqProvider(
        model="openai/gpt-oss-120b",
        api_key=_fake_key(),
        opener_fn=lambda _req, timeout=15.0: _FakeResp(
            {"choices": [{"message": {"content": "ok"}}], "usage": {"total_tokens": 50, "prompt_tokens": 40}},
            raw,
        ),
    )
    res = prov.answer_text("hi", "sys")
    assert res.ok is True
    assert res.was_sent is True
    assert "x-ratelimit-remaining-requests" in res.rate_limit_headers
    assert "set-cookie" not in res.rate_limit_headers
    assert "authorization" not in res.rate_limit_headers

    # Pre-send failure (empty key) -> was_sent=False
    prov_nokey = GroqProvider(model="openai/gpt-oss-120b", api_key="")
    res_nk = prov_nokey.answer_text("hi", "sys")
    assert res_nk.ok is False and res_nk.was_sent is False


def test_429_exhausts_bucket_and_triggers_fallback_retry(tmp_path: Path) -> None:
    qg = QuotaGuard(
        max_calls_per_minute=8,
        max_calls_per_day=90,
        models=("m-primary", "m-small"),
        allow_model_fallback=True,
        usage_file=tmp_path / "u.json",
    )
    models_called: list[str] = []

    class _FallbackProv:
        model = "m-primary"

        def answer_text(self, _u: str, _s: str, *, model: str | None = None) -> BrainResult:
            m = model or self.model
            models_called.append(m)
            if m == "m-primary":
                return BrainResult(
                    ok=False, error="rate limit", http_status=429, was_sent=True, model_used=m,
                    rate_limit_headers={"retry-after": "30"},
                )
            return BrainResult(ok=True, text='{"action":"give_up","reason":"ok"}', tokens_used=100, was_sent=True, model_used=m)

    be = FakeGuiBackend(windows=[WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=1, pid=2)])
    ex = GuiActionExecutor(be, gui_actions_enabled=True, consent_store=_FakeConsent(), stop_flag=StopFlag(), audit_log_path=tmp_path / "g.jsonl", output_fn=lambda _s: None)
    lines: list[str] = []
    run_gui_loop(
        "check",
        backend=be,
        executor=ex,
        provider=_FallbackProv(),
        quota_guard=qg,
        act=False,
        log_path=tmp_path / "agent.jsonl",
        output_fn=lines.append,
    )
    assert models_called == ["m-primary", "m-small"]
    assert any("using m-small (m-primary budget used up)" in ln for ln in lines)


def test_per_model_buckets_overrides_and_fallback_disabled(tmp_path: Path) -> None:
    qg = QuotaGuard(
        max_calls_per_minute=8,
        max_calls_per_day=90,
        models=("m1", "m2"),
        model_limits={"m1": {"max_calls_per_day": 1}, "m2": {"max_calls_per_day": 5}},
        allow_model_fallback=True,
        usage_file=tmp_path / "u.json",
    )
    ok, _ = qg.check_and_reserve(100, model="m1")
    assert ok is True
    # m1 exhausted; fallback picks m2
    sel, sw, _ = qg.select_model(100, allow_fallback=True)
    assert sel == "m2" and sw is True
    # With fallback disabled, returns None
    sel_no, sw_no, msg_no = qg.select_model(100, allow_fallback=False)
    assert sel_no is None and sw_no is False and "budget" in msg_no.lower()


def test_agent_preflight_refuses_before_backend_and_logs_schema_v4(tmp_path: Path) -> None:
    qg = QuotaGuard(max_calls_per_minute=8, max_calls_per_day=1, models=("m1",), usage_file=tmp_path / "u.json")
    list_calls = 0

    class _CountingBackend(FakeGuiBackend):
        def list_windows(self):
            nonlocal list_calls
            list_calls += 1
            return super().list_windows()

    be = _CountingBackend(windows=[WindowInfo("Settings", "SystemSettings.exe", "ApplicationFrameWindow", True, hwnd=1, pid=2)])
    ex = GuiActionExecutor(be, gui_actions_enabled=True, consent_store=_FakeConsent(), stop_flag=StopFlag(), audit_log_path=tmp_path / "g.jsonl", output_fn=lambda _s: None)
    lines: list[str] = []
    lp = tmp_path / "agent.jsonl"
    res = run_gui_loop(
        "check",
        backend=be,
        executor=ex,
        provider=SimpleNamespace(model="m1", answer_text=lambda *_a, **_kw: BrainResult(ok=True, text='{"action":"give_up","reason":"x"}', tokens_used=50, was_sent=True)),
        quota_guard=qg,
        act=False,
        log_path=lp,
        output_fn=lines.append,
    )
    assert res.stop_reason == "preflight_quota"
    assert list_calls == 0
    assert any("Not enough AI budget for a task:" in ln for ln in lines)
    rec = json.loads(lp.read_text(encoding="utf-8").strip())
    assert rec["schema_version"] == 4
    assert rec["model"] == "m1"

    # Stats split by model
    out: list[str] = []
    main_mod.run_agent_stats(log_path=lp, output_fn=out.append)
    txt = "\n".join(out)
    assert "v4=1" in txt
    assert "By model:" in txt
    assert "m1:" in txt


def test_ai_usage_per_model_and_provider_line_only_when_known(tmp_path: Path) -> None:
    qg = QuotaGuard(max_calls_per_minute=8, max_calls_per_day=90, models=("m1", "m2"), usage_file=tmp_path / "u.json")
    agent = SystemWindowsAgent(quota_guard=qg)
    spec = next(t for t in agent.tools() if t.name == "ai_usage")
    assert spec.level == Level.SAFE
    r1 = spec.handler()
    assert r1.ok is True
    assert "m1:" in r1.message and "m2:" in r1.message
    assert "Groq reports:" not in r1.message
    assert "reset: unknown" in r1.message
    assert qg.today_calls == 0

    qg.record_provider_headers({"x-ratelimit-remaining-requests": "77", "x-ratelimit-reset-requests": "5m"}, model="m1")
    r2 = spec.handler()
    assert "Groq reports: 77 requests left" in r2.message


def test_defaults_and_example_toml_are_8_90_7500_190000() -> None:
    p_def = ProviderConfig()
    b_def = BrainConfig()
    assert (p_def.max_calls_per_minute, p_def.max_calls_per_day, p_def.max_tokens_per_minute, p_def.max_tokens_per_day) == (8, 90, 7500, 190000)
    assert b_def.allow_model_fallback is True and b_def.agent_allow_fallback is True

    example = Path("config/settings.example.toml")
    cfg = load_config(example)
    g = cfg.brain.providers["groq"]
    assert (g.max_calls_per_minute, g.max_calls_per_day, g.max_tokens_per_minute, g.max_tokens_per_day) == (8, 90, 7500, 190000)
    assert "2027-01-02" in example.read_text(encoding="utf-8")
