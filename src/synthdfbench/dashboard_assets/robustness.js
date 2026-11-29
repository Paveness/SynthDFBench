/* Select sources and display the existing robustness service's saved values. */
(() => {
  const dialog = $("robustness-dialog"), form = $("robustness-form");
  const openDialog = window.dashboardDialogs?.open ?? (target => target.showModal());
  let context = null, busy = false, pending = null, uncertain = false, watched = null, timer = null;
  let activeJob = null, opening = 0, savedLoad = 0, submittedView = null;
  const completed = new Set();
  const metric = value => value === null || value === undefined ? "N/A" : Number(value).toFixed(2);

  function error(message = "") {
    $("robustness-error").hidden = !message;
    $("robustness-error").textContent = message;
  }
  function selected() {
    const keys = new Set([...$("robustness-experiments").querySelectorAll("input:checked")].map(n => n.value));
    return (context?.experiments || []).filter(item => keys.has(item.key));
  }
  function problem() {
    const choices = selected(), tool = $("robustness-tool").value.toLowerCase();
    if (choices.length < 2 || choices.length > 50) return "Select between 2 and 50 experiments.";
    if (new Set(choices.map(item => item.experiment_id)).size !== choices.length) return "Select each experiment identity only once.";
    if (tool) {
      const missing = choices.find(item => !item.tools.some(t => t.name.toLowerCase() === tool));
      if (missing) return `${missing.experiment_id} has no recorded attempt for the selected tool.`;
    }
    return "";
  }
  function setBusy(value) {
    busy = value;
    $("robustness-fields").disabled = value;
    $("submit-robustness").disabled = value || !context || Boolean(problem());
    $("submit-robustness").textContent = value ? "Generating…" : "Generate robustness report";
  }
  function preview() {
    const choices = selected(), tool = $("robustness-tool").value.toLowerCase();
    const totals = choices.map(item => tool ? item.tools.find(t => t.name.toLowerCase() === tool) : item);
    // Seed strings are canonical nonnegative integers, so length gives decimal order.
    const seeds = [...new Set(choices.map(item => String(item.seed)))].sort(
      (a, b) => a.length - b.length || a.localeCompare(b)
    );
    $("robustness-preview").textContent = `${choices.length} experiments · ${choices.reduce((n, item) => n + item.case_count, 0)} unique cases · ${totals.reduce((n, item) => n + (item?.attempts || 0), 0)} recordings · ${totals.reduce((n, item) => n + (item?.scored || 0), 0)} scored. Seeds: ${seeds.join(", ") || "none selected"}. ${problem() || "Counts will be verified again when generating."}`;
    $("robustness-destination").textContent = context ? `${context.output_directory} / ${$("robustness-id").value.trim() || "<automatic report ID>"}` : "";
    $("submit-robustness").disabled = busy || !context || Boolean(problem());
  }
  function table(headers, rows) {
    const node = el("table", "robustness-table"), head = el("tr"), body = el("tbody");
    headers.forEach(text => head.append(el("th", "", text)));
    node.append(add(el("thead"), head));
    rows.forEach(cells => {
      const tr = el("tr");
      cells.forEach(value => tr.append(value instanceof Node ? add(el("td"), value) : el("td", "", value)));
      body.append(tr);
    });
    node.append(body);
    return add(el("div", "table-scroll"), node);
  }
  async function openFolder() {
    try {
      const response = await api("/api/open-robustness-folder", {});
      notice(`Opened combined reports folder: ${response.opened}`);
    } catch (failure) { notice(failure.message, true); }
  }
  async function readReport(key, trigger) {
    const render = showModal("report", key, trigger, el("p", "", "Verifying this saved combined report…"));
    try {
      const data = await api(`/api/robustness-report?report=${encodeURIComponent(key)}`);
      const report = data.report, counts = data.counts;
      const cards = el("div", "robustness-counts");
      [[counts.experiments, "Experiments"], [counts.unique_cases, "Unique cases"],
       [counts.recordings, "Saved recordings"], [counts.scored, "Scored recordings"]].forEach(([value, label]) =>
        cards.append(add(el("div", "robustness-count"), el("b", "", value), el("span", "", label))));
      const overview = el("p", "", `Seeds: ${counts.seeds.join(", ")}. Completed recordings: ${counts.successful}; partial: ${counts.partial}; failed: ${counts.failed}; completed/partial without scores: ${counts.unscored}; missing case/condition entries: ${counts.missing}.`);
      const note = el("p", "metadata", "A repeated recording does not create another unique case. Recordings are not independent samples. N/A means no score was available; an observed zero score is shown as 0.00.");
      const sources = add(el("details"), el("summary", "", "Source experiments"));
      report.sources.forEach(source => sources.append(el("p", "path", `${source.experiment.experiment_id} · seed ${source.experiment.baseline_config.seed} · input manifest SHA-256 ${source.experiment_sha256}`)));
      const summary = table(["Group / tool", "Input", "Severity", "Seeds", "Unique cases", "Recordings", "Scored", "Partial", "Failed", "Unscored", "Missing", "Micro TP / FP / FN", "Micro P / R / F1", "Macro F1", "Mean F1 drop"],
        report.summaries.map(row => [
          add(el("div"), el("b", "", row.group_id), el("div", "", `${row.conditions.tool.name} ${row.conditions.tool.version || "(version unknown)"}`), el("small", "muted", row.conditions.evaluator ? `${row.conditions.evaluator.name} ${row.conditions.evaluator.version}` : "No evaluation recorded"), el("div", row.conditions.result_processing ? "banner warning" : "metadata", row.conditions.result_processing ? `Derived CSV · ${row.conditions.result_processing}; raw export required quote normalization` : row.conditions.evaluator ? "Raw export" : "No scored export")),
          readable(row.role), row.severity, row.seeds.join(", "), row.unique_cases,
          row.recorded_attempts, row.scored_attempts, row.partial_attempts, row.failed_attempts,
          row.unscored_attempts, row.missing_case_groups,
          row.micro ? `${row.micro.true_positives} / ${row.micro.false_positives} / ${row.micro.false_negatives}` : "N/A",
          row.micro ? `${metric(row.micro.precision)} / ${metric(row.micro.recall)} / ${metric(row.micro.f1)}` : "N/A",
          metric(row.macro_f1), metric(row.f1_drop_from_control?.mean)
        ]));
      const conditions = add(el("details"), el("summary", "", "Tool, evaluation and processing conditions"));
      const seen = new Set();
      report.summaries.forEach(row => {
        if (seen.has(row.group_id)) return;
        seen.add(row.group_id);
        conditions.append(el("h3", "", row.group_id), el("pre", "", JSON.stringify(row.conditions, null, 2)));
      });
      const attempts = [];
      report.sources.forEach(source => {
        const groups = new Map(source.groups.map(group => [group.group_id, group]));
        source.rows.forEach(row => {
          const group = groups.get(row.group_id), run = row.run;
          const identity = add(el("div"), el("div", "details-id", row.case_id), el("small", "muted", run?.run_id || "No recording"));
          const details = add(el("details"), el("summary", "", run?.error || "Source details"),
            el("p", "", run?.notes || "No notes recorded."), el("p", "path", row.run_directory || "No recording directory"));
          if (run?.results) details.append(el("p", "path", `Raw export: ${run.results.original_name}\nSHA-256: ${run.results.sha256}`));
          if (run?.result_processing) details.append(el("p", "banner warning", "This score applies to a separately recorded derived CSV. The raw export required quote normalization."));
          attempts.push([source.experiment.experiment_id, identity, `${group.tool.name} ${group.tool.version || "(version unknown)"}`,
            run?.result_processing ? `Derived CSV · ${run.result_processing.profile} ${run.result_processing.profile_version}` : row.evaluation ? "Raw export" : "No score",
            readable(row.status), metric(row.evaluation?.metrics?.precision), metric(row.evaluation?.metrics?.recall), metric(row.evaluation?.metrics?.f1), details]);
        });
      });
      const savedAttempts = table(["Experiment", "Case / recording", "Tool", "Scored values", "Outcome", "Precision", "Recall", "F1", "Error / source"], attempts);
      const qualifications = add(el("details"), el("summary", "", "How to interpret this report"));
      report.interpretation.forEach(line => qualifications.append(el("p", "muted", line)));
      const processed = report.sources.some(source => source.rows.some(row => row.run?.result_processing));
      const qualification = el("p", processed ? "banner warning" : "metadata", processed ? "This report includes derived CSV scores. The affected raw exports required quote normalization; these scores apply to the recorded derived values and are not raw CSV-conformance passes." : "Scores in this report use the original raw exports.");
      render(el("p", "banner", `${date(report.created_at)} · ${data.status_message}`),
        cards, overview, note, qualification, sources, el("h3", "", "Results grouped by compatible conditions"),
        el("p", "metadata", "Scored and unscored recordings stay separate. Unique cases in the rows below overlap when one case was recorded with and without evaluation; use the overall unique-case count above."),
        summary, conditions, el("h3", "", "All saved attempts"), savedAttempts, qualifications,
        button("Open combined reports folder", openFolder));
    } catch (failure) {
      render(el("div", "banner error", failure.message));
    }
  }
  const isOpen = ticket => dialog.open && ticket === opening;
  async function loadSaved() {
    if (!dialog.open) return;
    const ticket = opening, load = ++savedLoad;
    const isCurrent = () => isOpen(ticket) && load === savedLoad;
    const area = $("robustness-saved-reports");
    area.replaceChildren(el("p", "metadata", "Checking saved reports…"));
    try {
      const data = await api("/api/robustness-reports");
      if (!isCurrent()) return;
      area.replaceChildren();
      if (data.error) area.append(el("p", "banner error", data.error));
      if (!data.reports.length) area.append(el("p", "metadata", "No combined robustness reports saved yet."));
      data.reports.forEach(item => {
        const info = add(el("div"), el("b", "", item.report_id), el("p", "", `${item.status === "current" ? "Matches current sources" : item.status === "snapshot" ? "Saved snapshot" : "Validation failed"} · ${date(item.created_at)}`));
        if (item.counts) info.append(el("p", "", `${item.counts.experiments} experiments · ${item.counts.unique_cases} unique cases · ${item.counts.recordings} recordings · ${item.counts.scored} scored`));
        if (item.error) info.append(el("p", "", item.error));
        if (item.status === "snapshot") info.append(el("p", "", item.status_message));
        const read = button("Read combined report", event => readReport(item.key, event.currentTarget));
        read.disabled = item.status === "invalid";
        area.append(add(el("div", "report-entry"), info, read));
      });
      if (data.reports.length) area.append(button("Open combined reports folder", openFolder));
    } catch (failure) {
      if (isCurrent()) area.replaceChildren(el("p", "banner error", failure.message));
    }
  }
  function schedule(ms = 1200) {
    clearTimeout(timer);
    timer = setTimeout(poll, ms);
  }
  async function showJob(job) {
    if (!job || completed.has(job.request_id)) return;
    activeJob = job;
    const banner = $("robustness-status"), wasWatched = watched === job.request_id;
    banner.hidden = false;
    banner.className = `banner creation-job ${job.status === "failed" ? "error" : ""}`;
    banner.replaceChildren(add(el("div"), el("strong", "", job.status === "running" ? "Generating combined report" : job.status === "succeeded" ? "Combined report saved" : "Combined report not saved"), el("span", "", job.message)));
    $("robustness-progress").textContent = job.message;
    if (job.status === "running") {
      banner.prepend(el("span", "spinner"));
      watched = job.request_id;
      setBusy(true);
      schedule();
      return;
    }
    if (job.status === "succeeded") banner.append(button("Read combined report", event => readReport(job.report_id, event.currentTarget)), button("Open reports folder", openFolder));
    completed.add(job.request_id);
    if (watched === job.request_id) {
      pending = null; uncertain = false; watched = null;
      setBusy(false);
      if (job.status === "failed") error(job.message);
    }
    if (wasWatched && job.status === "succeeded" && dialog.open) {
      const view = submittedView;
      await loadSaved();
      if (activeJob !== job || view !== submittedView || !isOpen(view?.opening) ||
          view.navigation !== state.revision || view.dialog !== window.dashboardDialogs?.revision) return;
      const trigger = window.dashboardDialogs?.opener(dialog);
      dialog.close();
      await readReport(job.report_id, trigger);
    }
  }
  async function poll() {
    clearTimeout(timer);
    const captured = watched;
    try {
      const job = await api(`/api/robustness-reporting${captured ? `?request_id=${encodeURIComponent(captured)}` : ""}`);
      if (captured !== watched) return;
      if (job) await showJob(job);
      else if (uncertain) $("robustness-progress").textContent = "Submission not yet confirmed. Retry the same request to avoid creating a duplicate.";
    } catch (failure) {
      if (busy || uncertain) {
        $("robustness-progress").textContent = `Unable to check report status: ${failure.message} Keep this page open.`;
        schedule(4000);
      }
    }
  }
  async function send(payload) {
    watched = payload.request_id; pending = payload;
    setBusy(true);
    $("robustness-progress").textContent = "Submitting your combined report choices…";
    try {
      const job = await api("/api/generate-robustness-report", payload);
      pending = null; uncertain = false;
      await showJob(job);
    } catch (failure) {
      if (failure.status && failure.status < 500) {
        pending = null; uncertain = false; watched = null;
        setBusy(false); error(failure.message);
      } else {
        uncertain = true;
        $("submit-robustness").disabled = false;
        $("submit-robustness").textContent = "Retry same report request";
        error("Connection interrupted. Checking whether your report was saved…");
        await poll();
      }
    }
  }
  async function openForm(event) {
    const ticket = ++opening;
    error();
    if (!dialog.open) openDialog(dialog, event?.currentTarget);
    if (busy || uncertain) {
      if (!context) $("robustness-progress").textContent = "A combined report is in progress; follow its status banner.";
      await poll();
      if (!isOpen(ticket) || context) return;
    }
    const remembered = context ? selected().map(item => item.key) : (activeJob?.status === "running" ? activeJob.experiment_keys : [state.key]);
    context = null;
    $("submit-robustness").disabled = true;
    $("robustness-experiments").replaceChildren(el("p", "metadata", "Verifying saved experiments and recordings…"));
    try {
      const options = await api("/api/robustness-options");
      if (!isOpen(ticket)) return;
      context = options;
      $("robustness-experiments").replaceChildren();
      context.experiments.forEach(item => {
        const input = el("input"); input.type = "checkbox"; input.value = item.key;
        input.disabled = Boolean(item.blocked_reason); input.checked = !input.disabled && remembered.includes(item.key);
        input.addEventListener("change", preview);
        const description = add(el("span"), el("b", "", item.experiment_id), el("small", "", item.blocked_reason || `Seed ${item.seed} · ${item.case_count} cases · ${item.attempts} recordings · ${item.scored} scored`));
        $("robustness-experiments").append(add(el("label", "experiment-choice"), input, description));
      });
      if (!context.experiments.length) $("robustness-experiments").append(el("p", "metadata", "No experiments found in this workspace."));
      const previousTool = $("robustness-tool").value;
      $("robustness-tool").replaceChildren(el("option", "", "All recorded tools"));
      $("robustness-tool").firstChild.value = "";
      context.tools.forEach(name => { const option = el("option", "", name); option.value = name; $("robustness-tool").append(option); });
      if (context.tools.includes(previousTool)) $("robustness-tool").value = previousTool;
      $("robustness-progress").textContent = busy ? "Waiting for the active combined report…" : "Review the selected sources, then generate.";
      preview();
      setBusy(busy);
    } catch (failure) {
      if (!isOpen(ticket)) return;
      error(failure.message);
      $("robustness-progress").textContent = "Close and reopen after resolving this issue.";
    }
    await loadSaved();
  }
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (uncertain && pending) { error(); await send(pending); return; }
    if (busy || !context || problem() || !form.reportValidity()) return;
    error();
    submittedView = {opening, navigation: state.revision, dialog: window.dashboardDialogs?.revision};
    await send({request_id: crypto.randomUUID(), experiment_keys: selected().map(item => item.key),
      tool: $("robustness-tool").value || null, report_id: $("robustness-id").value.trim() || null});
  });
  $("robustness-button").addEventListener("click", openForm);
  $("close-robustness").addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => { if (!dialog.open) ++opening; });
  $("robustness-tool").addEventListener("change", preview);
  $("robustness-id").addEventListener("input", preview);
  $("refresh-robustness-reports").addEventListener("click", loadSaved);
  poll();
})();
