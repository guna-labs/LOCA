"""Unit tests for loca.core.llm_client (Groq Cloud LLM provider).

Tests host allowlist, request formatting, response parsing, error mapping,
key redaction, and FakeProvider. Pure unit tests with zero network access.
Built in Prompt 9A.
"""

import io
import json
import urllib.error
import urllib.request
import pytest

from loca.core.llm_client import (
    ALLOWED_HOST,
    BrainResult,
    FakeProvider,
    GroqProvider,
    ToolCallProposal,
    redact_key,
)


class DummyHTTPResponse:
    def __init__(self, data: bytes, code: int = 200, headers: dict | None = None):
        self._data = data
        self.code = code
        self.headers = headers or {}

    def read(self) -> bytes:
        return self._data

    def close(self):
        pass


def test_redact_key():
    secret = "gsk_" + "SecretGroqKey123456789"
    assert redact_key(f"Error connecting with {secret}", secret) == "Error connecting with [REDACTED]"
    assert redact_key("No secret here", secret) == "No secret here"
    assert redact_key("", secret) == ""
    assert redact_key("text", "") == "text"
    assert redact_key("text", None) == "text"


def test_host_allowlist_enforcement():
    opened = []

    def fake_opener(req, *args, **kwargs):
        opened.append(req)
        return DummyHTTPResponse(b"{}")

    # 1. Non-https scheme refused
    p_http = GroqProvider(
        base_url="http://api.groq.com/openai/v1",
        api_key="gsk_test123",
        model="openai/gpt-oss-120b",
        opener_fn=fake_opener,
    )
    res1 = p_http.propose("test", [], "system")
    assert res1.ok is False
    assert "must use https scheme" in res1.error
    assert len(opened) == 0

    # 2. Host spoofing refused
    p_spoof = GroqProvider(
        base_url="https://api.groq.com.attacker.com/openai/v1",
        api_key="gsk_test123",
        model="openai/gpt-oss-120b",
        opener_fn=fake_opener,
    )
    res2 = p_spoof.propose("test", [], "system")
    assert res2.ok is False
    assert f"host must be exactly {ALLOWED_HOST}" in res2.error
    assert len(opened) == 0

    # 3. Third-party provider URL refused
    p_other = GroqProvider(
        base_url="https://api.openai.com/v1",
        api_key="gsk_test123",
        model="openai/gpt-oss-120b",
        opener_fn=fake_opener,
    )
    res3 = p_other.propose("test", [], "system")
    assert res3.ok is False
    assert f"host must be exactly {ALLOWED_HOST}" in res3.error
    assert len(opened) == 0

    # 4. Empty base_url refused
    p_empty = GroqProvider(
        base_url="",
        api_key="gsk_test123",
        model="openai/gpt-oss-120b",
        opener_fn=fake_opener,
    )
    res4 = p_empty.propose("test", [], "system")
    assert res4.ok is False
    assert "base_url is empty" in res4.error
    assert len(opened) == 0


def test_missing_api_key_or_model():
    opened = []

    def fake_opener(req, *args, **kwargs):
        opened.append(req)
        return DummyHTTPResponse(b"{}")

    # Missing API key
    p_no_key = GroqProvider(
        api_key="",
        model="openai/gpt-oss-120b",
        opener_fn=fake_opener,
    )
    res_no_key = p_no_key.propose("hello", [], "sys")
    assert res_no_key.ok is False
    assert "Groq API key not set" in res_no_key.error
    assert len(opened) == 0

    # Missing Model
    p_no_model = GroqProvider(
        api_key="gsk_valid_key",
        model="",
        opener_fn=fake_opener,
    )
    res_no_model = p_no_model.propose("hello", [], "sys")
    assert res_no_model.ok is False
    assert "Set the Groq model in settings.toml" in res_no_model.error
    assert len(opened) == 0


