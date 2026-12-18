from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest

from foundry_orchestrator import inventory as inventory_module
from foundry_orchestrator.inventory import (
    RepositoryFile,
    RepositoryInventory,
    build_repository_inventory,
    classify_language,
    planner_file_candidates,
)


def test_classifies_common_source_and_config_files() -> None:
    assert classify_language("src/main.PY") == "python"
    assert classify_language("web/App.tsx") == "typescript"
    assert classify_language("config/pyproject.toml") == "toml"
    assert classify_language("assets/logo.svg") == "other"


def test_planner_candidates_prioritize_python_files_and_obey_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inventory = RepositoryInventory(
        file_count=4,
        files=[
            RepositoryFile(path="README.md", language="markdown"),
            RepositoryFile(path="src/app.py", language="python"),
            RepositoryFile(path="tests/test_app.py", language="python"),
            RepositoryFile(path="web/app.ts", language="typescript"),
        ],
        language_counts={"markdown": 1, "python": 2, "typescript": 1},
        truncated=False,
    )

    assert planner_file_candidates(inventory) == [
        "src/app.py",
        "tests/test_app.py",
        "README.md",
    ]

    monkeypatch.setattr(inventory_module, "MAX_PLANNER_CANDIDATE_FILES", 1)
    assert planner_file_candidates(inventory) == ["src/app.py"]


def test_inventory_lists_only_tracked_files_and_respects_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    test_root = Path(__file__).resolve().parents[2] / "data" / "inventory-tests"
    test_root.mkdir(parents=True, exist_ok=True)
    repository = test_root / uuid4().hex
    repository.mkdir()
    try:
        subprocess.run(
            ["git", "init", str(repository)], check=True, capture_output=True
        )
        (repository / "src").mkdir()
        (repository / "src" / "main.py").write_text("print('ok')\n", encoding="utf-8")
        (repository / "README.md").write_text("tracked\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repository), "add", "--all"], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(repository),
                "-c",
                "user.name=Foundry Test",
                "-c",
                "user.email=foundry-test@example.com",
                "commit",
                "-m",
                "inventory fixture",
            ],
            check=True,
            capture_output=True,
        )
        (repository / "untracked.py").write_text(
            "ignored by Git listing", encoding="utf-8"
        )

        inventory = build_repository_inventory(repository)

        assert [item.path for item in inventory.files] == ["README.md", "src/main.py"]
        assert inventory.language_counts == {"markdown": 1, "python": 1}
        assert inventory.file_count == 2
        assert inventory.truncated is False

        monkeypatch.setattr(inventory_module, "MAX_INVENTORY_FILES", 1)
        capped = build_repository_inventory(repository)
        assert capped.file_count == 1
        assert capped.truncated is True
    finally:
        shutil.rmtree(repository, ignore_errors=True)
