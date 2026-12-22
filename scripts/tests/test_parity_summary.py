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


if __name__ == "__main__":
    unittest.main()
