"""Generation tests for the oracle layout. They need no network and no Docker."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from aider_polyglot.adapter import AiderPolyglotAdapter


def write_exercise(
    repo: Path,
    examples: dict[str, str],
    declared_examples: list[str] | None = None,
    declared_solutions: list[str] | None = None,
    declared_tests: list[str] | None = None,
) -> None:
    """Write a one-exercise Python track; examples maps a relative path to its text."""
    exercise = repo / "python" / "exercises" / "practice" / "demo"
    (exercise / ".meta").mkdir(parents=True)
    (exercise / ".docs").mkdir()
    (exercise / ".docs" / "instructions.md").write_text("Add two numbers.\n")
    (exercise / "demo.py").write_text("def add(a, b):\n    pass\n")
    (exercise / "demo_test.py").write_text("from demo import add\n")
    for rel, text in examples.items():
        path = exercise / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    config = {
        "files": {
            "solution": declared_solutions
            if declared_solutions is not None
            else ["demo.py"],
            "test": declared_tests if declared_tests is not None else ["demo_test.py"],
            "example": declared_examples
            if declared_examples is not None
            else list(examples),
        }
    }
    (exercise / ".meta" / "config.json").write_text(json.dumps(config))


def make_adapter(
    tmp_path: Path,
    examples: dict[str, str],
    declared_examples: list[str] | None = None,
    declared_solutions: list[str] | None = None,
    declared_tests: list[str] | None = None,
) -> AiderPolyglotAdapter:
    repo = tmp_path / "polyglot"
    write_exercise(
        repo,
        examples,
        declared_examples=declared_examples,
        declared_solutions=declared_solutions,
        declared_tests=declared_tests,
    )
    return AiderPolyglotAdapter(
        task_dir=tmp_path / "tasks", polyglot_repo_path=repo, languages="python"
    )


def test_reference_goes_to_solution_and_stays_out_of_the_image(tmp_path: Path) -> None:
    reference = "def add(a, b):\n    return a + b\n"
    adapter = make_adapter(tmp_path, {".meta/example.py": reference})

    assert adapter.run(task_ids=["python_demo"]) == (1, 0)

    task_dir = tmp_path / "tasks" / "polyglot_python_demo"
    oracle = task_dir / "solution" / "oracle"
    assert (oracle / "files" / "example.py").read_text() == reference
    assert (oracle / "manifest.txt").read_text() == "files/example.py|demo.py\n"
    # environment/ is the Docker build context: the reference must not be in it.
    environment = task_dir / "environment"
    assert not (environment / "workspace" / ".oracle").exists()
    assert all(
        reference not in path.read_text()
        for path in environment.rglob("*")
        if path.is_file()
    )


@pytest.mark.parametrize(
    ("examples", "declared_examples", "declared_solutions", "declared_tests"),
    [
        pytest.param({}, None, None, None, id="no example files"),
        pytest.param(
            {".meta/a/example.py": "A = 1\n", ".meta/b/example.py": "B = 1\n"},
            None,
            None,
            None,
            id="two examples with one basename",
        ),
        pytest.param(
            {".meta/example.py": "A = 1\n"},
            [".meta/example.py", ".meta/missing_helper.py"],
            None,
            None,
            id="multi-file example with one declared file missing",
        ),
        pytest.param(
            {".meta/example.py": "A = 1\n", ".meta/extra.py": "B = 1\n"},
            None,
            None,
            None,
            id="two examples mapping to one workspace destination",
        ),
        pytest.param(
            {".meta/example.py": "A = 1\n"},
            None,
            ["demo.py", "missing_solution.py"],
            None,
            id="declared solution file missing",
        ),
        pytest.param(
            {".meta/example.py": "A = 1\n"},
            None,
            None,
            ["demo_test.py", "missing_test.py"],
            id="declared test file missing",
        ),
    ],
)
def test_task_without_a_usable_reference_is_not_generated(
    tmp_path: Path,
    examples: dict[str, str],
    declared_examples: list[str] | None,
    declared_solutions: list[str] | None,
    declared_tests: list[str] | None,
) -> None:
    adapter = make_adapter(
        tmp_path,
        examples,
        declared_examples=declared_examples,
        declared_solutions=declared_solutions,
        declared_tests=declared_tests,
    )

    assert adapter.run(task_ids=["python_demo"]) == (0, 1)
    assert not (tmp_path / "tasks" / "polyglot_python_demo").exists()
