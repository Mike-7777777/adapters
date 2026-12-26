"""Regression tests for deterministic parity arithmetic and contract checks."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import parity_stats as ps
import validate_adapter as validator

ROOT = Path(__file__).resolve().parents[2]


class ParityStatsTests(unittest.TestCase):
    def _audit_metric(
        self,
        metric: dict,
        *,
        number_of_runs: int | None = 3,
        agent: str = "a@1",
        parity_between: str | None = None,
        notes: str = "",
    ) -> ps.AdapterParityAudit:
        entry: dict = {
            "adapter_name": "ex",
            "agent": agent,
            "model": "m",
            "date": "2026-12-01",
            "notes": notes,
            "metrics": [metric],
        }
        if parity_between is not None:
            entry["parity_between"] = parity_between
        if number_of_runs is not None:
            entry["number_of_runs"] = number_of_runs
        raw = json.dumps([entry])
        return ps.audit_parity_data(
            "ex", ps.load_json_exact(raw), rel_file="src/ex/parity_experiment.json"
        )

    def _write_minimal_adapter(self, root: Path, name: str, parity_payload: list | str) -> Path:
        adir = root / "src" / name
        pkg_name = name.replace("-", "_")
        pkg = adir / "src" / pkg_name
        tpl = pkg / "task-template"
        for sub in (tpl / "environment", tpl / "tests", tpl / "solution"):
            sub.mkdir(parents=True, exist_ok=True)
        (adir / "pyproject.toml").write_text(
            f'[project]\nname = "harbor-{name}-adapter"\n[project.scripts]\n{name} = "{pkg_name}.main:main"\n',
            encoding="utf-8",
        )
        (adir / "README.md").write_text("# Demo\n", encoding="utf-8")
        (adir / f"{name}.yaml").write_text("jobs_dir: jobs\n", encoding="utf-8")
        (adir / "adapter_metadata.json").write_text(
            json.dumps([{
                "adapter_name": name,
                "adapter_builders": ["Harbor Team"],
                "original_benchmark": [{"name": name}],
                "harbor_adapter": [{
                    "adapted_benchmark_size": 10,
                    "parity_benchmark_size": 10,
                    "parity_sampling_rate": 1.0,
                    "registry_benchmark_size": 10,
                    "parity_costs": "$10",
                }],
            }]),
            encoding="utf-8",
        )
        (pkg / "adapter.py").write_text("class DemoAdapter:\n    pass\n", encoding="utf-8")
        (pkg / "main.py").write_text("def main():\n    pass\n", encoding="utf-8")
        (tpl / "task.toml").write_text(
            '[task]\nname = "t"\nauthors = [{ name = "Bench Author" }]\n',
            encoding="utf-8",
        )
        (tpl / "instruction.md").write_text("Do it.\n", encoding="utf-8")
        (tpl / "environment" / "Dockerfile").write_text("FROM python:3.12\n", encoding="utf-8")
        (tpl / "tests" / "test.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        (tpl / "solution" / "solve.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        text = parity_payload if isinstance(parity_payload, str) else json.dumps(parity_payload)
        (adir / "parity_experiment.json").write_text(text, encoding="utf-8")
        return adir

    def test_valid_overlapping_mean_and_sem_pass_cleanly(self):
        audit = self._audit_metric({
            "benchmark_name": "ex",
            "metric": "pass@1",
            "original": "45.2 ± 0.6245",
            "harbor": "44.8 ± 0.5292",
            "original_runs": [44.0, 45.5, 46.1],
            "harbor_runs": [43.8, 45.0, 45.6],
        })
        self.assertEqual([d for d in audit.diagnostics if d.level in ("error", "warning")], [])
        self.assertEqual(audit.metrics[0].status, "PASS")
        self.assertTrue(audit.metrics[0].ranges_overlap)

    def test_zero_variance_nonzero_sem_counterexamples_are_rejected(self):
        for score, runs in (("1.0 ± 0.08", [1.0, 1.0]), ("1.04 ± 0.04", [1.0, 1.0])):
            with self.subTest(score=score):
                audit = self._audit_metric(
                    {"benchmark_name": "ex", "metric": "acc", "harbor": score, "harbor_runs": runs},
                    number_of_runs=2,
                )
                self.assertEqual(audit.metrics[0].status, "FAIL")
                self.assertIn("ADP-STATS-SEM", [d.code for d in audit.diagnostics if d.level == "error"])

    def test_swegym_exact_half_up_ties_pass_without_input_rounding(self):
        for score, runs in (("16.30 ± 0.67", [16.96, 15.63]), ("36.01 ± 0.09", [35.92, 36.09])):
            with self.subTest(score=score):
                audit = self._audit_metric(
                    {"benchmark_name": "swegym", "metric": "Resolved Rate", "original": score, "original_runs": runs},
                    number_of_runs=2,
                )
                self.assertEqual([d.code for d in audit.diagnostics], [])

    def test_raw_json_decimal_precision_is_preserved(self):
        raw = '[{"adapter_name":"ex","agent":"a","model":"m","date":"2026-12-01","number_of_runs":2,"metrics":[{"benchmark_name":"ex","metric":"acc","harbor":"1.04 ± 0.00","harbor_runs":[1.000,1.000]}]}]'
        audit = ps.audit_parity_data("ex", ps.load_json_exact(raw), rel_file="src/ex/parity_experiment.json")
        self.assertIn("ADP-STATS-MEAN", [d.code for d in audit.diagnostics if d.level == "error"])

    def test_positive_exponent_scientific_notation_preserves_displayed_precision(self):
        cases = (
            ("1.2e2 ± 0", [124, 124], "PASS"),
            ("-1.2e2 ± 0", [-124, -124], "PASS"),
            ("1.3e2 ± 1.2e2", [6, 254], "PASS"),
            ("1.20e2 ± 0", [124, 124], "FAIL"),
        )
        for score, runs, expected in cases:
            with self.subTest(score=score, runs=runs):
                audit = self._audit_metric(
                    {
                        "benchmark_name": "ex",
                        "metric": "m",
                        "original": score,
                        "original_runs": runs,
                        "harbor": score,
                        "harbor_runs": runs,
                    },
                    number_of_runs=2,
                )
                self.assertEqual(audit.metrics[0].status, expected)

    def test_exponent_boundary_reports_clear_range_error(self):
        audit_ok = self._audit_metric(
            {"benchmark_name": "ex", "metric": "big", "harbor": "1e200 ± 0", "harbor_runs": [1e200, 1e200]},
            number_of_runs=2,
        )
        self.assertEqual([d for d in audit_ok.diagnostics if d.level == "error"], [])

        for oob_score in ("1e201 ± 0", "1e9999999999999999999999 ± 0"):
            with self.subTest(score=oob_score):
                audit_oob = self._audit_metric(
                    {"benchmark_name": "ex", "metric": "oob", "harbor": oob_score},
                    number_of_runs=2,
                )
                self.assertEqual(audit_oob.metrics[0].status, "FAIL")
                self.assertIn("out of supported range", audit_oob.diagnostics[0].check)

    def test_scientific_notation_and_negative_scale_guard(self):
        parsed = ps.parse_score_string("1e-3 ± 1e-4")
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(str(parsed.mean), "0.001")
        self.assertEqual(str(parsed.sem), "0.0001")
        self.assertEqual(parsed.trailing_text, "")

        audit = self._audit_metric(
            {"benchmark_name": "ex", "metric": "delta", "harbor": "-2.00", "harbor_runs": [-0.02, -0.02]},
            number_of_runs=2,
        )
        self.assertEqual([d.code for d in audit.diagnostics if d.level == "error"], ["ADP-STATS-MEAN"])

    def test_scale_100x_checks_sem_unit_bounds_explicit_percent_and_cross_side_units(self):
        audit = self._audit_metric({
            "benchmark_name": "cooperbench",
            "metric": "pass_rate",
            "original": "32.67 +/- 1.33",
            "original_runs": [0.34, 0.30, 0.34],
            "harbor": "30.67 +/- 9.99",
            "harbor_runs": [0.28, 0.32, 0.32],
        })
        codes = [d.code for d in audit.diagnostics if d.level == "error"]
        self.assertEqual(codes.count("ADP-STATS-SCALE-100X"), 2)
        self.assertIn("ADP-STATS-SEM", codes)

        # Runs outside [0, 1] must NOT be mislabeled as [0, 1] fraction scale.
        out_of_unit = self._audit_metric(
            {"benchmark_name": "ex", "metric": "pass_rate", "harbor": "2% ± 102%", "harbor_runs": [-1, 1.04]},
            number_of_runs=2,
        )
        self.assertNotIn("ADP-STATS-SCALE-100X", [d.code for d in out_of_unit.diagnostics])
        self.assertIn("ADP-STATS-MEAN", [d.code for d in out_of_unit.diagnostics if d.level == "error"])

        # Runs explicitly suffixed with "%" must NOT be called [0, 1] fraction scale.
        pct_runs = self._audit_metric(
            {"benchmark_name": "ex", "metric": "acc", "harbor": "50% ± 10%", "harbor_runs": ["0.4%", "0.6%"]},
            number_of_runs=2,
        )
        self.assertNotIn("ADP-STATS-SCALE-100X", [d.code for d in pct_runs.diagnostics])
        self.assertIn("ADP-STATS-MEAN", [d.code for d in pct_runs.diagnostics if d.level == "error"])

        # Explicit % with value in (0, 1] and plain numeric runs in [0, 1] is 100x scale.
        small_pct = self._audit_metric(
            {"benchmark_name": "ex", "metric": "acc", "harbor": "0.5% ± 0.1%", "harbor_runs": [0.004, 0.006]},
            number_of_runs=2,
        )
        self.assertEqual([d.code for d in small_pct.diagnostics if d.level == "error"], ["ADP-STATS-SCALE-100X"])

        # Scale-100x with missing SEM or single run records unchecked reason.
        no_sem_scale = self._audit_metric(
            {"benchmark_name": "ex", "metric": "acc", "harbor": "1%", "harbor_runs": [0.01, 0.01]},
            number_of_runs=2,
        )
        self.assertIn("harbor.sem:not_reported", no_sem_scale.metrics[0].unchecked_fields)
        single_scale = self._audit_metric(
            {"benchmark_name": "ex", "metric": "acc", "harbor": "100% ± 0", "harbor_runs": [1]},
            number_of_runs=1,
        )
        self.assertIn("harbor.sem:single_run", single_scale.metrics[0].unchecked_fields)

        # Cross-side unit mismatch (% vs plain, including cross-mixed summary/runs) must FAIL.
        for label, m_cross in (
            (
                "same_side_pct_vs_plain",
                {
                    "benchmark_name": "ex",
                    "metric": "acc",
                    "original": "0.5 ± 0",
                    "original_runs": [0.5, 0.5],
                    "harbor": "0.5% ± 0%",
                    "harbor_runs": ["0.5%", "0.5%"],
                },
            ),
            (
                "cross_mixed_summary_and_runs",
                {
                    "benchmark_name": "ex",
                    "metric": "acc",
                    "original": "10 ± 0",
                    "original_runs": ["10%", "10%"],
                    "harbor": "10% ± 0%",
                    "harbor_runs": [10, 10],
                },
            ),
            (
                "single_run_cross_side_unit_mismatch",
                {
                    "benchmark_name": "ex",
                    "metric": "acc",
                    "original": "1% ± 0",
                    "original_runs": ["1%"],
                    "harbor": "3 ± 0",
                    "harbor_runs": [3, 3],
                },
            ),
            (
                "summary_only_cross_side_unit_mismatch",
                {
                    "benchmark_name": "ex",
                    "metric": "acc",
                    "original": "50%",
                    "harbor": "50",
                },
            ),
        ):
            with self.subTest(case=label):
                cross_unit = self._audit_metric(m_cross, number_of_runs=2)
                self.assertEqual(cross_unit.metrics[0].status, "FAIL")
                self.assertIn("ADP-STATS-UNIT-MISMATCH", [d.code for d in cross_unit.diagnostics if d.level == "error"])

    def test_sample_std_reported_instead_of_sem_is_diagnosed(self):
        audit_two = self._audit_metric(
            {"benchmark_name": "ex", "metric": "acc", "original": "0.5 ± 0.71", "original_runs": [0, 1]},
            number_of_runs=2,
        )
        self.assertEqual(audit_two.metrics[0].status, "FAIL")
        self.assertEqual(
            [d.code for d in audit_two.diagnostics if d.level == "error"],
            ["ADP-STATS-STD-NOT-SEM"],
        )

        audit_three = self._audit_metric({
            "benchmark_name": "ex",
            "metric": "pass@1",
            "original": "45.2 ± 1.0817",
            "original_runs": [44.0, 45.5, 46.1],
        })
        self.assertEqual(
            [d.code for d in audit_three.diagnostics if d.level == "error"],
            ["ADP-STATS-STD-NOT-SEM"],
        )

    def test_strict_range_overlap_with_exact_near_boundary_precision(self):
        audit = self._audit_metric(
            {"benchmark_name": "ex", "metric": "m", "original_runs": [0, 0], "harbor_runs": [5e-13, 5e-13]},
            number_of_runs=2,
        )
        m = audit.metrics[0]
        self.assertFalse(m.ranges_overlap)
        self.assertTrue(m.near_boundary)
        self.assertEqual(m.status, "NEEDS_REVIEW")
        self.assertEqual([d for d in audit.diagnostics if d.level == "error"], [])
        self.assertEqual(
            [d.code for d in audit.diagnostics if d.level == "warning"],
            ["ADP-PARITY-RANGE-OVERLAP"],
        )
        self.assertIn("missing reported mean ± sample SEM summaries", m.status_reason)

        raw_hi_prec = '[{"adapter_name":"ex","agent":"a","model":"m","date":"2026-12-01","number_of_runs":2,"metrics":[{"benchmark_name":"ex","metric":"m","original_runs":[0,0],"harbor_runs":[1.00000000000000000000000000001e-12,1.00000000000000000000000000001e-12]}]}]'
        audit_hi = ps.audit_parity_data("ex", ps.load_json_exact(raw_hi_prec))
        self.assertFalse(audit_hi.metrics[0].ranges_overlap)
        self.assertFalse(audit_hi.metrics[0].near_boundary)
        self.assertEqual(audit_hi.metrics[0].status, "NEEDS_REVIEW")
        self.assertEqual(
            [d.code for d in audit_hi.diagnostics if d.level == "warning"],
            ["ADP-PARITY-RANGE-OVERLAP"],
        )

        # Valid arithmetic with non-overlapping ranges reports NEEDS_REVIEW warning (non-blocking),
        # never INSUFFICIENT_DATA or FAIL.
        audit_clean_gap = self._audit_metric(
            {
                "benchmark_name": "ex",
                "metric": "score",
                "original": "58.29 ± 0.32",
                "original_runs": [57.7308, 58.29, 58.8518],
                "harbor": "61.97 ± 0.23",
                "harbor_runs": [61.5692, 61.97, 62.3622],
            },
            number_of_runs=3,
        )
        mc = audit_clean_gap.metrics[0]
        self.assertFalse(mc.ranges_overlap)
        self.assertEqual(mc.status, "NEEDS_REVIEW")
        self.assertIn("exact arithmetic checks passed", mc.status_reason)
        self.assertEqual([d for d in audit_clean_gap.diagnostics if d.level == "error"], [])
        self.assertEqual(
            [d.code for d in audit_clean_gap.diagnostics if d.level == "warning"],
            ["ADP-PARITY-RANGE-OVERLAP"],
        )

        # Deterministic arithmetic error combined with non-overlapping ranges still FAILs.
        audit_err_gap = self._audit_metric(
            {
                "benchmark_name": "ex",
                "metric": "score",
                "original": "58.29 ± 9.99",
                "original_runs": [57.7308, 58.29, 58.8518],
                "harbor": "61.97 ± 0.23",
                "harbor_runs": [61.5692, 61.97, 62.3622],
            },
            number_of_runs=3,
        )
        self.assertEqual(audit_err_gap.metrics[0].status, "FAIL")
        self.assertIs(audit_err_gap.metrics[0].ranges_overlap, False)
        self.assertEqual(
            [d.code for d in audit_err_gap.diagnostics if d.level == "error"],
            ["ADP-STATS-SEM"],
        )
        self.assertEqual(
            [d.code for d in audit_err_gap.diagnostics if d.level == "warning"],
            ["ADP-PARITY-RANGE-OVERLAP"],
        )

        # Non-overlapping ranges combined with unrounded-mean info and/or missing summaries
        # stays NEEDS_REVIEW and surfaces the caveats in BOTH status_reason and the warning message.
        gap_unrounded = self._audit_metric(
            {
                "benchmark_name": "ex",
                "metric": "score",
                "original": "1.1 ± 0",
                "original_runs": [1, 1],
                "harbor": "3 ± 0",
                "harbor_runs": [3, 3],
            },
            number_of_runs=2,
        )
        mu = gap_unrounded.metrics[0]
        self.assertEqual(mu.status, "NEEDS_REVIEW")
        self.assertIn("reported mean requires unrounded runs", mu.status_reason)
        self.assertNotIn("missing reported mean ± sample SEM summaries", mu.status_reason)
        self.assertEqual(
            [d.code for d in gap_unrounded.diagnostics if d.level == "info"],
            ["ADP-STATS-MEAN-NEEDS-UNROUNDED"],
        )
        u_warns = [d for d in gap_unrounded.diagnostics if d.level == "warning"]
        self.assertEqual([d.code for d in u_warns], ["ADP-PARITY-RANGE-OVERLAP"])
        self.assertIn("reported mean requires unrounded runs", u_warns[0].message)

        gap_unrounded_missing_sem = self._audit_metric(
            {
                "benchmark_name": "ex",
                "metric": "score",
                "original": "1.1 ± 0",
                "original_runs": [1, 1],
                "harbor": "3",
                "harbor_runs": [3, 3],
            },
            number_of_runs=2,
        )
        mum = gap_unrounded_missing_sem.metrics[0]
        self.assertEqual(mum.status, "NEEDS_REVIEW")
        self.assertIn("reported mean requires unrounded runs", mum.status_reason)
        self.assertIn("missing reported mean ± sample SEM summaries", mum.status_reason)
        um_warns = [d for d in gap_unrounded_missing_sem.diagnostics if d.level == "warning"]
        self.assertEqual([d.code for d in um_warns], ["ADP-PARITY-RANGE-OVERLAP"])
        self.assertIn("reported mean requires unrounded runs", um_warns[0].message)
        self.assertIn("missing reported mean ± sample SEM summaries", um_warns[0].message)

        # Hygiene warnings (UNIT, TRAILING-PROSE, RUN-COUNT, DUPLICATE-RUNS) do not alter NEEDS_REVIEW priority.
        gap_plus_hygiene = self._audit_metric(
            {
                "benchmark_name": "ex",
                "metric": "score",
                "original": "55.0% ± 0.5% (3 runs)",
                "original_runs": [54.5, 55.5],
                "original_trials": [54.5, 55.5],
                "harbor": "58.0% ± 0.5%",
                "harbor_runs": [57.5, 58.5],
            },
            number_of_runs=3,
        )
        self.assertEqual(gap_plus_hygiene.metrics[0].status, "NEEDS_REVIEW")
        warn_codes = {d.code for d in gap_plus_hygiene.diagnostics if d.level == "warning"}
        self.assertTrue(
            {
                "ADP-PARITY-RANGE-OVERLAP",
                "ADP-STATS-UNIT",
                "ADP-STATS-TRAILING-PROSE",
                "ADP-PARITY-RUN-COUNT",
                "ADP-STATS-DUPLICATE-RUNS",
            }.issubset(warn_codes)
        )

    def test_comparison_pair_fixes_primary_baseline_and_never_pairs_original_variants(self):
        # Two original variants without harbor cannot pass.
        two_orig = self._audit_metric(
            {
                "benchmark_name": "ex",
                "metric": "acc",
                "original": "1 ± 0",
                "original_runs": [1, 1],
                "original_json": "1 ± 0",
                "original_json_runs": [1, 1],
            },
            number_of_runs=2,
        )
        self.assertIsNone(two_orig.metrics[0].comparison_pair)
        self.assertEqual(two_orig.metrics[0].status, "INSUFFICIENT_DATA")

        # Missing primary original (only runs null OR both summary & runs null) must NOT swap in original_json.
        for orig_val in ("99 ± 1", None):
            with self.subTest(original=orig_val):
                aux_swap = self._audit_metric(
                    {
                        "benchmark_name": "bfcl",
                        "metric": "acc",
                        "original": orig_val,
                        "original_runs": None,
                        "original_json": "1 ± 0",
                        "original_json_runs": [1, 1],
                        "harbor": "1 ± 0",
                        "harbor_runs": [1, 1],
                    },
                    number_of_runs=2,
                )
                self.assertIsNone(aux_swap.metrics[0].ranges_overlap)
                self.assertEqual(aux_swap.metrics[0].status, "INSUFFICIENT_DATA")

    def test_malformed_and_conflicting_runs_trials_combinations(self):
        for bad_runs in ("oops", {}, True, 42, None):
            with self.subTest(harbor_runs=bad_runs):
                audit = self._audit_metric(
                    {
                        "benchmark_name": "ex",
                        "metric": "acc",
                        "original": "1 ± 0",
                        "original_runs": [1, 1],
                        "harbor": "1 ± 0",
                        "harbor_runs": bad_runs,
                        "harbor_trials": [1, 1],
                    },
                    number_of_runs=2,
                )
                self.assertEqual(audit.metrics[0].status, "FAIL")
                self.assertIn("ADP-STATS-RUN-ARRAY", [d.code for d in audit.diagnostics if d.level == "error"])

        # Conflicting dual arrays (including [] vs [1,1], [1,1] vs [2,2], [1,1] vs ["bad"]) must FAIL.
        for r_val, t_val in (([1, 1], ["bad"]), ([1, 1], [2, 2]), ([], [1, 1])):
            with self.subTest(runs=r_val, trials=t_val):
                audit = self._audit_metric(
                    {
                        "benchmark_name": "ex",
                        "metric": "m",
                        "original": "1 ± 0",
                        "original_runs": [1, 1],
                        "harbor": "1 ± 0",
                        "harbor_runs": r_val,
                        "harbor_trials": t_val,
                    },
                    number_of_runs=2,
                )
                self.assertEqual(audit.metrics[0].status, "FAIL")
                self.assertIn("ADP-STATS-RUN-CONFLICT", [d.code for d in audit.diagnostics if d.level == "error"])

        # Identical dual arrays warn on duplicate legacy field while evaluating canonical runs.
        dup = self._audit_metric(
            {
                "benchmark_name": "ex",
                "metric": "m",
                "original": "1 ± 0",
                "original_runs": [1, 1],
                "harbor": "1 ± 0",
                "harbor_runs": [1, 1],
                "harbor_trials": [1, 1],
            },
            number_of_runs=2,
        )
        self.assertEqual(dup.metrics[0].status, "PASS")
        self.assertIn("ADP-STATS-DUPLICATE-RUNS", [d.code for d in dup.diagnostics if d.level == "warning"])

    def test_mixed_run_units_is_rejected_and_standalone_trials_still_works(self):
        audit = self._audit_metric(
            {
                "benchmark_name": "ex",
                "metric": "m",
                "original": "1.0",
                "original_runs": ["1%", 1],
                "harbor_trials": [0.5, 0.5],
            },
            number_of_runs=2,
        )
        self.assertIn("ADP-STATS-MIXED-RUN-UNITS", [d.code for d in audit.diagnostics])
        self.assertEqual(audit.metrics[0].sides["harbor"].run_count, 2)
        self.assertEqual(audit.metrics[0].sides["harbor"].runs_source, "harbor_trials")

    def test_explicit_statuses_distinguish_oracle_and_reject_negated_phrases(self):
        oracle = self._audit_metric(
            {"benchmark_name": "aime", "metric": "oracle_success_rate", "harbor": "1.0"},
            number_of_runs=1,
            agent="oracle@harbor-0.24.0",
            parity_between="Harbor-only oracle validation; no upstream comparison",
        )
        self.assertEqual(oracle.metrics[0].status, "NOT_APPLICABLE")

        for misleading_note in ("not an oracle run", "No oracle was used", "oracle failed first"):
            with self.subTest(notes=misleading_note):
                non_oracle = self._audit_metric(
                    {"benchmark_name": "ex", "metric": "acc", "harbor": "0.5", "harbor_runs": [0.5]},
                    number_of_runs=1,
                    agent="terminus-2@1.0",
                    notes=misleading_note,
                )
                self.assertEqual(non_oracle.metrics[0].status, "INSUFFICIENT_DATA")

        for negated_between in (
            "not an oracle-only run",
            "Harbor vs Original, NOT Harbor-only oracle validation",
            "orig vs Harbor (not oracle-only)",
            "Harbor-only oracle validation was not run",
            "Oracle-only verification disabled",
            "Oracle-only validation: false",
        ):
            with self.subTest(parity_between=negated_between):
                non_oracle = self._audit_metric(
                    {"benchmark_name": "ex", "metric": "acc", "harbor": "1 ± 0", "harbor_runs": [1, 1]},
                    number_of_runs=2,
                    agent="terminus-2@1.0",
                    parity_between=negated_between,
                )
                self.assertEqual(non_oracle.metrics[0].status, "INSUFFICIENT_DATA")

        single = self._audit_metric(
            {"benchmark_name": "osworld", "metric": "acc", "original": "0.2", "original_runs": [0.2], "harbor": "0.2", "harbor_runs": [0.2]},
            number_of_runs=1,
        )
        self.assertEqual(single.metrics[0].status, "INSUFFICIENT_DATA")

    def test_baseline_separation_dependency_scoping_and_exact_hashing(self):
        with tempfile.TemporaryDirectory() as td:
            base_dir = Path(td) / "base" / "src" / "demo"
            head_dir = Path(td) / "head" / "src" / "demo"
            base_dir.mkdir(parents=True)
            head_dir.mkdir(parents=True)

            # 1) FeatureBench-style trials -> runs migration keeps unchanged SCALE-100X preexisting.
            fb_base = [{
                "adapter_name": "demo", "agent": "a", "model": "m", "date": "2026-12-01",
                "number_of_trials": 2,
                "metrics": [{
                    "benchmark_name": "fb", "metric": "resolved_rate",
                    "original": "13.3% ± 0.0%", "harbor": "15.0% ± 1.7%",
                    "original_trials": [0.133, 0.133], "harbor_trials": [0.133, 0.167],
                }],
            }]
            fb_migrated = [{
                "adapter_name": "demo", "agent": "a", "model": "m", "date": "2026-12-01",
                "number_of_runs": 2,
                "metrics": [{
                    "benchmark_name": "fb", "metric": "resolved_rate",
                    "original": "13.3% ± 0.0%", "harbor": "15.0% ± 1.7%",
                    "original_runs": [0.133, 0.133], "harbor_runs": [0.133, 0.167],
                }],
            }]
            (base_dir / "parity_experiment.json").write_text(json.dumps(fb_base))
            (head_dir / "parity_experiment.json").write_text(json.dumps(fb_migrated))
            rb = validator.validate_adapter(base_dir)
            rh = validator.validate_adapter(head_dir)
            validator.separate_preexisting(rh, rb)
            self.assertEqual([e for e in rh.errors if e.check.startswith("ADP-STATS")], [])

            # 2) TextArena-style legal mean rounding change (0.3548 -> 0.3549) keeps SEM preexisting.
            ta_base = [{
                "adapter_name": "demo", "agent": "a", "model": "m", "date": "2026-12-01",
                "number_of_runs": 2,
                "metrics": [{
                    "benchmark_name": "ta", "metric": "Mean Resolved Rate",
                    "original": "0.3548 ± 0.0161", "original_runs": [0.3387, 0.3710],
                    "harbor": "0.3387 ± 0.0161", "harbor_runs": [0.3226, 0.3548],
                }],
            }]
            ta_head = json.loads(json.dumps(ta_base))
            ta_head[0]["metrics"][0]["original"] = "0.3549 ± 0.0161"
            (base_dir / "parity_experiment.json").write_text(json.dumps(ta_base))
            (head_dir / "parity_experiment.json").write_text(json.dumps(ta_head))
            rb2 = validator.validate_adapter(base_dir)
            rh2 = validator.validate_adapter(head_dir)
            validator.separate_preexisting(rh2, rb2)
            self.assertEqual([e for e in rh2.errors if e.check.startswith("ADP-STATS")], [])

            # 3) Unrelated summary edit keeps RUN-VALUE preexisting; unrelated 3rd side keeps OVERLAP warning identity_key stable.
            rv_base = [{
                "adapter_name": "demo", "agent": "a", "model": "m", "date": "2026-12-01",
                "number_of_runs": 2,
                "metrics": [
                    {"benchmark_name": "b", "metric": "m1", "harbor": "1 ± 0", "harbor_runs": ["oops", 1]},
                    {"benchmark_name": "b", "metric": "m2", "original": "55.0 ± 0.5", "original_runs": [54.5, 55.5], "harbor": "52.0 ± 0.5", "harbor_runs": [51.5, 52.5]},
                ],
            }]
            rv_head = json.loads(json.dumps(rv_base))
            rv_head[0]["metrics"][0]["harbor"] = "1.0 ± 0"
            rv_head[0]["metrics"][1]["original_json"] = "1.0 ± 0.0"
            rv_head[0]["metrics"][1]["original_json_runs"] = [1.0, 1.0]
            (base_dir / "parity_experiment.json").write_text(json.dumps(rv_base))
            (head_dir / "parity_experiment.json").write_text(json.dumps(rv_head))
            rb3 = validator.validate_adapter(base_dir)
            rh3 = validator.validate_adapter(head_dir)
            validator.separate_preexisting(rh3, rb3)
            self.assertEqual([e for e in rh3.errors if e.check.startswith(("ADP-STATS", "ADP-PARITY"))], [])
            base_ov = [w for w in rb3.warnings if w.check == "ADP-PARITY: run-score ranges do not overlap"]
            head_ov = [w for w in rh3.warnings if w.check == "ADP-PARITY: run-score ranges do not overlap"]
            self.assertEqual(len(base_ov), 1)
            self.assertEqual(len(head_ov), 1)
            self.assertIsNotNone(base_ov[0].key)
            self.assertEqual(base_ov[0].key, head_ov[0].key)
            rv_changed = json.loads(json.dumps(rv_head))
            rv_changed[0]["metrics"][1]["harbor_runs"] = [51.4, 52.6]
            (head_dir / "parity_experiment.json").write_text(json.dumps(rv_changed))
            rh3_changed = validator.validate_adapter(head_dir)
            changed_ov = [w for w in rh3_changed.warnings if w.check == "ADP-PARITY: run-score ranges do not overlap"]
            self.assertEqual(len(changed_ov), 1)
            self.assertNotEqual(base_ov[0].key, changed_ov[0].key)

            # 4) Value / type / exponent / deep-leaf mutations DO trigger new errors.
            deep_a: object = 1
            deep_b: object = "1"
            for _ in range(40):
                deep_a = [deep_a]
                deep_b = [deep_b]
            self.assertNotEqual(ps._hash_canonical_value(deep_a), ps._hash_canonical_value(deep_b))
            self.assertNotEqual(
                ps._hash_canonical_value(ps.load_json_exact("1e2")),
                ps._hash_canonical_value(ps.load_json_exact("100")),
            )

            m_bool = {"benchmark_name": "t", "metric": "m", "harbor": True, "harbor_runs": [None, 1]}
            m_str = {"benchmark_name": "t", "metric": "m", "harbor": "True", "harbor_runs": ["None", 1]}
            (base_dir / "parity_experiment.json").write_text(json.dumps([dict(rv_base[0], metrics=[m_bool])]))
            (head_dir / "parity_experiment.json").write_text(json.dumps([dict(rv_base[0], metrics=[m_str])]))
            rb4 = validator.validate_adapter(base_dir)
            rh4 = validator.validate_adapter(head_dir)
            validator.separate_preexisting(rh4, rb4)
            self.assertEqual(len([e for e in rh4.errors if e.check.startswith("ADP-STATS")]), 2)

            # 5) Truncated display text on long invalid PR URL / number_of_runs still distinguishes tail edits.
            long_base = [{
                "adapter_name": "demo", "agent": "a", "model": "m", "date": "2026-12-01",
                "number_of_runs": "X" * 50 + "A",
                "adapter_pr": ["bad-" + "X" * 210 + "A"],
                "dataset_pr": ["https://github.com/laude-institute/harbor-datasets/pull/1"],
                "parity_pr": ["https://huggingface.co/datasets/harborframework/parity-experiments/discussions/1"],
                "metrics": [{"benchmark_name": "b", "metric": "m", "harbor": "1 ± 0", "harbor_runs": [1, 1]}],
            }]
            long_head = json.loads(json.dumps(long_base))
            long_head[0]["number_of_runs"] = "X" * 50 + "B"
            long_head[0]["adapter_pr"] = ["bad-" + "X" * 210 + "B"]
            (base_dir / "parity_experiment.json").write_text(json.dumps(long_base))
            (head_dir / "parity_experiment.json").write_text(json.dumps(long_head))
            rb5 = validator.validate_adapter(base_dir)
            rh5 = validator.validate_adapter(head_dir)
            validator.separate_preexisting(rh5, rb5)
            new_checks = {e.check for e in rh5.errors}
            self.assertIn("Parity JSON schema", new_checks)
            self.assertIn("Parity PR link invalid URL", new_checks)

    def test_module_and_script_cli_invocations_and_dot_baseline_on_synthetic_fixture(self):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        with tempfile.TemporaryDirectory() as td:
            repo_root = Path(td)
            broken_parity = [{
                "adapter_name": "fixture-demo",
                "agent": "a@1",
                "model": "m",
                "date": "2026-12-01",
                "number_of_runs": 3,
                "adapter_pr": ["https://github.com/harbor-framework/adapters/pull/1"],
                "dataset_pr": ["https://github.com/laude-institute/harbor-datasets/pull/1"],
                "parity_pr": ["https://huggingface.co/datasets/harborframework/parity-experiments/discussions/1"],
                "metrics": [{
                    "benchmark_name": "Demo",
                    "metric": "pass_rate",
                    "original": "32.67 +/- 1.33",
                    "harbor": "30.67 +/- 1.33",
                    "original_runs": [0.34, 0.30, 0.34],
                    "harbor_runs": [0.28, 0.32, 0.32],
                }],
            }]
            adir = self._write_minimal_adapter(repo_root, "fixture-demo", broken_parity)

            # Both script and module entry points fail without --baseline and pass with --baseline.
            for base_cmd in (
                [sys.executable, str(ROOT / "scripts" / "validate_adapter.py")],
                [sys.executable, "-m", "scripts.validate_adapter"],
            ):
                with self.subTest(cmd=base_cmd):
                    proc_fail = subprocess.run(
                        [*base_cmd, str(adir)],
                        cwd=str(ROOT),
                        env=env,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(proc_fail.returncode, 1)
                    self.assertIn("ADP-STATS: 100x unit-scale mismatch", proc_fail.stdout)
                    self.assertIn(
                        "Parity audit (`ADP-STATS` / `ADP-PARITY`): 0 PASS | 1 FAIL | 0 NEEDS_REVIEW",
                        proc_fail.stdout,
                    )

                    proc_base = subprocess.run(
                        [*base_cmd, "--baseline", str(repo_root), str(adir)],
                        cwd=str(ROOT),
                        env=env,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(proc_base.returncode, 0, proc_base.stderr + proc_base.stdout)
                    self.assertIn("pre-existing errors", proc_base.stdout)

            # Non-overlapping ranges with valid arithmetic emit a non-blocking warning (exit 0, NEEDS_REVIEW).
            gap_parity = [{
                "adapter_name": "fixture-gap",
                "agent": "a@1",
                "model": "m",
                "date": "2026-12-01",
                "number_of_runs": 2,
                "adapter_pr": ["https://github.com/harbor-framework/adapters/pull/1"],
                "dataset_pr": ["https://github.com/laude-institute/harbor-datasets/pull/1"],
                "parity_pr": ["https://huggingface.co/datasets/harborframework/parity-experiments/discussions/1"],
                "metrics": [{
                    "benchmark_name": "Demo",
                    "metric": "score",
                    "original": "55.0 ± 0.5",
                    "harbor": "58.0 ± 0.5",
                    "original_runs": [54.5, 55.5],
                    "harbor_runs": [57.5, 58.5],
                }],
            }]
            gap_dir = self._write_minimal_adapter(repo_root, "fixture-gap", gap_parity)
            gap_json = repo_root / "gap.json"
            proc_gap = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "validate_adapter.py"),
                    "--json-output",
                    str(gap_json),
                    str(gap_dir),
                ],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_gap.returncode, 0, proc_gap.stderr + proc_gap.stdout)
            self.assertIn("ADP-PARITY: run-score ranges do not overlap", proc_gap.stdout)
            self.assertIn(
                "Parity audit (`ADP-STATS` / `ADP-PARITY`): 0 PASS | 0 FAIL | 1 NEEDS_REVIEW | 0 INSUFFICIENT_DATA | 0 NOT_APPLICABLE",
                proc_gap.stdout,
            )
            gap_payload = json.loads(gap_json.read_text(encoding="utf-8"))[0]
            self.assertEqual(gap_payload["errors"], [])
            self.assertEqual(gap_payload["parity_audit"]["status_counts"]["NEEDS_REVIEW"], 1)
            self.assertFalse(any("ADP-STATS / ADP-PARITY audit:" in p for p in gap_payload["passed"]))

            # Same metric with BOTH SEM error and overlap warning across baseline transitions.
            def _make_combo(orig_score: str) -> list[dict]:
                return [{
                    "adapter_name": "fixture-combo",
                    "agent": "a@1",
                    "model": "m",
                    "date": "2026-12-01",
                    "number_of_runs": 2,
                    "adapter_pr": ["https://github.com/harbor-framework/adapters/pull/1"],
                    "dataset_pr": ["https://github.com/laude-institute/harbor-datasets/pull/1"],
                    "parity_pr": ["https://huggingface.co/datasets/harborframework/parity-experiments/discussions/1"],
                    "metrics": [{
                        "benchmark_name": "Demo",
                        "metric": "score",
                        "original": orig_score,
                        "harbor": "58.0 ± 0.5",
                        "original_runs": [54.5, 55.5],
                        "harbor_runs": [57.5, 58.5],
                    }],
                }]

            combo_base_root = Path(td) / "combo_base"
            combo_head_root = Path(td) / "combo_head"
            self._write_minimal_adapter(combo_base_root, "fixture-combo", _make_combo("55.0 ± 9.9"))
            combo_dir = self._write_minimal_adapter(combo_head_root, "fixture-combo", _make_combo("55.0 ± 9.9"))

            # (a) No baseline -> FAIL, 1 error, 1 overlap warning, exit 1
            p_no_base = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "validate_adapter.py"), "--json-output", str(repo_root / "c1.json"), str(combo_dir)],
                cwd=str(ROOT), env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_no_base.returncode, 1)
            c1 = json.loads((repo_root / "c1.json").read_text(encoding="utf-8"))[0]
            self.assertEqual(len(c1["errors"]), 1)
            self.assertEqual(c1["parity_audit"]["metrics"][0]["status"], "FAIL")

            # (b) Same SEM error in baseline -> FAIL status retained, 0 new errors, preexisting=True only on error, overlap warning kept, exit 0
            p_same_base = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "validate_adapter.py"), "--baseline", str(combo_base_root), "--json-output", str(repo_root / "c2.json"), str(combo_dir)],
                cwd=str(ROOT), env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_same_base.returncode, 0, p_same_base.stderr + p_same_base.stdout)
            c2 = json.loads((repo_root / "c2.json").read_text(encoding="utf-8"))[0]
            self.assertEqual(c2["errors"], [])
            self.assertEqual(len(c2["preexisting_errors"]), 1)
            self.assertEqual(c2["parity_audit"]["metrics"][0]["status"], "FAIL")
            c2_diags = {d["code"]: d for d in c2["parity_audit"]["diagnostics"]}
            self.assertTrue(c2_diags["ADP-STATS-SEM"]["preexisting"])
            self.assertFalse(c2_diags["ADP-PARITY-RANGE-OVERLAP"]["preexisting"])
            self.assertTrue(any(w["check"] == "ADP-PARITY: run-score ranges do not overlap" for w in c2["warnings"]))

            # (c) Mutated to a different wrong SEM -> FAIL, 1 new error, exit 1
            (combo_dir / "parity_experiment.json").write_text(json.dumps(_make_combo("55.0 ± 8.8")), encoding="utf-8")
            p_mut_base = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "validate_adapter.py"), "--baseline", str(combo_base_root), "--json-output", str(repo_root / "c3.json"), str(combo_dir)],
                cwd=str(ROOT), env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_mut_base.returncode, 1)
            c3 = json.loads((repo_root / "c3.json").read_text(encoding="utf-8"))[0]
            self.assertEqual(len(c3["errors"]), 1)
            self.assertEqual(c3["parity_audit"]["metrics"][0]["status"], "FAIL")

            # (d) Fixed SEM, still non-overlapping -> NEEDS_REVIEW, 0 errors, overlap warning kept, exit 0
            (combo_dir / "parity_experiment.json").write_text(json.dumps(_make_combo("55.0 ± 0.5")), encoding="utf-8")
            p_fixed = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "validate_adapter.py"), "--baseline", str(combo_base_root), "--json-output", str(repo_root / "c4.json"), str(combo_dir)],
                cwd=str(ROOT), env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_fixed.returncode, 0, p_fixed.stderr + p_fixed.stdout)
            c4 = json.loads((repo_root / "c4.json").read_text(encoding="utf-8"))[0]
            self.assertEqual(c4["errors"], [])
            self.assertEqual(c4["parity_audit"]["metrics"][0]["status"], "NEEDS_REVIEW")
            self.assertTrue(any(w["check"] == "ADP-PARITY: run-score ranges do not overlap" for w in c4["warnings"]))

            # Verify audit passed check emission across all edge cases (all PASS, PASS+REVIEW, empty, oracle-only, valid+null).
            pass_m = {
                "benchmark_name": "Demo", "metric": "ok",
                "original": "55.0 ± 0.5", "harbor": "55.0 ± 0.5",
                "original_runs": [54.5, 55.5], "harbor_runs": [54.5, 55.5],
            }
            gap_m = {
                "benchmark_name": "Demo", "metric": "gap",
                "original": "55.0 ± 0.5", "harbor": "58.0 ± 0.5",
                "original_runs": [54.5, 55.5], "harbor_runs": [57.5, 58.5],
            }
            oracle_entry = {
                "adapter_name": "fixture-ok-check", "agent": "oracle@1", "model": "m",
                "date": "2026-12-01", "number_of_runs": 1,
                "metrics": [{"benchmark_name": "Demo", "metric": "oracle", "harbor": "1.0"}],
            }
            base_entry = {
                "adapter_name": "fixture-ok-check", "agent": "a@1", "model": "m",
                "date": "2026-12-01", "number_of_runs": 2,
            }
            ok_cases = (
                ("all_pass", [dict(base_entry, metrics=[pass_m])], True),
                ("pass_and_oracle", [dict(base_entry, metrics=[pass_m]), oracle_entry], True),
                ("pass_and_review", [dict(base_entry, metrics=[pass_m, gap_m])], False),
                ("zero_metrics", [dict(base_entry, metrics=[])], False),
                ("oracle_only", [oracle_entry], False),
                ("valid_plus_null_metric", [dict(base_entry, metrics=[pass_m, None])], False),
            )
            ok_dir = self._write_minimal_adapter(repo_root, "fixture-ok-check", [dict(base_entry, metrics=[pass_m])])
            for label, payload, expect_ok in ok_cases:
                with self.subTest(audit_ok_case=label):
                    (ok_dir / "parity_experiment.json").write_text(json.dumps(payload), encoding="utf-8")
                    rep = validator.validate_adapter(ok_dir)
                    has_audit_ok = any("ADP-STATS / ADP-PARITY audit:" in p for p in rep.passed)
                    self.assertEqual(has_audit_ok, expect_ok)

            # Running from inside the adapter dir with `.` resolves adapter name & baseline properly.
            proc_dot = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "validate_adapter.py"), "--baseline", str(repo_root), "."],
                cwd=str(adir),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_dot.returncode, 0, proc_dot.stderr + proc_dot.stdout)
            self.assertIn("Adapter Validation: `fixture-demo`", proc_dot.stdout)

    def test_repository_adapters_structural_and_baseline_invariants(self):
        src_dir = ROOT / "src"
        adapter_dirs = sorted(p for p in src_dir.iterdir() if p.is_dir())
        self.assertGreater(len(adapter_dirs), 0)
        total = 0
        for d in adapter_dirs:
            audit = ps.audit_adapter_dir(d)
            self.assertIsNotNone(audit, d.name)
            assert audit is not None
            serialized = audit.to_dict()
            self.assertEqual(serialized["metric_count"], len(audit.metrics))
            for m in audit.metrics:
                total += 1
                self.assertIn(
                    m.status,
                    ("PASS", "FAIL", "NEEDS_REVIEW", "INSUFFICIENT_DATA", "NOT_APPLICABLE"),
                )
                if m.status == "PASS":
                    self.assertIs(m.ranges_overlap, True)
                    self.assertIn("ranges_overlap", m.checked_fields)
                elif m.status == "FAIL":
                    self.assertTrue(any(d.level == "error" for d in m.diagnostics))
                elif m.status == "NEEDS_REVIEW":
                    self.assertIs(m.ranges_overlap, False)
                    self.assertFalse(any(d.level == "error" for d in m.diagnostics))
                    self.assertTrue(
                        any(
                            d.code == "ADP-PARITY-RANGE-OVERLAP" and d.level == "warning"
                            for d in m.diagnostics
                        )
                    )
                if m.ranges_overlap is False:
                    has_err = any(d.level == "error" for d in m.diagnostics)
                    self.assertEqual(m.status, "FAIL" if has_err else "NEEDS_REVIEW")
            rh = validator.validate_adapter(d)
            rb = validator.validate_adapter(d)
            validator.separate_preexisting(rh, rb)
            self.assertEqual(rh.errors, [], d.name)
        self.assertGreater(total, 0)

    def test_missing_or_invalid_sem_cannot_pass(self):
        base = {
            "benchmark_name": "clbench",
            "metric": "score",
            "original": "0.10 ± 0.01",
            "original_runs": [0.09, 0.11],
            "harbor_runs": [0.09, 0.11],
        }
        for bad_val, expected_status in (
            (None, "INSUFFICIENT_DATA"),
            ("0.10", "INSUFFICIENT_DATA"),
            ("0.10 ± NaN", "FAIL"),
            ("0.10 ± Infinity", "FAIL"),
        ):
            with self.subTest(harbor=bad_val):
                audit = self._audit_metric(dict(base, harbor=bad_val), number_of_runs=2)
                self.assertEqual(audit.metrics[0].status, expected_status)

    def test_strict_json_configurable_int_limit_and_no_contradictory_valid_ok(self):
        for bad_json in ("[NaN]", "[Infinity]", "[-Infinity]"):
            with self.assertRaises(ValueError):
                ps.load_json_exact(bad_json)

        # Verify load_json_exact respects sys.get_int_max_str_digits() dynamically.
        prev_limit = sys.get_int_max_str_digits()
        try:
            sys.set_int_max_str_digits(640)
            self.assertEqual(ps.load_json_exact(f"[{'9' * 640}]")[0], ps.Decimal("9" * 640))
            with self.assertRaises(ValueError):
                ps.load_json_exact(f"[{'9' * 641}]")
        finally:
            sys.set_int_max_str_digits(prev_limit)

        with tempfile.TemporaryDirectory() as td:
            adir = Path(td) / "src" / "hugejson"
            adir.mkdir(parents=True)
            for payload in (
                '[{"adapter_name":"hugejson","agent":"a","model":"m","date":"2026-12-01","number_of_runs":2,"metrics":[{"benchmark_name":"b","metric":"m","harbor":1e999999999999999999999999}]}]',
                '[{"adapter_name":"hugejson","agent":"a","model":"m","date":"2026-12-01","number_of_runs":2,"metrics":[{"benchmark_name":"b","metric":"m","harbor":NaN}]}]',
            ):
                (adir / "parity_experiment.json").write_text(payload)
                rep = validator.validate_adapter(adir)
                self.assertTrue(any("invalid JSON number" in e.check for e in rep.errors))
                self.assertFalse(any("valid JSON array" in p for p in rep.passed))

    def test_nested_metrics_diagnostics_sync_preexisting_and_structured_dedup(self):
        with tempfile.TemporaryDirectory() as td:
            base_dir = Path(td) / "base" / "src" / "cb"
            head_dir = Path(td) / "head" / "src" / "cb"
            base_dir.mkdir(parents=True)
            head_dir.mkdir(parents=True)
            payload = json.dumps([{
                "adapter_name": "cb", "agent": "a", "model": "m", "date": "2026-12-01", "number_of_runs": 3,
                "metrics": [{
                    "benchmark_name": "cb", "metric": "original_runs",
                    "original": "32.67 +/- 1.33", "original_trials": [0.34, 0.30],
                    "original_json_runs": [0.34, 0.30],
                }],
            }])
            (base_dir / "parity_experiment.json").write_text(payload)
            (head_dir / "parity_experiment.json").write_text(payload)
            rb = validator.validate_adapter(base_dir)
            rh = validator.validate_adapter(head_dir)
            validator.separate_preexisting(rh, rb)
            err_diags = [d for d in rh.parity_audit.metrics[0].diagnostics if d.level == "error"]
            self.assertEqual([d.code for d in err_diags], ["ADP-STATS-MEAN", "ADP-STATS-SEM"])
            self.assertTrue(all(d.preexisting for d in err_diags))
            rc_msgs = [w.message for w in rh.warnings if w.check == "ADP-PARITY: run count mismatch"]
            self.assertTrue(any("`original_trials`" in msg for msg in rc_msgs))
            self.assertTrue(any("`original_json_runs`" in msg for msg in rc_msgs))

    def test_partial_sem_parse_underflow_and_empty_ext_runs(self):
        for bad_score in (
            "0.1067 ± 0.0000 ± NaN",
            "0.1067 ± 0.0000e+",
            "0.1067 ± 0,01",
            "0.1067 ± 0.0000 (ok)\n± NaN",
        ):
            with self.subTest(score=bad_score):
                audit = self._audit_metric(
                    {
                        "benchmark_name": "ex",
                        "metric": "m",
                        "original": bad_score,
                        "original_runs": [0.1067, 0.1067],
                        "harbor": "0.1067 ± 0.0000",
                        "harbor_runs": [0.1067, 0.1067],
                    },
                    number_of_runs=2,
                )
                self.assertEqual(audit.metrics[0].status, "FAIL")

        audit_tiny = self._audit_metric(
            {"benchmark_name": "ex", "metric": "tiny", "original": "0 ± 2e-162", "original_runs": [2e-162, -2e-162], "harbor": "0 ± 2e-162", "harbor_runs": [2e-162, -2e-162]},
            number_of_runs=2,
        )
        self.assertEqual(audit_tiny.to_dict()["metrics"][0]["sides"]["harbor"]["sample_sem"].lower(), "2e-162")

        audit_empty = self._audit_metric(
            {"benchmark_name": "ex", "metric": "m", "original_json_runs": []},
            number_of_runs=2,
        )
        self.assertIn("ADP-PARITY-RUN-COUNT", [d.code for d in audit_empty.diagnostics if d.level == "warning"])

    def test_security_redos_backticks_80_report_size_surrogate_and_validator_injection(self):
        # Linear-time score/run parsing AND zero-allocation depth-bounded _json_key_lines.
        import tracemalloc
        t0 = time.perf_counter()
        ps._parse_runs(["1" + " " * 20000 + "x"])
        ps.parse_score_string("1" + " " * 20000 + "x")
        deep_wide = "[" * 768 + ",".join(["0"] * 6144) + "]" * 768
        tracemalloc.start()
        try:
            dw_lines = validator._json_key_lines(deep_wide)
            _, peak_bytes = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertLessEqual(len(dw_lines), 10)
        self.assertLess(peak_bytes, 10_240)
        self.assertLess(time.perf_counter() - t0, 1.0)

        # cmark-gfm 80-backtick fence limit: 79 uses 80-backtick fence; 80 & 81 escape backticks cleanly.
        for count in (79, 80, 81):
            with self.subTest(backticks=count):
                formatted = ps.format_inline_code("[fake](https://example.org) " + "`" * count, max_len=300)
                leading = len(formatted) - len(formatted.lstrip("`"))
                self.assertLessEqual(leading, 80)
                self.assertTrue(formatted.startswith("`" * leading) and formatted.endswith("`" * leading))
                if count >= 80:
                    self.assertEqual(leading, 1)
                    self.assertIn("\\u0060", formatted)

        self.assertEqual(ps.format_inline_code(""), "`(empty)`")

        # Report volume scales linearly (and stays bounded) with a valid 190-digit number_of_runs
        # that actually triggers 2*n ADP-PARITY-RUN-COUNT diagnostics (safe even when int digit limit = 640).
        with tempfile.TemporaryDirectory() as td:
            sizes = {}
            for count in (64, 256):
                adir = Path(td) / "src" / f"bloat{count}"
                adir.mkdir(parents=True)
                metric_json = json.dumps({
                    "benchmark_name": "b", "metric": "x",
                    "original": "1 ± 0", "original_runs": [1, 1],
                    "harbor": "1 ± 0", "harbor_runs": [1, 1],
                })
                raw = (
                    '[{"adapter_name":"bloat","agent":"' + "X" * 4096 + '","model":"m","date":"2026-12-01",'
                    '"number_of_runs":1' + "0" * 190 + ',"metrics":[' + ",".join([metric_json] * count) + "]}]"
                )
                (adir / "parity_experiment.json").write_text(raw)
                rep = validator.validate_adapter(adir)
                assert rep.parity_audit is not None
                self.assertEqual(len(rep.parity_audit.diagnostics), 2 * count)
                self.assertTrue(all(len(d.identity_key) < 80 for d in rep.parity_audit.diagnostics))
                sizes[count] = (len(validator.format_markdown([rep])), len(validator.format_json([rep])))
            # Scaling metrics 4x (64 -> 256) must stay roughly linear (< 5x), never quadratic (16x).
            self.assertLess(sizes[256][0] / sizes[64][0], 5.0)
            self.assertLess(sizes[256][1] / sizes[64][1], 5.0)

        # Validator markdown injection paths (number_of_runs, adapter_pr, adapter_builders, adapter_name, sizes).
        with tempfile.TemporaryDirectory() as td:
            adir = Path(td) / "src" / "inj"
            adir.mkdir(parents=True)
            (adir / "parity_experiment.json").write_text(json.dumps([{
                "adapter_name": "[fake](https://example.org)",
                "agent": "a", "model": "m", "date": "2026-12-01",
                "number_of_runs": "1\n\n## FAKE\n\n",
                "parity_benchmark_size": 10,
                "adapter_pr": ["bad` [fake](https://example.org) `"],
                "dataset_pr": ["https://github.com/laude-institute/harbor-datasets/pull/1"],
                "parity_pr": ["https://huggingface.co/datasets/harborframework/parity-experiments/discussions/1"],
                "metrics": [{"benchmark_name": "b", "metric": "m`\n\n## FAKE2\n\n`", "harbor": "100% ± 0% " + "[fake](https://example.org) " + "`" * 80, "harbor_runs": [1, 1]}],
            }]))
            (adir / "adapter_metadata.json").write_text(json.dumps([{
                "adapter_name": "inj",
                "adapter_builders": ["bad` [fake](https://example.org) `"],
                "original_benchmark": [{}],
                "harbor_adapter": [{"parity_benchmark_size": "[fake](https://example.org)"}],
            }]))
            rep = validator.validate_adapter(adir)
            md = validator.format_markdown([rep])
            self.assertNotIn("\n## FAKE", md)
            self.assertIn("`` bad` [fake](https://example.org) ` ``", md)
            # Strip all valid <=80-backtick inline code spans; no raw markdown link may remain outside them.
            import re as _re
            def _strip_code_spans(text: str) -> str:
                out, i, n = [], 0, len(text)
                while i < n:
                    if text[i] == "`":
                        j = i
                        while j < n and text[j] == "`":
                            j += 1
                        k = j - i
                        if k <= 80:
                            m_end = _re.search(rf"(?<!`){'`' * k}(?!`)", text[j:])
                            if m_end:
                                i = j + m_end.end()
                                continue
                    out.append(text[i])
                    i += 1
                return "".join(out)
            self.assertNotIn("[fake](https://example.org)", _strip_code_spans(md))

        # Lone UTF-16 surrogates in JSON never crash CLI UTF-8 output.
        with tempfile.TemporaryDirectory() as td:
            adir = Path(td) / "src" / "surr"
            adir.mkdir(parents=True)
            (adir / "parity_experiment.json").write_text(
                '[{"adapter_name":"surr","agent":"a","model":"m","date":"2026-12-01","number_of_runs":2,"metrics":[{"benchmark_name":"b","metric":"m\\ud800","harbor":"\\ud800"}]}]'
            )
            out_md = Path(td) / "out.md"
            proc = subprocess.run(
                [sys.executable, "scripts/validate_adapter.py", "--output", str(out_md), str(adir)],
                cwd=str(ROOT),
                env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 1, proc.stderr)
            self.assertNotIn("UnicodeEncodeError", proc.stderr)
            out_md.read_text(encoding="utf-8")

    def test_negative_sem_corrupted_runs_unusual_json_shapes_and_deep_nesting(self):
        neg = self._audit_metric(
            {"benchmark_name": "ex", "metric": "m", "harbor": "0.5 ± -0.1", "harbor_runs": [0.5, 0.5]},
            number_of_runs=2,
        )
        self.assertEqual(neg.metrics[0].status, "FAIL")
        self.assertIn("harbor.sem:negative_sem", neg.metrics[0].unchecked_fields)
        self.assertIn("harbor.mean:invalid_score", neg.metrics[0].unchecked_fields)

        corrupt = self._audit_metric(
            {
                "benchmark_name": "ex",
                "metric": "m",
                "original": "0.5 ± 0.0",
                "original_runs": [0.5, 0.5],
                "harbor": "0.5 ± 0.0",
                "harbor_runs": [0.5, 0.5, "oops"],
            },
            number_of_runs=3,
        )
        m = corrupt.metrics[0]
        self.assertEqual(m.status, "FAIL")
        self.assertEqual([d.code for d in corrupt.diagnostics if d.level == "error"], ["ADP-STATS-RUN-VALUE"])
        self.assertEqual(m.sides["harbor"].raw_run_count, 3)
        self.assertEqual(m.sides["harbor"].run_count, 0)
        self.assertIsNone(m.sides["harbor"].mean)
        self.assertIn("harbor.mean:invalid_runs", m.unchecked_fields)
        self.assertIsNone(m.ranges_overlap)

        with tempfile.TemporaryDirectory() as td:
            adir = Path(td) / "src" / "edge"
            adir.mkdir(parents=True)
            # Non-integer / huge / string number_of_runs gets schema error without distorting value.
            for bad_nr, expected_substr in (
                ("3.000000000000000001", "3.000000000000000001"),
                ("1e50000", "1E+50000"),
                ('"2"', "`2`"),
            ):
                (adir / "parity_experiment.json").write_text(
                    f'[{{"adapter_name":"edge","agent":"a","model":"m","date":"2026-12-01","number_of_runs":{bad_nr},"metrics":[{{"benchmark_name":"b","metric":"m","original":"1 ± 0","original_runs":[1,1]}}]}}]'
                )
                rep = validator.validate_adapter(adir)
                schema_errs = [e for e in rep.errors if e.check == "Parity JSON schema" and "number_of_runs" in e.message]
                self.assertTrue(schema_errs, bad_nr)
                self.assertIn(expected_substr, schema_errs[0].message)

            # Non-list metrics, unhashable adapter_name / sizes, bool adapter_builders never raise TypeError.
            (adir / "parity_experiment.json").write_text(json.dumps([
                {"adapter_name": [], "parity_benchmark_size": {}, "metrics": 42},
                {"adapter_name": "edge", "parity_benchmark_size": {}, "metrics": [{"benchmark_name": "b", "metric": "m", "harbor": "1"}]},
            ]))
            (adir / "adapter_metadata.json").write_text(json.dumps([{
                "adapter_name": "edge",
                "adapter_builders": True,
                "original_benchmark": [{}],
                "harbor_adapter": [{"parity_benchmark_size": {}, "adapted_benchmark_size": []}],
            }]))
            rep_weird = validator.validate_adapter(adir)
            self.assertTrue(any(e.check == "Parity JSON structure" for e in rep_weird.errors))
            self.assertTrue(any("adapter_builders" in e.message for e in rep_weird.errors))

            # Deeply nested JSON (works cleanly on both Python 3.11 and 3.12 with no RecursionError).
            for depth in (1200, 12000):
                (adir / "parity_experiment.json").write_text("[" * depth + "]" * depth)
                (adir / "adapter_metadata.json").write_text("[" * depth + "]" * depth)
                rep_deep = validator.validate_adapter(adir)
                self.assertTrue(len(rep_deep.errors) > 0)
                ps.audit_adapter_dir(adir)


if __name__ == "__main__":
    unittest.main()
