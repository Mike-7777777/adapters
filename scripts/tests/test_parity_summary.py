"""Regression tests for scripts/generate_parity_summary.py.

Run with: python3 -m unittest discover -s scripts/tests -v
"""

import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import generate_parity_summary as gps


class ParitySummaryComparisonLabelTests(unittest.TestCase):
    def _process(self, entries: list[dict], adapter_name: str = "example") -> list[dict]:
        with tempfile.TemporaryDirectory() as tmp:
            adapter_dir = Path(tmp) / adapter_name
            adapter_dir.mkdir()
            (adapter_dir / "parity_experiment.json").write_text(json.dumps(entries))
            return gps.process_adapter(adapter_dir)

    def test_explicit_parity_between_always_wins(self):
        rows = self._process(
            [
                {
                    "adapter_name": "aime",
                    "parity_between": "Harbor-only oracle validation; no upstream comparison",
                    "notes": "Terminal-Bench should not override explicit label",
                    "metrics": [
                        {
                            "metric": "oracle_success_rate",
                            "original": None,
                            "original_runs": [],
                            "harbor": "1.0",
                            "harbor_runs": [1.0],
                        }
                    ],
                }
            ]
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            rows[0]["Parity between"],
            "Harbor-only oracle validation; no upstream comparison",
        )
        self.assertEqual(rows[0]["Source value"], "")
        self.assertEqual(rows[0]["Target value"], "1.0")
        self.assertEqual(rows[0]["Target runs"], "1.0")

    def test_harbor_only_when_original_missing_or_null(self):
        rows = self._process(
            [
                {
                    "adapter_name": "kumo",
                    "metrics": [
                        {
                            "metric": "Accuracy",
                            "harbor": "0.832 +/- 0.018",
                            "harbor_trials": [0.83, 0.80, 0.86],
                        }
                    ],
                },
                {
                    "adapter_name": "bixbench",
                    "metrics": [
                        {
                            "metric": "Resolved Rate",
                            "original": None,
                            "original_runs": [],
                            "harbor": "0.280",
                            "harbor_runs": [0.28],
                        }
                    ],
                },
                {
                    "adapter_name": "crmarena",
                    "metrics": [
                        {
                            "metric": "overall_mean",
                            "original": None,
                            "original_runs": None,
                            "harbor": "0.83",
                            "harbor_runs": [0.831],
                        }
                    ],
                },
            ]
        )
        self.assertEqual(len(rows), 3)
        for row, expected_target, expected_runs in zip(
            rows,
            ["0.832", "0.280", "0.83"],
            ["0.83, 0.8, 0.86", "0.28", "0.831"],
        ):
            self.assertEqual(row["Parity between"], "harbor adapter only")
            self.assertEqual(row["Source value"], "")
            self.assertEqual(row["Source Std"], "")
            self.assertEqual(row["Source runs"], "")
            self.assertEqual(row["Target value"], expected_target)
            self.assertEqual(row["Target runs"], expected_runs)

    def test_numeric_and_string_zero_without_runs_count_as_values(self):
        rows = self._process(
            [
                {
                    "adapter_name": "zero-score",
                    "metrics": [
                        {
                            "metric": "int_zero",
                            "original": 0,
                            "harbor": "0",
                        },
                        {
                            "metric": "float_zero",
                            "original": 0.0,
                            "harbor": 1.0,
                        },
                    ],
                }
            ]
        )
        self.assertEqual(rows[0]["Parity between"], "harbor adapter x original")
        self.assertEqual(rows[0]["Source value"], "0")
        self.assertEqual(rows[0]["Target value"], "0")
        self.assertEqual(rows[1]["Parity between"], "harbor adapter x original")
        self.assertEqual(rows[1]["Source value"], "0.0")
        self.assertEqual(rows[1]["Target value"], "1.0")

    def test_runs_only_side_is_preserved_in_both_label_and_columns(self):
        rows = self._process(
            [
                {
                    "adapter_name": "runs-only-original",
                    "metrics": [
                        {
                            "metric": "accuracy",
                            "harbor": 1,
                            "original_runs": [1, 2],
                        }
                    ],
                },
                {
                    "adapter_name": "runs-only-original-json",
                    "metrics": [
                        {
                            "metric": "accuracy",
                            "harbor": 1,
                            "original_json": None,
                            "original_json_runs": [2, 3],
                        }
                    ],
                },
                {
                    "adapter_name": "empty-runs-populated-trials",
                    "metrics": [
                        {
                            "metric": "accuracy",
                            "original": None,
                            "original_runs": [],
                            "original_trials": [4, 5],
                            "harbor": 6,
                        }
                    ],
                },
            ]
        )
        self.assertEqual(rows[0]["Parity between"], "harbor adapter x original")
        self.assertEqual(rows[0]["Source runs"], "1, 2")
        self.assertEqual(rows[0]["Target value"], "1")

        self.assertEqual(rows[1]["Parity between"], "harbor adapter x original")
        self.assertEqual(rows[1]["Source runs"], "2, 3")
        self.assertEqual(rows[1]["Target value"], "1")

        self.assertEqual(rows[2]["Parity between"], "harbor adapter x original")
        self.assertEqual(rows[2]["Source runs"], "4, 5")
        self.assertEqual(rows[2]["Target value"], "6")

    def test_inferred_per_metric_within_single_entry(self):
        rows = self._process(
            [
                {
                    "adapter_name": "mixed",
                    "metrics": [
                        {
                            "metric": "paired_metric",
                            "original": "50.0 ± 1.0",
                            "original_runs": [49.0, 51.0],
                            "harbor": "50.5 ± 0.5",
                            "harbor_runs": [50.0, 51.0],
                        },
                        {
                            "metric": "harbor_only_metric",
                            "original": None,
                            "original_runs": [],
                            "harbor": "42.0 ± 1.0",
                            "harbor_runs": [41.0, 43.0],
                        },
                    ],
                }
            ]
        )
        self.assertEqual(rows[0]["Parity between"], "harbor adapter x original")
        self.assertEqual(rows[0]["Source runs"], "49.0, 51.0")
        self.assertEqual(rows[1]["Parity between"], "harbor adapter only")
        self.assertEqual(rows[1]["Source value"], "")
        self.assertEqual(rows[1]["Target value"], "42.0")
        self.assertEqual(rows[1]["Target runs"], "41.0, 43.0")

    def test_terminal_bench_notes_match_whole_terms_only(self):
        false_positive_notes = [
            "Terminus-2 is a terminal-based agent that reads documents via bash.",
            "Both sides run ContractBench's own tool-calling loop.",
            "Setup notes are documented in adapters/medagentbench/README.md.",
            "Harbor runs inside /testbed with Modal inference.",
            "Requires a 2 TB disk for the cached dataset.",
            "Requires a 2TB NVMe volume.",
        ]
        for note in false_positive_notes:
            with self.subTest(note=note):
                rows = self._process(
                    [
                        {
                            "adapter_name": "fp-case",
                            "notes": note,
                            "metrics": [
                                {
                                    "metric": "acc",
                                    "original": "50.0",
                                    "harbor": "50.5",
                                }
                            ],
                        }
                    ]
                )
                self.assertEqual(
                    rows[0]["Parity between"], "harbor adapter x original"
                )

        true_positive_notes = [
            "Terminal-Bench side ran on local Docker; Harbor side ran on Daytona.",
            "Parity comparison against original benchmark run on the terminal-bench harness.",
            "100 tasks; TB -> Harbor parity.",
        ]
        for note in true_positive_notes:
            with self.subTest(note=note):
                rows = self._process(
                    [
                        {
                            "adapter_name": "tp-case",
                            "notes": note,
                            "metrics": [
                                {
                                    "metric": "acc",
                                    "original": "50.0",
                                    "harbor": "50.5",
                                }
                            ],
                        }
                    ]
                )
                self.assertEqual(
                    rows[0]["Parity between"],
                    "harbor adapter x terminal-bench adapter",
                )

    def test_legacy_schemas_three_sides_and_malformed_placeholders(self):
        rows = self._process(
            [
                {
                    "adapter_name": "tb-orig",
                    "metrics": [
                        {
                            "metric": "acc",
                            "original": "40.0",
                            "original_runs": [39.0, 41.0],
                            "tb_adapter": "40.5",
                            "tb_adapter_runs": [40.0, 41.0],
                        }
                    ],
                },
                {
                    "adapter_name": "tb-harbor-null-orig",
                    "metrics": [
                        {
                            "metric": "acc",
                            "original": None,
                            "tb_adapter": "53.2 +/- 0.9",
                            "tb_adapter_trials": [52.3, 54.1],
                            "harbor": "53.5 +/- 0.8",
                            "harbor_trials": [52.7, 54.3],
                        }
                    ],
                },
                {
                    "adapter_name": "three-sides",
                    "metrics": [
                        {
                            "metric": "acc",
                            "original": "30.0",
                            "tb_adapter": "40.0",
                            "harbor": "41.0",
                        }
                    ],
                },
                {
                    "adapter_name": "defensive-inputs",
                    "parity_between": True,
                    "notes": None,
                    "metrics": [
                        {
                            "metric": "acc",
                            "original": False,
                            "original_runs": [None],
                            "harbor": "55.0",
                        }
                    ],
                },
            ]
        )
        self.assertEqual(
            rows[0]["Parity between"], "terminal-bench adapter x original"
        )
        self.assertEqual(rows[0]["Source value"], "40.0")
        self.assertEqual(rows[0]["Source runs"], "39.0, 41.0")
        self.assertEqual(rows[0]["Target value"], "40.5")
        self.assertEqual(rows[0]["Target runs"], "40.0, 41.0")

        self.assertEqual(
            rows[1]["Parity between"], "harbor adapter x terminal-bench adapter"
        )
        self.assertEqual(rows[1]["Source value"], "53.2")
        self.assertEqual(rows[1]["Source runs"], "52.3, 54.1")
        self.assertEqual(rows[1]["Target value"], "53.5")
        self.assertEqual(rows[1]["Target runs"], "52.7, 54.3")

        # When all three sides are populated, label and Source column agree on tb_adapter vs harbor.
        self.assertEqual(
            rows[2]["Parity between"], "harbor adapter x terminal-bench adapter"
        )
        self.assertEqual(rows[2]["Source value"], "40.0")
        self.assertEqual(rows[2]["Target value"], "41.0")

        # Non-string parity_between, boolean score placeholders, and [None] runs do not crash or fabricate a baseline.
        self.assertEqual(rows[3]["Parity between"], "harbor adapter only")
        self.assertEqual(rows[3]["Source value"], "")
        self.assertEqual(rows[3]["Target value"], "55.0")

    def test_side_selection_is_independent_of_json_key_order(self):
        # 1. Real repository BFCL fixture (look up both baseline models by model name)
        bfcl_dir = gps.ADAPTERS_DIR / "bfcl"
        bfcl_entries = json.loads((bfcl_dir / "parity_experiment.json").read_text())

        def _rev(obj):
            if isinstance(obj, dict):
                return {k: _rev(v) for k, v in reversed(list(obj.items()))}
            if isinstance(obj, list):
                return [_rev(v) for v in obj]
            return obj

        bfcl_forward = gps.process_adapter(bfcl_dir)
        bfcl_backward = self._process(_rev(bfcl_entries), "bfcl")
        self.assertEqual(bfcl_forward, bfcl_backward)

        by_model = {r["Model"]: r for r in bfcl_forward}
        for model, expected in [
            (
                "gpt-5-mini-2025-08-07",
                (
                    "harbor adapter x original",
                    "83.20",
                    "0.72",
                    "82.11, 82.93, 84.55",
                    "83.47",
                    "0.98",
                    "85.37, 82.11, 82.93",
                ),
            ),
            (
                "gpt-4o-mini-2024-07-18",
                (
                    "harbor adapter x original",
                    "65.85",
                    "1.69",
                    "69.11, 63.41, 65.04",
                    "65.31",
                    "1.08",
                    "67.48, 64.23, 64.23",
                ),
            ),
        ]:
            self.assertIn(model, by_model)
            r = by_model[model]
            self.assertEqual(
                (
                    r["Parity between"],
                    r["Source value"],
                    r["Source Std"],
                    r["Source runs"],
                    r["Target value"],
                    r["Target Std"],
                    r["Target runs"],
                ),
                expected,
            )

        # 2. Competing fallbacks, runs/trials precedence, and TB multi-original cases
        cases = [
            (
                "tb-multi-original",
                {
                    "metric": "Accuracy",
                    "original": "80.0 +/- 0.5",
                    "original_runs": [79.5, 80.5],
                    "original_json": "70.0 +/- 1.0",
                    "original_json_runs": [69.0, 71.0],
                    "tb_adapter": "80.2 +/- 0.4",
                    "tb_adapter_runs": [79.8, 80.6],
                },
                ("terminal-bench adapter x original", "80.0", "0.5", "79.5, 80.5", "80.2", "0.4", "79.8, 80.6"),
            ),
            (
                "tb-ablations-without-canonical-original",
                {
                    "metric": "Accuracy",
                    "original": None,
                    "original_llm": "60.0 +/- 1.2",
                    "original_llm_runs": [58.8, 61.2],
                    "original_json": "70.0 +/- 0.8",
                    "original_json_runs": [69.2, 70.8],
                    "tb_adapter": "71.0 +/- 0.5",
                    "tb_adapter_runs": [70.5, 71.5],
                },
                ("terminal-bench adapter x original", "70.0", "0.8", "69.2, 70.8", "71.0", "0.5", "70.5, 71.5"),
            ),
            (
                "harbor-with-null-original-and-ablations",
                {
                    "metric": "Accuracy",
                    "original": None,
                    "original_runs": [],
                    "original_llm": "66.94 +/- 1.18",
                    "original_llm_runs": [66.67, 69.11],
                    "original_json": "76.42 +/- 1.24",
                    "original_json_runs": [73.98, 77.24],
                    "harbor": "83.47 +/- 0.98",
                    "harbor_runs": [85.37, 82.11],
                },
                ("harbor adapter x original", "76.42", "1.24", "73.98, 77.24", "83.47", "0.98", "85.37, 82.11"),
            ),
            (
                "canonical-original-runs-only-beats-ablation-score",
                {
                    "metric": "Accuracy",
                    "original_runs": [82.0, 84.0],
                    "original_trials": [1.0, 2.0],
                    "original_json": "70.0 +/- 1.0",
                    "original_json_runs": [69.0, 71.0],
                    "harbor": "83.0 +/- 0.5",
                    "harbor_runs": [82.5, 83.5],
                },
                ("harbor adapter x original", "", "", "82.0, 84.0", "83.0", "0.5", "82.5, 83.5"),
            ),
            (
                "canonical-original-trials-fallback-beats-ablation",
                {
                    "metric": "Accuracy",
                    "original": None,
                    "original_runs": [],
                    "original_trials": [81.0, 83.0],
                    "original_json": "70.0 +/- 1.0",
                    "harbor": "82.0 +/- 0.5",
                },
                ("harbor adapter x original", "", "", "81.0, 83.0", "82.0", "0.5", ""),
            ),
            (
                "runs-preferred-over-trials-and-json-trials-only",
                {
                    "metric": "Accuracy",
                    "original_json_trials": [74.0, 76.0],
                    "harbor": "75.0 +/- 0.5",
                    "harbor_runs": [74.5, 75.5],
                    "harbor_trials": [10.0, 20.0],
                },
                ("harbor adapter x original", "", "", "74.0, 76.0", "75.0", "0.5", "74.5, 75.5"),
            ),
            (
                "harbor-tb-original-three-sides-default",
                {
                    "metric": "Accuracy",
                    "original": "30.0 +/- 0.5",
                    "original_runs": [29.5, 30.5],
                    "tb_adapter": "40.0 +/- 0.4",
                    "tb_adapter_runs": [39.6, 40.4],
                    "harbor": "41.0 +/- 0.3",
                    "harbor_runs": [40.7, 41.3],
                },
                ("harbor adapter x terminal-bench adapter", "40.0", "0.4", "39.6, 40.4", "41.0", "0.3", "40.7, 41.3"),
            ),
        ]
        for name, metric, expected in cases:
            with self.subTest(case=name):
                forward = self._process([{"adapter_name": name, "metrics": [metric]}], name)
                backward = self._process([{"adapter_name": name, "metrics": [_rev(metric)]}], name)
                self.assertEqual(forward, backward)
                row = forward[0]
                self.assertEqual(
                    (
                        row["Parity between"],
                        row["Source value"],
                        row["Source Std"],
                        row["Source runs"],
                        row["Target value"],
                        row["Target Std"],
                        row["Target runs"],
                    ),
                    expected,
                )

    def test_explicit_parity_between_aligns_three_side_selection(self):
        three_side_metric = {
            "metric": "Accuracy",
            "original": "30.0 +/- 0.5",
            "original_runs": [29.5, 30.5],
            "original_json": "20.0 +/- 0.6",
            "original_json_runs": [19.4, 20.6],
            "tb_adapter": "40.0 +/- 0.4",
            "tb_adapter_runs": [39.6, 40.4],
            "harbor": "41.0 +/- 0.3",
            "harbor_runs": [40.7, 41.3],
        }
        cases = [
            (
                "harbor adapter x original",
                ("harbor adapter x original", "30.0", "0.5", "29.5, 30.5", "41.0", "0.3", "40.7, 41.3"),
            ),
            (
                "original x harbor adapter",
                ("original x harbor adapter", "30.0", "0.5", "29.5, 30.5", "41.0", "0.3", "40.7, 41.3"),
            ),
            (
                "harbor×original",
                ("harbor×original", "30.0", "0.5", "29.5, 30.5", "41.0", "0.3", "40.7, 41.3"),
            ),
            (
                "harbor versus original",
                ("harbor versus original", "30.0", "0.5", "29.5, 30.5", "41.0", "0.3", "40.7, 41.3"),
            ),
            (
                "harbor x original (not terminal-bench)",
                ("harbor x original (not terminal-bench)", "30.0", "0.5", "29.5, 30.5", "41.0", "0.3", "40.7, 41.3"),
            ),
            (
                "swebench leaderboard x harbor daytona",
                ("swebench leaderboard x harbor daytona", "30.0", "0.5", "29.5, 30.5", "41.0", "0.3", "40.7, 41.3"),
            ),
            (
                "harbor vs tb_adapter (not original)",
                ("harbor vs tb_adapter (not original)", "40.0", "0.4", "39.6, 40.4", "41.0", "0.3", "40.7, 41.3"),
            ),
            (
                "Harbor vs. tb_adapter (original benchmark tasks)",
                ("Harbor vs. tb_adapter (original benchmark tasks)", "40.0", "0.4", "39.6, 40.4", "41.0", "0.3", "40.7, 41.3"),
            ),
            (
                "harbor adapter x terminal-bench adapter",
                ("harbor adapter x terminal-bench adapter", "40.0", "0.4", "39.6, 40.4", "41.0", "0.3", "40.7, 41.3"),
            ),
            (
                "terminal-bench adapter x swebench-verified original",
                ("terminal-bench adapter x swebench-verified original", "30.0", "0.5", "29.5, 30.5", "40.0", "0.4", "39.6, 40.4"),
            ),
            (
                "original_json vs harbor",
                ("original_json vs harbor", "20.0", "0.6", "19.4, 20.6", "41.0", "0.3", "40.7, 41.3"),
            ),
            (
                "Harbor-only (original not run)",
                ("Harbor-only (original not run)", "", "", "", "41.0", "0.3", "40.7, 41.3"),
            ),
            (
                "GAIA2 CLI Variant (Harbor-only reporting entry)",
                ("GAIA2 CLI Variant (Harbor-only reporting entry)", "", "", "", "41.0", "0.3", "40.7, 41.3"),
            ),
            (
                "Original vs Harbor (subset (n=50), not tb_adapter)",
                ("Original vs Harbor (subset (n=50), not tb_adapter)", "30.0", "0.5", "29.5, 30.5", "41.0", "0.3", "40.7, 41.3"),
            ),
            (
                "original vs Harbor, not tb_adapter",
                ("original vs Harbor, not tb_adapter", "30.0", "0.5", "29.5, 30.5", "41.0", "0.3", "40.7, 41.3"),
            ),
            (
                "original vs Harbor leaderboard",
                ("original vs Harbor leaderboard", "30.0", "0.5", "29.5, 30.5", "41.0", "0.3", "40.7, 41.3"),
            ),
            (
                "Terminal-Bench leaderboard vs original",
                ("Terminal-Bench leaderboard vs original", "30.0", "0.5", "29.5, 30.5", "40.0", "0.4", "39.6, 40.4"),
            ),
            (
                "original vs Harbor only on Linux",
                ("original vs Harbor only on Linux", "30.0", "0.5", "29.5, 30.5", "41.0", "0.3", "40.7, 41.3"),
            ),
        ]
        for label, expected in cases:
            with self.subTest(parity_between=label):
                forward = self._process(
                    [{"adapter_name": "three", "parity_between": label, "metrics": [three_side_metric]}]
                )
                rev_metric = dict(reversed(list(three_side_metric.items())))
                backward = self._process(
                    [{"adapter_name": "three", "parity_between": label, "metrics": [rev_metric]}]
                )
                self.assertEqual(forward, backward)
                r = forward[0]
                self.assertEqual(
                    (
                        r["Parity between"],
                        r["Source value"],
                        r["Source Std"],
                        r["Source runs"],
                        r["Target value"],
                        r["Target Std"],
                        r["Target runs"],
                    ),
                    expected,
                )

        # Missing requested side stays blank rather than silently borrowing a third side or ablation
        missing_side_rows = self._process(
            [
                {
                    "adapter_name": "missing-requested",
                    "parity_between": "harbor adapter x original",
                    "metrics": [
                        three_side_metric,
                        {
                            "metric": "MissingOriginal",
                            "original": None,
                            "original_json": "20.0 +/- 0.6",
                            "tb_adapter": "40.0 +/- 0.4",
                            "tb_adapter_runs": [39.6, 40.4],
                            "harbor": "41.0 +/- 0.3",
                            "harbor_runs": [40.7, 41.3],
                        },
                    ],
                },
                {
                    "adapter_name": "missing-canonical-vs-ablation",
                    "parity_between": "original vs original_json",
                    "metrics": [
                        {
                            "metric": "MissingCanonical",
                            "original_json": "20.0 +/- 0.6",
                            "original_json_runs": [19.4, 20.6],
                        }
                    ],
                },
            ]
        )
        self.assertEqual(missing_side_rows[0]["Source value"], "30.0")
        self.assertEqual(missing_side_rows[1]["Source value"], "")
        self.assertEqual(missing_side_rows[1]["Source runs"], "")
        self.assertEqual(missing_side_rows[1]["Target value"], "41.0")
        self.assertEqual(missing_side_rows[2]["Source value"], "")
        self.assertEqual(missing_side_rows[2]["Source runs"], "")
        self.assertEqual(missing_side_rows[2]["Target value"], "20.0")
        self.assertEqual(missing_side_rows[2]["Target runs"], "19.4, 20.6")

    def test_empty_original_only_multi_variants_and_invalid_placeholders(self):
        rows = self._process(
            [
                None,
                42,
                "oops",
                [],
                {"adapter_name": "non-list-metrics", "metrics": 3},
                {"adapter_name": "bool-metrics", "metrics": True},
                {"adapter_name": "dict-metrics", "metrics": {"original": 1}},
                {
                    "adapter_name": "all-empty-orig-harbor",
                    "adapter_pr": [{"b": 2, "a": 1}],
                    "metrics": [None, {"metric": "acc", "original": None, "harbor": None}],
                },
                {
                    "adapter_name": "all-empty-tb-harbor",
                    "metrics": [{"metric": "acc", "tb_adapter": None, "harbor": None}],
                },
                {
                    "adapter_name": "original-only-with-ablation",
                    "metrics": [
                        {
                            "metric": "acc",
                            "original": "1.0",
                            "original_json": "2.0",
                            "harbor": None,
                        }
                    ],
                },
                {
                    "adapter_name": "original-ablations-only",
                    "metrics": [
                        {
                            "metric": "acc",
                            "original_llm": "2.0",
                            "original_json": "1.0",
                        }
                    ],
                },
                {
                    "adapter_name": "placeholder-hygiene",
                    "metrics": [
                        {"metric": "bool-score", "original": False, "original_runs": [0], "harbor": 1},
                        {"metric": "null-runs", "original": 0, "original_runs": [None], "harbor": 1},
                        {"metric": "list-score", "original": [], "original_trials": [0], "harbor": 1},
                        {"metric": "mixed-runs", "original_runs": [None, 0, False, "", {"a": 1}], "harbor": 1},
                        {"metric": "scalar-runs", "original_runs": 2, "original_trials": [5], "harbor": 1},
                        {"metric": "dict-score", "original": {"a": 1, "b": 2}, "original_json": "4.0", "harbor": 1},
                        {"metric": "empty-key-str", "": "999", "harbor": "1.0"},
                        {"metric": "empty-key-list", "original": None, "": [999], "harbor": "1.0"},
                        {"metric": "nan-score", "original": float("nan"), "original_json": "4.0", "harbor": 1},
                        {"metric": "inf-score", "original": float("inf"), "original_json": "4.0", "harbor": 1},
                        {"metric": "na-str", "original": "N/A", "original_json": "4.0", "harbor": 1},
                        {"metric": "null-str", "original": "null", "original_json": "4.0", "harbor": 1},
                        {"metric": "nan-runs", "original_runs": [float("nan")], "original_trials": [5], "harbor": 1},
                        {"metric": "inf-str", "original": "Infinity", "original_json": "4.0", "harbor": 1},
                        {"metric": "neginf-str", "original": "-inf", "original_json": "4.0", "harbor": 1},
                        {"metric": "nan-pm-str", "original": "NaN ± NaN", "original_json": "4.0", "harbor": 1},
                        {"metric": "na-pm-str", "original": "N/A ± N/A", "original_json": "4.0", "harbor": 1},
                    ],
                },
            ]
        )
        # Non-dict / non-list malformed entries skipped safely; dict adapter_pr does not leak
        self.assertEqual(rows[0]["Harbor Adapter PR"], "")
        self.assertEqual(gps._infer_parity_between({"metrics": {"original": 1}}), "")

        # All-empty metrics do not fabricate a two-sided comparison
        for idx in (0, 1):
            self.assertEqual(rows[idx]["Parity between"], "")
            self.assertEqual(rows[idx]["Source value"], "")
            self.assertEqual(rows[idx]["Target value"], "")

        # Original-only multi-variants fill Source only and never fabricate Target
        self.assertEqual(rows[2]["Parity between"], "original only")
        self.assertEqual(rows[2]["Source value"], "1.0")
        self.assertEqual(rows[2]["Target value"], "")
        self.assertEqual(rows[3]["Parity between"], "original only")
        self.assertEqual(rows[3]["Source value"], "1.0")
        self.assertEqual(rows[3]["Target value"], "")

        # Invalid placeholders, empty-key lists, non-finite floats, and N/A strings never leak
        self.assertEqual((rows[4]["Source value"], rows[4]["Source runs"]), ("", "0"))
        self.assertEqual((rows[5]["Source value"], rows[5]["Source runs"]), ("0", ""))
        self.assertEqual((rows[6]["Source value"], rows[6]["Source runs"]), ("", "0"))
        self.assertEqual((rows[7]["Source value"], rows[7]["Source runs"]), ("", "0"))
        self.assertEqual((rows[8]["Source value"], rows[8]["Source runs"]), ("", "5"))
        self.assertEqual((rows[9]["Source value"], rows[9]["Source runs"]), ("4.0", ""))
        self.assertEqual(
            (rows[10]["Parity between"], rows[10]["Source value"], rows[10]["Source runs"], rows[10]["Target value"], rows[10]["Target runs"]),
            ("harbor adapter only", "", "", "1.0", ""),
        )
        self.assertEqual(
            (rows[11]["Parity between"], rows[11]["Source value"], rows[11]["Source runs"], rows[11]["Target value"], rows[11]["Target runs"]),
            ("harbor adapter only", "", "", "1.0", ""),
        )
        self.assertEqual(rows[12]["Source value"], "4.0")
        self.assertEqual(rows[13]["Source value"], "4.0")
        self.assertEqual(rows[14]["Source value"], "4.0")
        self.assertEqual(rows[15]["Source value"], "4.0")
        self.assertEqual(rows[16]["Source runs"], "5")
        for idx in (17, 18, 19, 20):
            self.assertEqual(rows[idx]["Source value"], "4.0")


if __name__ == "__main__":
    unittest.main()
