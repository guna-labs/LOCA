"""Groq LLM client and provider implementation for LOCA.

Standard library urllib.request is confined strictly to this module.
Handles host allowlisting (api.groq.com only), key authorization,
defensive redaction, request timeouts, and plain human-readable errors.
Built in Prompt 9A.
"""

from dataclasses import dataclass, field
import json
from typing import Any, Callable, Sequence
import urllib.error
import urllib.parse
import urllib.request

ALLOWED_HOST = "api.groq.com"
DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_TIMEOUT_SECONDS = 15.0


@dataclass(frozen=True)
class ToolCallProposal:
    name: str
    arguments: dict[str, Any]


@dataclass
class BrainResult:
    ok: bool
    calls: list[ToolCallProposal] = field(default_factory=list)
    text: str | None = None
    clarifying_question: str | None = None
    is_clarifying: bool = False
    tokens_used: int = 0
    prompt_tokens: int = 0
    error: str | None = None


def redact_key(text: str, key: str | None) -> str:
    """Safely scrubs key occurrences from any message or exception text."""
    if not text or not key or not key.strip():
        return text
    return text.replace(key, "[REDACTED]")


class BrainProvider:
    """Abstract provider interface for LLM backends."""

    def propose(
        self,
        sentence: str,
        tools: Sequence[dict[str, Any]],
        system_instruction: str,
        context: Sequence[dict[str, str]] | None = None,
    ) -> BrainResult:
        raise NotImplementedError

    def answer_text(
        self,
        user_content: str,
        system_instruction: str,
    ) -> BrainResult:
        """Executes a text-only second-round answer call with no tool declarations."""
        raise NotImplementedError


# Canonical provider interface alias (Prompt 15A)
Provider = BrainProvider


