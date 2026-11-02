"""One real integration check for the runnable project smoke workflow."""

import importlib.util
import json
from pathlib import Path

import pytest

from synthdfbench.robustness import RobustnessReport
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.storage import read_model
from synthdfbench.tool_runs import validate_tool_run


@pytest.fixture(scope="module")
def smoke_script():
    path = Path(__file__).resolve().parents[1] / "scripts/smoke.py"
    spec = importlib.util.spec_from_file_location("synthdfbench_smoke_test_script", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_real_workflow_preserves_control_scores_and_damaged_outcomes(tmp_path, smoke_script):
    summary_path = smoke_script.run_smoke(
        tmp_path / "smoke", seeds=[11, 22], records=25, severities=[0.5],
    )
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["passed"] is True
    assert len(summary["cases"]) == 4
    for item in summary["cases"]:
        run = validate_tool_run(Path(item["run_directory"]))
        assert run.tool.name == "Python sqlite3 urls extractor"
        assert run.status == item["extraction_status"]
        assert run.tool.settings["method_id"] == "python-sqlite3-active-urls-v1"
        assert run.attachments  # Actual execution and archived implementation.
        if item["role"] == "control":
            assert run.metrics.true_positives == 25
            assert run.metrics.false_positives == run.metrics.false_negatives == 0
        if run.status == "failed":
            assert item["metrics"] is None
            assert run.results is run.evaluation is None
    robustness = read_model(Path(summary["robustness_report"]) / "report.json", RobustnessReport)
    assert robustness.seeds == [11, 22]
    assert len(robustness.sources) == 2
    assert sum(summary.recorded_attempts for summary in robustness.summaries) == 4
    # An existing output folder is never overwritten by another invocation.
    before = summary_path.read_bytes()
    with pytest.raises(FileExistsError):
        smoke_script.run_smoke(tmp_path / "smoke", seeds=[11, 22], records=25, severities=[0.5])
    assert summary_path.read_bytes() == before


def test_smoke_rejects_duplicate_seeds_before_creating_output(tmp_path, smoke_script):
    destination = tmp_path / "bad"
    with pytest.raises(ValueError, match="distinct seeds"):
        smoke_script.run_smoke(destination, seeds=[7, 7])
    assert not destination.exists()


def test_evaluation_rejection_preserves_real_attempt_without_a_score(tmp_path, smoke_script, monkeypatch):
    def reject_export(*args, **kwargs):
        raise SynthDFBenchError("explicit test of an unavailable scalar comparison")

    monkeypatch.setattr(smoke_script, "evaluate_case", reject_export)
    path = smoke_script.run_smoke(tmp_path / "unscored", seeds=[11, 22], records=25, severities=[0.5])
    summary = json.loads(path.read_text(encoding="utf-8"))
    assert summary["passed"] is False  # An unscored control cannot pass the smoke check.
    for item in summary["cases"]:
        run = validate_tool_run(Path(item["run_directory"]))
        assert run.metrics is run.evaluation is None
        if item["role"] == "control":
            assert run.status == "success"  # Execution and accuracy remain separate.
            assert run.results is not None
            assert "Evaluation unavailable" in run.notes
            assert "unavailable scalar comparison" in item["evaluation_error"]