def test_request_headers_and_body_formatting():
    captured_requests = []

    def fake_opener(req, *args, **kwargs):
        captured_requests.append(req)
        resp_data = {
            "choices": [{
                "message": {
                    "tool_calls": [{
                        "function": {
                            "name": "set_volume",
                            "arguments": "{\"level\": 30}",
                        }
                    }]
                }
            }],
            "usage": {
                "total_tokens": 125,
            },
        }
        return DummyHTTPResponse(json.dumps(resp_data).encode("utf-8"))

    secret_key = "gsk_SuperSecretKey12345"
    provider = GroqProvider(
        api_key=secret_key,
        model="openai/gpt-oss-120b",
        opener_fn=fake_opener,
    )

    tools = [{
        "type": "function",
        "function": {
            "name": "set_volume",
            "description": "Set system volume.",
            "parameters": {"type": "object", "properties": {"level": {"type": "integer"}}},
        },
    }]

    context = [{"role": "assistant", "content": "Did you mean screen brightness or volume?"}]
    res = provider.propose("set volume to 30", tools, "System prompt here", context=context)

    assert res.ok is True
    assert res.tokens_used == 125
    assert len(res.calls) == 1
    assert res.calls[0].name == "set_volume"
    assert res.calls[0].arguments == {"level": 30}

    assert len(captured_requests) == 1
    req = captured_requests[0]
    assert req.full_url == "https://api.groq.com/openai/v1/chat/completions"
    assert req.headers["Authorization"] == f"Bearer {secret_key}"
    assert req.headers["Content-type"] == "application/json"

    # Verify payload JSON structure
    payload = json.loads(req.data.decode("utf-8"))
    assert payload["model"] == "openai/gpt-oss-120b"
    assert payload["tool_choice"] == "auto"
    assert len(payload["tools"]) == 1
    assert len(payload["messages"]) == 3
    assert payload["messages"][0] == {"role": "system", "content": "System prompt here"}
    assert payload["messages"][1] == {"role": "assistant", "content": "Did you mean screen brightness or volume?"}
    assert payload["messages"][2] == {"role": "user", "content": "set volume to 30"}


def test_plain_text_response_and_clarifying_question():
    def fake_opener(req, *args, **kwargs):
        resp_data = {
            "choices": [{
                "message": {
                    "content": "Which folder would you like to search in?",
                }
            }],
            "usage": {"total_tokens": 80},
        }
        return DummyHTTPResponse(json.dumps(resp_data).encode("utf-8"))

    provider = GroqProvider(api_key="gsk_key", model="openai/gpt-oss-120b", opener_fn=fake_opener)
    res = provider.propose("find my file", [], "sys")

    assert res.ok is True
    assert res.text == "Which folder would you like to search in?"
    assert res.is_clarifying is True
    assert res.clarifying_question == "Which folder would you like to search in?"
    assert res.calls == []
    assert res.tokens_used == 80


def test_multiple_tool_calls_parsing():
    def fake_opener(req, *args, **kwargs):
        resp_data = {
            "choices": [{
                "message": {
                    "tool_calls": [
                        {"function": {"name": "wifi_status", "arguments": "{}"}},
                        {"function": {"name": "ip_address", "arguments": "{}"}},
                    ]
                }
            }],
            "usage": {"total_tokens": 200},
        }
        return DummyHTTPResponse(json.dumps(resp_data).encode("utf-8"))

    provider = GroqProvider(api_key="gsk_key", model="openai/gpt-oss-120b", opener_fn=fake_opener)
    res = provider.propose("network status", [], "sys")

    assert res.ok is True
    assert len(res.calls) == 2
    assert res.calls[0].name == "wifi_status"
    assert res.calls[0].arguments == {}
    assert res.calls[1].name == "ip_address"
    assert res.calls[1].arguments == {}


