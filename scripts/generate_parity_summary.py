#!/usr/bin/env python3
"""Generate parity_summary.csv from all adapters' parity_experiment.json files.

In this repo adapters live under ``src/<adapter>/`` and the summary is written to
the repo-root ``parity_summary.csv``.
"""

import csv
import json
import math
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


_NON_VALUE_TOKENS = frozenset(
    {
        "n/a",
        "na",
        "null",
        "none",
        "nan",
        "-",
        "inf",
        "+inf",
        "-inf",
        "infinity",
        "+infinity",
        "-infinity",
    }
)
_STD_SPLIT_RE = re.compile(r"\s*(?:±|\+/-)\s*")


def _has_scalar_value(value) -> bool:
    """Return True when value is a valid summary score or run item (0 counts)."""
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return False
        head = _STD_SPLIT_RE.split(stripped, maxsplit=1)[0].strip().lower()
        return stripped.lower() not in _NON_VALUE_TOKENS and head not in _NON_VALUE_TOKENS
    return False


def _valid_runs(runs) -> list:
    """Return valid scalar elements from a runs/trials list."""
    if not isinstance(runs, list):
        return []
    return [item for item in runs if _has_scalar_value(item)]


def _has_runs(runs) -> bool:
    """Return True when a runs/trials field is a list containing at least one valid score."""
    return bool(_valid_runs(runs))


def format_runs(runs) -> str:
    """Format a list of run values as a comma-separated string."""
    valid = _valid_runs(runs)
    if not valid:
        return ""
    return ", ".join(str(r) for r in valid)


_TERMINAL_BENCH_NOTES_RE = re.compile(
    r"\bterminal[- ]?bench\b|(?<!\d)(?<!\d )\btb\b",
    re.IGNORECASE,
)

_COMPARISON_SEP_RE = re.compile(
    r"\s+x\s+|\s*×\s*|\s+vs\.?\s+|\s+versus\s+",
    re.IGNORECASE,
)
_HARBOR_ONLY_RE = re.compile(r"\bharbor[- ]?only\b", re.IGNORECASE)
_NEGATED_HARBOR_ONLY_RE = re.compile(r"\bnot\s+harbor[- ]?only\b", re.IGNORECASE)
_NEGATED_SIDE_RE = re.compile(
    r"\bnot\s+(?:the\s+|a\s+)?"
    r"(?:terminal[- ]?bench(?:\s+adapter)?|tb_adapter|tb|original_json|original_llm|original|harbor(?:\s+adapter)?)\b",
    re.IGNORECASE,
)
_SIDE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("original_json", re.compile(r"\boriginal_json\b", re.IGNORECASE)),
    ("original_llm", re.compile(r"\boriginal_llm\b", re.IGNORECASE)),
    (
        "tb_adapter",
        re.compile(
            r"\btb_adapter\b|\bterminal[- ]?bench\b|(?<!\d)(?<!\d )\btb\b",
            re.IGNORECASE,
        ),
    ),
    ("harbor", re.compile(r"\bharbor\b", re.IGNORECASE)),
    ("original", re.compile(r"\boriginal\b", re.IGNORECASE)),
)
_LEADERBOARD_RE = re.compile(r"\bleaderboard\b", re.IGNORECASE)


def _strip_parentheticals(text: str) -> str:
    """Remove parenthesized segments including nested parentheses."""
    out: list[str] = []
    depth = 0
    for ch in text:
        if ch == "(":
            depth += 1
            out.append(" ")
        elif ch == ")":
            if depth > 0:
                depth -= 1
            out.append(" ")
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def _populated_value_keys(metric_dict: dict) -> set[str]:
    """Return canonical value keys that carry a valid summary score or run list."""
    found: set[str] = set()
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
        if base not in KNOWN_VALUE_KEYS or base in found:
            continue
        runs_key = find_runs_key(metric_dict, base)
        if _has_scalar_value(metric_dict.get(base)) or (
            runs_key is not None and _has_runs(metric_dict.get(runs_key))
        ):
            found.add(base)
    return found


def _pick_original_key(populated: set[str]) -> str:
    """Prefer canonical 'original' when populated; otherwise pick deterministically."""
    if "original" in populated:
        return "original"
    original_keys = [k for k in populated if k.startswith("original")]
    return min(original_keys) if original_keys else ""


def _classify_label_side(side_text: str) -> str | None:
    """Map one side of a comparison label to a canonical side kind if unambiguous."""
    cleaned = _NEGATED_SIDE_RE.sub(" ", side_text)
    matches = [kind for kind, pat in _SIDE_PATTERNS if pat.search(cleaned)]
    if len(matches) == 1:
        return matches[0]
    if not matches and _LEADERBOARD_RE.search(cleaned):
        return "original"
    return None


