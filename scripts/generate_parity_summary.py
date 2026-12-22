#!/usr/bin/env python3
"""Generate parity_summary.csv from all adapters' parity_experiment.json files.

In this repo adapters live under ``src/<adapter>/`` and the summary is written to
the repo-root ``parity_summary.csv``.
"""

import csv
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ADAPTERS_DIR = REPO_ROOT / "src"

KNOWN_VALUE_KEYS = {
    "original",
    "harbor",
    "tb_adapter",
    "original_json",
    "original_llm",
}

KNOWN_RUNS_KEYS = {
    "original_trials",
    "harbor_trials",
    "tb_adapter_trials",
    "original_runs",
    "harbor_runs",
    "original_json_trials",
    "original_llm_trials",
}

SKIP_METRIC_KEYS = {
    "benchmark_name",
    "metric",
    "harbor_std_error",
    "harbor_success_counts",
    "original_success_counts",
}

CSV_FIELDS = [
    "Name",
    "Harbor Status",
    "Harbor Adapter PR",
    "Metric",
    "Parity between",
    "Source value",
    "Source Std",
    "Source runs",
    "Target value",
    "Target Std",
    "Target runs",
    "Parity task num",
    "# runs",
    "Model",
    "Agent",
]


def parse_mean(value_str: str) -> str:
    """Extract the mean from '10.71 +/- 0.94' or '10.71 ± 0.94' or plain number."""
    if not value_str:
        return ""
    s = str(value_str).strip()
    m = re.match(r"^([+-]?\d+\.?\d*)", s)
    return m.group(1) if m else s


def parse_std(value_str: str) -> str:
    """Extract the std from '10.71 +/- 0.94' or '10.71 ± 0.94'."""
    if not value_str:
        return ""
    s = str(value_str).strip()
    m = re.search(r"[±]\s*([+-]?\d+\.?\d*)|[+]/-\s*([+-]?\d+\.?\d*)", s)
    if m:
        return m.group(1) or m.group(2)
    return ""


def format_runs(runs) -> str:
    """Format a list of run values as a comma-separated string."""
    if not runs or not isinstance(runs, list):
        return ""
    return ", ".join(str(r) for r in runs)


_TERMINAL_BENCH_NOTES_RE = re.compile(
    r"\bterminal[- ]?bench\b|(?<!\d)(?<!\d )\btb\b",
    re.IGNORECASE,
)


def _has_value(value) -> bool:
    """Return True when a metric field carries an actual score or run list (0 counts)."""
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, list):
        return any(_has_value(item) for item in value)
    return True


def _populated_value_keys(metric_dict: dict) -> list[str]:
    """Return canonical value keys that carry a summary value or non-empty run list."""
    seen: list[str] = []
    for k in metric_dict:
        if k in SKIP_METRIC_KEYS:
            continue
        if k in KNOWN_VALUE_KEYS:
            base = k
        elif k.endswith("_runs"):
            base = k[: -len("_runs")]
        elif k.endswith("_trials"):
            base = k[: -len("_trials")]
        else:
            continue
        if base not in KNOWN_VALUE_KEYS or base in seen:
            continue
        if _has_value(metric_dict.get(base)) or _has_value(
            metric_dict.get(find_runs_key(metric_dict, base))
        ):
            seen.append(base)
    return seen


def detect_sides(metric_dict: dict) -> tuple[str, str, str, str]:
    """Detect source and target keys from a metric entry.

    Returns (source_label, source_value_key, target_label, target_value_key).
    The 'target' is preferentially 'harbor'; the 'source' is the other side.
    """
    value_keys = _populated_value_keys(metric_dict)
    if not value_keys:
        value_keys = [
            k
            for k in metric_dict
            if k not in SKIP_METRIC_KEYS
            and k not in KNOWN_RUNS_KEYS
            and k in KNOWN_VALUE_KEYS
        ]

    if len(value_keys) >= 2:
        if "harbor" in value_keys:
            target = "harbor"
            others = [k for k in value_keys if k != "harbor"]
            source = "tb_adapter" if "tb_adapter" in others else others[0]
        elif "tb_adapter" in value_keys:
            target = "tb_adapter"
            source = [k for k in value_keys if k != "tb_adapter"][0]
        else:
            source, target = sorted(value_keys)[:2]
        return source, source, target, target
    elif len(value_keys) == 1:
        k = value_keys[0]
        if k == "harbor":
            return "", "", "harbor", "harbor"
        return k, k, "", ""
    else:
        return "original", "original", "harbor", "harbor"


def find_runs_key(metric_dict: dict, label: str) -> str:
    """Find the runs/trials key for a given side label, preferring one with values."""
    if not label:
        return ""
    present = [label + suffix for suffix in ("_runs", "_trials") if (label + suffix) in metric_dict]
    for key in present:
        if _has_value(metric_dict.get(key)):
            return key
    return present[0] if present else ""