def test_http_error_mappings():
    secret_key = "gsk_SuperSecretKey999"

    def make_error_opener(code: int, msg: str = "Error", headers: dict | None = None):
        def _opener(req, *args, **kwargs):
            fp = io.BytesIO(f'{{"error": "{msg} with key {secret_key}"}}'.encode("utf-8"))
            raise urllib.error.HTTPError(
                url=req.full_url,
                code=code,
                msg=msg,
                hdrs=headers or {},
                fp=fp,
            )
        return _opener

    # 1. 401 Unauthorized
    p401 = GroqProvider(api_key=secret_key, opener_fn=make_error_opener(401, "Unauthorized"))
    res401 = p401.propose("hi", [], "sys")
    assert res401.ok is False
    assert "unauthorized" in res401.error.lower() or "rejected" in res401.error.lower()
    assert secret_key not in res401.error

    # 2. 403 Forbidden
    p403 = GroqProvider(api_key=secret_key, opener_fn=make_error_opener(403, "Forbidden"))
    res403 = p403.propose("hi", [], "sys")
    assert res403.ok is False
    assert "unauthorized" in res403.error.lower() or "rejected" in res403.error.lower()
    assert secret_key not in res403.error

    # 3. 429 Rate Limit with Retry-After
    p429 = GroqProvider(api_key=secret_key, opener_fn=make_error_opener(429, "Too Many Requests", {"Retry-After": "12"}))
    res429 = p429.propose("hi", [], "sys")
    assert res429.ok is False
    assert "rate limit" in res429.error.lower()
    assert secret_key not in res429.error

    # 4. 413 Payload Too Large
    p413 = GroqProvider(api_key=secret_key, opener_fn=make_error_opener(413, "Payload Too Large"))
    res413 = p413.propose("hi", [], "sys")
    assert res413.ok is False
    assert "Request too large for Groq" in res413.error

    # 5. 404 Unknown Model
    p404 = GroqProvider(api_key=secret_key, opener_fn=make_error_opener(404, "Not Found"))
    res404 = p404.propose("hi", [], "sys")
    assert res404.ok is False
    assert "Groq model not available" in res404.error

    # 6. 503 Service Unavailable
    p503 = GroqProvider(api_key=secret_key, opener_fn=make_error_opener(503, "Service Unavailable"))
    res503 = p503.propose("hi", [], "sys")
    assert res503.ok is False
    assert "Groq server error" in res503.error


def test_timeout_and_malformed_json():
    secret_key = "gsk_SecretKey111"

    # Timeout
    def timeout_opener(req, *args, **kwargs):
        raise TimeoutError(f"Connection timed out for {secret_key}")

    p_timeout = GroqProvider(api_key=secret_key, opener_fn=timeout_opener)
    res_t = p_timeout.propose("hi", [], "sys")
    assert res_t.ok is False
    assert "Groq request timed out" in res_t.error
    assert secret_key not in res_t.error

    # Malformed JSON response
    def bad_json_opener(req, *args, **kwargs):
        return DummyHTTPResponse(b"this is not json {")

    p_bad_json = GroqProvider(api_key=secret_key, opener_fn=bad_json_opener)
    res_b = p_bad_json.propose("hi", [], "sys")
    assert res_b.ok is False
    assert "could not be parsed" in res_b.error.lower()


def test_fake_provider():
    fake = FakeProvider(canned_result=BrainResult(
        ok=True,
        calls=[ToolCallProposal("ping", {})],
        tokens_used=50,
    ))
    res = fake.propose("are you there", [], "system")
    assert res.ok is True
    assert len(res.calls) == 1
    assert res.calls[0].name == "ping"
    assert len(fake.recorded_calls) == 1
    assert fake.recorded_calls[0]["sentence"] == "are you there"


def test_groq_provider_answer_text_has_no_tools_and_ignores_tool_calls():
    captured_requests = []
    secret_key = "gsk_AnswerSecretKey999"

    def fake_opener(req, *args, **kwargs):
        captured_requests.append(json.loads(req.data.decode("utf-8")))
        resp_data = {
            "choices": [{
                "message": {
                    "content": "  Yes, the CPU is at 12%.  " + ("Z" * 600),
                    "tool_calls": [{"function": {"name": "delete_result", "arguments": "{\"n\": 1}"}}],
                }
            }],
            "usage": {"total_tokens": 310, "prompt_tokens": 250},
        }
        return DummyHTTPResponse(json.dumps(resp_data).encode("utf-8"))

    prov = GroqProvider(api_key=secret_key, model="openai/gpt-oss-120b", opener_fn=fake_opener)
    res = prov.answer_text("User question: cpu?\nData: CPU 12%", "Answer using ONLY the data below.")
    assert res.ok is True
    assert len(res.calls) == 0
    assert res.text.startswith("Yes, the CPU is at 12%.")
    assert len(res.text) <= 500
    assert res.tokens_used == 310

    body = captured_requests[0]
    assert "tools" not in body
    assert "tool_choice" not in body
    assert body["messages"] == [
        {"role": "system", "content": "Answer using ONLY the data below."},
        {"role": "user", "content": "User question: cpu?\nData: CPU 12%"},
    ]
    assert secret_key not in json.dumps(body)
