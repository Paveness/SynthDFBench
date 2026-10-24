import base64
import csv
import hashlib
import io
import json
import tempfile
import time
import unittest
from pathlib import Path

from synthdfbench.errors import SynthDFBenchError
from synthdfbench.dashboard_data import DashboardStore
from synthdfbench.dashboard_recording import RecordingConflict, RecordingJobs
from synthdfbench.experiment_models import ExperimentManifest
from synthdfbench.experiments import generate_experiment
from synthdfbench.export_normalization import (
    AUTOPSY_SQLITE_TITLE_QUOTES, normalize_autopsy_sqlite_title_quotes,
)
from synthdfbench.models import PluginSelection, RunConfig
from synthdfbench.plugins.sqlite_extraction import COLUMNS, ROWS
from synthdfbench.reports import generate_experiment_report
from synthdfbench.robustness import generate_robustness_report
from synthdfbench.tool_run_models import RunObservation, ToolDetails
from synthdfbench.tool_runs import record_tool_run, validate_tool_run


def malformed_export(rows=ROWS, *, ending=b"\n", bom=b"") -> bytes:
    def field(value):
        # Deliberately models the observed external serialization defect: values
        # are wrapped but literal quotes are not escaped.
        return b'"' + str(value).encode("utf-8") + b'"'
    return bom + ending.join([
        b",".join(field(value) for value in COLUMNS),
        *(b",".join(field(value) for value in row) for row in rows),
    ]) + ending


