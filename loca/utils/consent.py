"""Consent and one-time cloud notice persistence for LOCA (Prompt 14).

Stores user decisions lazily in data/consent.json using atomic writes.
Never creates data/consent.json on import or read.
"""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any

SCREEN_CONSENT_VERSION = 1
GUI_CONSENT_VERSION = 1
CLOUD_NOTICE_VERSION = 1

SCREEN_CONSENT_TEXT = (
    "Screen reading consent required: LOCA will read control names and states of visible windows. "
    "Blocked apps are never read. Screen text may be sent to the cloud AI provider (Groq) when the brain answers. "
    "This is read-only (no clicks, typing, or screenshots). "
    "Type yes to grant consent. Anything else cancels. Expires in 30 seconds."
)

GUI_CONSENT_TEXT = (
    "GUI actions consent required: LOCA will control your mouse and keyboard to operate windows on your behalf; "
    "it reads control names and states and may send them to the cloud AI (Groq); "
    "risky actions ask for a typed yes; password fields and blocked apps are never touched; press Esc to stop. "
    "Type yes to grant consent. Anything else cancels. Expires in 30 seconds."
)

CLOUD_NOTICE_TEXT = (
    "Privacy notice: When offline rules do not match, LOCA sends your typed sentence and tool declarations "
    "to Groq (api.groq.com). Type 'privacy' anytime for details."
)

PRIVACY_SUMMARY_LINES: tuple[str, ...] = (
    "LOCA Privacy Summary:",
    "- Provider: Groq (https://api.groq.com) only; key sent in Authorization header, never in prompts.",
    "- Sent (when brain enabled & rules miss): your typed sentence, tool list, and up to 1 clarifying exchange.",
    "- First-call sentence has NO automatic redaction; avoid typing secrets or passwords.",
    "- Answer-from-results (default OFF): sends redacted, capped system-info/read-only output (refuses >50% redacted).",
    "- Screen reading (default OFF, consent required): sends allowed window titles & control names/states (read-only).",
    "- Allowed screen titles/controls have NO regex redaction; password/edit/document values & blocked apps are skipped.",
    "- Never sent: .env, API key, full history DB, or file contents unless a qualifying result includes them.",
    "- Stored locally: data/loca.db, logs/loca.log, brain_examples.jsonl, lane_skills.jsonl, lane_log.jsonl, consent.json.",
    "- Revoke screen consent anytime with: revoke screen consent",
)


def _default_consent_path() -> Path:
    root = Path(__file__).resolve().parent.parent.parent
    return root / "data" / "consent.json"


class ConsentStore:
    """Manages versioned screen-reading consent and one-time cloud notice flags."""

    def __init__(self, consent_file: Path | None = None):
        self.consent_file = Path(consent_file) if consent_file is not None else _default_consent_path()

    def _read_raw(self) -> dict[str, Any]:
        if not self.consent_file.exists():
            return {}
        try:
            data = json.loads(self.consent_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _write_atomic(self, data: dict[str, Any]) -> None:
        self.consent_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.consent_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.consent_file)

    def has_screen_consent(self, version: int = SCREEN_CONSENT_VERSION) -> bool:
        entry = self._read_raw().get("screen")
        if not isinstance(entry, dict):
            return False
        return entry.get("version") == version and bool(entry.get("granted_at"))

    def grant_screen_consent(self, version: int = SCREEN_CONSENT_VERSION) -> None:
        data = self._read_raw()
        data["screen"] = {
            "version": version,
            "granted_at": datetime.now(timezone.utc).isoformat(),
        }
        self._write_atomic(data)

    def revoke_screen_consent(self) -> bool:
        data = self._read_raw()
        if "screen" not in data:
            return False
        data.pop("screen", None)
        self._write_atomic(data)
        return True

    def has_gui_consent(self, version: int = GUI_CONSENT_VERSION) -> bool:
        entry = self._read_raw().get("gui_actions")
        if not isinstance(entry, dict):
            return False
        return entry.get("version") == version and bool(entry.get("granted_at"))

    def grant_gui_consent(self, version: int = GUI_CONSENT_VERSION) -> None:
        data = self._read_raw()
        data["gui_actions"] = {
            "version": version,
            "granted_at": datetime.now(timezone.utc).isoformat(),
        }
        self._write_atomic(data)

    def revoke_gui_consent(self) -> bool:
        data = self._read_raw()
        if "gui_actions" not in data:
            return False
        data.pop("gui_actions", None)
        self._write_atomic(data)
        return True

    def has_cloud_notice(self, version: int = CLOUD_NOTICE_VERSION) -> bool:
        return self._read_raw().get("cloud_notice_version") == version

    def mark_cloud_notice_seen(self, version: int = CLOUD_NOTICE_VERSION) -> None:
        data = self._read_raw()
        data["cloud_notice_version"] = version
        self._write_atomic(data)
