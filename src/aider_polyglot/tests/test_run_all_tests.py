"""Tests for which Exercism tests the verifier runs. They need no network and no Docker."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from aider_polyglot.adapter import AiderPolyglotAdapter

from aider_polyglot import utils

# The sed call in the test.sh template that re-enables disabled Java tests.
JAVA_SED = re.compile(r"sed -i -E '(s/@Disabled[^']*)'")


def generate(tmp_path: Path, language: str, files: dict[str, str]) -> Path:
    """Generate one task from a one-exercise track; files maps a relative path to its text."""
    exercise = tmp_path / "polyglot" / language / "exercises" / "practice" / "demo"
    for rel, text in files.items():
        path = exercise / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    (exercise / ".docs").mkdir()
    (exercise / ".docs" / "instructions.md").write_text("Do the thing.\n")
    adapter = AiderPolyglotAdapter(
        task_dir=tmp_path / "tasks",
        polyglot_repo_path=tmp_path / "polyglot",
        languages=language,
    )
    assert adapter.run(task_ids=[f"{language}_demo"]) == (1, 0)
    return tmp_path / "tasks" / f"polyglot_{language}_demo"


def config(solution: str, test: str, example: str) -> str:
    return json.dumps(
        {"files": {"solution": [solution], "test": [test], "example": [example]}}
    )


def enable_java_tests(source: str) -> str:
    """Apply the test.sh template's sed program to a Java test source."""
    template = Path(utils.__file__).parent / "task-template" / "tests" / "test.sh"
    program = JAVA_SED.search(template.read_text()).group(1)
    return subprocess.run(
        ["sed", "-E", program],
        input=source,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


# Every form of the annotation in polyglot-benchmark's Java tests at 7e0611e.
@pytest.mark.parametrize(
    "annotation",
    [
        '@Disabled("Remove to run test")',
        '@Disabled("Remove to run")',
        '@Disabled("Remove to run test.")',
    ],
)
def test_java_tests_disabled_with_a_reason_are_enabled(annotation: str) -> None:
    source = f"    {annotation}\n    @Test\n    public void second() {{}}\n"
    assert "@Disabled" not in enable_java_tests(source)


def test_java_bare_disabled_stays_as_in_aiders_harness() -> None:
    source = "    @Disabled\n    @Test\n    public void slow() {}\n"
    assert enable_java_tests(source) == source


def test_rust_tasks_ship_the_whole_tests_directory(tmp_path: Path) -> None:
    task_dir = generate(
        tmp_path,
        "rust",
        {
            ".meta/config.json": config(
                "src/lib.rs", "tests/demo.rs", ".meta/example.rs"
            ),
            ".meta/example.rs": "pub fn demo() {}\n",
            "Cargo.toml": '[package]\nname = "demo"\nversion = "0.1.0"\n',
            "src/lib.rs": "pub fn demo() {}\n",
            "tests/demo.rs": "#[test]\nfn first() {}\n",
            "tests/invalid/fixture.rs": "fn main() {}\n",
        },
    )
    assert (task_dir / "tests" / "tests" / "invalid" / "fixture.rs").is_file()


def _gnu_sed_or_skip() -> str:
    # GNU sed is required for `sed -i` (without backup arg) and `\b` word boundaries;
    # the task container image ships GNU sed.
    sed = shutil.which("gsed") or shutil.which("sed")
    if (
        not sed
        or subprocess.run(
            [sed, "--version"], capture_output=True, check=False
        ).returncode
    ):
        pytest.skip("needs GNU sed")
    return sed


def test_javascript_enables_xtest_only_as_aiders_harness_does() -> None:
    sed = _gnu_sed_or_skip()
    program = re.search(
        r"sed -i '([^']*)'", utils.get_test_staging_commands("javascript")
    ).group(1)
    source = "xtest('a', f);\nxit('b', f);\ntest.skip('c', f);\n"
    enabled = subprocess.run(
        [sed, program], input=source, capture_output=True, text=True, check=True
    ).stdout
    assert enabled == "test('a', f);\nxit('b', f);\ntest.skip('c', f);\n"


def _run_test_sh_sandbox(
    task_dir: Path,
    root: Path,
    extra_bins: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    app_dir = root / "app"
    tests_dir = root / "tests"
    logs_dir = root / "logs" / "verifier"
    bin_dir = root / "bin"
    shutil.copytree(task_dir / "environment" / "workspace", app_dir)
    shutil.copytree(task_dir / "tests", tests_dir)
    bin_dir.mkdir(parents=True, exist_ok=True)

    for name, body in extra_bins.items():
        exe = bin_dir / name
        exe.write_text(f"#!/bin/bash\n{body}\n", encoding="utf-8")
        exe.chmod(0o755)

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
    return subprocess.run(
        ["bash", "-c", script],
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )


def test_javascript_sed_failure_aborts_before_runner_without_reward(
    tmp_path: Path,
) -> None:
    task_dir = generate(
        tmp_path,
        "javascript",
        {
            ".meta/config.json": config("demo.js", "demo.spec.js", ".meta/proof.ci.js"),
            ".meta/proof.ci.js": "export const ok = () => true;\n",
            "package.json": '{"scripts": {"test": "jest"}}\n',
            "demo.js": "export const ok = () => false;\n",
            "demo.spec.js": "test('smoke', () => {});\nxtest('real', () => { throw new Error(); });\n",
        },
    )
    root = tmp_path / "run_js_sed_fail"
    stale = root / "logs" / "verifier" / "reward.txt"
    stale.parent.mkdir(parents=True)
    stale.write_text("1", encoding="utf-8")

    res = _run_test_sh_sandbox(
        task_dir,
        root,
        extra_bins={
            "npm": 'if [ "$1" = "install" ]; then exit 0; fi; grep -q "xtest(" demo.spec.js && exit 0 || exit 1',
            "sed": "exit 2",
        },
    )
    assert res.returncode != 0, (
        f"expected verifier failure, got 0:\n{res.stdout}\n{res.stderr}"
    )
    assert not stale.exists()


def test_java_sed_failure_aborts_without_reward_and_readonly_tests_dir_works(
    tmp_path: Path,
) -> None:
    task_dir = generate(
        tmp_path,
        "java",
        {
            ".meta/config.json": config(
                "src/main/java/Demo.java",
                "src/test/java/DemoTest.java",
                ".meta/src/reference/java/Demo.java",
            ),
            ".meta/src/reference/java/Demo.java": "class Demo {}\n",
            "build.gradle": "// stub\n",
            "src/main/java/Demo.java": "class Demo {}\n",
            "src/test/java/DemoTest.java": (
                '@Disabled("Remove to run test")\n@Test void second() {}\n'
            ),
        },
    )
    # 1. Broken sed must fail closed without invoking gradle or writing reward 1.
    root_fail = tmp_path / "run_java_sed_fail"
    res_fail = _run_test_sh_sandbox(
        task_dir,
        root_fail,
        extra_bins={
            "sed": "exit 2",
            "gradle": 'grep -q "@Disabled" src/test/java/DemoTest.java && exit 0 || exit 1',
        },
    )
    assert res_fail.returncode != 0
    assert not (root_fail / "logs" / "verifier" / "reward.txt").exists()

    # 2. Read-only $TEST_DIR must still rewrite the staged copy in /app/src/test/java.
    gnu_sed = _gnu_sed_or_skip()
    root_ro = tmp_path / "run_java_ro"
    shutil.copytree(task_dir / "environment" / "workspace", root_ro / "app")
    shutil.copytree(task_dir / "tests", root_ro / "tests")
    for p in [root_ro / "tests", *list((root_ro / "tests").rglob("*"))]:
        p.chmod(0o555 if p.is_dir() else 0o444)
    try:
        bin_dir = root_ro / "bin"
        bin_dir.mkdir()
        sed_bin = bin_dir / "sed"
        sed_bin.write_text(f'#!/bin/bash\nexec "{gnu_sed}" "$@"\n', encoding="utf-8")
        sed_bin.chmod(0o755)
        gradle = bin_dir / "gradle"
        gradle.write_text(
            '#!/bin/bash\ngrep -q "@Disabled" src/test/java/DemoTest.java && exit 1 || exit 0\n',
            encoding="utf-8",
        )
        gradle.chmod(0o755)
        script = (task_dir / "tests" / "test.sh").read_text(encoding="utf-8")
        for old, new in (
            ("/logs/verifier", str(root_ro / "logs" / "verifier")),
            ("/app/", f"{root_ro / 'app'}/"),
            ("cd /app", f"cd {root_ro / 'app'}"),
            ("/tests", str(root_ro / "tests")),
        ):
            script = script.replace(old, new)
        env = dict(os.environ)
        env["TEST_DIR"] = str(root_ro / "tests")
        env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
        res_ro = subprocess.run(
            ["bash", "-c", script],
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=30,
        )
        assert res_ro.returncode == 0, f"{res_ro.stdout}\n{res_ro.stderr}"
        assert (root_ro / "logs" / "verifier" / "reward.txt").read_text().strip() == "1"
    finally:
        for p in [root_ro / "tests", *list((root_ro / "tests").rglob("*"))]:
            p.chmod(0o755 if p.is_dir() else 0o644)


def test_colliding_workspace_directory_does_not_bypass_staged_tests(
    tmp_path: Path,
) -> None:
    task_dir = generate(
        tmp_path,
        "javascript",
        {
            ".meta/config.json": config("demo.js", "demo.spec.js", ".meta/proof.ci.js"),
            ".meta/proof.ci.js": "export const ok = () => true;\n",
            "package.json": '{"scripts": {"test": "jest"}}\n',
            "demo.js": "export const ok = () => false;\n",
            "demo.spec.js": "xtest('real', () => { throw new Error(); });\n",
        },
    )
    # Plant a directory at workspace/demo.spec.js before grading runs.
    colliding = task_dir / "environment" / "workspace" / "demo.spec.js"
    colliding.mkdir()
    (colliding / "fake.spec.js").write_text("test('fake', () => {});\n")

    gnu_sed = _gnu_sed_or_skip()
    extra = {
        "npm": (
            'if [ "$1" = "install" ]; then exit 0; fi; '
            '[ -f demo.spec.js ] && grep -q "^test(" demo.spec.js && exit 1 || exit 0'
        ),
        "sed": f'exec "{gnu_sed}" "$@"',
    }

    root = tmp_path / "run_collision"
    res = _run_test_sh_sandbox(task_dir, root, extra_bins=extra)
    assert res.returncode == 0, f"{res.stdout}\n{res.stderr}"
    assert (root / "logs" / "verifier" / "reward.txt").read_text().strip() == "0"


def test_candidate_tampering_with_verifier_log_dir_still_scores_zero(
    tmp_path: Path,
) -> None:
    task_dir = generate(
        tmp_path,
        "python",
        {
            ".meta/config.json": config("demo.py", "demo_test.py", ".meta/example.py"),
            ".meta/example.py": "def ok():\n    return True\n",
            "demo.py": "def ok():\n    return False\n",
            "demo_test.py": "def test_ok():\n    assert False\n",
        },
    )
    root = tmp_path / "run_tamper_logs"
    logs_dir = root / "logs" / "verifier"
    res = _run_test_sh_sandbox(
        task_dir,
        root,
        extra_bins={
            "pytest": f'rm -rf "{logs_dir}" && mkdir -p "{logs_dir}/reward.txt" && exit 1',
            "python3": f'rm -rf "{logs_dir}" && mkdir -p "{logs_dir}/reward.txt" && exit 1',
        },
    )
    assert res.returncode == 0, f"{res.stdout}\n{res.stderr}"
    reward = logs_dir / "reward.txt"
    assert reward.is_file()
    assert reward.read_text(encoding="utf-8").strip() == "0"
