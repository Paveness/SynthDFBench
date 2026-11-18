"""Member 3 damage fixtures coexist with the existing scored WAL task."""
import pytest

from synthdfbench.config import Settings
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.models import GroundTruth, PluginSelection, RunConfig
from synthdfbench.pipeline import generate_case
from synthdfbench.plugins.member3_wal import GENERATOR as DAMAGE_GENERATOR, OPERATORS
from synthdfbench.plugins.registry import default_registry
from synthdfbench.plugins.sqlite_wal import GENERATOR as PREFIX_GENERATOR, MUTATOR, EVALUATOR, PROFILE
from synthdfbench.storage import read_model
from synthdfbench.validation import validate_case
from synthdfbench.wal_acceptance import audit_wal_case
from synthdfbench.wal_expectations import validate_expected_results
from test_member3_acceptance import requires_full_sqlite
from test_dashboard_extraction import run_frontend


def test_wal_plugin_names_and_options_do_not_collide():
    catalog = default_registry().describe()
    names = [item["name"] for item in catalog["generator"]]
    assert names.count(PREFIX_GENERATOR) == names.count(DAMAGE_GENERATOR) == 1
    prefix, prefix_options = default_registry().resolve("generator", PluginSelection(name=PREFIX_GENERATOR))
    damage, damage_options = default_registry().resolve("generator", PluginSelection(name=DAMAGE_GENERATOR))
    assert prefix.name != damage.name
    assert "workload" not in prefix_options.model_dump()
    assert damage_options.workload == "mixed"
    assert EVALUATOR in [item["name"] for item in catalog["evaluator"]]


def test_damage_wal_recording_requires_the_pair_without_selecting_prefix_evaluator():
    run_frontend(r"""
const h=harness(process.argv[1]); await tick();
const damage={...caseInfo('CASE-DAMAGE'),artifact_format:'sqlite-wal',
 artifact_file:'EXP-DAMAGE/CASE-DAMAGE/artifacts/mutated/history.sqlite',
 evidence_file:'EXP-DAMAGE/CASE-DAMAGE/evidence/evidence.zip',
 artifact_files:['EXP-DAMAGE/CASE-DAMAGE/artifacts/mutated/history.sqlite',
                 'EXP-DAMAGE/CASE-DAMAGE/artifacts/mutated/history.sqlite-wal']};
h.context.state.data={experiment:{experiment_id:'EXP-DAMAGE'},cases:[damage]};
h.context.state.key='EXP-DAMAGE';
h.setRoute(async path=>path==='/api/recording-options'?recordOptions:null);
assert.equal(await h.context.window.openRecordingForm('EXP-DAMAGE','CASE-DAMAGE'),true);
const input=h.get('record-input');
assert.equal(input.value,''); assert.equal(input.required,true);
assert.equal(h.get('record-evaluator').value,'');
assert.equal(h.get('record-normalization-field').hidden,true);
input.value='artifact'; await input.fire('change');
assert.match(h.get('record-input-path').textContent,/Database: EXP-DAMAGE\/CASE-DAMAGE\/artifacts\/mutated\/history\.sqlite/);
assert.match(h.get('record-input-path').textContent,/Adjacent WAL: EXP-DAMAGE\/CASE-DAMAGE\/artifacts\/mutated\/history\.sqlite-wal/);
""", asset="recording.js")


@requires_full_sqlite
def test_both_wal_workflows_keep_their_declared_truth_contracts(tmp_path):
    prefix_case = generate_case(Settings(output_dir=tmp_path, run=RunConfig(severity=.5,
        generator=PluginSelection(name=PREFIX_GENERATOR, options={"records": 20, "transactions": 10}),
        mutator=PluginSelection(name=MUTATOR))), case_id="CASE-PREFIX")
    assert validate_case(prefix_case).schema_version == "1.1"
    expected = validate_expected_results(prefix_case)
    assert expected.total_commits == 10 and expected.retained_commits == 5
    assert read_model(prefix_case / "ground_truth.json", GroundTruth).profile == PROFILE
    damage_case = generate_case(Settings(output_dir=tmp_path, run=RunConfig(severity=.5,
        generator=PluginSelection(name=DAMAGE_GENERATOR, options={"records": 80, "transactions": 8}),
        mutator=PluginSelection(name=OPERATORS[1]))), case_id="CASE-DAMAGE")
    assert validate_case(damage_case).schema_version == "1.0"
    assert not (damage_case / "expected_results.json").exists()
    assert read_model(damage_case / "ground_truth.json", GroundTruth).profile == "chrome-history"
    assert audit_wal_case(damage_case)["all_checks_passed"]


@pytest.mark.parametrize("generator,mutator", [(PREFIX_GENERATOR, OPERATORS[0]), (DAMAGE_GENERATOR, MUTATOR)])
def test_existing_prefix_pairing_guard_still_rejects_mixed_task_recipes(tmp_path, generator, mutator):
    with pytest.raises(SynthDFBenchError, match="must be used together"):
        generate_case(Settings(output_dir=tmp_path / "rejected", run=RunConfig(
            generator=PluginSelection(name=generator), mutator=PluginSelection(name=mutator))))
    assert not (tmp_path / "rejected").exists()