def build_provider(
    provider_name: str,
    *,
    api_key: str | None = None,
    model: str = "openai/gpt-oss-120b",
    base_url: str = DEFAULT_BASE_URL,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> Provider:
    """Constructs the configured AI provider; fails clearly on unknown provider names."""
    name = (provider_name or "").strip().lower()
    if name == "groq":
        return GroqProvider(
            api_key=api_key or "",
            model=model,
            base_url=base_url,
            timeout=timeout_seconds,
        )
    raise ValueError(f"Unsupported AI provider '{provider_name}'. Supported providers: groq.")


class GroqProvider(BrainProvider):
    """Groq Cloud provider using standard-library urllib.request."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        model: str = "openai/gpt-oss-120b",
        api_key: str | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        opener_fn: Callable[..., Any] | None = None,
        timeout: float | None = None,
    ):
        self.base_url = (base_url or "").strip().rstrip("/")
        self.model = (model or "").strip()
        self.api_key = api_key.strip() if api_key and api_key.strip() else None
        self.timeout_seconds = timeout if timeout is not None else timeout_seconds
        self.opener_fn = opener_fn or urllib.request.urlopen

    def _validate_host(self) -> str | None:
        """Validates base_url against strict host allowlist."""
        if not self.base_url:
            return "Refused: base_url is empty."
        try:
            parsed = urllib.parse.urlparse(self.base_url)
        except Exception:
            return "Refused: base_url is invalid."

        if parsed.scheme.lower() != "https":
            return "Refused: base_url must use https scheme."
        if (parsed.hostname or "").lower() != ALLOWED_HOST:
            return f"Refused: base_url host must be exactly {ALLOWED_HOST}."
        return None

    def _post_endpoint_json(
        self,
        endpoint: str,
        req_data: bytes,
        content_type: str,
        *,
        missing_key_msg: str = "Groq API key not set in environment or .env.",
        too_large_msg: str = "Request too large for Groq model context.",
        rate_limit_msg: str = "Groq rate limit reached. Rules and learned phrases still work.",
        server_err_msg: str = "Groq server error (5xx). Rules and learned phrases still work.",
        timeout_seconds: float | None = None,
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Enforces host allowlist, key header only, and plain error mapping for Groq POST calls."""
        host_err = self._validate_host()
        if host_err:
            return None, host_err
        if not self.api_key:
            return None, missing_key_msg

        req = urllib.request.Request(
            endpoint,
            data=req_data,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": content_type,
                "User-Agent": "LOCA/1.0",
            },
            method="POST",
        )
        eff_timeout = self.timeout_seconds if timeout_seconds is None else timeout_seconds

        try:
            resp = self.opener_fn(req, timeout=eff_timeout)
            raw_body = resp.read() if hasattr(resp, "read") else b"{}"
            body_str = raw_body if isinstance(raw_body, str) else raw_body.decode("utf-8", errors="replace")
            parsed = json.loads(body_str)
            if not isinstance(parsed, dict):
                return None, "Groq reply could not be parsed."
            return parsed, None
        except urllib.error.HTTPError as e:
            status = e.code
            err_body = ""
            try:
                err_body = e.read().decode("utf-8", errors="replace").lower()
            except Exception:
                pass
            if status in (401, 403):
                return None, "Groq API key was rejected (unauthorized)."
            if status == 429:
                return None, rate_limit_msg
            if status == 413 or (status == 400 and "context_length_exceeded" in err_body):
                return None, too_large_msg
            if status == 404 or (status == 400 and "model_not_found" in err_body):
                return None, "Groq model not available."
            if status >= 500:
                return None, server_err_msg
            return None, "Could not reach Groq."
        except TimeoutError:
            return None, "Groq request timed out."
        except urllib.error.URLError as e:
            reason_str = redact_key(str(e.reason).lower(), self.api_key)
            if "timed out" in reason_str:
                return None, "Groq request timed out."
            return None, "Could not reach Groq."
        except json.JSONDecodeError:
            return None, "Groq reply could not be parsed."
        except Exception as e:
            safe_msg = redact_key(str(e), self.api_key)
            if "timed out" in safe_msg.lower():
                return None, "Groq request timed out."
            return None, "Could not reach Groq."

    def _send_chat_payload(self, payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        """Validates host/key/model and posts payload to /chat/completions safely."""
        if not self.model:
            host_err = self._validate_host()
            if host_err:
                return None, host_err
            if not self.api_key:
                return None, "Groq API key not set in environment or .env."
            return None, "Set the Groq model in settings.toml."

        try:
            req_data = json.dumps(payload).encode("utf-8")
        except Exception as e:
            return None, f"Could not encode request: {e}"

        return self._post_endpoint_json(
            f"{self.base_url}/chat/completions",
            req_data,
            "application/json",
        )

    def propose(
        self,
        sentence: str,
        tools: Sequence[dict[str, Any]],
        system_instruction: str,
        context: Sequence[dict[str, str]] | None = None,
    ) -> BrainResult:
        messages: list[dict[str, str]] = [
            {"role": "system", "content": system_instruction},
        ]
        if context:
            for item in context:
                role = item.get("role", "user")
                content = item.get("content", "")
                if content:
                    messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": sentence})

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "tools": list(tools),
            "tool_choice": "auto",
        }

        data, err_msg = self._send_chat_payload(payload)
        if err_msg or data is None:
            return BrainResult(ok=False, error=err_msg or "Could not reach Groq.")

        # Parse response choices & usage
        usage = data.get("usage", {})
        total_tokens = int(usage.get("total_tokens", 0)) if isinstance(usage, dict) else 0
        prompt_tokens = int(usage.get("prompt_tokens", 0)) if isinstance(usage, dict) else 0

        choices = data.get("choices", [])
        if not choices or not isinstance(choices, list):
            return BrainResult(
                ok=False,
                error="Groq reply contained no choices.",
                tokens_used=total_tokens,
                prompt_tokens=prompt_tokens,
            )

        choice = choices[0]
        message = choice.get("message", {})
        if not isinstance(message, dict):
            return BrainResult(
                ok=False,
                error="Groq reply had invalid message structure.",
                tokens_used=total_tokens,
                prompt_tokens=prompt_tokens,
            )

        # Check for tool_calls
        raw_tool_calls = message.get("tool_calls")
        if raw_tool_calls and isinstance(raw_tool_calls, list):
            proposals: list[ToolCallProposal] = []
            for tc in raw_tool_calls[:3]:  # Cap at 3 calls per prompt requirement
                fn = tc.get("function", {})
                name = str(fn.get("name", "")).strip()
                raw_args = fn.get("arguments", "{}")
                if isinstance(raw_args, str):
                    try:
                        args_dict = json.loads(raw_args)
                    except json.JSONDecodeError:
                        return BrainResult(
                            ok=False,
                            error="Groq reply had invalid tool arguments.",
                            tokens_used=total_tokens,
                            prompt_tokens=prompt_tokens,
                        )
                elif isinstance(raw_args, dict):
                    args_dict = raw_args
                else:
                    args_dict = {}

                if name:
                    proposals.append(ToolCallProposal(name=name, arguments=args_dict))

            if proposals:
                return BrainResult(
                    ok=True,
                    calls=proposals,
                    tokens_used=total_tokens,
                    prompt_tokens=prompt_tokens,
                )

        # Check for text response
        content = message.get("content")
        if content and isinstance(content, str) and content.strip():
            clean_text = content.strip()[:500]  # Capped at 500 characters
            is_q = "?" in clean_text
            return BrainResult(
                ok=True,
                text=clean_text,
                clarifying_question=clean_text if is_q else None,
                is_clarifying=is_q,
                tokens_used=total_tokens,
                prompt_tokens=prompt_tokens,
            )

        return BrainResult(
            ok=False,
            error="Groq returned neither tool calls nor text.",
            tokens_used=total_tokens,
            prompt_tokens=prompt_tokens,
        )

    def answer_text(
        self,
        user_content: str,
        system_instruction: str,
    ) -> BrainResult:
        """Executes a text-only second call with NO tools and NO tool_choice fields."""
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": user_content},
            ],
        }
        data, err_msg = self._send_chat_payload(payload)
        if err_msg or data is None:
            return BrainResult(ok=False, error=err_msg or "Could not reach Groq.")

        usage = data.get("usage", {})
        total_tokens = int(usage.get("total_tokens", 0)) if isinstance(usage, dict) else 0
        prompt_tokens = int(usage.get("prompt_tokens", 0)) if isinstance(usage, dict) else 0

        choices = data.get("choices", [])
        if not choices or not isinstance(choices, list) or not isinstance(choices[0], dict):
            return BrainResult(
                ok=False,
                error="Groq reply contained no choices.",
                tokens_used=total_tokens,
                prompt_tokens=prompt_tokens,
            )

        message = choices[0].get("message", {})
        if not isinstance(message, dict):
            return BrainResult(
                ok=False,
                error="Groq reply had invalid message structure.",
                tokens_used=total_tokens,
                prompt_tokens=prompt_tokens,
            )

        content = message.get("content")
        if content and isinstance(content, str) and content.strip():
            return BrainResult(
                ok=True,
                text=content.strip()[:500],
                tokens_used=total_tokens,
                prompt_tokens=prompt_tokens,
            )

        return BrainResult(
            ok=False,
            error="Groq reply contained no answer text.",
            tokens_used=total_tokens,
            prompt_tokens=prompt_tokens,
        )


