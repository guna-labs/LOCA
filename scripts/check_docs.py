"""Side-effect-free documentation count verifier for LOCA (Prompt 14/15A).

Reads the canonical `## Status` block in docs/PROGRESS.md and compares
`Tool count` and `Declared count` against the real in-process registry
and brain declarations WITHOUT calling build_app(), QuotaGuard, or writing
to data/ or anywhere on disk. Exits non-zero with file and line on mismatch.
"""

from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent.parent


def _parse_status_block(progress_path: Path) -> tuple[dict[str, tuple[int, int]], list[str]]:
    """Returns ({field_key: (value, line_number)}, errors)."""
    errors: list[str] = []
    if not progress_path.exists():
        return {}, [f"{progress_path}:1: missing file"]

    lines = progress_path.read_text(encoding="utf-8").splitlines()
    in_status = False
    found: dict[str, tuple[int, int]] = {}
    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if stripped.startswith("## "):
            if stripped == "## Status":
                in_status = True
                continue
            elif in_status:
                break
        if not in_status:
            continue
        m_tools = re.match(r"^-\s*Tool count:\s*(\d+)\s*$", stripped, re.IGNORECASE)
        if m_tools:
            found["tool_count"] = (int(m_tools.group(1)), idx)
        m_decls = re.match(r"^-\s*Declared count:\s*(\d+)\s*$", stripped, re.IGNORECASE)
        if m_decls:
            found["declared_count"] = (int(m_decls.group(1)), idx)

    if not in_status and not found:
        errors.append(f"{progress_path}:1: missing '## Status' block")
    if "tool_count" not in found:
        errors.append(f"{progress_path}:1: missing '- Tool count: <N>' in Status block")
    if "declared_count" not in found:
        errors.append(f"{progress_path}:1: missing '- Declared count: <N>' in Status block")
    return found, errors


def compute_registry_and_declaration_counts() -> tuple[int, int]:
    """Computes (registered_tool_count, full_model_declaration_count) with zero side effects."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from loca.__main__ import create_default_registry
    from loca.core.brain import Brain
    from loca.safety.action_policy import ActionPolicy
    from loca.safety.stop import StopFlag
    from loca.utils.config import BrainConfig, LaneConfig, NetworkConfig, Settings

    settings = Settings(
        app_name="LOCA",
        log_level="INFO",
        brain=BrainConfig(enabled=True, tool_shortlist_enabled=False),
        network=NetworkConfig(offline_ok=True),
        lane=LaneConfig(enabled=True),
    )
    policy = ActionPolicy()
    reg, _ = create_default_registry(settings, StopFlag(), action_policy=policy)
    brain = Brain(
        registry=reg,
        provider=None,
        quota_guard=None,
        enabled=True,
        examples_file=Path("__nonexistent_examples__.jsonl"),
        action_policy=policy,
        lane_enabled=True,
        tool_shortlist_enabled=False,
    )
    return len(reg.tools()), len(brain.get_declarations())


def check_docs(
    progress_path: Path | None = None,
    actual_tool_count: int | None = None,
    actual_declared_count: int | None = None,
) -> tuple[bool, list[str]]:
    """Checks docs/PROGRESS.md Status block counts against the real registry."""
    target = Path(progress_path) if progress_path is not None else ROOT / "docs" / "PROGRESS.md"
    found, errors = _parse_status_block(target)
    if errors:
        return False, errors

    if actual_tool_count is None or actual_declared_count is None:
        reg_count, decl_count = compute_registry_and_declaration_counts()
        if actual_tool_count is None:
            actual_tool_count = reg_count
        if actual_declared_count is None:
            actual_declared_count = decl_count

    mismatches: list[str] = []
    doc_tools, tools_line = found["tool_count"]
    if doc_tools != actual_tool_count:
        mismatches.append(
            f"{target}:{tools_line}: Tool count mismatch (docs={doc_tools}, actual={actual_tool_count})"
        )
    doc_decls, decls_line = found["declared_count"]
    if doc_decls != actual_declared_count:
        mismatches.append(
            f"{target}:{decls_line}: Declared count mismatch (docs={doc_decls}, actual={actual_declared_count})"
        )
    return (len(mismatches) == 0, mismatches)


def main() -> int:
    ok, errors = check_docs()
    if not ok:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    print("PASSED: docs/PROGRESS.md Status counts match registry and brain declarations.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
