from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from sldbench.adapter import TASK_NAMES, TASK_SCHEMA_MAP, SLDBenchAdapter

EXPECTED_REVISION = "721b846056f031737ff7fa72572c021324e3ec0e"


def render_all_tasks(tmp_path: Path) -> Path:
    out_dir = tmp_path / "tasks"
    SLDBenchAdapter(output_dir=out_dir).run()
    return out_dir


def make_datasets_stub(stub_dir: Path, mode: str, fallback_hub_dir: Path) -> None:
    stub_dir.mkdir(parents=True, exist_ok=True)
    (stub_dir / "datasets.py").write_text(
        f"""from __future__ import annotations
import json
import os
from pathlib import Path
import pandas as pd

MODE = {mode!r}
SCHEMA = {TASK_SCHEMA_MAP!r}
FALLBACK_HUB = Path({str(fallback_hub_dir)!r})

class _Split:
    def __init__(self, df):
        self._df = df
    def to_pandas(self):
        return self._df

def load_dataset(repo_id, name=None, split=None, revision=None, cache_dir=None, **kwargs):
    # Mirror huggingface_hub.hf_hub_download, which writes into HF_HUB_CACHE
    # rather than datasets.load_dataset's cache_dir parameter.
    hub_cache = Path(os.environ.get("HF_HUB_CACHE") or FALLBACK_HUB)
    hub_cache.mkdir(parents=True, exist_ok=True)
    hub_sentinel = hub_cache / "test-00000-of-00001.parquet"
    hub_sentinel.write_text("secret-hub-parquet", encoding="utf-8")

    log_path = os.environ.get("STUB_CALL_LOG")
    if log_path:
        Path(log_path).write_text(
            json.dumps({{
                "repo_id": repo_id,
                "name": name,
                "split": split,
                "revision": revision,
                "cache_dir": cache_dir,
                "hub_sentinel": str(hub_sentinel),
            }}),
            encoding="utf-8",
        )
    if cache_dir:
        (Path(cache_dir) / "sentinel.arrow").write_text("secret-test-rows", encoding="utf-8")
    if MODE == "connection_error":
        raise ConnectionError("simulated cold-cache download failure")
    schema = SCHEMA[name]
    features = schema["feature_names"]
    targets = schema["target_name"]
    if isinstance(targets, str):
        targets = [targets]
    rows = []
    for idx in (1.0, 2.0, 3.0):
        row = {{"group": "g1"}}
        for f in features:
            row[f] = idx
        for t in targets:
            row[t] = 2.0 * idx + 1.0
        rows.append(row)
    return _Split(pd.DataFrame(rows))
""",
        encoding="utf-8",
    )


def run_task_in_sandbox(
    task_dir: Path,
    root: Path,
    stub_dir: Path,
    python_exe: str = sys.executable,
) -> subprocess.CompletedProcess[str]:
    (root / "app").mkdir(parents=True, exist_ok=True)
    tests_copy = root / "tests"
    tests_copy.mkdir(parents=True, exist_ok=True)
    for src in (task_dir / "tests").iterdir():
        (tests_copy / src.name).write_text(
            src.read_text(encoding="utf-8"), encoding="utf-8"
        )

    for name in ("test.sh", "test_outputs.py"):
        p = tests_copy / name
        text = p.read_text(encoding="utf-8")
        for old, new in (
            ("/logs/verifier", str(root / "logs" / "verifier")),
            ("/app/", f"{root / 'app'}/"),
            ("/tests", str(tests_copy)),
        ):
            text = text.replace(old, new)
        p.write_text(text, encoding="utf-8")

    env = dict(os.environ)
    env["PYTHONPATH"] = str(stub_dir)
    env["STUB_CALL_LOG"] = str(root / "call.json")
    venv_bin = Path(python_exe).parent
    env["PATH"] = f"{venv_bin}:{env.get('PATH', '')}"

    return subprocess.run(
        ["bash", str(tests_copy / "test.sh")],
        cwd=root / "app",
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )


