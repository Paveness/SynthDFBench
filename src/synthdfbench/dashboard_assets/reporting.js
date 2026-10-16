/* A thin report-generation form; the Python report service owns comparisons. */
(() => {
  const dialog = $("report-dialog"), form = $("report-form");
  let context = null, busy = false, watched = null, pending = null, uncertain = false, timer = null;
  const completed = new Set();

  function error(message = "") {
    $("report-error").hidden = !message;
    $("report-error").textContent = message;
  }
  function setBusy(value) {
    busy = value;
    $("report-fields").disabled = value;
    $("submit-report").disabled = value || !context || Boolean(context.blocked_reason);
    $("submit-report").textContent = value ? "Generating…" : "Generate report";
  }
  function preview() {
    if (!context) return;
    const selected = context.tools.find(tool => tool.name === $("report-tool").value);
    const counts = selected || context;
    $("report-summary").textContent = `${counts.attempts} recorded attempt(s), including ${counts.scored} scored attempt(s), across an experiment with ${context.case_count} cases. Counts are checked again when the report is built.`;
    $("report-destination").textContent = `${context.output_directory} / ${$("new-report-id").value.trim() || "<automatic report ID>"}`;
  }
  function schedule(ms = 1200) {
    clearTimeout(timer);
    timer = setTimeout(poll, ms);
  }
  async function readResult(job) {
    try {
      await selectExperiment(job.key);
      if (state.key !== job.key || !state.data) return;
      const item = state.data.saved_reports.find(report => report.key === job.report_id);
      if (!item) throw new Error("The report was saved, but is not in the refreshed list. Refresh & verify to check its folder.");
      await openReport(item, job.key);
    } catch (failure) { notice(failure.message, true); }
  }
  async function openResultFolder(job) {
    try {
      const result = await api("/api/open-folder", {key: job.key, target: "reports"});
      notice(`Opened reports folder: ${result.opened}`);
    } catch (failure) { notice(failure.message, true); }
  }
  async function showJob(job) {
    if (!job) return;
    const banner = $("reporting-status");
    banner.hidden = false;
    banner.className = `banner creation-job ${job.status === "failed" ? "error" : ""}`;
    banner.replaceChildren(add(el("div"), el("strong", "", job.status === "running" ? "Generating report" : job.status === "succeeded" ? "Report saved" : "Report not saved"), el("span", "", `${job.key} · ${job.message}`)));
    if (job.status === "running") {
      banner.prepend(el("span", "spinner"));
      if (!watched) watched = job.request_id;
      setBusy(true);
      schedule();
    }
    if (job.status === "succeeded") {
      banner.append(button("Read report", () => readResult(job)), button("Open reports folder", () => openResultFolder(job)));
    }
    const firstCompletion = job.status !== "running" && !completed.has(job.request_id);
    if (job.status !== "running") completed.add(job.request_id);
    if (job.request_id === watched) {
      uncertain = false;
      $("report-progress").textContent = job.message;
      if (job.status !== "running") {
        setBusy(false);
        pending = null;
        if (job.status === "failed") error(job.message);
        else if (firstCompletion) {
          error();
          const openWhenReady = dialog.open;
          dialog.close();
          if (openWhenReady) await readResult(job);
          else if (state.key === job.key) await selectExperiment(job.key);
        }
      }
    }
  }
  async function poll() {
    clearTimeout(timer);
    try {
      const job = await api(`/api/reporting${watched ? `?request_id=${encodeURIComponent(watched)}` : ""}`);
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
        $("submit-report").disabled = false;
        $("submit-report").textContent = "Retry same report request";
        error("The connection was interrupted. Checking whether the report was saved…");
        await poll();
      }
    }
  }
  window.openReportForm = async key => {
    if (busy || uncertain) {
      if (context && !dialog.open) dialog.showModal();
      else if (!context) notice("A report is being generated. Follow its status banner.");
      await poll();
      return;
    }
    form.reset(); error(); context = null; watched = null; pending = null;
    $("report-experiment").textContent = key;
    $("report-summary").textContent = "Checking the recorded tools and attempts…";
    $("report-destination").textContent = "";
    $("report-progress").textContent = "Loading report choices…";
    $("report-tool").replaceChildren(el("option", "", "All recorded tools"));
    $("report-tool").firstChild.value = "";
    dialog.showModal();
    setBusy(true);
    try {
      context = await api(`/api/report-options?key=${encodeURIComponent(key)}`);
      $("report-experiment").textContent = context.experiment_id;
      for (const tool of context.tools) {
        const option = el("option", "", `${tool.name} · ${tool.attempts} attempt(s)`);
        option.value = tool.name;
        $("report-tool").append(option);
      }
      preview();
      error(context.blocked_reason || "");
      $("report-progress").textContent = context.blocked_reason || "Review the selection, then generate the report.";
    } catch (failure) {
      error(failure.message);
      $("report-progress").textContent = "Close and reopen the form after resolving this issue.";
    } finally { setBusy(false); }
  };
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (uncertain && pending) { error(); await send(pending); return; }
    if (busy || !context || context.blocked_reason || !form.reportValidity()) return;
    error();
    await send({request_id: crypto.randomUUID(), experiment_key: context.key,
      report_id: $("new-report-id").value.trim() || null, tool: $("report-tool").value || null});
  });
  $("report-tool").addEventListener("change", preview);
  $("new-report-id").addEventListener("input", preview);
  $("close-report").addEventListener("click", () => dialog.close());
  poll();
})();
