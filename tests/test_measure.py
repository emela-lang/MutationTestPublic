from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from measure import CATEGORIES, check_source, execute, fingerprint, read_reports, reconcile, remaining, score, split


def outcome(name, summary):
    return {"scenario": {"Mutant": {"name": name}}, "summary": summary, "phase_results": [
        {"phase": "Build", "duration": 1.0}, {"phase": "Test", "duration": 0.5}
    ]}


class Measurement(unittest.TestCase):
    def setUp(self):
        self.names = ["a", "b", "c", "d"]
        self.job = dict(crate="emela-fmt", k=0, n=1, size=4, digest=fingerprint(self.names))
        self.base = {"scenario": "Baseline", "summary": "Success", "phase_results": []}
        self.results = [outcome(n, s) for n, s in zip(self.names, CATEGORIES)]

    def test_round_robin_covers_every_element_once(self):
        names = [str(i) for i in range(31)]
        jobs = list(split("emela-fmt", names, "frontend"))
        self.assertEqual(6, len(jobs))
        self.assertEqual(31, sum(j["size"] for j in jobs))
        for k, job in enumerate(jobs):
            self.assertEqual(fingerprint(names[k::6]), job["digest"])

    def test_smoke_is_bounded(self):
        jobs = list(split("emela-fmt", list("abcdefg"), "smoke"))
        self.assertEqual(1, len(jobs))
        self.assertEqual(fingerprint(["a", "e"]), jobs[0]["digest"])

    def test_other_crates_sample_is_bounded_and_interleaved(self):
        names = [str(i) for i in range(575)]
        job, = split("emela-codegen-c", names, "other-crates")
        self.assertEqual(16, job["size"])
        self.assertEqual(fingerprint(names[18::36]), job["digest"])

    def test_progress_does_not_publish_a_mutant_name(self):
        with tempfile.TemporaryDirectory() as directory, patch("measure.subprocess.Popen") as process:
            output = Path(directory) / "outcomes.json"
            data = {"outcomes": [self.base, outcome("example-survivor", "MissedMutant")]}
            output.write_text(json.dumps(data))
            process.return_value.__enter__.return_value.wait.side_effect = [
                subprocess.TimeoutExpired("cargo", 60), 2
            ]
            log = io.StringIO()
            with redirect_stdout(log):
                self.assertEqual(data, execute(["cargo"], output, 2))
            self.assertIn("1/2 mutants", log.getvalue())
            self.assertNotIn("example-survivor", log.getvalue())

    def test_tool_error_fails_the_job(self):
        with patch("measure.subprocess.Popen") as process:
            process.return_value.__enter__.return_value.wait.return_value = 1
            with self.assertRaises(RuntimeError):
                execute(["cargo"], Path("outcomes.json"), 2)

    def test_modified_inputs_always_fail_without_listing_locations(self):
        changes = b"path/proptest-regressions/a.txt\0test.proptest-regressions\0source.rs\0Cargo.lock\0"
        with patch.dict(os.environ, EMELA_SHA="revision"), patch("measure.subprocess.check_output") as git:
            git.side_effect = ["revision\n", b"", "revision\n", changes, "another\n"]
            check_source()
            with self.assertRaisesRegex(ValueError, "2 regression seeds, 1 Rust, 1 other") as raised:
                check_source()
            self.assertNotIn("source.rs", str(raised.exception))
            with self.assertRaisesRegex(ValueError, "revision"):
                check_source()

    def test_reject_empty_and_duplicate_inventory(self):
        for names in ([], ["x", "x"]):
            with self.assertRaises(ValueError):
                list(split("emela-fmt", names, "frontend"))

    def test_counts_and_phase_times(self):
        metrics = score(self.job, {"outcomes": [self.base, *reversed(self.results)]})
        self.assertEqual(dict(caught=1, missed=1, timeout=1, unviable=1), metrics["counts"])
        self.assertEqual(4.0, metrics["build_s"])
        self.assertEqual(2.0, metrics["test_s"])

    def test_failed_baseline_invalidates_the_shard(self):
        failed = {**self.base, "summary": "Failure"}
        with self.assertRaises(ValueError):
            score(self.job, {"outcomes": [failed, *self.results]})

    def test_reject_replaced_or_missing_mutant(self):
        for rows in (self.results[:-1], [self.results[1], *self.results[1:]]):
            with self.assertRaises(ValueError):
                score(self.job, {"outcomes": [self.base, *rows]})

    def test_aggregate_requires_one_matching_report_per_job(self):
        counts = dict(caught=1, missed=1, timeout=0, unviable=2)
        row = dict(shard=self.job, sha="abc", counts=counts)
        self.assertEqual(counts, reconcile([self.job], [row], "abc")["emela-fmt"])
        for reports in ([], [row, row], [dict(row, sha="old")],
                        [dict(row, counts=dict(counts, timeout=1))],
                        [dict(row, shard=dict(self.job, digest="other"))]):
            with self.assertRaises(ValueError):
                reconcile([self.job], reports, "abc")

    def test_resume_only_skips_matching_verified_shards(self):
        jobs = list(split("emela-fmt", [str(i) for i in range(24)], "frontend"))
        counts = dict(caught=2, missed=1, timeout=0, unviable=1)
        row = dict(shard=jobs[1], sha="abc", counts=counts)
        self.assertEqual([jobs[0], *jobs[2:]], remaining(jobs, [row], "abc"))
        for rows in ([], [row, row], [dict(row, sha="stale")],
                     [dict(row, shard=dict(jobs[1], digest="wrong"))],
                     [dict(row, shard=job) for job in jobs]):
            with self.assertRaises(ValueError):
                remaining(jobs, rows, "abc")

    def test_nested_and_new_reports_are_both_read(self):
        with tempfile.TemporaryDirectory() as root:
            for i, path in enumerate(["counts-carried/0", "counts-emela-lir-1"]):
                folder = Path(root) / path
                folder.mkdir(parents=True)
                (folder / "result.json").write_text(json.dumps({"index": i}))
            self.assertEqual([0, 1], sorted(r["index"] for r in read_reports(Path(root))))

    def test_report_uses_the_viable_denominator_and_keeps_timeouts_separate(self):
        script = Path(__file__).resolve().parents[1] / "measure.py"
        for counts, rate in [
            (dict(caught=1, missed=1, timeout=1, unviable=1), "66.7%"),
            (dict(caught=0, missed=0, timeout=0, unviable=4), "n/a"),
        ]:
            with self.subTest(counts=counts), tempfile.TemporaryDirectory() as root:
                directory = Path(root) / "reports" / "counts-emela-fmt-0"
                directory.mkdir(parents=True)
                row = dict(shard=self.job, sha="abc", counts=counts, started=10, elapsed_s=60)
                (directory / "result.json").write_text(json.dumps(row))
                summary = Path(root) / "summary.md"
                env = dict(os.environ, EMELA_SHA="abc", GITHUB_STEP_SUMMARY=str(summary),
                           MATRIX=json.dumps({"include": [self.job]}))
                subprocess.run([sys.executable, script, "report"], check=True, cwd=root,
                               env=env, stdout=subprocess.PIPE)
                self.assertIn(f"| Total | 4 | {' | '.join(map(str, counts.values()))} | {rate} |",
                              summary.read_text())


if __name__ == "__main__":
    unittest.main()