class FakeProvider(BrainProvider):
    """Test fake provider capturing calls and returning configured results."""

    def __init__(
        self,
        canned_result: BrainResult | None = None,
        responses: list[BrainResult] | None = None,
        answer_responses: list[BrainResult] | None = None,
    ):
        self.canned_result = canned_result
        self.responses: list[BrainResult] = list(responses or [])
        self.answer_responses: list[BrainResult] = list(answer_responses or [])
        self.history: list[dict[str, Any]] = []
        self.answer_history: list[dict[str, Any]] = []

    @property
    def recorded_calls(self) -> list[dict[str, Any]]:
        return self.history

    def propose(
        self,
        sentence: str,
        tools: Sequence[dict[str, Any]],
        system_instruction: str,
        context: Sequence[dict[str, str]] | None = None,
    ) -> BrainResult:
        self.history.append({
            "mode": "propose",
            "sentence": sentence,
            "tools": list(tools),
            "system_instruction": system_instruction,
            "context": list(context or []),
        })
        if self.responses:
            return self.responses.pop(0)
        if self.canned_result:
            return self.canned_result
        return BrainResult(ok=True, text="I can help with that.")

    def answer_text(
        self,
        user_content: str,
        system_instruction: str,
    ) -> BrainResult:
        rec = {
            "mode": "answer_text",
            "user_content": user_content,
            "system_instruction": system_instruction,
            "tools": None,
        }
        self.answer_history.append(rec)
        self.history.append(rec)
        if self.answer_responses:
            return self.answer_responses.pop(0)
        if self.responses:
            return self.responses.pop(0)
        if self.canned_result:
            return self.canned_result
        return BrainResult(ok=True, text="I can help with that.")

