"""Learned action skills cache and audit log for LOCA's on-the-spot action lane.

Stores successful exact-sentence PowerShell skills locally in data/lane_skills.jsonl
(max 300 lines) and logs all proposed/executed lane actions locally in data/lane_log.jsonl
(max 1000 lines). Both files are strictly local and never hold environment secrets.
Built in Prompt 9B.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Sequence

from loca.core.answers import redact_for_answer

logger = logging.getLogger("loca")

MAX_SKILLS_LINES = 300
MAX_LOG_LINES = 1000
MAX_LOG_STREAM_CHARS = 2000


def normalize_sentence(text: str) -> str:
    """Normalizes a sentence identically for replay lookup and forget commands."""
    return re.sub(r"\s+", " ", (text or "").lower().strip())


_normalize_sentence = normalize_sentence


@dataclass(frozen=True)
class SkillEntry:
    """One persisted learned PowerShell action skill."""

    timestamp: str
    sentence: str
    script: str
    action_class: str
    purpose: str


def _append_jsonl_capped(
    file_path: Path,
    payload: dict[str, Any],
    max_lines: int,
    tmp_prefix: str,
):
    """Appends one JSON line to file_path capped at max_lines using atomic replacement."""
    file_path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    if file_path.exists():
        with open(file_path, "r", encoding="utf-8") as f:
            lines = [line for line in f if line.strip()]
    lines.append(json.dumps(payload, ensure_ascii=False) + "\n")
    if len(lines) > max_lines:
        lines = lines[-max_lines:]
    tmp_file = file_path.parent / f"{tmp_prefix}.{os.getpid()}.{time.time_ns()}"
    with open(tmp_file, "w", encoding="utf-8") as f:
        f.writelines(lines)
    os.replace(tmp_file, file_path)


def remove_sentence_from_jsonl(file_path: Path, sentence: str, tmp_prefix: str) -> int:
    """Atomically removes entries whose normalized sentence matches target, preserving other lines verbatim."""
    norm = _normalize_sentence(sentence)
    if not norm or not file_path.exists():
        return 0

    kept: list[str] = []
    removed = 0
    with open(file_path, "r", encoding="utf-8") as f:
        for raw_line in f:
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                data = json.loads(stripped)
            except json.JSONDecodeError:
                kept.append(raw_line)
                continue
            if isinstance(data, dict) and _normalize_sentence(str(data.get("sentence", ""))) == norm:
                removed += 1
            else:
                kept.append(raw_line)

    if removed > 0:
        tmp_file = file_path.parent / f"{tmp_prefix}.{os.getpid()}.{time.time_ns()}"
        with open(tmp_file, "w", encoding="utf-8") as f:
            f.writelines(kept)
        os.replace(tmp_file, file_path)
    return removed


def last_entry_info(file_path: Path) -> tuple[str | None, str | None]:
    """Returns (timestamp, sentence) of the last valid JSON entry in file_path, or (None, None)."""
    if not file_path.exists():
        return None, None
    last_ts: str | None = None
    last_sentence: str | None = None
    with open(file_path, "r", encoding="utf-8") as f:
        for raw_line in f:
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                data = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict) and isinstance(data.get("sentence"), str) and data["sentence"].strip():
                last_ts = str(data.get("timestamp", ""))
                last_sentence = data["sentence"]
    return last_ts, last_sentence


def count_entries_in_jsonl(file_path: Path) -> int:
    """Returns the number of non-empty lines in file_path without modifying it."""
    if not file_path.exists():
        return 0
    with open(file_path, "r", encoding="utf-8") as f:
        return sum(1 for line in f if line.strip())


def clear_all_entries_from_jsonl(file_path: Path, tmp_prefix: str) -> int:
    """Atomically removes all entries from file_path and returns how many non-empty entries were removed."""
    if not file_path.exists():
        return 0
    with open(file_path, "r", encoding="utf-8") as f:
        count = sum(1 for line in f if line.strip())
    tmp_file = file_path.parent / f"{tmp_prefix}.{os.getpid()}.{time.time_ns()}"
    with open(tmp_file, "w", encoding="utf-8") as f:
        f.write("")
    os.replace(tmp_file, file_path)
    return count


def remove_last_entry_from_jsonl(file_path: Path, tmp_prefix: str) -> str | None:
    """Atomically removes the last valid entry from file_path, returning its sentence or None."""
    if not file_path.exists():
        return None
    with open(file_path, "r", encoding="utf-8") as f:
        lines = [line for line in f if line.strip()]

    target_idx: int | None = None
    target_sentence: str | None = None
    for idx in range(len(lines) - 1, -1, -1):
        try:
            data = json.loads(lines[idx].strip())
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and isinstance(data.get("sentence"), str) and data["sentence"].strip():
            target_idx = idx
            target_sentence = data["sentence"]
            break

    if target_idx is None:
        return None

    kept = [line for idx, line in enumerate(lines) if idx != target_idx]
    tmp_file = file_path.parent / f"{tmp_prefix}.{os.getpid()}.{time.time_ns()}"
    with open(tmp_file, "w", encoding="utf-8") as f:
        f.writelines(kept)
    os.replace(tmp_file, file_path)
    return target_sentence


class SkillStore:
    """Manages local learned action skills and lane action audit log."""

    def __init__(
        self,
        skills_file: Path | None = None,
        log_file: Path | None = None,
        clock_fn: Callable[[], datetime] | None = None,
    ):
        root = Path(__file__).resolve().parent.parent.parent
        self.skills_file = Path(skills_file) if skills_file is not None else (root / "data" / "lane_skills.jsonl")
        self.log_file = Path(log_file) if log_file is not None else (root / "data" / "lane_log.jsonl")
        self.clock_fn = clock_fn or (lambda: datetime.now(timezone.utc))
        self._lock = threading.Lock()
        self._script_sentences: dict[str, str] = {}

    def remember_script_sentence(self, script: str, sentence: str):
        """Remembers the latest normalized user sentence for a routed script (in memory only)."""
        norm = _normalize_sentence(sentence)
        if not script or not norm:
            return
        with self._lock:
            self._script_sentences.pop(script, None)
            self._script_sentences[script] = norm
            while len(self._script_sentences) > 64:
                oldest = next(iter(self._script_sentences))
                self._script_sentences.pop(oldest, None)

    def lookup_script_sentence(self, script: str) -> str:
        """Returns the remembered normalized sentence for a script, or ''."""
        if not script:
            return ""
        with self._lock:
            return self._script_sentences.get(script, "")

    def lookup_skill(self, sentence: str) -> SkillEntry | None:
        """Returns the latest matching SkillEntry for the exact normalized sentence, or None."""
        norm = _normalize_sentence(sentence)
        if not norm or not self.skills_file.exists():
            return None

        matched: SkillEntry | None = None
        with self._lock:
            try:
                with open(self.skills_file, "r", encoding="utf-8") as f:
                    for raw_line in f:
                        s = raw_line.strip()
                        if not s:
                            continue
                        try:
                            data = json.loads(s)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(data, dict):
                            continue
                        if _normalize_sentence(str(data.get("sentence", ""))) == norm and isinstance(data.get("script"), str) and data["script"].strip():
                            matched = SkillEntry(
                                timestamp=str(data.get("timestamp", "")),
                                sentence=norm,
                                script=data["script"],
                                action_class=str(data.get("class", "CHANGE")),
                                purpose=str(data.get("purpose", "")),
                            )
            except Exception as e:
                logger.warning("Could not read lane skills cache: %s", e)
        return matched

    def record_skill(self, sentence: str, script: str, action_class: str, purpose: str = ""):
        """Records a verified successful action skill (capped at 300 lines)."""
        norm = _normalize_sentence(sentence)
        if not norm or not script or not script.strip():
            return

        cls_short = "READ" if action_class in ("READ", "READ-ONLY") else "CHANGE"
        entry = {
            "timestamp": self.clock_fn().isoformat(),
            "sentence": norm,
            "script": script,
            "class": cls_short,
            "purpose": (purpose or "")[:120],
        }
        with self._lock:
            try:
                _append_jsonl_capped(self.skills_file, entry, MAX_SKILLS_LINES, "skills.tmp")
            except Exception as e:
                logger.warning("Could not record lane skill: %s", e)

    def log_action(
        self,
        sentence: str,
        script: str,
        action_class: str,
        reasons: Sequence[str],
        decision: str,
        exit_code: int | None = None,
        duration_ms: int | None = None,
        learned: bool = False,
        stdout: str = "",
        stderr: str = "",
    ):
        """Appends an audit record for a proposed or executed lane action (capped at 1000 lines)."""
        out_clean = (
            redact_for_answer(stdout, max_chars=MAX_LOG_STREAM_CHARS).text
            if isinstance(stdout, str) and stdout.strip()
            else ""
        )
        err_clean = (
            redact_for_answer(stderr, max_chars=MAX_LOG_STREAM_CHARS).text
            if isinstance(stderr, str) and stderr.strip()
            else ""
        )
        entry = {
            "timestamp": self.clock_fn().isoformat(),
            "sentence": _normalize_sentence(sentence),
            "script": script,
            "class": action_class,
            "reasons": list(reasons),
            "decision": decision,
            "exit_code": exit_code,
            "duration_ms": duration_ms,
            "learned": bool(learned),
            "stdout": out_clean,
            "stderr": err_clean,
        }
        with self._lock:
            try:
                _append_jsonl_capped(self.log_file, entry, MAX_LOG_LINES, "lanelog.tmp")
            except Exception as e:
                logger.warning("Could not write lane audit log: %s", e)

    def remove_skill(self, sentence: str) -> int:
        """Removes all saved action skills matching normalized sentence atomically."""
        with self._lock:
            try:
                return remove_sentence_from_jsonl(self.skills_file, sentence, "skills.tmp")
            except Exception as e:
                logger.warning("Could not remove lane skill: %s", e)
                return 0

    def count_skills(self) -> int:
        """Returns the number of non-empty entries currently stored in skills_file."""
        with self._lock:
            try:
                return count_entries_in_jsonl(self.skills_file)
            except Exception as e:
                logger.warning("Could not count lane skills: %s", e)
                return 0

    def clear_all_skills(self) -> int:
        """Atomically removes all saved action skills and returns how many entries were removed."""
        with self._lock:
            try:
                return clear_all_entries_from_jsonl(self.skills_file, "skills.tmp")
            except Exception as e:
                logger.warning("Could not clear lane skills: %s", e)
                return 0

    def last_skill_info(self) -> tuple[str | None, str | None]:
        """Returns (timestamp, sentence) of the most recently saved action skill, or (None, None)."""
        with self._lock:
            try:
                return last_entry_info(self.skills_file)
            except Exception as e:
                logger.warning("Could not inspect last lane skill: %s", e)
                return None, None

    def remove_last_skill(self) -> str | None:
        """Removes the most recently saved action skill atomically, returning its sentence or None."""
        with self._lock:
            try:
                return remove_last_entry_from_jsonl(self.skills_file, "skills.tmp")
            except Exception as e:
                logger.warning("Could not remove last lane skill: %s", e)
                return None
