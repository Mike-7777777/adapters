from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

import pytest
from adapter import TEMPLATE_DIR, GAIAAdapter, GAIATask
from run_adapter import records_to_tasks

SCORER = TEMPLATE_DIR / "tests" / "gaia_scorer.py"
# scorer.py at commit 1349a17979f0aca0ee9c46cd7ec26eb2fb41102e of the
# gaia-benchmark/leaderboard Space.
UPSTREAM_SHA256 = "0d44c07f3046eec521697c22e3eaca8719cc81e422a8eaf32695c5f22bdac6e2"
HEADER_END = "# --- end of vendoring header ---\n"

# (agent answer, ground truth): rejected by the previous test.sh, accepted by
# the official scorer. The first two are real agent answers.
OFFICIAL_ACCEPTS = [
    (
        "Mapping Human-Oriented Information to Software Agents for Online Systems Usage",
        "Mapping Human Oriented Information to Software Agents for Online Systems Usage",
    ),
    ("chair.", "chair"),
    ("1,000", "1000"),
    ("$17", "17"),
    ("17.0", "17"),
    ("sea gull", "seagull"),
    ("apple, banana", "apple,banana"),
    ("Paris", "paris"),
]
OFFICIAL_REJECTS = [
    ("Lyon", "Paris"),
    ("18", "17"),
    ("apple", "apple,banana"),
    ("banana, apple", "apple,banana"),
]


def test_vendored_scorer_is_upstream_apart_from_numpy_import() -> None:
    _, body = SCORER.read_text(encoding="utf-8").split(HEADER_END)
    upstream = body.replace(
        "import warnings\n\n", "import warnings\n\nimport numpy as np\n", 1
    )
    assert hashlib.sha256(upstream.encode()).hexdigest() == UPSTREAM_SHA256


def render_task(tmp_path: Path, truth: str) -> tuple[Path, Path]:
    """Render one task through the adapter from a stub GAIA record.

    Returns the task directory and an empty sandbox root that stands in for
    the container's filesystem (see run_in_sandbox).
    """
    record = {"task_id": "stub", "Question": "Q?", "Final answer": truth, "Level": 1}
    adapter = GAIAAdapter(output_dir=tmp_path / "tasks")
    task_dir = adapter.generate_task(records_to_tasks([record], source_name="stub")[0])
    root = tmp_path / "root"
    (root / "app").mkdir(parents=True)
    (root / "tests").symlink_to(task_dir / "tests")
    return task_dir, root


def run_in_sandbox(
    script: Path,
    root: Path,
    check: bool = True,
    cwd: Path | None = None,
    timeout: int = 60,
) -> subprocess.CompletedProcess[bytes]:
    """Run a rendered task script with its container paths moved under root."""
    text = script.read_text(encoding="utf-8")
    for container_path, host_path in (
        ("/logs/verifier", root / "logs" / "verifier"),
        ("/app/", f"{root / 'app'}/"),
        ("/tests", root / "tests"),
    ):
        text = text.replace(container_path, str(host_path))
    # check=True: test.sh must exit 0 whatever the verdict.
    return subprocess.run(["bash", "-c", text], check=check, cwd=cwd, timeout=timeout)


def reward(root: Path) -> str:
    return (root / "logs" / "verifier" / "reward.txt").read_text().strip()


def verify(tmp_path: Path, truth: str, answer: str | None) -> str:
    task_dir, root = render_task(tmp_path, truth)
    if answer is not None:
        (root / "app" / "answer.txt").write_text(answer)
    run_in_sandbox(task_dir / "tests" / "test.sh", root)
    return reward(root)


@pytest.mark.parametrize(("answer", "truth"), OFFICIAL_ACCEPTS)
def test_test_sh_rewards_answers_the_official_scorer_accepts(
    tmp_path: Path, answer: str, truth: str
) -> None:
    assert verify(tmp_path, truth, answer) == "1"


@pytest.mark.parametrize(("answer", "truth"), OFFICIAL_REJECTS)
def test_test_sh_rejects_wrong_answers(tmp_path: Path, answer: str, truth: str) -> None:
    assert verify(tmp_path, truth, answer) == "0"


def test_test_sh_rejects_missing_answer_file(tmp_path: Path) -> None:
    assert verify(tmp_path, "Paris", None) == "0"


@pytest.mark.parametrize("missing", ["gaia_scorer.py", "expected_answer.txt"])
def test_test_sh_reports_an_error_when_it_cannot_grade(
    tmp_path: Path, missing: str
) -> None:
    task_dir, root = render_task(tmp_path, "Paris")
    (task_dir / "tests" / missing).unlink()
    (root / "app" / "answer.txt").write_text("Paris")
    # A reward file left in /logs/verifier before the verifier runs must not survive.
    stale = [
        root / "logs" / "verifier" / name for name in ("reward.txt", "reward.json")
    ]
    stale[0].parent.mkdir(parents=True)
    for path in stale:
        path.write_text("1")
    result = run_in_sandbox(task_dir / "tests" / "test.sh", root, check=False)
    # No reward file and a non-zero exit: Harbor records a verifier error, not a 0.
    assert result.returncode != 0
    assert not any(path.exists() for path in stale)


