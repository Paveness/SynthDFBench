/* A thin report-generation form; the Python report service owns comparisons. */
(() => {
  const dialog = $("report-dialog"), form = $("report-form");
  let context = null, busy = false, watched = null, pending = null, uncertain = false, timer = null;
  const openDialog = window.dashboardDialogs?.open ?? (target => target.showModal());
  let loading = false, opening = 0, eligible = false, submittedView = null;
  const caseChoices = new Map();
  const completed = new Set();

  function error(message = "") {
    $("report-error").hidden = !message;
    $("report-error").textContent = message;
  }
  function setBusy(value) {
    busy = value;
    updateControls();
  }
  function updateControls() {
    $("report-fields").disabled = busy || loading || uncertain;
    $("submit-report").disabled = uncertain ? false : busy || loading || !context || Boolean(context.blocked_reason) || !eligible;
    $("submit-report").textContent = uncertain ? "Retry same report request" : busy ? "Generating…" : "Generate report";
  }
  function selectedCaseIds() {
    return context ? context.cases.filter(item => caseChoices.get(item.case_id)?.input.checked).map(item => item.case_id) : [];
  }
  function caseCounts(item) {
    const tool = $("report-tool").value;
    return tool ? item.tools.find(entry => entry.name.toLowerCase() === tool.toLowerCase()) || {attempts: 0, scored: 0} : item;
  }
  function renderCases() {
    $("report-cases").replaceChildren(); caseChoices.clear();
    for (const item of context.cases) {
      const choice = el("label", "report-case-choice"), input = document.createElement("input");
      input.type = "checkbox"; input.checked = true;
      input.setAttribute("aria-label", `Include ${item.case_id}`);
      const detail = el("small");
      choice.append(input, add(el("span"), el("b", "", item.case_id), detail));
      caseChoices.set(item.case_id, {input, detail});
      input.addEventListener("change", preview);
      $("report-cases").append(choice);
    }
  }
  function preview() {
    if (!context) return;
    const ids = selectedCaseIds(), counts = {attempts: 0, scored: 0};
    for (const item of context.cases) {
      const total = caseCounts(item);
      caseChoices.get(item.case_id).detail.textContent = `${item.role === "control" ? "CONTROL" : "Corrupted"} · severity ${item.severity} · ${total.attempts} recorded / ${total.scored} scored attempt(s)`;
      if (ids.includes(item.case_id)) { counts.attempts += total.attempts; counts.scored += total.scored; }
    }
    eligible = ids.length > 0 && counts.attempts > 0;
    $("report-summary").textContent = `${ids.length} of ${context.case_count} cases selected; ${counts.attempts} matching recorded attempt(s), including ${counts.scored} scored attempt(s). All matching attempts of selected cases are retained. Counts are checked again when the report is built.`;
    const noControl = context.mode === "corruption" && !context.cases.some(item => item.role === "control" && ids.includes(item.case_id));
    $("report-control-warning").hidden = !noControl;
    $("report-control-warning").textContent = noControl ? "CONTROL is not selected. Scores can be reported, but change from control is unavailable. No control outside your selection will be used." : "";
    $("report-selection-help").textContent = !ids.length ? "Select at least one case." : !counts.attempts ? "No recorded attempts match these cases and the selected tool. Include a case with an attempt or change the tool filter." : "Excluded cases are outside this report’s scope; they will not be shown as missing.";
    $("report-destination").textContent = `${context.output_directory} / ${$("new-report-id").value.trim() || "<automatic report ID>"}`;
    updateControls();
  }
  function schedule(ms = 1200) {
    clearTimeout(timer);
    timer = setTimeout(poll, ms);
  }
  async function readResult(job, trigger) {
    const view = window.dashboardDialogs?.revision;
    try {
      const verification = selectExperiment(job.key);
      const navigation = state.revision;
      await verification;
      if (navigation !== state.revision || view !== window.dashboardDialogs?.revision ||
          document.querySelector?.("dialog[open]") || state.key !== job.key || !state.data) return;
      const item = state.data.saved_reports.find(report => report.key === job.report_id);
      if (!item) throw new Error("The report was saved, but is not in the refreshed list. Refresh & verify to check its folder.");
      await openReport(item, job.key, trigger?.isConnected ? trigger : $("generate-report-button"));
    } catch (failure) { notice(failure.message, true); }
  }
  async function openResultFolder(job) {
    try {
      const result = await api("/api/open-folder", {key: job.key, target: "reports"});
      notice(`Opened reports folder: ${result.opened}`);
    } catch (failure) { notice(failure.message, true); }
  }
  async function showJob(job) {
    if (!job || completed.has(job.request_id)) return;
    const banner = $("reporting-status");
    banner.hidden = false;
    banner.className = `banner creation-job ${job.status === "failed" ? "error" : ""}`;
    banner.replaceChildren(add(el("div"), el("strong", "", job.status === "running" ? "Generating report" : job.status === "succeeded" ? "Report saved" : "Report not saved"), el("span", "", `${job.key} · ${job.message}`)));
    if (job.status === "running") {
      banner.prepend(el("span", "spinner"));
      if (!watched && !loading && !context) watched = job.request_id;
      if (watched === job.request_id) { setBusy(true); schedule(); }
    }
    if (job.status === "succeeded") {
      banner.append(button("Read report", event => readResult(job, event.currentTarget)), button("Open reports folder", () => openResultFolder(job)));
    }
    if (job.status !== "running") completed.add(job.request_id);
    if (job.request_id === watched) {
      uncertain = false;
      updateControls();
      $("report-progress").textContent = job.message;
      if (job.status !== "running") {
        setBusy(false);
        pending = null;
        if (job.status === "failed") error(job.message);
        else {
          error();
          if (dialog.open && submittedView?.opening === opening && submittedView.navigation === state.revision &&
              submittedView.dialog === window.dashboardDialogs?.revision && state.key === job.key) {
            dialog.close();
            await readResult(job);
          }
        }
      }
    }
  }
  async function poll() {
    clearTimeout(timer);
    const captured = watched;
    try {
      const job = await api(`/api/reporting${watched ? `?request_id=${encodeURIComponent(watched)}` : ""}`);
      if (captured !== watched) return;
      if (job) await showJob(job);
      else if (uncertain) $("report-progress").textContent = "The request could not be confirmed. Retry the same request; its submission ID prevents a duplicate in this dashboard session.";
    } catch (failure) {
      if (busy || uncertain) {
        $("report-progress").textContent = `Unable to check report status: ${failure.message} Keep this page open.`;
        schedule(4000);
      }
    }
  }
  async function send(payload) {
    watched = payload.request_id;
    pending = payload;
    setBusy(true);
    $("report-progress").textContent = "Submitting your report choices…";
    try {
      const job = await api("/api/generate-report", payload);
      pending = null;
      uncertain = false;
      await showJob(job);
    } catch (failure) {
      if (failure.status && failure.status < 500) {
        setBusy(false); pending = null; watched = null;
        error(failure.message);
        $("report-progress").textContent = "Review the message above before generating.";
      } else {
        uncertain = true;
        updateControls();
        error("The connection was interrupted. Checking whether the report was saved…");
        await poll();
      }
    }
  }
  window.openReportForm = async (key, trigger) => {
    if (busy || uncertain) {
      if (context && !dialog.open) { ++opening; openDialog(dialog, trigger); }
      else if (!context) notice("A report is being generated. Follow its status banner.");
      await poll();
      return;
    }
    const ticket = ++opening;
    loading = true; eligible = false;
    clearTimeout(timer);
    form.reset(); error(); context = null; watched = null; pending = null;
    caseChoices.clear(); $("report-cases").replaceChildren();
    $("report-control-warning").hidden = true;
    $("report-selection-help").textContent = "Loading cases…";
    $("report-experiment").textContent = key;
    $("report-summary").textContent = "Checking the recorded tools and attempts…";
    $("report-destination").textContent = "";
    $("report-progress").textContent = "Loading report choices…";
    $("report-tool").replaceChildren(el("option", "", "All recorded tools"));
    $("report-tool").firstChild.value = "";
    if (!dialog.open) openDialog(dialog, trigger);
    updateControls();
    try {
      const choices = await api(`/api/report-options?key=${encodeURIComponent(key)}`);
      if (ticket !== opening || !dialog.open) return;
      if (choices.key !== key) throw new Error("Report choices do not belong to the requested experiment.");
      context = choices;
      $("report-experiment").textContent = context.experiment_id;
      for (const tool of context.tools) {
        const option = el("option", "", `${tool.name} · ${tool.attempts} attempt(s)`);
        option.value = tool.name;
        $("report-tool").append(option);
      }
      renderCases(); preview();
      error(context.blocked_reason || "");
      $("report-progress").textContent = context.blocked_reason || "Review the selection, then generate the report.";
    } catch (failure) {
      if (ticket !== opening || !dialog.open) return;
      error(failure.message);
      $("report-progress").textContent = "Close and reopen the form after resolving this issue.";
    } finally { if (ticket === opening) { loading = false; updateControls(); } }
  };
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (uncertain && pending) { error(); await send(pending); return; }
    if (busy || loading || !context || context.blocked_reason || !eligible || !form.reportValidity()) return;
    error();
    submittedView = {opening, navigation: state.revision, dialog: window.dashboardDialogs?.revision};
    await send({request_id: crypto.randomUUID(), experiment_key: context.key,
      report_id: $("new-report-id").value.trim() || null, tool: $("report-tool").value || null,
      case_ids: selectedCaseIds()});
  });
  $("report-tool").addEventListener("change", preview);
  $("new-report-id").addEventListener("input", preview);
  for (const [id, value] of [["report-select-all", true], ["report-clear-selection", false]]) {
    $(id).addEventListener("click", () => {
      if (busy || loading || uncertain || !context) return;
      for (const choice of caseChoices.values()) choice.input.checked = value;
      preview();
    });
  }
  $("close-report").addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => {
    if (dialog.open) return;
    ++opening; loading = false;
    if (!busy && !uncertain) { context = null; caseChoices.clear(); }
    updateControls();
  });
  poll();
})();
