"""Unit tests for repository structure, placeholders, imports, and reference assets."""

import ast
import importlib
from pathlib import Path


def get_root() -> Path:
    return Path(__file__).resolve().parent.parent


def test_packages_import_cleanly():
    packages = [
        "loca",
        "loca.core",
        "loca.agents",
        "loca.safety",
        "loca.storage",
        "loca.ui",
        "loca.utils",
    ]
    for pkg in packages:
        mod = importlib.import_module(pkg)
        assert mod is not None


def test_section_d_files_exist():
    root = get_root()
    required_files = [
        root / "logs" / ".gitkeep",
        root / "data" / "private" / ".gitkeep",
        root / "docs" / "reference" / "LOCA_Guide_Plain_Language.pdf",
        root / "docs" / "reference" / "LOCA_Guide_Technical.pdf",
        root / "loca" / "__main__.py",
        root / "loca" / "core" / "models.py",
        root / "loca" / "core" / "registry.py",
        root / "loca" / "core" / "orchestrator.py",
        root / "loca" / "core" / "brain.py",
        root / "loca" / "core" / "llm_client.py",
        root / "loca" / "core" / "quota.py",
        root / "loca" / "core" / "skills.py",
        root / "loca" / "core" / "builtin_agent.py",
        root / "loca" / "core" / "parser.py",
        root / "loca" / "agents" / "action_agent.py",
        root / "loca" / "agents" / "action_runner.py",
        root / "loca" / "agents" / "system_agent.py",
        root / "loca" / "agents" / "system_windows.py",
        root / "loca" / "agents" / "app_agent.py",
        root / "loca" / "agents" / "app_index.py",
        root / "loca" / "agents" / "file_search.py",
        root / "loca" / "agents" / "file_agent.py",
        root / "loca" / "agents" / "file_ops.py",
        root / "loca" / "agents" / "trash.py",
        root / "loca" / "agents" / "launcher.py",
        root / "loca" / "agents" / "audio_backend.py",
        root / "loca" / "agents" / "display_backend.py",
        root / "loca" / "agents" / "power_backend.py",
        root / "loca" / "agents" / "power_agent.py",
        root / "loca" / "agents" / "network_backend.py",
        root / "loca" / "agents" / "network_agent.py",
        root / "loca" / "agents" / "gui_backend.py",
        root / "loca" / "agents" / "screen_agent.py",
        root / "loca" / "safety" / "action_policy.py",
        root / "loca" / "safety" / "permissions.py",
        root / "loca" / "safety" / "confirmation.py",
        root / "loca" / "safety" / "stop.py",
        root / "loca" / "storage" / "db.py",
        root / "loca" / "ui" / "console.py",
        root / "loca" / "ui" / "window.py",
        root / "loca" / "ui" / "tray.py",
        root / "loca" / "utils" / "config.py",
        root / "loca" / "utils" / "logger.py",
        root / "loca" / "utils" / "single_instance.py",
        root / "scripts" / "snapshot.py",
    ]
    for rf in required_files:
        assert rf.exists(), f"Missing required file: {rf}"


def test_reference_pdfs_exist_and_non_empty():
    root = get_root()
    pdf1 = root / "docs" / "reference" / "LOCA_Guide_Plain_Language.pdf"
    pdf2 = root / "docs" / "reference" / "LOCA_Guide_Technical.pdf"
    assert pdf1.exists() and pdf1.stat().st_size > 0
    assert pdf2.exists() and pdf2.stat().st_size > 0


def test_placeholder_files_contain_only_docstrings():
    root = get_root()
    placeholders = [
        root / "loca" / "core" / "connectivity.py",
        root / "loca" / "ui" / "status_window.py",
    ]

    assert len(placeholders) == 2

    for p in placeholders:
        assert p.exists(), f"Placeholder file does not exist: {p}"
        content = p.read_text(encoding="utf-8")
        tree = ast.parse(content)
        assert len(tree.body) == 1, f"Placeholder {p.name} contains more than one AST node (must be docstring only)."
        node = tree.body[0]
        assert isinstance(node, ast.Expr), f"Placeholder {p.name} statement is not an expression."
        assert isinstance(node.value, ast.Constant), f"Placeholder {p.name} expression is not a constant."
        assert isinstance(node.value.value, str), f"Placeholder {p.name} constant is not a string docstring."
        assert "Prompt" in node.value.value, f"Placeholder {p.name} docstring must name the prompt that builds it."
