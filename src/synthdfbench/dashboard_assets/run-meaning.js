"use strict";

// Explain saved scores without reinterpreting rows or selecting another baseline.
const describeRunMeaning = (() => {
  const count = (value) => Number.isSafeInteger(value) && value >= 0;
  const preview = (value) => {
    const text = String(value).replace(/\r/g, "\\r").replace(/\n/g, "\\n").replace(/\t/g, "\\t");
    return text.length > 72 ? text.slice(0, 71) + "…" : text;
  };
  const f1 = (value, places = 4) => value && Math.abs(value) < 10 ** -places ? value.toExponential(2) :
    value.toFixed(places).replace(/(\.\d{2}\d*?)0+$/, "$1");

  function comparison(row, rows, mode) {
    if (mode === "extraction" || row.comparison === "extraction_only") {
      return "This clean extraction test has no corruption comparison.";
    }
    const prefix = row.role === "control" ? "This is the unchanged control. " : "";
    switch (row.comparison) {
      case "not_scored":
        return prefix + "There is no control comparison because this run is unscored.";
      case "tool_metadata_unknown":
        return prefix + "Control comparison requires a recorded tool version and settings.";
      case "no_matching_scored_control":
        return prefix + "There is no compatible completed and scored control.";
      case "multiple_matching_controls":
        return prefix + "Several compatible scored controls are available. A comparison requires exactly one.";
      case "matched_control": {
        const baseline = rows.find(item => item.group_id === row.group_id && item.role === "control" &&
          item.run?.run_id === row.control_run_id);
        const delta = row.f1_change_from_control;
        const score = row.run.metrics?.f1, controlScore = baseline?.run.metrics?.f1;
        if (!Number.isFinite(delta) || !Number.isFinite(controlScore) || !Number.isFinite(score)) break;
        if (baseline.run.run_id === row.run.run_id) return prefix + `This run supplies the baseline F1 of ${f1(score)}.`;
        const places = delta === 0 ? 4 : Math.max(4, Math.min(13, Math.ceil(-Math.log10(Math.abs(delta))) + 1));
        const change = delta === 0 ? "equal to" : `${f1(Math.abs(delta), places)} ${delta > 0 ? "higher than" : "lower than"}`;
        return prefix + `F1 ${f1(score, places)} is ${change} the compatible control ${baseline.run.run_id} (F1 ${f1(controlScore, places)}).`;
      }
    }
    return prefix + "The control comparison is unavailable.";
  }

  function identity(item, fields) {
    const key = item.key;
    if (Array.isArray(key) && key.length) {
      if (key.length === 1 && fields?.[0]) {
        const label = fields[0] === "record_id" ? "ID" : preview(fields[0]);
        return `${label} ${preview(key[0])}`;
      }
      const parts = key.slice(0, 3).map((value, i) => fields?.[i] ?
        `${preview(fields[i])} ${preview(value)}` : preview(value));
      return `key (${parts.join(", ")}${key.length > 3 ? ", …" : ""})`;
    }
    if (item.record_id != null) {
      const label = fields?.length === 1 && fields[0] === "record_id" ? "ID" : "expected ID";
      return `${label} ${preview(item.record_id)}`;
    }
    return "";
  }

  function differences(diagnostics, metrics) {
    const lines = [];
    const totals = [diagnostics.missing_records_count, diagnostics.unexpected_records_count,
      diagnostics.mismatched_rows_count, diagnostics.duplicate_result_rows];
    let examplesSkipped = false, examplesShown = false;
    function addTotal(total, label, examples, describe) {
      if (!count(total) || !total) return;
      const shown = describe && Array.isArray(examples) ? examples.slice(0, 2).map(describe).filter(Boolean) : [];
      if (describe) {
        examplesSkipped ||= total > shown.length;
        examplesShown ||= shown.length > 0;
      }
      lines.push(`${label} · ${total}${shown.length ? ` (e.g. ${shown.join(", ")})` : ""}`);
    }
    const id = (item) => item && identity(item, diagnostics.match_fields);
    addTotal(diagnostics.missing_records_count, "Expected matching keys absent", diagnostics.missing_records, id);
    addTotal(diagnostics.unexpected_records_count, "Export rows with unexpected keys", diagnostics.unexpected_records, id);
    addTotal(diagnostics.mismatched_rows_count, "Export rows with different field values", diagnostics.mismatched_rows, (item) => {
      const key = id(item);
      const fields = Array.isArray(item?.fields) ? item.fields.slice(0, 3).map(preview).join(", ") : "";
      return key && fields ? `${key} differs in ${fields}${item.fields.length > 3 ? ", …" : ""}` : key;
    });
    addTotal(diagnostics.duplicate_result_rows, "Additional export rows sharing a record key");
    if (diagnostics.duplicate_result_rows > 0 && lines.length > 1) {
      lines.push("An export row can be counted in more than one category.");
    }
    const {false_negatives: unmatchedExpected, false_positives: unmatchedOutput} = metrics;
    if (!totals.every(count) && (unmatchedExpected || unmatchedOutput)) {
      const qualification = totals.some(count) ? "Only part of the breakdown was saved." : "A row-level breakdown was not saved.";
      const expected = `${unmatchedExpected} expected ${unmatchedExpected === 1 ? "record" : "records"}`;
      const output = `${unmatchedOutput} output ${unmatchedOutput === 1 ? "row was" : "rows were"}`;
      lines.push(`Overall, ${expected} did not match and ${output} not counted as matches. ${qualification}`);
    }
    if (examplesSkipped || diagnostics.diagnostics_truncated) {
      lines.push(examplesShown ? "Examples shown are a subset of the differences." : "No examples were retained for these differences.");
    }
    return lines;
  }

  return (row, rows = [], mode = null) => {
    const run = row.run, metrics = run.metrics, evaluation = row.evaluation;
    const diagnostics = evaluation?.diagnostics || {};
    const outcome = run.status === "failed" ? "The attempt failed and produced no usable export." :
      run.status === "partial" ? "The attempt saved an export with limitations." :
      "The attempt completed and an export was saved.";
    const scope = [];
    if (run.result_processing) scope.push(metrics ? "The score applies to the derived CSV. The original export is preserved." :
      "The original export and the derived CSV are preserved.");
    if (row.attribution_corrections?.length) {
      scope.push(`The recorded input was corrected to ${run.input_kind === "evidence" ? "the evidence package" : "the artifact"}.`);
    }
    const limitation = run.error;
    const baseline = comparison(row, rows, mode);
    if (!metrics) {
      return {outcome, limitation, matches: "No evaluation score is available.", scope, differences: [], baseline};
    }
    const expected = count(diagnostics.truth_records) ? diagnostics.truth_records :
      metrics.true_positives + metrics.false_negatives;
    const matchTarget = diagnostics.identity_only_comparison ? "on their identifiers" : "on the checked fields";
    let matches = `${metrics.true_positives} of ${expected} expected records matched ${matchTarget}.`;
    const output = count(diagnostics.result_rows) ? diagnostics.result_rows :
      evaluation?.evaluator?.name === "demo-csv" ? metrics.true_positives + metrics.false_positives : null;
    if (output !== null) matches += ` ${output} ${run.result_processing ? "derived CSV" : "export"} ${output === 1 ? "row" : "rows"} evaluated.`;
    if (diagnostics.partial_field_comparison && !diagnostics.identity_only_comparison) {
      scope.push("The evaluation checked only the configured fields.");
    }
    if (diagnostics.wal_task || evaluation?.expected_results) {
      scope.push("The expected records describe the database state after the retained WAL transactions.");
    }
    return {outcome, limitation, matches, scope, differences: differences(diagnostics, metrics), baseline};
  };
})();
