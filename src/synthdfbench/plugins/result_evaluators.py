"""Member 5 forensic export evaluators; no forensic tool is invoked here."""

from __future__ import annotations

from pathlib import Path

from ..adapters.csv_adapter import AUTOPSY_ALIASES, CSVAdapterOptions, read_csv
from ..benchmark.matcher import score_table, task_fields
from ..models import GroundTruth
from .base import EvaluationResult, Evaluator, PluginContext


class GenericCSVEvaluator(Evaluator):
    name = "generic-csv"
    version = "1.0.0"
    options_model = CSVAdapterOptions
    aliases: dict[str, tuple[str, ...]] = {}

    def evaluate(
        self, ctx: PluginContext, truth: GroundTruth, results_path: Path,
        options: CSVAdapterOptions, *, strict_quotes: bool = False,
    ) -> EvaluationResult:
        required, compare = task_fields(truth, options)
        table = read_csv(results_path, required, options, aliases=self.aliases, strict_quotes=strict_quotes)
        metrics, diagnostics = score_table(truth, table, options, required, compare)
        diagnostics["adapter"] = {"name": self.name, "version": self.version}
        diagnostics["format_scope"] = (
            "single UTF-8 CSV table; Autopsy aliases cover English web-history columns only"
            if self.aliases else "single UTF-8 CSV table with canonical or explicitly mapped headers"
        )
        ctx.logger.info("scored %d tool rows against %d truth records", len(table.rows), len(truth.records))
        return EvaluationResult(
            metrics=metrics,
            matching_policy=(
                "Record-level one-to-one exact comparison after explicitly configured scalar "
                "normalization; match_fields=" + repr(options.match_fields)
                + "; compare_fields=" + repr(compare)
                + "; duplicate_policy=" + options.duplicate_policy
                + ". Wrong fields count as one FP and one FN; each truth key contributes at "
                "most one TP; all remaining output rows count as FP. Extra columns are ignored. "
                "Undefined metric denominators yield 0. See diagnostics for partial task scope "
                "and all effective normalization options."
            ),
            diagnostics=diagnostics,
        )


class AutopsyCSVEvaluator(GenericCSVEvaluator):
    """Limited header adapter, requiring explicit task/format choices by examiner.

    Native Autopsy IDs do not identify synthetic records. Use a unique semantic
    key such as [url, visited_at] when record_id is absent. Set compare_fields
    explicitly if the export does not contain every synthetic truth attribute.
    Display timestamps must be converted/exported as one of the declared formats;
    locale date parsing and timezone guesses are intentionally unsupported.
    """

    name = "autopsy-csv"
    aliases = AUTOPSY_ALIASES