def _requested_pair(parity_between: str) -> tuple[str, str] | None:
    """Return requested (source_key, target_key) when an explicit label is unambiguous."""
    if not parity_between:
        return None
    cleaned = _strip_parentheticals(parity_between).strip()

    parts = _COMPARISON_SEP_RE.split(cleaned)
    if len(parts) == 2:
        left = _classify_label_side(parts[0])
        right = _classify_label_side(parts[1])
        if left and right and left != right:
            if "harbor" in (left, right):
                other = right if left == "harbor" else left
                return (other, "harbor")
            if "tb_adapter" in (left, right):
                other = right if left == "tb_adapter" else left
                return (other, "tb_adapter")
            return (left, right)
        return None

    unnegated = _NEGATED_HARBOR_ONLY_RE.sub(" ", parity_between)
    if _HARBOR_ONLY_RE.search(unnegated):
        return ("", "harbor")
    return None


def _resolve_requested_side(key: str, populated: set[str]) -> str:
    """Resolve an explicitly requested side strictly without substituting another side."""
    return key if key and key in populated else ""


def detect_sides(
    metric_dict: dict, parity_between: str = ""
) -> tuple[str, str, str, str]:
    """Detect source and target keys from a metric entry.

    Returns (source_label, source_value_key, target_label, target_value_key).
    Only populated sides are selected; canonical 'original' is preferred over
    ablations ('original_json', 'original_llm'). When an explicit parity_between
    unambiguously identifies the compared sides, only those sides are selected
    (leaving a missing side blank rather than borrowing a third side).
    """
    populated = _populated_value_keys(metric_dict)

    req = _requested_pair(parity_between)
    if req is not None:
        src = _resolve_requested_side(req[0], populated)
        tgt = _resolve_requested_side(req[1], populated)
        return src, src, tgt, tgt

    has_harbor = "harbor" in populated
    has_tb = "tb_adapter" in populated
    orig_key = _pick_original_key(populated)

    if has_harbor and has_tb:
        return "tb_adapter", "tb_adapter", "harbor", "harbor"
    if has_harbor and orig_key:
        return orig_key, orig_key, "harbor", "harbor"
    if has_tb and orig_key:
        return orig_key, orig_key, "tb_adapter", "tb_adapter"
    if has_harbor:
        return "", "", "harbor", "harbor"
    if has_tb:
        return "tb_adapter", "tb_adapter", "", ""
    if orig_key:
        return orig_key, orig_key, "", ""
    return "", "", "", ""


def find_runs_key(metric_dict: dict, label: str) -> str | None:
    """Find the runs/trials key for a given side label, preferring one with valid values."""
    if not label:
        return None
    present = [label + suffix for suffix in ("_runs", "_trials") if (label + suffix) in metric_dict]
    for key in present:
        if _has_runs(metric_dict.get(key)):
            return key
    return present[0] if present else None


def _infer_parity_between(entry: dict, metric: dict | None = None) -> str:
    """Infer parity_between from populated metric sides and notes when field is missing."""
    if metric is None:
        metrics = entry.get("metrics")
        if not isinstance(metrics, list) or not metrics or not isinstance(metrics[0], dict):
            return ""
        metric = metrics[0]

    populated = _populated_value_keys(metric)
    has_tb = "tb_adapter" in populated
    has_harbor = "harbor" in populated
    has_original = bool(_pick_original_key(populated))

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

    return ""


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
        if not isinstance(entry, dict):
            continue
        adapter_name = entry.get("adapter_name", adapter_dir.name)
        raw_parity_between = entry.get("parity_between")
        explicit_parity_between = (
            raw_parity_between.strip() if isinstance(raw_parity_between, str) else ""
        )
        adapter_pr_list = entry.get("adapter_pr")
        adapter_pr = (
            adapter_pr_list[0].strip()
            if isinstance(adapter_pr_list, list)
            and adapter_pr_list
            and isinstance(adapter_pr_list[0], str)
            else ""
        )
        num_runs = entry.get("number_of_runs") or entry.get("number_of_trials", "")
        parity_task_num = entry.get("parity_benchmark_size", "")
        model = entry.get("model", "")
        agent = entry.get("agent", "")
        raw_metrics = entry.get("metrics")
        metrics = raw_metrics if isinstance(raw_metrics, list) else []
        for metric in metrics:
            if not isinstance(metric, dict):
                continue
            metric_name = metric.get("metric", "")
            parity_between = explicit_parity_between or _infer_parity_between(
                entry, metric
            )

            source_label, source_vk, target_label, target_vk = detect_sides(
                metric, parity_between=explicit_parity_between
            )

            source_raw = metric.get(source_vk) if source_vk else None
            target_raw = metric.get(target_vk) if target_vk else None
            source_value = str(source_raw) if _has_scalar_value(source_raw) else ""
            target_value = str(target_raw) if _has_scalar_value(target_raw) else ""

            source_runs_key = find_runs_key(metric, source_label)
            target_runs_key = find_runs_key(metric, target_label)

            source_runs = format_runs(
                metric.get(source_runs_key) if source_runs_key is not None else []
            )
            target_runs = format_runs(
                metric.get(target_runs_key) if target_runs_key is not None else []
            )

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
