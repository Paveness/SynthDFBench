/* Execution, supervised recording and scoring are separate actions. */
(() => {
  const dialog = $("extraction-dialog"), form = $("extraction-form");
  const openDialog = window.dashboardDialogs?.open ?? (target => target.showModal());
  let context = null, busy = false, uncertain = false, pending = null;
  let watched = null, currentJob = null, timer = null, generation = 0;

  function error(message = "") {
    $("extraction-error").hidden = !message;
    $("extraction-error").textContent = message;
  }
  function setBusy(value) {
    busy = value;
    $("extraction-fields").disabled = value;
    $("submit-extraction").disabled = value;
    $("submit-extraction").textContent = value ? "Running…" : "Run SQLite extraction";
  }
  function schedule(ms = 1200) {
    clearTimeout(timer);
    timer = setTimeout(poll, ms);
  }
  async function openFolder(job) {
    try {
      const result = await api("/api/open-extraction-folder", {request_id: job.request_id});
      notice(`Opened extraction folder: ${result.opened}`);
    } catch (failure) { error(failure.message); }
  }
  async function viewCase(job) {
    const revision = state.revision + 1;
    await selectExperiment(job.key);
    if (state.revision !== revision || state.key !== job.key || !state.data) return;
    state.group = "all"; state.caseId = job.case_id; renderExperiment();
  }
  async function prepare(job) {
    const operation = ++generation;
    const view = window.dashboardDialogs?.revision, navigation = state.revision;
    $("extraction-progress").textContent = "Rechecking the source and original extraction files for recording…";
    error();
    try {
      const prepared = await api("/api/prepare-extraction-recording", {request_id: job.request_id});
      if (operation !== generation || !dialog.open || currentJob?.request_id !== job.request_id ||
          view !== window.dashboardDialogs?.revision || navigation !== state.revision) return;
      const trigger = window.dashboardDialogs?.opener(dialog);
      dialog.close();
      await window.openRecordingForm(job.key, job.case_id, prepared, trigger);
    } catch (failure) {
      if (operation === generation && dialog.open) error(failure.message);
    }
  }
  function result(job) {
    const area = $("extraction-result");
    area.replaceChildren(); area.hidden = false;
    area.append(el("h3", "", `${job.case_id} · ${job.attempt_id}`),
      el("p", "", job.message));
    if (job.method) area.append(el("p", "metadata", `Method: ${job.method.name} ${job.method.version}. Table: ${job.method.table}.`));
    if (job.status === "running") return;
    area.append(el("p", "metadata", `Outcome: ${job.extraction_status || "unverified"}. Complete rows: ${job.row_count ?? "N/A"}. CSV: ${job.csv_available ? "original export available" : "none"}.`));
    if (job.errors.length) area.append(add(el("details"), el("summary", "", "Original execution errors"), el("pre", "", JSON.stringify(job.errors, null, 2))));
    if (job.service_error) area.append(el("div", "banner error", job.service_error));
    if (job.directory) {
      area.append(el("p", "path", job.directory), add(el("div", "actions"),
        button("Open extraction folder", () => openFolder(job)),
        button("Review and record", () => prepare(job), "primary")));
    }
    area.append(el("p", "metadata", "This extraction has no ToolRun or score. Review and record opens the existing form; Save tool run is a separate action. Reports use saved recordings later."));
  }
  function viewExtraction(job, trigger) {
    ++generation;
    currentJob = job;
    context = {key: job.key, caseId: job.case_id};
    $("extraction-context").textContent = `${job.experiment_id || job.key} / ${job.case_id}`;
    $("extraction-preview").hidden = true;
    $("extraction-fields").hidden = true;
    $("submit-extraction").hidden = true;
    $("extraction-progress").textContent = job.message;
    error(); result(job);
    if (!dialog.open) openDialog(dialog, trigger);
  }
  function showJob(job) {
    if (!job) return;
    currentJob = job;
    const banner = $("extraction-status");
    banner.hidden = false;
    const failed = job.status === "failed" || job.extraction_status === "failed";
    const partial = job.extraction_status === "partial";
    banner.className = `banner creation-job ${failed ? "error" : partial ? "warning" : ""}`;
    const title = job.status === "running" ? "SQLite extraction running" : job.status === "failed"
      ? "SQLite extraction unverified" : failed ? "SQLite extraction failed" : partial
      ? "SQLite extraction partial" : "SQLite extraction completed";
    banner.replaceChildren(add(el("div"), el("strong", "", title),
      el("span", "", `${job.case_id} · ${job.message}`)),
      button("View extraction", event => viewExtraction(job, event.currentTarget)), button("View case", () => viewCase(job)));
    if (job.status === "running") { banner.prepend(el("span", "spinner")); schedule(); }
    if (!watched) watched = job.request_id;
    if (watched === job.request_id) {
      uncertain = false;
      setBusy(job.status === "running");
      if (job.status !== "running") pending = null;
      if (dialog.open && context?.key === job.key && context?.caseId === job.case_id) {
        $("extraction-progress").textContent = job.message;
        $("submit-extraction").hidden = true;
        result(job);
      }
    }
  }
  async function poll() {
    clearTimeout(timer);
    const requestId = watched, operation = generation;
    try {
      const job = await api(`/api/extraction${requestId ? `?request_id=${encodeURIComponent(requestId)}` : ""}`);
      if (requestId !== watched || (requestId === null && operation !== generation)) return;
      if (job) showJob(job);
      else if (uncertain) $("extraction-progress").textContent = "The request is not confirmed. Retry the same request; its submission ID prevents duplicate execution in this session.";
    } catch (failure) {
      if (busy || uncertain) {
        $("extraction-progress").textContent = `Unable to check extraction: ${failure.message}`;
        schedule(4000);
      }
    }
  }
  async function send(payload) {
    watched = payload.request_id; pending = payload; setBusy(true); error();
    try {
      const job = await api("/api/run-sqlite-extraction", payload);
      pending = null; uncertain = false; showJob(job);
    } catch (failure) {
      if (failure.status && failure.status < 500) {
        setBusy(false); pending = null; watched = null; error(failure.message);
      } else {
        uncertain = true;
        $("submit-extraction").disabled = false;
        $("submit-extraction").textContent = "Retry same extraction request";
        error("The connection was interrupted. Checking whether extraction started; retry keeps the same choices and submission ID.");
        await poll();
      }
    }
  }
  window.openExtractionForm = async (key, caseId, trigger) => {
    if (busy || uncertain) {
      if (currentJob) viewExtraction(currentJob, trigger);
      else if (!dialog.open) { ++generation; openDialog(dialog, trigger); }
      return;
    }
    const operation = ++generation;
    context = {key, caseId}; watched = null; pending = null; currentJob = null;
    form.reset(); error(); setBusy(false);
    $("extraction-context").textContent = `${key} / ${caseId}`;
    $("extraction-preview").hidden = false;
    $("extraction-fields").hidden = false;
    $("extraction-result").hidden = true;
    $("submit-extraction").hidden = false;
    $("submit-extraction").disabled = true;
    $("extraction-input").textContent = "Verifying the selected input…";
    $("extraction-output").textContent = "";
    $("extraction-method").textContent = "";
    $("extraction-progress").textContent = "Loading this case’s eligibility and captured input.";
    if (!dialog.open) openDialog(dialog, trigger);
    try {
      const options = await api(`/api/extraction-options?key=${encodeURIComponent(key)}&case_id=${encodeURIComponent(caseId)}`);
      if (operation !== generation || !dialog.open) return;
      context = {key, caseId, options};
      $("extraction-context").textContent = `${options.experiment_id} / ${options.case_id}`;
      $("extraction-input").textContent = `${options.input.path}\nSHA-256: ${options.input.sha256}`;
      $("extraction-output").textContent = `${options.output_directory} / <fresh EXTRACT ID>`;
      $("extraction-method").textContent = options.method
        ? `${options.method.name} ${options.method.version}. ${options.method.scope}`
        : "No SQLite extraction method is available for this case.";
      $("extraction-timeout").value = options.timeout_seconds;
      $("extraction-timeout").max = options.max_timeout_seconds;
      $("submit-extraction").disabled = busy || !options.eligible;
      $("extraction-progress").textContent = options.eligible ? "Review the captured case, then run the extraction." : options.reason;
      if (!options.eligible) error(options.reason);
    } catch (failure) {
      if (operation === generation && dialog.open) error(failure.message);
    }
  };
  window.extractionAction = (key, caseId) => {
    const area = el("div", "extraction-action");
    const action = button("Run SQLite extraction", event => window.openExtractionForm(key, caseId, event.currentTarget));
    action.disabled = true;
    const hint = el("p", "metadata", "Checking SQLite extraction eligibility…");
    area.append(action, hint);
    api(`/api/extraction-options?key=${encodeURIComponent(key)}&case_id=${encodeURIComponent(caseId)}`).then(options => {
      if (!area.isConnected) return;
      action.disabled = !options.eligible;
      hint.textContent = options.eligible ? `Query this case’s active ${options.method?.table || "selected"} table. Review and recording follow separately.` : options.reason;
    }).catch(failure => { if (area.isConnected) hint.textContent = failure.message; });
    return area;
  };
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (uncertain && pending) { await send(pending); return; }
    if (busy || !context?.options?.eligible || !form.reportValidity()) return;
    const captured = context;
    const timeout = Number($("extraction-timeout").value);
    if (!Number.isFinite(timeout) || timeout <= 0 || timeout > 300) { error("Enter a timeout greater than 0 and at most 300 seconds."); return; }
    await send({request_id: crypto.randomUUID(), experiment_key: captured.key,
      case_id: captured.caseId, timeout_seconds: timeout});
  });
  $("close-extraction").addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => { if (!dialog.open) ++generation; });
  if (state.data) renderExperiment();
  poll();
})();
