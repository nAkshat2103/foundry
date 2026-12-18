from __future__ import annotations

from pathlib import Path

import pytest

from foundry_orchestrator import python_map as python_map_module
from foundry_orchestrator.python_map import (
    build_python_repository_map,
    planner_symbol_candidates,
)


def test_python_map_extracts_classes_functions_methods_and_line_numbers(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    (workspace / "app.py").write_text(
        """@decorator
class Service:
    def run(self, value: int) -> str:
        return str(value)

def helper() -> None:
    pass
""",
        encoding="utf-8",
    )

    result = build_python_repository_map(workspace, ["app.py"])

    assert result.python_file_count == 1
    assert result.scanned_file_count == 1
    assert result.truncated is False
    assert result.files[0].has_syntax_errors is False
    assert [
        (symbol.kind, symbol.name, symbol.line) for symbol in result.files[0].symbols
    ] == [
        ("class", "Service", 2),
        ("method", "Service.run", 3),
        ("function", "helper", 6),
    ]


def test_python_map_reports_parse_errors_and_oversized_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    (workspace / "broken.py").write_text("def unfinished(:\n", encoding="utf-8")
    (workspace / "large.py").write_text("x = 1\n" * 100, encoding="utf-8")
    monkeypatch.setattr(python_map_module, "MAX_PYTHON_FILE_BYTES", 100)

    result = build_python_repository_map(workspace, ["broken.py", "large.py"])

    assert result.files[0].has_syntax_errors is True
    assert result.files[0].skipped_reason is None
    assert result.files[1].skipped_reason == "file_size_limit"
    assert result.scanned_file_count == 1


def test_python_map_rejects_path_escape_and_caps_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    (workspace / "inside.py").write_text("def okay(): pass\n", encoding="utf-8")
    (tmp_path / "outside.py").write_text("def secret(): pass\n", encoding="utf-8")

    escaped = build_python_repository_map(workspace, ["../outside.py"])
    assert escaped.files == []

    monkeypatch.setattr(python_map_module, "MAX_PYTHON_MAP_FILES", 1)
    capped = build_python_repository_map(workspace, ["inside.py", "missing.py"])
    assert capped.truncated is True
    assert [item.path for item in capped.files] == ["inside.py"]


def test_python_map_marks_symbol_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    (workspace / "app.py").write_text(
        "def first(): pass\ndef second(): pass\n", encoding="utf-8"
    )
    monkeypatch.setattr(python_map_module, "MAX_SYMBOLS_PER_FILE", 1)

    result = build_python_repository_map(workspace, ["app.py"])

    assert [symbol.name for symbol in result.files[0].symbols] == ["first"]
    assert result.files[0].symbols_truncated is True


def test_planner_symbol_candidates_follow_file_order_and_obey_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    (workspace / "a.py").write_text(
        "class Alpha:\n    def run(self): pass\n", encoding="utf-8"
    )
    (workspace / "b.py").write_text("def helper(): pass\n", encoding="utf-8")
    repository_map = build_python_repository_map(workspace, ["a.py", "b.py"])

    selected = planner_symbol_candidates(repository_map, ["b.py", "a.py"])

    assert [(item.path, item.name) for item in selected] == [
        ("b.py", "helper"),
        ("a.py", "Alpha"),
        ("a.py", "Alpha.run"),
    ]
    monkeypatch.setattr(python_map_module, "MAX_PLANNER_SYMBOL_CANDIDATES", 1)
    assert len(planner_symbol_candidates(repository_map, ["a.py", "b.py"])) == 1