def test_cold_cache_connection_error_fails_verifier_without_writing_reward(
    tmp_path: Path,
) -> None:
    tasks_dir = render_all_tasks(tmp_path)
    stub_dir = tmp_path / "stub_err"
    make_datasets_stub(
        stub_dir, mode="connection_error", fallback_hub_dir=tmp_path / "hub"
    )

    for task_name in TASK_NAMES:
        root = tmp_path / "runs" / task_name
        (root / "app").mkdir(parents=True)
        (root / "app" / "law.py").write_text(
            "def law(input_data, group):\n    return input_data\n",
            encoding="utf-8",
        )
        (root / "app" / "explain.md").write_text("notes\n", encoding="utf-8")
        verifier_dir = root / "logs" / "verifier"
        verifier_dir.mkdir(parents=True)
        for stale in ("reward.txt", "reward.json"):
            (verifier_dir / stale).write_text("1.0", encoding="utf-8")

        res = run_task_in_sandbox(tasks_dir / task_name, root, stub_dir)
        assert res.returncode != 0, (
            f"{task_name} unexpectedly exited 0: {res.stdout}\n{res.stderr}"
        )
        assert not (verifier_dir / "reward.txt").exists()
        assert not (verifier_dir / "reward.json").exists()


def test_train_and_test_splits_pin_same_revision_and_clean_hub_and_arrow_caches(
    tmp_path: Path,
) -> None:
    tasks_dir = render_all_tasks(tmp_path)
    stub_dir = tmp_path / "stub_ok"
    fallback_hub = tmp_path / "default_hub_cache"
    make_datasets_stub(stub_dir, mode="ok", fallback_hub_dir=fallback_hub)

    task_name = "sft_scaling_law"
    dockerfile = (tasks_dir / task_name / "environment" / "Dockerfile").read_text(
        encoding="utf-8"
    )
    assert f"revision={EXPECTED_REVISION!r}" in dockerfile
    assert "split='train'" in dockerfile

    root = tmp_path / "run_ok"
    (root / "app").mkdir(parents=True)
    (root / "app" / "explain.md").write_text("Explanation.\n", encoding="utf-8")
    (root / "app" / "law.py").write_text(
        f"""from pathlib import Path
import json

def law(input_data, group):
    call = json.loads(Path({str(root / "call.json")!r}).read_text())
    cache_dir = call.get("cache_dir")
    hub_sentinel = call.get("hub_sentinel")
    assert cache_dir and not Path(cache_dir).exists(), "Arrow cache_dir leaked into law() runtime"
    assert hub_sentinel and not Path(hub_sentinel).exists(), "HF_HUB_CACHE parquet leaked into law() runtime"
    return [{{"sft_loss": 2.0 * row["sft_data_size"] + 1.0}} for row in input_data]
""",
        encoding="utf-8",
    )
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "datasets.py").write_text(
        "raise RuntimeError('hijacked by stray /tests/datasets.py')\n",
        encoding="utf-8",
    )

    res = run_task_in_sandbox(tasks_dir / task_name, root, stub_dir)
    assert res.returncode == 0, f"{res.stdout}\n{res.stderr}"
    assert not fallback_hub.exists()
    call = json.loads((root / "call.json").read_text(encoding="utf-8"))
    assert call["revision"] == EXPECTED_REVISION
    assert call["split"] == "test"
    reward = float((root / "logs" / "verifier" / "reward.txt").read_text().strip())
    assert reward == pytest.approx(1.0)


def test_missing_deliverables_stop_in_test_sh_without_reward_as_on_main(
    tmp_path: Path,
) -> None:
    tasks_dir = render_all_tasks(tmp_path)
    stub_dir = tmp_path / "stub_nop"
    make_datasets_stub(stub_dir, mode="ok", fallback_hub_dir=tmp_path / "hub")

    root = tmp_path / "run_nop"
    res = run_task_in_sandbox(tasks_dir / "vocab_scaling_law", root, stub_dir)
    assert res.returncode != 0
    assert not (root / "logs" / "verifier" / "reward.txt").exists()


def test_all_eight_oracle_solutions_run_through_solve_sh_and_test_sh(
    tmp_path: Path,
) -> None:
    tasks_dir = render_all_tasks(tmp_path)
    stub_dir = tmp_path / "stub_oracle"
    make_datasets_stub(stub_dir, mode="ok", fallback_hub_dir=tmp_path / "hub")

    for task_name in TASK_NAMES:
        root = tmp_path / "oracle_runs" / task_name
        (root / "app").mkdir(parents=True)
        solve_text = (tasks_dir / task_name / "solution" / "solve.sh").read_text(
            encoding="utf-8"
        )
        solve_text = solve_text.replace("/app/", f"{root / 'app'}/")
        subprocess.run(["bash", "-c", solve_text], check=True, timeout=30)

        res = run_task_in_sandbox(tasks_dir / task_name, root, stub_dir)
        assert res.returncode == 0, f"{task_name}: {res.stdout}\n{res.stderr}"
        reward = float((root / "logs" / "verifier" / "reward.txt").read_text().strip())
        assert -1.0 <= reward <= 1.0