class ExportNormalizationTests(unittest.TestCase):
    def extraction_experiment(self, root, experiment_id):
        experiment = generate_experiment(
            RunConfig(generator=PluginSelection(name="sqlite-extraction-fixture")),
            root / "experiments", experiment_id=experiment_id,
            severities=[], mode="extraction",
        )
        manifest = ExperimentManifest.model_validate_json(
            (experiment / "experiment.json").read_text(encoding="utf-8")
        )
        return experiment, experiment / manifest.cases[0].case_path

    def test_quote_only_derivative_preserves_all_source_bytes(self):
        raw = malformed_export()
        result = normalize_autopsy_sqlite_title_quotes(raw)
        self.assertEqual(result.profile, AUTOPSY_SQLITE_TITLE_QUOTES)
        self.assertEqual([change.record_id for change in result.changes], ["0003", "0012"])
        self.assertEqual(sum(change.inserted_quotes for change in result.changes), 4)
        parsed = list(csv.reader(io.StringIO(result.derived.decode()), strict=True))
        self.assertEqual(parsed[0], list(COLUMNS))
        self.assertEqual(parsed[3][2], 'He said "hello"')
        self.assertEqual(parsed[12][2], 'Résumé, "quoted" 中文')
        # Removing only the recorded inserted bytes reconstructs the source.
        derived = bytearray(result.derived)
        offsets = sorted(offset for change in result.changes
                         for offset in change.source_byte_offsets)
        for insertion_number, offset in reversed(list(enumerate(offsets))):
            del derived[offset + insertion_number + 1]
        self.assertEqual(bytes(derived), raw)

    def test_bom_crlf_unicode_and_spaces_are_preserved(self):
        raw = malformed_export(ending=b"\r\n", bom=b"\xef\xbb\xbf")
        result = normalize_autopsy_sqlite_title_quotes(raw)
        self.assertTrue(result.derived.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(result.derived.count(b"\r\n"), raw.count(b"\r\n"))
        self.assertIn("  Keep these spaces  ".encode(), result.derived)
        self.assertIn("中文 日本語".encode(), result.derived)

    def test_ambiguous_invalid_and_unnecessary_inputs_reject(self):
        valid = io.StringIO(newline="")
        writer = csv.writer(valid)
        writer.writerow(COLUMNS)
        writer.writerows(ROWS)
        cases = [
            b"wrong,header\n",
            malformed_export().replace(b'"He said "hello""', b'"He said "","hello"""'),
            malformed_export().replace(
                b'"0001","https://example.test/ordinary"',
                b'0001,"https://example.test/ordinary"',
            ),
            malformed_export().replace(
                b'"0001","https://example.test/ordinary"',
                b'"0001",https://exa"mple.test/ordinary',
            ),
            malformed_export().replace(
                b'"News, weather and travel"', b"News, weather and travel"
            ),
            b"\xff" + malformed_export(),
            valid.getvalue().encode(),
        ]
        for raw in cases:
            with self.subTest(raw=raw[:30]), self.assertRaises(SynthDFBenchError):
                normalize_autopsy_sqlite_title_quotes(raw)

    def test_recording_preserves_raw_scores_derived_and_reports_qualification(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            experiment, case = self.extraction_experiment(root, "EXP-NORMALIZE")
            raw = malformed_export()
            export = root / "CONTROL.csv"
            export.write_bytes(raw)
            run_dir = record_tool_run(
                case,
                RunObservation(
                    tool=ToolDetails(name="Synthetic malformed CSV writer", version="1", settings={}),
                    status="partial", error="Embedded title quotes were not escaped",
                    notes="Synthetic fixture; not an Autopsy observation",
                ),
                results_path=export, evaluate=True,
                evaluator=PluginSelection(name="sqlite-extraction-csv"),
                normalization=AUTOPSY_SQLITE_TITLE_QUOTES,
                output_dir=root / "results/EXP-NORMALIZE/runs",
                run_id="RUN-NORMALIZED",
            )
            run = validate_tool_run(run_dir)
            self.assertEqual((run_dir / run.results.path).read_bytes(), raw)
            self.assertEqual(run.results.sha256, hashlib.sha256(raw).hexdigest())
            self.assertEqual(run.schema_version, "1.1")
            self.assertEqual(run.metrics.f1, 1)
            self.assertEqual(
                run.evaluation.sha256,
                hashlib.sha256((run_dir / "evaluation.json").read_bytes()).hexdigest(),
            )
            evaluation = (run_dir / "evaluation.json").read_text(encoding="utf-8")
            self.assertIn("metrics apply to the derived CSV values", evaluation)
            report_dir = generate_experiment_report(
                experiment, runs_dir=run_dir.parent,
                output_dir=root / "results/EXP-NORMALIZE/reports",
                report_id="REPORT-NORMALIZED",
            )
            markdown = (report_dir / "report.md").read_text(encoding="utf-8")
            self.assertIn("Raw CSV required quote normalization", markdown)
            self.assertIn("CONTROL.normalized.csv", markdown)
            report_json = (report_dir / "report.json").read_text(encoding="utf-8")
            self.assertIn("autopsy-sqlite-title-quotes-v1 1.0.0", report_json)
            report_csv = (report_dir / "report.csv").read_text(encoding="utf-8")
            self.assertIn("result_processing", report_csv.splitlines()[0])
            self.assertIn("CONTROL.normalized.csv", report_csv)
            robustness_dir = generate_robustness_report(
                [experiment], runs_dirs=[run_dir.parent],
                output_dir=root / "results/EXP-NORMALIZE/robustness",
                report_id="REPORT-NORMALIZED-ROBUSTNESS",
            )
            with (robustness_dir / "attempts.csv").open(
                newline="", encoding="utf-8"
            ) as stream:
                attempt = next(csv.DictReader(stream))
            self.assertEqual(attempt["result_values"], "Derived CSV")
            self.assertEqual(
                attempt["result_processing_profile"], AUTOPSY_SQLITE_TITLE_QUOTES
            )
            self.assertEqual(attempt["result_processing_version"], "1.0.0")
            self.assertEqual(attempt["raw_export_sha256"], run.results.sha256)
            self.assertEqual(
                attempt["derived_export_sha256"], run.result_processing.derived.sha256
            )
            self.assertIn("raw CSV required quote normalization", attempt["matching_policy"])
            self.assertIn(
                "metrics apply to the derived CSV values",
                attempt["processing_qualification"],
            )
            with (robustness_dir / "report.csv").open(
                newline="", encoding="utf-8"
            ) as stream:
                aggregate = next(csv.DictReader(stream))
            self.assertEqual(aggregate["result_values"], "Derived CSV")
            self.assertEqual(
                aggregate["result_processing_profile"], AUTOPSY_SQLITE_TITLE_QUOTES
            )
            robustness_markdown = (robustness_dir / "report.md").read_text(encoding="utf-8")
            self.assertIn(
                "Derived CSV — autopsy-sqlite-title-quotes-v1 1.0.0; "
                "raw export required quote normalization",
                robustness_markdown,
            )
            evaluation_path = run_dir / "evaluation.json"
            evaluation_data = json.loads(evaluation_path.read_text(encoding="utf-8"))
            evaluation_data["diagnostics"].pop("result_processing")
            evaluation_data["matching_policy"] = evaluation_data["matching_policy"].split(
                " Result input: derived CSV", 1
            )[0]
            evaluation_path.write_text(json.dumps(evaluation_data), encoding="utf-8")
            run_path = run_dir / "run.json"
            run_data = json.loads(run_path.read_text(encoding="utf-8"))
            run_data["evaluation"]["sha256"] = hashlib.sha256(
                evaluation_path.read_bytes()
            ).hexdigest()
            run_data["evaluation"]["size_bytes"] = evaluation_path.stat().st_size
            run_path.write_text(json.dumps(run_data), encoding="utf-8")
            (run_dir / "run.sha256").write_text(
                f"{hashlib.sha256(run_path.read_bytes()).hexdigest()}  run.json\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(SynthDFBenchError, "qualification"):
                validate_tool_run(run_dir)

    def test_dashboard_opt_in_uses_the_same_recording_service(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            experiment, case = self.extraction_experiment(root, "EXP-GUI-NORMALIZE")
            jobs = RecordingJobs(DashboardStore(root))
            self.addCleanup(jobs.close)
            raw = malformed_export()
            payload = {
                "request_id": "a5c8bd91-4757-4cb6-b92c-93cf22c933da",
                "experiment_key": experiment.name,
                "case_id": case.name,
                "input_kind": "artifact",
                "observation": {
                    "tool": {"name": "Synthetic malformed CSV writer", "version": "1", "settings": {}},
                    "status": "partial",
                    "error": "Embedded title quotes were not escaped",
                    "notes": "Synthetic fixture; not an Autopsy observation",
                },
                "results": {
                    "name": "CONTROL.csv",
                    "content_base64": base64.b64encode(raw).decode("ascii"),
                },
                "attachments": [],
                "evaluator": {"name": "sqlite-extraction-csv", "options": {}},
                "normalization": AUTOPSY_SQLITE_TITLE_QUOTES,
            }
            jobs.start(payload)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                job = jobs.latest()
                if job and job["status"] != "running":
                    break
                time.sleep(.01)
            self.assertEqual(job["status"], "succeeded", job["message"])
            run = validate_tool_run(Path(job["directory"]))
            self.assertEqual(run.result_processing.profile, AUTOPSY_SQLITE_TITLE_QUOTES)
            self.assertEqual(run.metrics.f1, 1)
            changed = {**payload, "normalization": None}
            with self.assertRaises(RecordingConflict):
                jobs.start(changed)

    def test_dashboard_source_visibly_qualifies_processed_scores(self):
        source = (Path(__file__).resolve().parents[1]
                  / "src/synthdfbench/dashboard_assets/app.js").read_text(encoding="utf-8")
        for phrase in (
            "Derived CSV score — raw export required quote normalization.",
            "Derived CSV values — ",
            "Derived CSV · ",
            "Raw export",
        ):
            self.assertIn(phrase, source)

    def test_wrong_semantic_value_is_not_repaired_from_truth(self):
        rows = list(ROWS)
        rows[0] = (*rows[0][:2], "Wrong title", *rows[0][3:])
        result = normalize_autopsy_sqlite_title_quotes(malformed_export(rows))
        parsed = list(csv.reader(io.StringIO(result.derived.decode()), strict=True))
        self.assertEqual(parsed[1][2], "Wrong title")


if __name__ == "__main__":
    unittest.main()