def _infer_parity_between(entry: dict, metric: dict | None = None) -> str:
    """Infer parity_between from populated metric sides and notes when field is missing."""
    if metric is None:
        metrics = entry.get("metrics", [])
        if not metrics:
            return "harbor adapter x original"
        metric = metrics[0]

    populated = set(_populated_value_keys(metric))
    has_tb = "tb_adapter" in populated
    has_harbor = "harbor" in populated
    has_original = any(k.startswith("original") for k in populated)

    notes = entry.get("notes") if isinstance(entry.get("notes"), str) else ""

    if has_tb and has_harbor:
        return "harbor adapter x terminal-bench adapter"
    if has_tb and has_original:
        return "terminal-bench adapter x original"
    if has_harbor and has_original:
        if _TERMINAL_BENCH_NOTES_RE.search(notes):
            return "harbor adapter x terminal-bench adapter"
        return "harbor adapter x original"
    if has_harbor:
        return "harbor adapter only"
    if has_tb:
        return "terminal-bench adapter only"
    if has_original:
        return "original only"

    return "harbor adapter x original"


def process_adapter(adapter_dir: Path) -> list[dict]:
    """Process one adapter's parity_experiment.json and return CSV rows."""
    parity_file = adapter_dir / "parity_experiment.json"
    if not parity_file.exists():
        return []

    try:
        data = json.loads(parity_file.read_text())
    except (json.JSONDecodeError, OSError) as e:
        print(f"Warning: skipping {parity_file}: {e}", file=sys.stderr)
        return []

    if not isinstance(data, list):
        return []

    rows = []
    for entry in data:
        adapter_name = entry.get("adapter_name", adapter_dir.name)
        raw_parity_between = entry.get("parity_between")
        explicit_parity_between = (
            raw_parity_between.strip() if isinstance(raw_parity_between, str) else ""
        )
        adapter_pr_list = entry.get("adapter_pr", [])
        adapter_pr = adapter_pr_list[0] if adapter_pr_list else ""
        num_runs = entry.get("number_of_runs") or entry.get("number_of_trials", "")
        parity_task_num = entry.get("parity_benchmark_size", "")
        model = entry.get("model", "")
        agent = entry.get("agent", "")
        for metric in entry.get("metrics", []):
            metric_name = metric.get("metric", "")
            parity_between = explicit_parity_between or _infer_parity_between(
                entry, metric
            )

            source_label, source_vk, target_label, target_vk = detect_sides(metric)

            source_raw = metric.get(source_vk, "")
            target_raw = metric.get(target_vk, "")
            source_value = str(source_raw) if source_raw is not None else ""
            target_value = str(target_raw) if target_raw is not None else ""

            source_runs_key = find_runs_key(metric, source_label)
            target_runs_key = find_runs_key(metric, target_label)

            source_runs = format_runs(metric.get(source_runs_key, []))
            target_runs = format_runs(metric.get(target_runs_key, []))

            rows.append(
                {
                    "Name": adapter_name,
                    "Harbor Status": "Merged",
                    "Harbor Adapter PR": adapter_pr,
                    "Metric": metric_name,
                    "Parity between": parity_between,
                    "Source value": parse_mean(source_value),
                    "Source Std": parse_std(source_value),
                    "Source runs": source_runs,
                    "Target value": parse_mean(target_value),
                    "Target Std": parse_std(target_value),
                    "Target runs": target_runs,
                    "Parity task num": parity_task_num,
                    "# runs": num_runs,
                    "Model": model,
                    "Agent": agent,
                }
            )

    return rows


def main():
    import argparse

    parser = argparse.ArgumentParser(description="Generate parity summary CSV")
    parser.add_argument(
        "--output",
        "-o",
        type=Path,
        default=REPO_ROOT / "parity_summary.csv",
        help="Output CSV path (default: parity_summary.csv at repo root)",
    )
    parser.add_argument(
        "--no-header",
        action="store_true",
        help="Omit CSV header row (useful when Sheet has its own header)",
    )
    parser.add_argument(
        "--adapters-dir",
        type=Path,
        default=ADAPTERS_DIR,
        help="Path to adapters directory",
    )
    args = parser.parse_args()

    all_rows = []
    for adapter_dir in sorted(args.adapters_dir.iterdir()):
        if not adapter_dir.is_dir():
            continue
        rows = process_adapter(adapter_dir)
        all_rows.extend(rows)

    with args.output.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if not args.no_header:
            writer.writeheader()
        writer.writerows(all_rows)

    print(
        f"Generated {len(all_rows)} rows from {sum(1 for p in args.adapters_dir.iterdir() if p.is_dir())} adapters → {args.output}"
    )


if __name__ == "__main__":
    main()
