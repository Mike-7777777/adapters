"""Editor files reach the agent's workspace and match the grader's copy."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

import aider_polyglot.adapter as adapter_mod
import pytest
from aider_polyglot.adapter import AiderPolyglotAdapter

# One exercise per language, shaped like java/alphametics and go/sublist in
# polyglot-benchmark: solution file, editor files, test file, example file.
CASES = {
    "java": (
        "src/main/java/Demo.java",
        ["src/main/java/DemoException.java"],
        "src/test/java/DemoTest.java",
        ".meta/src/reference/java/Demo.java",
    ),
    "go": (
        "demo.go",
        ["relations.go", "cases_test.go"],
        "demo_test.go",
        ".meta/example.go",
    ),
}


def generate(tmp_path: Path, language: str) -> Path:
    solution, editor, test, example = CASES[language]
    exercise = tmp_path / "polyglot" / language / "exercises" / "practice" / "demo"
    config = {
        "files": {
            "solution": [solution],
            "test": [test],
            "example": [example],
            "editor": editor,
        }
    }
    files = {
        solution: "stub\n",
        **{rel: f"editor {rel}\n" for rel in editor},
        test: "test\n",
        example: "reference\n",
        ".meta/config.json": json.dumps(config),
        ".docs/instructions.md": "Do the thing.\n",
    }
    for rel, text in files.items():
        path = exercise / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    adapter = AiderPolyglotAdapter(
        task_dir=tmp_path / "tasks",
        polyglot_repo_path=tmp_path / "polyglot",
        languages=language,
    )
    assert adapter.run(task_ids=[f"{language}_demo"]) == (1, 0)
    return tmp_path / "tasks" / f"polyglot_{language}_demo"


def oracle_manifest(task: Path) -> list[str]:
    """Lines of the oracle payload's manifest: files/<name>|<destination in /app>."""
    plain = task / "solution" / "oracle" / "manifest.txt"
    if plain.is_file():
        return plain.read_text(encoding="utf-8").splitlines()
    enc = task / "environment" / "workspace" / ".oracle" / "solution.enc"
    tar = subprocess.run(
        ["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2"]
        + ["-pass", f"pass:{adapter_mod.DEFAULT_ORACLE_SECRET}", "-in", str(enc)],
        capture_output=True,
        check=True,
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(tar)) as payload:
        return payload.extractfile("payload/manifest.txt").read().decode().splitlines()


@pytest.mark.parametrize("language", sorted(CASES))
def test_editor_files_are_in_the_workspace_and_in_tests(
    tmp_path: Path, language: str
) -> None:
    _, editor, test, example = CASES[language]
    task = generate(tmp_path, language)
    workspace = task / "environment" / "workspace"
    for rel in editor:
        assert (task / "tests" / rel).read_text() == f"editor {rel}\n"
        # Go's cases_test.go holds the test cases, which stay hidden.
        assert (workspace / rel).exists() == (not rel.endswith("_test.go"))
    assert (workspace / editor[0]).read_text() == f"editor {editor[0]}\n"
    assert not (workspace / test).exists()
    assert not (workspace / example).exists()


@pytest.mark.parametrize("language", sorted(CASES))
def test_oracle_still_replaces_the_solution_file(tmp_path: Path, language: str) -> None:
    solution, _, _, example = CASES[language]
    task = generate(tmp_path, language)
    assert oracle_manifest(task) == [f"files/{Path(example).name}|{solution}"]


def test_java_workspace_editor_helper_wins_and_oracle_helpers_do_not_leak_to_tests(
    tmp_path: Path,
) -> None:
    exercise = tmp_path / "polyglot" / "java" / "exercises" / "practice" / "demo"
    workspace_helper = "class TreeNode { int getNodeId() { return 1; } }\n"
    stale_meta_helper = "class TreeNode { public int getNodeId() { return 2; } }\n"
    files = {
        "src/main/java/Demo.java": "class Demo {}\n",
        "src/main/java/TreeNode.java": workspace_helper,
        "src/test/java/DemoTest.java": "class DemoTest {}\n",
        ".meta/src/reference/java/Demo.java": "class Demo { PrivateCard c; }\n",
        ".meta/src/reference/java/TreeNode.java": stale_meta_helper,
        ".meta/src/reference/java/PrivateCard.java": "class PrivateCard {}\n",
        ".meta/config.json": json.dumps(
            {
                "files": {
                    "solution": ["src/main/java/Demo.java"],
                    "editor": ["src/main/java/TreeNode.java"],
                    "test": ["src/test/java/DemoTest.java"],
                    "example": [
                        ".meta/src/reference/java/Demo.java",
                        ".meta/src/reference/java/PrivateCard.java",
                    ],
                }
            }
        ),
        ".docs/instructions.md": "Build tree.\n",
    }
    for rel, text in files.items():
        path = exercise / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    adapter = AiderPolyglotAdapter(
        task_dir=tmp_path / "tasks",
        polyglot_repo_path=tmp_path / "polyglot",
        languages="java",
    )
    assert adapter.run(task_ids=["java_demo"]) == (1, 0)
    task = tmp_path / "tasks" / "polyglot_java_demo"

    # Workspace and grader carry the exact same files.editor version.
    assert (
        task / "environment" / "workspace" / "src/main/java/TreeNode.java"
    ).read_text() == workspace_helper
    assert (
        task / "tests" / "src/main/java/TreeNode.java"
    ).read_text() == workspace_helper
    # Oracle-only helper classes stay out of tests/src/main/java so agent builds
    # cannot collide with reference-private classes at grading time.
    assert not (task / "tests" / "src/main/java/PrivateCard.java").exists()
    assert sorted(oracle_manifest(task)) == [
        "files/Demo.java|src/main/java/Demo.java",
        "files/PrivateCard.java|src/main/java/PrivateCard.java",
    ]