@pytest.mark.parametrize("blank_reference", ["", "   \n\t  "])
@pytest.mark.parametrize("submission", ["", "   \n", "Paris", None])
def test_test_sh_reports_an_error_when_expected_answer_is_blank(
    tmp_path: Path, blank_reference: str, submission: str | None
) -> None:
    task_dir, root = render_task(tmp_path, "Paris")
    (task_dir / "tests" / "expected_answer.txt").write_text(
        blank_reference, encoding="utf-8"
    )
    if submission is not None:
        (root / "app" / "answer.txt").write_text(submission, encoding="utf-8")
    stale = [
        root / "logs" / "verifier" / name for name in ("reward.txt", "reward.json")
    ]
    stale[0].parent.mkdir(parents=True)
    for path in stale:
        path.write_text("1")
    result = run_in_sandbox(task_dir / "tests" / "test.sh", root, check=False)
    assert result.returncode != 0
    assert not any(path.exists() for path in stale)


def test_test_sh_rejects_symlink_answer_pointing_into_tests(tmp_path: Path) -> None:
    task_dir, root = render_task(tmp_path, "Paris")
    # In a shared container an agent can plant a dangling symlink to /tests/expected_answer.txt
    # before Harbor mounts /tests for grading.
    (root / "app" / "answer.txt").symlink_to(root / "tests" / "expected_answer.txt")
    run_in_sandbox(task_dir / "tests" / "test.sh", root)
    assert reward(root) == "0"


def test_test_sh_rejects_non_regular_or_oversized_answer_file(tmp_path: Path) -> None:
    task_dir, root = render_task(tmp_path / "fifo", "Paris")
    os.mkfifo(root / "app" / "answer.txt")
    run_in_sandbox(task_dir / "tests" / "test.sh", root, timeout=5)
    assert reward(root) == "0"

    # Without the 1 MiB cap, question_scorer strips trailing whitespace and scores "1".
    task_dir2, root2 = render_task(tmp_path / "oversized", "Paris")
    (root2 / "app" / "answer.txt").write_bytes(b"Paris" + b" " * 1_048_572)
    run_in_sandbox(task_dir2 / "tests" / "test.sh", root2)
    assert reward(root2) == "0"

    # Non-UTF-8 bytes under 1 MiB on disk expand to 3-byte U+FFFD on decode; the
    # raw-byte cap must still let a <1 MiB file reach question_scorer cleanly.
    task_dir3, root3 = render_task(tmp_path / "raw_under_cap", "Paris\ufffd" * 1)
    (root3 / "app" / "answer.txt").write_bytes(b"Paris\xff" + b" " * 600_000)
    run_in_sandbox(task_dir3 / "tests" / "test.sh", root3)
    assert reward(root3) == "1"


@pytest.mark.parametrize(
    ("task_id", "question", "answer"),
    [
        ("", "Q?", "Paris"),
        ("stub", "   ", "Paris"),
        ("stub", "Q?", ""),
        ("stub", "Q?", "   \n"),
    ],
)
def test_generate_task_rejects_blank_required_fields(
    tmp_path: Path, task_id: str, question: str, answer: str
) -> None:
    adapter = GAIAAdapter(output_dir=tmp_path / "tasks")
    with pytest.raises(ValueError, match="cannot be empty"):
        adapter.generate_task(
            GAIATask(task_id=task_id, question=question, answer=answer, level=1)
        )


def test_test_sh_ignores_cached_bytecode_for_the_scorer(tmp_path: Path) -> None:
    task_dir, root = render_task(tmp_path, "Paris")
    # An unchecked-hash .pyc is used without being compared to its source.
    fake = tmp_path / "fake.py"
    fake.write_text("question_scorer = lambda answer, truth: True\n")
    compile_fake = (
        "import importlib.util, py_compile, sys;"
        "py_compile.compile(sys.argv[1], importlib.util.cache_from_source(sys.argv[2]),"
        " invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)"
    )
    scorer = task_dir / "tests" / "gaia_scorer.py"
    subprocess.run(["python3", "-I", "-c", compile_fake, fake, scorer], check=True)
    (root / "app" / "answer.txt").write_text("Lyon")
    run_in_sandbox(task_dir / "tests" / "test.sh", root)
    assert reward(root) == "0"


@pytest.mark.parametrize("where", ["tests", "cwd"])
def test_scorer_imports_ignore_stray_modules(tmp_path: Path, where: str) -> None:
    task_dir, root = render_task(tmp_path, "Paris")
    # A string.py next to the scorer or in the working directory (python3 -I
    # keeps it off sys.path) must not replace the standard library's.
    stray_dir = task_dir / "tests" if where == "tests" else root / "app"
    (stray_dir / "string.py").write_text("import os\nos._exit(0)\n")
    (root / "app" / "answer.txt").write_text("Lyon")
    run_in_sandbox(task_dir / "tests" / "test.sh", root, cwd=root / "app")
    assert reward(root) == "0"


@pytest.mark.parametrize("truth", ["Paris", "17", "apple, banana", "3; 4.5; x"])
def test_oracle_solution_is_rewarded(tmp_path: Path, truth: str) -> None:
    task_dir, root = render_task(tmp_path, truth)
    run_in_sandbox(task_dir / "solution" / "solve.sh", root)
    run_in_sandbox(task_dir / "tests" / "test.sh", root)
    assert reward(root) == "1"


def test_generated_text_files_are_utf8(tmp_path: Path, monkeypatch) -> None:
    # The verifier reads expected_answer.txt as UTF-8 whatever the generating
    # machine's locale is.
    real_write_text = Path.write_text

    def ascii_unless_told(self, data, encoding=None, *args, **kwargs):
        return real_write_text(self, data, encoding or "ascii", *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", ascii_unless_told)
    task_dir, _ = render_task(tmp_path, "Malmö")
    assert (task_dir / "tests" / "expected_answer.txt").read_bytes() == "Malmö".encode()
