"""Clean allowlist release packager for LOCA (Prompt 14).

Builds a release zip using an explicit allowlist, verifies zero forbidden paths
or secret patterns inside the resulting archive in-process, and prints summary
metadata (file count, size, SHA-256).

Uses Python stdlib only. Does NOT import subprocess, os.system, shell=True, eval, or exec.
"""

from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re
import sys
import zipfile

DEFAULT_OUTPUT_DIR = Path(r"C:\Users\SSN\Desktop\loca-releases")

ALLOWED_DIRS: tuple[str, ...] = ("loca", "tests", "docs", "scripts")
ALLOWED_EXACT_FILES: tuple[str, ...] = (
    "README.md",
    "docs/CHANGELOG.md",
    "docs/DESIGN.md",
    "docs/SAFETY.md",
    "docs/PROGRESS.md",
    "pyproject.toml",
    "eval/eval_set.json",
    "config/settings.example.toml",
    ".env.example",
)

FORBIDDEN_EXACT_NAMES: frozenset[str] = frozenset({
    ".env",
    ".venv",
    ".git",
    "__pycache__",
})

FORBIDDEN_TOP_PREFIXES: tuple[str, ...] = (
    ".venv/",
    "data/",
    "logs/",
    "backups/",
    ".git/",
    "eval/results/",
)

FORBIDDEN_SUFFIXES: tuple[str, ...] = (
    ".db",
    ".db-wal",
    ".db-shm",
    ".db-journal",
    ".sqlite",
    ".sqlite3",
    ".log",
    ".jsonl",
    ".pyc",
    ".pyo",
)

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("groq_key", re.compile(r"gsk_[A-Za-z0-9_]{20,}")),
    (
        "groq_env_value",
        re.compile(
            r"^\s*GROQ_API_KEY\s*=\s*(?!\s*$)(?!your_key_here\b)(?!placeholder\b)(?!<[^>]+>)\S+",
            re.MULTILINE,
        ),
    ),
    ("generic_api_key", re.compile(r"api[_-]?key\s*=\s*\S{20,}", re.IGNORECASE)),
)

TEXT_EXTENSIONS: frozenset[str] = frozenset({
    ".py",
    ".md",
    ".txt",
    ".toml",
    ".json",
    ".cfg",
    ".ini",
    ".yaml",
    ".yml",
    ".example",
    "",
})


def is_forbidden_path(rel_posix: str) -> str | None:
    """Returns a reason string if rel_posix is forbidden in a release archive, else None."""
    norm = rel_posix.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    if not norm:
        return "empty_path"
    parts = norm.split("/")
    for part in parts:
        if part in FORBIDDEN_EXACT_NAMES:
            return f"forbidden_component:{part}"
    if norm.endswith("/.env") or norm == ".env":
        return "forbidden_env"
    for prefix in FORBIDDEN_TOP_PREFIXES:
        if norm.startswith(prefix):
            return f"forbidden_prefix:{prefix}"
    low = norm.lower()
    for suffix in FORBIDDEN_SUFFIXES:
        if low.endswith(suffix):
            return f"forbidden_suffix:{suffix}"
    return None


def collect_allowlisted_files(project_root: Path) -> list[tuple[Path, str]]:
    """Collects (abs_path, arcname) strictly from the release allowlist."""
    items: list[tuple[Path, str]] = []
    seen: set[str] = set()

    def _add(abs_path: Path, rel_posix: str) -> None:
        if not abs_path.is_file():
            return
        if rel_posix in seen:
            return
        if is_forbidden_path(rel_posix) is not None:
            return
        seen.add(rel_posix)
        items.append((abs_path, rel_posix))

    for exact in ALLOWED_EXACT_FILES:
        _add(project_root / exact, exact)

    for req in sorted(project_root.glob("requirements*.txt")):
        _add(req, req.relative_to(project_root).as_posix())

    for dir_name in ALLOWED_DIRS:
        base = project_root / dir_name
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(project_root).as_posix()
            _add(p, rel)

    items.sort(key=lambda pair: pair[1])
    return items


def _is_scannable_text(arcname: str) -> bool:
    name = Path(arcname).name
    if name == ".env.example":
        return True
    suffix = Path(arcname).suffix.lower()
    return suffix in TEXT_EXTENSIONS


def verify_release_zip(zip_path: Path) -> tuple[bool, list[str]]:
    """Verifies no forbidden names and no secret patterns exist inside zip_path.

    Returns (ok, findings). Findings contain ONLY file name and pattern/reason name,
    never matched secret text.
    """
    findings: list[str] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        for arcname in zf.namelist():
            reason = is_forbidden_path(arcname)
            if reason is not None:
                findings.append(f"FORBIDDEN_PATH {arcname} ({reason})")
                continue
            if not _is_scannable_text(arcname):
                continue
            raw = zf.read(arcname)
            if b"\x00" in raw[:4096]:
                continue
            text = raw.decode("utf-8", errors="ignore")
            for pat_name, pat in SECRET_PATTERNS:
                if pat.search(text):
                    findings.append(f"SECRET_HIT {arcname} (pattern={pat_name})")
    return (len(findings) == 0, findings)


def build_release(
    project_root: Path | None = None,
    output_dir: Path | None = None,
    timestamp: str | None = None,
) -> tuple[bool, Path | None, dict[str, object], list[str]]:
    """Builds and verifies a clean release zip. Returns (ok, zip_path, meta, findings)."""
    root = (project_root or Path(__file__).resolve().parent.parent).resolve()
    out_dir = (output_dir or DEFAULT_OUTPUT_DIR).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = timestamp or datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    zip_path = out_dir / f"loca_release_{ts}.zip"

    files = collect_allowlisted_files(root)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for abs_path, arcname in files:
            zf.write(abs_path, arcname=arcname)

    ok, findings = verify_release_zip(zip_path)
    if not ok:
        try:
            zip_path.unlink(missing_ok=True)
        except OSError:
            pass
        return False, None, {}, findings

    raw_bytes = zip_path.read_bytes()
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    meta: dict[str, object] = {
        "zip_path": str(zip_path),
        "file_count": len(files),
        "size_bytes": len(raw_bytes),
        "sha256": sha256,
    }
    return True, zip_path, meta, []


def main() -> int:
    ok, _zip_path, meta, findings = build_release()
    if not ok:
        print("RELEASE VERIFICATION FAILED; zip deleted:", file=sys.stderr)
        for item in findings:
            print(f"  - {item}", file=sys.stderr)
        return 1
    print(f"Release zip: {meta['zip_path']}")
    print(f"File count:  {meta['file_count']}")
    print(f"Total size:  {meta['size_bytes']} bytes")
    print(f"SHA-256:     {meta['sha256']}")
    print("Secret scan: CLEAN (0 hits, 0 forbidden paths)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
