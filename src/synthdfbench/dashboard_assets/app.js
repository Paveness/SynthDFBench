"use strict";
const $ = (id) => document.getElementById(id);
const token = location.hash.slice(1) || sessionStorage.getItem("dashboard-token") || "";
if (token) sessionStorage.setItem("dashboard-token", token);
if (location.hash) history.replaceState(null, "", location.pathname);
const state = {catalog: null, key: null, data: null, caseId: null, group: "all", revision: 0};
const el = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
};
const add = (parent, ...nodes) => { parent.append(...nodes); return parent; };
const button = (text, action, cls = "secondary") => { const b = el("button", cls, text); b.type = "button"; b.addEventListener("click", action); return b; };
const dialogOrigins = new Map();
let dialogRevision = 0;
const dashboardDialogs = window.dashboardDialogs = {
  get revision() { return dialogRevision; },
  opener(dialog) { return dialogOrigins.get(dialog)?.trigger; },
  open(dialog, trigger = document.activeElement) {
    if (dialog.open) return;
    dialogOrigins.delete(dialog);
    dialogOrigins.set(dialog, {trigger, navigation: state.revision});
    ++dialogRevision;
    dialog.showModal();
  }
};
function enableBackdropDismissal(dialog) {
  let press = null, release = null;
  function clear() { press = null; release = null; }
  function onBackdrop(event) {
    const {left, right, top, bottom} = dialog.getBoundingClientRect();
    return dialog.open && event.target === dialog &&
      (event.clientX < left || event.clientX >= right || event.clientY < top || event.clientY >= bottom);
  }
  function moved(event) { return Math.hypot(event.clientX - press.x, event.clientY - press.y) > 8; }
  function restoreFocus(origin, closingRevision) {
    if (!origin || dialog.open || closingRevision !== dialogRevision || origin.navigation !== state.revision) return;
    const trigger = origin.trigger, active = document.activeElement;
    if (!trigger?.isConnected || trigger.disabled || (active !== document.body && !dialog.contains(active))) return;
    const foreground = [...dialogOrigins.keys()].findLast(candidate => candidate.open);
    if (!foreground || foreground.contains(trigger)) trigger.focus({preventScroll: true});
  }
  // The dialog is also the pointer target over its padding and scrollbars.
  // Only close on the click that finishes a deliberate backdrop gesture.
  dialog.addEventListener("pointerdown", event => {
    clear();
    if (event.isPrimary && event.button === 0 && onBackdrop(event)) {
      press = {id: event.pointerId, x: event.clientX, y: event.clientY};
    }
  });
  dialog.addEventListener("pointermove", event => {
    if (press?.id === event.pointerId && (!onBackdrop(event) || moved(event))) clear();
  });
  dialog.addEventListener("pointerup", event => {
    if (press?.id === event.pointerId && event.button === 0 && onBackdrop(event) && !moved(event)) {
      release = event.pointerId;
    }
    press = null;
  });
  dialog.addEventListener("pointercancel", clear);
  dialog.addEventListener("click", event => {
    const dismiss = release !== null && event.button === 0 && event.detail > 0 &&
      (event.pointerId === undefined || event.pointerId === release) && onBackdrop(event);
    clear();
    if (dismiss) {
      event.preventDefault();
      const origin = dialogOrigins.get(dialog), closingRevision = dialogRevision;
      dialog.close();
      restoreFocus(origin, closingRevision);
    }
  });
  dialog.addEventListener("close", () => {
    if (dialog.open) return;
    clear();
    const origin = dialogOrigins.get(dialog), closingRevision = dialogRevision;
    dialogOrigins.delete(dialog);
    restoreFocus(origin, closingRevision);
    requestAnimationFrame(() => restoreFocus(origin, closingRevision));
  });
}
for (const name of ["create", "report", "robustness", "record", "extraction"]) {
  enableBackdropDismissal($(`${name}-dialog`));
}
enableBackdropDismissal($("modal"));