def test_undeclared_go_helpers_reach_workspace_and_oracle_replaces_solution(
    tmp_path: Path,
) -> None:
    exercise = tmp_path / "polyglot" / "go" / "exercises" / "practice" / "counter"
    files = {
        "counter.go": "package counter\n",
        "interface.go": "package counter\ntype Counter interface{}\n",
        "impl1.go": "package counter\n",
        "counter_test.go": "package counter\n",
        ".meta/example.go": "package counter\n// solved\n",
        ".meta/config.json": json.dumps(
            {
                "files": {
                    "solution": ["counter.go"],
                    "test": ["counter_test.go"],
                    "example": [".meta/example.go"],
                }
            }
        ),
        ".docs/instructions.md": "Count.\n",
    }
    for rel, text in files.items():
        path = exercise / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    adapter = AiderPolyglotAdapter(
        task_dir=tmp_path / "tasks",
        polyglot_repo_path=tmp_path / "polyglot",
        languages="go",
    )
    assert adapter.run(task_ids=["go_counter"]) == (1, 0)
    task = tmp_path / "tasks" / "polyglot_go_counter"
    workspace = task / "environment" / "workspace"

    assert (workspace / "interface.go").is_file()
    assert (workspace / "impl1.go").is_file()
    assert (task / "tests" / "interface.go").is_file()
    assert oracle_manifest(task) == ["files/example.go|counter.go"]


@pytest.mark.parametrize("language", ["java", "go"])
def test_grader_restores_readonly_editor_helper_before_running_tests(
    tmp_path: Path, language: str
) -> None:
    task = generate(tmp_path, language)
    helper_rel = CASES[language][1][0]
    expected = f"editor {helper_rel}\n"

    if language == "go":
        assert "cp -n" not in (task / "tests" / "test.sh").read_text(encoding="utf-8")

    root = tmp_path / f"run_{language}"
    app_dir = root / "app"
    tests_dir = root / "tests"
    logs_dir = root / "logs" / "verifier"
    logs_dir.mkdir(parents=True)
    shutil.copytree(task / "environment" / "workspace", app_dir)
    shutil.copytree(task / "tests", tests_dir)
    if language == "java":
        (app_dir / "build.gradle").write_text("// stub\n", encoding="utf-8")

    # Simulate an agent mutating the read-only editor helper in /app.
    (app_dir / helper_rel).write_text("tampered by agent\n", encoding="utf-8")

    bin_dir = root / "bin"
    bin_dir.mkdir()
    if language == "java":
        gnu_sed = shutil.which("gsed") or shutil.which("sed")
        if (
            not gnu_sed
            or subprocess.run(
                [gnu_sed, "--version"], capture_output=True, check=False
            ).returncode
        ):
            pytest.skip("needs GNU sed")
        sed_bin = bin_dir / "sed"
        sed_bin.write_text(f'#!/bin/bash\nexec "{gnu_sed}" "$@"\n', encoding="utf-8")
        sed_bin.chmod(0o755)
    runner = "gradle" if language == "java" else "go"
    stub = bin_dir / runner
    stub.write_text(
        f'#!/bin/bash\n[ "$(cat {helper_rel!r})" = {expected.strip()!r} ] && exit 0 || exit 1\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)

    script = (tests_dir / "test.sh").read_text(encoding="utf-8")
    for old, new in (
        ("/logs/verifier", str(logs_dir)),
        ("/app/", f"{app_dir}/"),
        ("cd /app", f"cd {app_dir}"),
        ("/tests", str(tests_dir)),
    ):
        script = script.replace(old, new)

    env = dict(os.environ)
    env["TEST_DIR"] = str(tests_dir)
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    res = subprocess.run(
        ["bash", "-c", script],
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert res.returncode == 0, f"{res.stdout}\n{res.stderr}"
    assert (logs_dir / "reward.txt").read_text().strip() == "1"