const date = (value) => value ? new Date(value).toLocaleString() : "Not recorded";
const score = (value) => value === null || value === undefined ? "—" : Number(value).toFixed(2);
const readable = (value) => String(value).replaceAll("_", " ");
const sqliteOutput = "Generates a SQLite database.";
const walOutput = "Generates a SQLite database and a companion write-ahead log (WAL) file.";
const artifactGenerators = new Map([
  ["sqlite-android-sms", {label: "Android SMS messages", output: sqliteOutput}],
  ["sqlite-chrome-downloads", {label: "Chrome download history", output: sqliteOutput}],
  ["sqlite-chrome-history", {label: "Chrome browsing history", output: sqliteOutput}],
  ["sqlite-chrome-visits", {label: "Chrome individual visits", output: sqliteOutput}],
  ["sqlite-chrome-wal", {label: "Chrome URL database + WAL", output: walOutput}],
  ["sqlite-chrome-wal-damage", {label: "WAL damage fixtures", output: walOutput}],
  ["sqlite-demo", {label: "Synthetic SQLite visits", output: sqliteOutput}],
  ["sqlite-extraction-fixture", {label: "SQLite extraction fixture", output: sqliteOutput}]
]);
const artifactGeneratorLabel = (name) => artifactGenerators.get(name)?.label ?? name.replace(/^member3-/, "");
const corruptionMethodLabels = new Map([
  ["member3-database-truncation", "Database truncation"],
  ["member3-partial-page-overwrite", "Partial page overwrite"],
  ["member3-wal-partial-frame", "Cut the final WAL frame short"],
  ["member3-wal-payload-overwrite", "Overwrite WAL page data"],
  ["member3-wal-tail-truncation", "WAL transaction truncation"],
  ["sqlite-demo-title-bitflip", "Readable title bitflips"],
  ["sqlite-tail-truncate", "SQLite tail truncation"],
  ["sqlite-wal-tail-truncate", "Remove latest WAL transactions"],
  ["noop", "No corruption"]
]);
const corruptionMethodLabel = (name) => corruptionMethodLabels.get(name) ?? name.replace(/^member3-/, "");
const badge = (text, kind = "") => el("span", `badge ${kind}`, text);
async function api(path, body) {
  const response = await fetch(path, {method: body ? "POST" : "GET", cache: "no-store", headers: {
    "X-Dashboard-Token": token, ...(body ? {"Content-Type": "application/json"} : {})
  }, ...(body ? {body: JSON.stringify(body)} : {})});
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(data.error || "Unable to load the dashboard.");
    error.status = response.status;
    throw error;
  }
  return data;
}
function notice(message, error = false) {
  $("notice").hidden = !message;
  $("notice").className = `banner ${error ? "error" : ""}`;
  $("notice").textContent = message;
}
function empty(title, message) {
  return add(el("section", "empty"), el("span", "eyebrow", "WORKSPACE"), el("h2", "", title), el("p", "", message));
}
function renderNavigation() {
  const query = $("search").value.toLowerCase();
  const entries = (state.catalog?.experiments || []).filter(item => item.experiment_id.toLowerCase().includes(query));
  $("experiments").replaceChildren(...entries.map(item => {
    const node = button(item.experiment_id, () => selectExperiment(item.key), "experiment-link");
    node.append(el("small", "", item.error ? "Needs attention" : `${item.case_count} cases`));
    if (state.key === item.key) node.setAttribute("aria-current", "page");
    return node;
  }));
  if (!entries.length) $("experiments").append(el("p", "metadata", "No matching experiments."));
}
async function refresh() {
  const revision = ++state.revision;
  state.data = null;
  $("refresh-button").disabled = true;
  $("content").replaceChildren(empty("Checking saved experiments…", "Verifying case files and recorded runs."));
  notice("");
  try {
    const catalog = await api("/api/experiments");
    if (revision !== state.revision) return;
    state.catalog = catalog;
    $("project-path").textContent = catalog.project_dir;
    if (!catalog.experiments.some(item => item.key === state.key)) state.key = catalog.experiments[0]?.key || null;
    renderNavigation();
    if (state.key) await selectExperiment(state.key);
    else $("content").replaceChildren(empty("No experiments yet", `Choose Create experiment for a clean extraction test or matching control and corrupted cases. Looking in: ${catalog.experiments_dir}`));
  } catch (error) {
    if (revision === state.revision) $("content").replaceChildren(empty("Workspace unavailable", error.message));
  } finally { $("refresh-button").disabled = false; }
}
function selectedConditionRunId() {
  if (state.group === "all") return null;
  return state.data?.report?.rows.find(row => row.group_id === state.group && row.run)?.run.run_id;
}
function showExperimentData(data, conditionRunId) {
  state.data = data;
  if (!data.cases.some(c => c.case_id === state.caseId)) state.caseId = data.cases[0]?.case_id || null;
  if (conditionRunId) {
    // Group IDs can move when another tool is recorded. Keep the same conditions.
    state.group = data.report?.rows.find(row => row.run?.run_id === conditionRunId)?.group_id || "all";
  } else if (!(data.report?.groups || []).some(g => g.group_id === state.group)) state.group = "all";
  renderExperiment();
}
async function selectExperiment(key, {caseId = null, runId = null} = {}) {
  const revision = ++state.revision;
  const changed = state.key !== key;
  const conditionRunId = changed || caseId ? null : selectedConditionRunId();
  state.key = key;
  state.data = null;
  if (changed || caseId) { state.caseId = caseId; state.group = "all"; }
  renderNavigation(); notice("");
  $("content").replaceChildren(empty("Verifying this experiment…", "Reading the saved evidence, hashes and recorded attempts."));
  try {
    const data = await api(`/api/experiment?key=${encodeURIComponent(key)}`);
    if (revision === state.revision) {
      showExperimentData(data, conditionRunId);
      if (runId) {
        const target = $(`attempt-${runId}`) || $("case-detail");
        target?.focus({preventScroll: true});
        target?.scrollIntoView({block: "nearest"});
      }
    }
    return data;
  } catch (error) {
    if (revision === state.revision) $("content").replaceChildren(empty("Experiment unavailable", error.message));
    return null;
  }
}
function currentRows() {
  return (state.data.report?.rows || []).filter(row => state.group === "all" || row.group_id === state.group);
}
function panel(title, subtitle) {
  const node = el("section", "panel");
  node.append(add(el("div", "panel-head"), add(el("div"), el("h3", "", title), el("p", "", subtitle))));
  return node;
}
async function folder(target, caseId) {
  const selection = {key: state.key, target, ...(caseId ? {case_id: caseId} : {})};
  try { const result = await api("/api/open-folder", selection); notice(`Opened folder: ${result.opened}`); }
  catch (error) { notice(error.message, true); }
}
function renderExperiment() {
  const data = state.data, experiment = data.experiment, rows = currentRows();
  const cleanOnly = experiment.mode === "extraction";
  const root = el("div");
  const info = add(el("div"), el("span", "eyebrow", "SAVED EXPERIMENT"), el("h2", "", experiment.experiment_id));
  const tags = el("div", "tags"), config = experiment.baseline_config;
  for (const value of [`Seed ${config.seed}`, artifactGeneratorLabel(config.generator.name), corruptionMethodLabel(config.mutator.name)]) tags.append(el("span", "tag", value));
  info.append(tags);
  root.append(add(el("section", "heading"), info, button("Open experiment folder", () => folder("experiment"))));
  const workflow = el("div", "workflow");
  [["Generate", cleanOnly ? "Create unchanged extraction evidence" : "Create matching control and variants"], ["Verify", "Check saved evidence and records"], ["Test externally", "Use Autopsy or another tool"], ["Compare", "Review exports against ground truth"]].forEach(([name, description], i) => {
    workflow.append(add(el("div", "step"), add(el("b"), el("span", "number", `0${i + 1}`), document.createTextNode(name)), document.createTextNode(description)));
  });
  root.append(workflow);
  if (data.integrity !== "verified") {
    root.append(el("div", "banner error", `Experiment validation failed. Scores are withheld. ${data.integrity_error}`));
    $("content").replaceChildren(root); return;
  }
  root.append(el("div", "banner", `Evidence verified · ${data.cases.length} cases share the expected clean inputs and ground truth. Checked ${date(data.checked_at)}.`));
  if (data.extraction_test) {
    const task = data.extraction_test, taskPanel = panel(task.task_id, "Clean active-row extraction test");
    taskPanel.append(add(el("div", "panel-body"), el("p", "", task.purpose),
      el("p", "metadata", `Table: ${task.table}. Columns: ${task.columns.join(", ")}.`),
      el("p", "", "Expected for a complete correct export: TP 12, FP 0, FN 0, precision/recall/F1 1.00. These are expected values, not an observed result."),
      el("p", "metadata", "Select the SQLite file in Autopsy, open Application, choose extraction_records, then export that whole table. Return here to Record tool run with sqlite-extraction-csv."),
      el("p", "metadata", task.scope)));
    root.append(taskPanel);
  }
  if (data.chrome_visits_test) {
    const task = data.chrome_visits_test, taskPanel = panel(task.task_id, "Individual Chrome visits");
    taskPanel.append(add(el("div", "panel-body"),
      el("p", "", `${task.url_count} URL rows → ${task.record_count} expected visits. ${task.purpose}`),
      el("p", "metadata", `Table: ${task.table}. Export all columns: ${task.columns.join(", ")}.`),
      el("p", "", `For a complete correct export: TP ${task.record_count}, FP 0, FN 0, precision/recall/F1 1.00. These are conditional expected values; actual outcomes require a recorded export.`),
      el("p", "metadata", "Use raw integer values: url is a URL row ID; visit_time and visit_duration are microseconds. Empty and uppercase NULL are the declared null values. Severity is not a record-loss rate."),
      el("p", "metadata", "Export the complete visits table in an external tool, or use Run SQLite extraction for the built-in Python method. Review and record the original export with chrome-visits-csv."),
      el("p", "metadata", task.scope)));
    root.append(taskPanel);
  }
  if (data.run_error) root.append(el("div", "banner error", `Run validation failed. Scores are withheld; this is not a zero score. ${data.run_error}`));
  const runs = rows.filter(row => row.run), scored = runs.filter(row => row.run.metrics !== null);
  const missing = data.cases.filter(c => !runs.some(row => row.case_id === c.case_id)).length;
  const stats = el("div", "stats");
  [["GENERATED CASES", data.cases.length, cleanOnly ? "One unchanged extraction case" : "Matching control + variants"], ["RECORDED ATTEMPTS", data.run_error ? "—" : runs.length, "For the selected tool conditions"], ["SCORED ATTEMPTS", data.run_error ? "—" : scored.length, "Exports compared with ground truth"], ["CASES WITHOUT RUNS", data.run_error ? "—" : missing, "For the selected tool conditions"]].forEach(([label, value, sub]) => {
    stats.append(add(el("div", "stat"), el("span", "stat-label", label), el("b", "stat-value", value), el("small", "", sub)));
  });
  root.append(stats);
  const layout = el("div", "layout"), left = el("div"), right = el("div");
  left.append(caseTable(rows), savedReports());
  const interpretation = panel("What these scores mean", "Keep the test outcome separate from the score.");
  const text = el("div", "panel-body interpretation");
  if (data.report) for (const line of data.report.interpretation) text.append(el("p", "", line));
  else text.append(el("p", "", "A saved experiment contains test inputs. Choose Record tool run in the case inspector to save an observation and optionally evaluate an export. A missing or failed run is not assigned a zero score."));
  interpretation.append(text); left.append(interpretation);
  right.append(caseDetails(rows)); layout.append(left, right); root.append(layout);
  $("content").replaceChildren(root);
}
function caseTable(rows) {
  const pane = panel("Cases & results", "Select a case to inspect its input and every recorded attempt.");
  const groups = state.data.report?.groups || [];
  if (groups.length) {
    const filter = el("select"); filter.id = "conditions";
    const all = el("option", "", "All tool conditions"); all.value = "all"; filter.append(all);
    groups.forEach(g => { const option = el("option", "", `${g.tool.name} ${g.tool.version || "(version unknown)"} · ${g.input_kind} · ${g.result_processing ? "Derived CSV · " + g.result_processing : "Raw export"} · ${g.group_id}`); option.value = g.group_id; filter.append(option); });
    filter.value = state.group;
    filter.addEventListener("change", () => { ++state.revision; state.group = filter.value; renderExperiment(); });
    const label = el("label", "", "Tool conditions"); label.htmlFor = filter.id;
    pane.append(add(el("div", "conditions"), label, filter));
  }
  const table = el("table"), head = el("tr");
  ["CASE", "SEVERITY", "ATTEMPTS", "F1"].forEach(label => head.append(el("th", "", label)));
  table.append(add(el("thead"), head)); const body = el("tbody");
  state.data.cases.forEach(c => {
    const matching = rows.filter(row => row.case_id === c.case_id && row.run);
    const tr = el("tr", state.caseId === c.case_id ? "selected" : "");
    const choose = button(c.role === "control" ? "Control" : "Corrupted variant", () => {
      ++state.revision;
      state.caseId = c.case_id;
      renderExperiment();
      $("case-detail").focus({preventScroll: true});
    }, "case-button");
    choose.append(el("small", "", c.case_id)); choose.setAttribute("aria-label", `Inspect ${c.case_id}`);
    choose.setAttribute("aria-pressed", String(state.caseId === c.case_id));
    tr.append(add(el("td"), choose), el("td", "", c.severity), el("td", "", state.data.run_error ? "Unavailable" : matching.length));
    const td = el("td");
    if (matching.length === 1 && matching[0].run.metrics) {
      const value = matching[0].run.metrics.f1, bar = el("progress"); bar.max = 1; bar.value = value; bar.setAttribute("aria-label", `F1 ${score(value)}`);
      td.append(add(el("div", "score-line"), el("span", "score", score(value)), bar));
      if (matching[0].run.result_processing) td.append(el("small", "muted", "Derived CSV"));
    } else td.append(el("span", "metadata", matching.length > 1 ? "View attempts" : "—"));
    tr.append(td); body.append(tr);
  });
  table.append(body); pane.append(add(el("div", "table-scroll"), table));
  pane.append(el("div", "panel-note", "Severity is defined by the selected mutator. F1 measures the evaluator’s matching policy. Multiple attempts remain separate; no score is chosen or averaged."));
  return pane;
}
function caseDetails(rows) {
  const c = state.data.cases.find(c => c.case_id === state.caseId);
  const pane = panel("Case inspector", "Input files, observations and provenance");
  pane.id = "case-detail"; pane.tabIndex = -1;
  if (!c) return pane;
  const body = el("div", "panel-body");
  body.append(el("div", "details-id", c.case_id), add(el("div", "facts"),
    fact("Role", readable(c.role)), fact("Severity", c.severity), fact("Ground-truth records", c.record_count), fact("Artifact format", c.artifact_format)));
  if (c.artifact_format === "sqlite-wal") body.append(el("p", "banner", "This input is a database/WAL pair. Keep both files together when testing a tool; expected results include the committed WAL changes."));
  [["Artifact input", (c.artifact_files || [c.artifact_file]).join("\n"), "artifact"], ["Evidence package", c.evidence_file, "evidence"]].forEach(([label, path, target]) => {
    body.append(add(el("div", "file-block"), el("strong", "", label), el("p", "path", path), button("Open containing folder", () => folder(target, c.case_id))));
  });
  if (c.wal_task) {
    body.append(el("p", "path", `Adjacent WAL: ${c.wal_task.wal_file}`),
      el("p", "metadata", `${c.wal_task.task_id}: ${c.wal_task.retained_commits}/${c.wal_task.total_commits} committed updates retained; ${c.wal_task.expected_rows} expected URL rows. ${c.wal_task.scope}`),
      el("p", "path", `Expected results SHA-256: ${c.wal_task.expected_sha256}`));
  }
  body.append(el("p", "metadata", "Use the input kind recorded for your run. ZIP packages are containers, not disk images."));
  const caseKey = state.key;
  body.append(button("Record tool run", event => window.openRecordingForm(caseKey, c.case_id, null, event.currentTarget), "primary"));
  if (window.extractionAction) body.append(window.extractionAction(caseKey, c.case_id));
  const attempts = rows.filter(row => row.case_id === c.case_id && row.run);
  body.append(el("h3", "", "Recorded attempts"));
  if (!attempts.length) body.append(el("p", "metadata", state.data.run_error ? "Unavailable while run validation is failing." : "No recorded attempts for these tool conditions. Test the input in your external tool, then choose Record tool run."));
  attempts.forEach(row => body.append(attempt(row)));
  pane.append(body); return pane;
}
function fact(name, value) { return add(el("div", "fact"), el("small", "", name), el("span", "", value)); }
function taskOutcome(evaluation) {
  const test = evaluation?.diagnostics?.wal_task || evaluation?.diagnostics?.extraction_test;
  return test ? `${test.task_id}: ${test.outcome.toUpperCase()}` : "";
}
function runMeaning(row, data, message) {
  const section = add(el("section", "run-meaning"), el("h5", "", "What this run means"));
  if (!row) return add(section, el("p", "", message));
  const meaning = describeRunMeaning(row, data.report.rows, data.experiment.mode);
  section.append(el("p", "", meaning.outcome));
  if (meaning.limitation) {
    section.append(add(el("p", "run-meaning-limitation"),
      el("strong", "", "Recorded limitation"), el("br"), document.createTextNode(meaning.limitation)));
  }
  section.append(el("p", "", meaning.matches));
  for (const line of meaning.scope) section.append(el("p", "", line));
  if (meaning.differences.length) {
    section.append(add(el("ul"), ...meaning.differences.map(line => el("li", "", line))));
  }
  section.append(el("p", "run-meaning-baseline", meaning.baseline));
  return section;
}
function attempt(row) {
  const run = row.run, block = el("article", "attempt");
  block.id = `attempt-${run.run_id}`;
  block.tabIndex = -1;
  block.append(add(el("div", "attempt-title"), el("h4", "", run.run_id), badge(readable(run.status), run.status === "success" ? "good" : run.status === "failed" ? "bad" : "warn")));
  block.append(el("p", "metadata", `${run.tool.name} ${run.tool.version || "· version not recorded"} · ${run.input_kind} input`));
  if (row.attribution_corrections?.length) block.append(el("div", "banner warning",
    `Input attribution corrected to ${run.input_kind === "evidence" ? "Evidence package" : "Artifact"}. This is the same original attempt, counted once.`));
  if (run.result_processing) block.append(el("div", "banner warning",
    "Derived CSV score — raw export required quote normalization."));
  if (taskOutcome(row.evaluation)) block.append(el("div", (row.evaluation.diagnostics.wal_task || row.evaluation.diagnostics.extraction_test).outcome === "pass" ? "banner" : "banner error",
    `${run.result_processing ? "Derived CSV values — " : ""}${taskOutcome(row.evaluation)}`));
  if (run.metrics) {
    const values = el("div", "metrics");
    const prefix = run.result_processing ? "DERIVED " : "";
    [[prefix + "PRECISION", score(run.metrics.precision)], [prefix + "RECALL", score(run.metrics.recall)], [prefix + "F1", score(run.metrics.f1)], ["TRUE POSITIVES", run.metrics.true_positives], ["FALSE POSITIVES", run.metrics.false_positives], ["FALSE NEGATIVES", run.metrics.false_negatives]].forEach(([key, value]) => values.append(add(el("div", "metric"), el("small", "", key), el("b", "", value))));
    block.append(values);
  }
  block.append(runMeaning(row, state.data));
  const detail = add(el("details"), el("summary", "", "Settings, dates & source files"));
  const meta = el("div", "metadata");
  meta.append(el("p", "", `Performed: ${date(run.performed_at)}. Recorded: ${date(run.recorded_at)}.`));
  meta.append(el("pre", "", run.tool.settings === null ? "Settings not recorded" : JSON.stringify(run.tool.settings, null, 2)));
  if (run.notes) meta.append(el("p", "", run.notes));
  for (const snapshot of row.attribution_corrections || []) {
    const correction = snapshot.correction;
    meta.append(el("p", "", `${correction.correction_id}: ${correction.before.input_kind} → ${correction.after.input_kind}. ${correction.reason} Basis: ${correction.basis}`),
      el("p", "path", `Correction SHA-256: ${snapshot.sha256}\nOriginal run SHA-256: ${correction.original.run_sha256}`));
  }
  meta.append(el("p", "path", row.run_directory));
  if (run.results) meta.append(el("p", "path", `Export: ${run.results.original_name}\nSHA-256: ${run.results.sha256}`));
  if (run.result_processing) {
    const processing = run.result_processing;
    meta.append(el("div", "banner warning",
      "Raw CSV required quote normalization. Any displayed score applies to the derived CSV values."));
    meta.append(el("p", "path",
      `Derived: ${processing.derived.original_name}\nSHA-256: ${processing.derived.sha256}\nProfile: ${processing.profile} ${processing.profile_version}\nChanged records: ${processing.changes.map(item => item.record_id).join(", ")}`));
  }
  if (run.attachments.length) meta.append(el("p", "", `Supporting files: ${run.attachments.map(file => file.original_name).join(", ")}`));
  if (row.evaluation) meta.append(el("p", "", `Matching policy: ${row.evaluation.matching_policy}`));
  if (row.evaluation?.expected_results) meta.append(el("p", "path", `Expected task: ${row.evaluation.expected_results.task_id}\nSHA-256: ${row.evaluation.expected_results.sha256}`));
  if (row.evaluation?.diagnostics) meta.append(add(el("details"), el("summary", "", "Evaluation diagnostics"), el("pre", "", JSON.stringify(row.evaluation.diagnostics, null, 2))));
  meta.append(el("p", "", "Run observations are manually recorded. File validation checks saved contents; it does not prove which file was selected in an external tool."));
  detail.append(meta); block.append(detail); return block;
}
function savedReports() {
  const pane = panel("Saved reports", "Previously generated snapshots of this experiment");
  const generate = button("Generate report", event => window.openReportForm(state.key, event.currentTarget), "primary");
  generate.id = "generate-report-button";
  pane.querySelector(".panel-head").append(generate);
  const reports = state.data.saved_reports;
  if (state.data.saved_reports_error) pane.append(el("div", "panel-body metadata", state.data.saved_reports_error));
  if (!reports.length) pane.append(el("p", "panel-body metadata", "No saved reports found. The live overview above is assembled from recorded runs."));
  reports.forEach(report => {
    const scope = report.selected_case_count === undefined ? "" : ` · ${report.selected_case_count} of ${report.total_case_count} cases`;
    const info = add(el("div"), el("b", "", report.report_id), el("p", "", `${report.status === "current" ? "Matches current runs within its selection" : report.status === "snapshot" ? "Saved snapshot · selected runs differ or current runs unavailable" : "Validation failed"}${scope} · ${date(report.created_at)}`));
    if (report.error) info.append(el("p", "", report.error));
    const read = button("Read report", event => openReport(report, state.key, event.currentTarget)); read.disabled = report.status === "invalid";
    pane.append(add(el("div", "report-entry"), info, read));
  });
  if (reports.length) pane.append(add(el("div", "panel-body"), button("Open reports folder", () => folder("reports"))));
  return pane;
}
function showModal(kind, title, opener, ...nodes) {
  const modal = $("modal"), body = $("modal-body");
  modal.dataset.kind = kind;
  $("modal-title").textContent = title;
  body.replaceChildren(...nodes);
  dashboardDialogs.open(modal, opener);
  // A new reader can open the same report before an earlier read finishes.
  const marker = body.firstChild;
  return (...content) => {
    if (modal.open && body.firstChild === marker) body.replaceChildren(...content);
  };
}
async function openReport(item, key = state.key, opener) {
  const render = showModal("report", item.report_id, opener, el("p", "", "Checking the saved report…"));
  try {
    const report = await api(`/api/report?key=${encodeURIComponent(key)}&report=${encodeURIComponent(item.key)}`);
    const description = el("div", "", `Saved ${date(report.created_at)}. ${item.status === "current" ? "This snapshot matches current runs within its saved case and tool selection." : "This is a saved snapshot; its selected run set differs or current runs could not be validated."}`);
    const selectedIds = report.case_filter ?? report.experiment.cases.map(entry => entry.case_id);
    description.append(el("p", "banner", `${selectedIds.length} of ${report.experiment.cases.length} cases selected. Tool filter: ${report.tool_filter || "All recorded tools"}. All matching attempts of selected cases are retained.`),
      el("p", "details-id", selectedIds.join(", ")),
      el("p", "metadata", "Excluded cases are outside this report’s scope, not missing attempts. The full experiment manifest is retained as provenance."));
    if (report.experiment.mode === "corruption" && !report.experiment.cases.some(entry => entry.role === "control" && selectedIds.includes(entry.case_id))) {
      description.append(el("p", "banner warning", "CONTROL was not selected. Change from control is unavailable; no control outside this report is used."));
    }
    const table = el("table"), head = el("tr");
    ["CASE / RUN", "TOOL / CONDITIONS", "STATUS", "PRECISION", "RECALL", "F1", "Δ F1"].forEach(h => head.append(el("th", "", h)));
    table.append(add(el("thead"), head)); const body = el("tbody");
    const groups = new Map(report.groups.map(group => [group.group_id, group]));
    report.rows.forEach(row => {
      const tr = el("tr"), metrics = row.run?.metrics, group = groups.get(row.group_id);
      const scoreCell = el("td", "score", score(metrics?.f1));
      if (row.run?.result_processing) scoreCell.append(el("small", "muted", " Derived CSV"));
      tr.append(add(el("td"), el("div", "details-id", row.case_id), el("small", "muted", row.run?.run_id || "No recorded attempt")), add(el("td"), el("div", "", `${group.tool.name} ${group.tool.version || "(version unknown)"}`), el("small", "muted", `${group.group_id} · ${group.result_processing ? "Derived CSV · " + group.result_processing : "Raw export"}`)), el("td", "", readable(row.status)), el("td", "", score(metrics?.precision)), el("td", "", score(metrics?.recall)), scoreCell, el("td", "", score(row.f1_change_from_control))); body.append(tr);
    }); table.append(body);
    report.rows.forEach(row => {
      if (row.attribution_corrections?.length) description.append(el("p", "banner warning",
        `${row.run.run_id}: input attribution corrected to ${row.run.input_kind === "evidence" ? "Evidence package" : "Artifact"}; same original attempt counted once. Correction evidence is retained in report.json and the Markdown report.`));
      if (row.run?.result_processing) description.append(el("div", "banner warning",
        `${row.run.run_id}: Derived CSV score; raw export required quote normalization.`));
      if (taskOutcome(row.evaluation)) description.append(el("p", "",
        `${row.run.run_id}: ${row.run.result_processing ? "Derived CSV values — " : ""}${taskOutcome(row.evaluation)}`));
    });
    const conditions = add(el("details"), el("summary", "", "Tool conditions in this report"));
    report.groups.forEach(group => {
      conditions.append(el("p", "", `${group.group_id}: ${group.tool.name} ${group.tool.version || "(version unknown)"} · ${group.input_kind} input · ${group.result_processing ? "Derived CSV: " + group.result_processing : "Raw export"}`),
        el("pre", "", group.tool.settings === null ? "Settings not recorded" : JSON.stringify(group.tool.settings, null, 2)));
    });
    render(description, add(el("div", "table-scroll"), table), conditions, ...report.interpretation.map(line => el("p", "muted", line)));
  } catch (error) { render(el("div", "banner error", error.message)); }
}
$("help-button").addEventListener("click", event => {
  const steps = el("ol");
  [["Create or choose an experiment", "Choose Create experiment for the fixed SQLite extraction test or a recipe with corruption levels. Extraction creates one unchanged case; corruption adds an unchanged control. The sidebar discovers saved experiments; this dashboard is not tied to EXP-BITFLIP-001."],
   ["Verify the inputs", "Opening or refreshing an experiment runs the existing integrity checks. This confirms the saved cases still match their manifests and share the expected starting evidence."],
   ["Inspect a case and test its input", "Select a row, then open the artifact or package folder. Run the appropriate input in Autopsy or another external tool. Eligible Chrome-style cases also offer Run SQLite extraction for the bounded active urls or visits table method."],
   ["Record your observation", "Choose Record tool run in the case inspector. Enter the tool version, settings and outcome, select the export, and choose whether to evaluate it. The form uses the same recording and evaluation functions as the CLI. Failed, unscored and missing attempts remain distinct."],
   ["Compare and keep a report", "Choose Generate report under Saved reports. Select test cases and all recorded tools or one tool, then save a new snapshot. Every matching attempt of each selected case is retained. Read it in the dashboard or open the reports folder."]].forEach(([title, text]) => steps.append(add(el("li"), el("strong", "", `${title}. `), document.createTextNode(text))));
  showModal("help", "Your experiment workflow", event.currentTarget, steps, el("p", "muted", "The GUI creates experiments, records observations and saves reports using the same core code as the CLI. Autopsy and other external tool testing remain manual; the built-in SQLite extraction has a separate review-and-record step. Keep the launching terminal open; Ctrl+C stops the dashboard and waits for active jobs to finish."));
});
$("close-modal").addEventListener("click", () => $("modal").close());
$("refresh-button").addEventListener("click", refresh);
$("search").addEventListener("input", renderNavigation);
refresh();
