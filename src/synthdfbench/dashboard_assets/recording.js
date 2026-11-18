/* Forms collect observations; the server's existing services own scoring. */
(() => {
  let catalog = null, context = null, busy = false, watched = null, pending = null;
  let uncertain = false, timer = null, prepared = null, opening = 0, loading = false;
  let submittedView = null;
  const sourceFields = ["record-case", "record-input", "record-tool", "record-version", "record-modules",
    "record-time", "record-outcome", "record-reason", "record-settings", "record-export", "record-attachments", "record-normalization"];
  function preparedLocks() {
    if (prepared) for (const id of sourceFields) $(id).disabled = true;
    $("record-export").required = !prepared && $("record-outcome").value !== "failed";
  }
  const completed = new Set();
  const form = $("record-form"), dialog = $("record-dialog");
  const openDialog = window.dashboardDialogs?.open ?? (target => target.showModal());
  const help = {
    "sqlite-wal-urls-csv": "Export the complete urls table as UTF-8 CSV: id, url, title, visit_count, last_visit_time. Keep the raw Chrome microsecond timestamp. All fields are scored against this case’s committed WAL prefix.",
    "sqlite-extraction-csv": "Fixed SQLITE-ACTIVE-ROWS-001 test. Export the complete extraction_records table as UTF-8 CSV. Checks every field, significant spaces and leading-zero IDs; no options needed.",
    "chrome-visits-csv": "Export the complete visits table as UTF-8 CSV with id, url, visit_time, from_visit, transition, segment_id and visit_duration. Keep raw integers; empty and uppercase NULL are the declared null values. All seven columns are scored; no options needed.",
    "demo-csv": "For our SQLite demo exports: requires record_id and every ground-truth field. Use this for the original BITFLIP experiment.",
    "generic-csv": "Compare a CSV using explicit column mappings, matching fields and timestamp settings. Configure options to match the export.",
    "autopsy-csv": "For a single English web-history CSV table. Configure its identity fields, columns and timestamp formats. This does not launch Autopsy or automatically support every Autopsy export."
  };

  function error(message = "") {
    $("record-error").hidden = !message;
    $("record-error").textContent = message;
  }
  function setBusy(value) {
    busy = value;
    $("record-fields").disabled = value;
    $("submit-record").disabled = value;
    $("submit-record").textContent = value ? "Saving…" : "Save tool run";
    preparedLocks();
  }
  function inputPreview() {
    const c = context?.cases.find(item => item.case_id === $("record-case").value);
    const kind = $("record-input").value;
    const files = c?.artifact_files || (c?.wal_task ? [c.artifact_file, c.wal_task.wal_file] : [c?.artifact_file]);
    const walFile = c?.wal_task?.wal_file || c?.artifact_files?.find(path => path.endsWith("-wal"));
    $("record-input-path").textContent = !c || !kind ? "Choose what was actually used." : kind === "artifact"
      ? (walFile ? `Database: ${c.artifact_file}\nAdjacent WAL: ${walFile}` : files.join("\n")) : c.evidence_file;
  }
  function evaluationChoice() {
    const name = $("record-evaluator").value;
    const plugin = catalog?.evaluators.find(item => item.name === name);
    $("record-evaluator-help").textContent = name ? (help[name] || "Use this registered evaluator’s documented export format and options.") : "Preserve the export and observation without assigning a score.";
    $("record-options-detail").hidden = !name;
    $("record-options").disabled = !name;
    $("record-options-schema").textContent = plugin ? JSON.stringify(plugin.options_schema, null, 2) : "";
  }
  function outcomeChoice() {
    const outcome = $("record-outcome").value, failed = outcome === "failed";
    $("record-reason-field").hidden = outcome === "success";
    $("record-reason").required = outcome !== "success";
    $("record-reason").disabled = outcome === "success";
    $("record-export-fields").hidden = failed;
    $("record-failed-help").hidden = !failed;
    $("record-export").required = !failed;
    for (const id of ["record-export", "record-normalization", "record-evaluator", "record-options", "record-options-file"]) $(id).disabled = failed;
    if (!failed) evaluationChoice();
    preparedLocks();
  }
  function objectJSON(text, label) {
    let value;
    try { value = JSON.parse(text || "{}"); }
    catch { throw new Error(`${label} must be valid JSON. Load a saved options file or correct the text.`); }
    if (!value || Array.isArray(value) || typeof value !== "object") throw new Error(`${label} must be a JSON object.`);
    return value;
  }
  async function upload(file) {
    const bytes = new Uint8Array(await file.arrayBuffer());
    let binary = "";
    for (let index = 0; index < bytes.length; index += 32768) binary += String.fromCharCode(...bytes.subarray(index, index + 32768));
    return {name: file.name, content_base64: btoa(binary)};
  }
  async function submission() {
    const captured = context, source = prepared;
    if (source) {
      const recording = source.recording;
      const name = $("record-evaluator").value;
      return {request_id: crypto.randomUUID(), experiment_key: captured.key,
        case_id: recording.case_id, run_id: $("record-id").value.trim() || null,
        input_kind: recording.input_kind,
        observation: {...recording.observation, notes: $("record-notes").value.trim()},
        results: recording.results, attachments: recording.attachments,
        evaluator: recording.results && name ? {name, options: objectJSON($("record-options").value, "Evaluator options")} : null,
        normalization: null};
    }
    const failed = $("record-outcome").value === "failed";
    const result = failed ? null : $("record-export").files[0];
    const attachments = Array.from($("record-attachments").files);
    if (!failed && !result) throw new Error("Select the export produced by the tool.");
    if (attachments.length > catalog.max_attachments) throw new Error("Choose up to 5 supporting files.");
    if ([...(result ? [result] : []), ...attachments].reduce((sum, file) => sum + file.size, 0) > catalog.max_upload_bytes) throw new Error("Choose files totalling no more than 10 MiB.");
    const settingsText = $("record-settings").value.trim();
    let settings = settingsText ? objectJSON(settingsText, "Tool settings") : null;
    const modules = $("record-modules").value.split(",").map(value => value.trim()).filter(Boolean);
    if (modules.length) {
      if (settings && Object.hasOwn(settings, "ingest_modules")) throw new Error("Enter ingest modules in the named field or additional settings, not both.");
      settings = {...(settings || {}), ingest_modules: modules};
    }
    const time = $("record-time").value ? new Date($("record-time").value) : null;
    if (time && (!Number.isFinite(time.getTime()) || time > new Date())) throw new Error("Enter a valid past time, or leave the time blank if unknown.");
    const evaluatorName = failed ? "" : $("record-evaluator").value;
    const options = evaluatorName ? objectJSON($("record-options").value, "Evaluator options") : null;
    return {request_id: crypto.randomUUID(), experiment_key: captured.key,
      case_id: $("record-case").value, run_id: $("record-id").value.trim() || null,
      input_kind: $("record-input").value,
      observation: {tool: {name: $("record-tool").value.trim(), version: $("record-version").value.trim() || null, settings},
        status: $("record-outcome").value, performed_at: time ? time.toISOString() : null,
        error: $("record-outcome").value === "success" ? null : $("record-reason").value.trim(), notes: $("record-notes").value.trim()},
      results: result ? await upload(result) : null,
      attachments: await Promise.all(attachments.map(upload)),
      evaluator: evaluatorName ? {name: evaluatorName, options} : null,
      normalization: (!failed && $("record-normalization").checked)
        ? "autopsy-sqlite-title-quotes-v1" : null};
  }
  function schedule(ms = 1200) {
    clearTimeout(timer);
    timer = setTimeout(poll, ms);
  }
  async function showSavedMeaning(job, banner, follow, updateView) {
    const section = runMeaning(null, null, "Checking the saved attempt…");
    banner.append(button("View recorded case", () => selectExperiment(job.key, {
      caseId: job.case_id, runId: job.run_id
    })), section);
    const revision = state.revision, view = window.dashboardDialogs?.revision;
    let data = null;
    try {
      data = follow ? await selectExperiment(job.key, {caseId: job.case_id}) :
        await api(`/api/experiment?key=${encodeURIComponent(job.key)}`);
    } catch {
      // Saving succeeded. A failed read only makes the explanation unavailable.
    }
    if (!section.isConnected) return;
    const row = data?.key === job.key && data.integrity === "verified" && !data.run_error ?
      data.report?.rows.find(item => item.case_id === job.case_id && item.run?.run_id === job.run_id) : null;
    section.replaceWith(runMeaning(row, data, "The run was saved. A verified explanation is unavailable. Open the recorded case to check it again."));
    if (row && updateView && !follow && revision === state.revision && state.key === job.key && state.data &&
        view === window.dashboardDialogs?.revision && !document.querySelector("dialog[open]")) {
      showExperimentData(data, selectedConditionRunId());
    }
  }
  async function showJob(job) {
    if (!job || (watched && job.request_id !== watched) || completed.has(job.request_id)) return;
    if (job.status !== "running") completed.add(job.request_id);
    const sameForm = dialog.open && submittedView?.requestId === job.request_id &&
      submittedView.opening === opening && submittedView.revision === state.revision &&
      submittedView.dialog === window.dashboardDialogs?.revision;
    const banner = $("recording-status");
    banner.hidden = false;
    banner.className = `banner creation-job ${job.status === "failed" ? "error" : ""}`;
    const text = add(el("div"), el("strong", "", job.status === "running" ? "Saving tool run" : job.status === "succeeded" ? "Tool run saved" : "Tool run not saved"), el("span", "", `${job.case_id} · ${job.message}`));
    banner.replaceChildren(text);
    if (job.status === "running") {
      banner.prepend(el("span", "spinner"));
      if (!watched) watched = job.request_id;
      setBusy(true);
      schedule();
    }
    if (watched === job.request_id) {
      uncertain = false;
      $("record-progress").textContent = job.message;
      if (job.status !== "running") {
        setBusy(false);
        pending = null;
        if (job.status === "failed") {
          error(`${job.message} Correct the form and save again, or choose Save without a score if you want to preserve an export that cannot yet be evaluated.`);
        } else if (sameForm) dialog.close();
      }
    }
    if (job.status === "succeeded") {
      await showSavedMeaning(job, banner, sameForm && !submittedView.prepared, sameForm);
    }
  }
  async function poll() {
    clearTimeout(timer);
    try {
      const requestId = watched, operation = opening;
      const job = await api(`/api/recording${requestId ? `?request_id=${encodeURIComponent(requestId)}` : ""}`);
      if (requestId !== watched || (requestId === null && operation !== opening)) return;
      if (job) await showJob(job);
      else if (uncertain) {
        $("record-progress").textContent = "The save could not be confirmed. Retry the same request; its submission ID prevents a duplicate in this dashboard session.";
      }
    } catch (failure) {
      if (busy || uncertain) {
        $("record-progress").textContent = `Unable to check save status: ${failure.message} Keep this page open.`;
        schedule(4000);
      }
    }
  }
  async function send(payload) {
    watched = payload.request_id;
    pending = payload;
    setBusy(true);
    $("record-progress").textContent = "Uploading to the local dashboard and checking your observation…";
    try {
      const job = await api("/api/record-run", payload);
      if (watched !== payload.request_id) return;
      pending = null;
      uncertain = false;
      await showJob(job);
    } catch (failure) {
      if (watched !== payload.request_id) return;
      if (failure.status && failure.status < 500) {
        setBusy(false); pending = null; watched = null;
        error(failure.message);
        $("record-progress").textContent = "Review the message above before saving.";
      } else {
        // A lost response is not evidence of failure. Keep the exact request for
        // retry and disable edits until we know whether it has been accepted.
        uncertain = true;
        $("submit-record").disabled = false;
        $("submit-record").textContent = "Retry same save request";
        error("The dashboard connection was interrupted. Checking whether your attempt was saved…");
        await poll();
      }
    }
  }
  window.openRecordingForm = async (key, caseId, observation = null, trigger) => {
    if ((busy && !loading) || uncertain) {
      if (context && !dialog.open) { ++opening; openDialog(dialog, trigger); }
      else if (!context) notice("A tool run is being saved. Follow its status banner; the form will be available when recording finishes.");
      await poll();
      return false;
    }
    const captured = observation ? {
      key: observation.context.key,
      experiment: {experiment_id: observation.context.experiment_id},
      cases: [observation.context.case], extraction_test: null, chrome_visits_test: null
    } : state.key === key && state.data ? {
      key, experiment: state.data.experiment, cases: state.data.cases,
      extraction_test: state.data.extraction_test, chrome_visits_test: state.data.chrome_visits_test
    } : null;
    if (!captured || captured.key !== key || !captured.cases.some(item => item.case_id === caseId)
        || (observation && (observation.recording.experiment_key !== key || observation.recording.case_id !== caseId))) {
      notice("The selected case changed. Open its recording form again.", true);
      return false;
    }
    const operation = ++opening;
    prepared = null;
    for (const id of sourceFields) $(id).disabled = false;
    error(); form.reset(); setBusy(false); watched = null; pending = null; catalog = null;
    context = captured;
    prepared = observation ? JSON.parse(JSON.stringify(observation)) : null;
    $("record-prepared-files").hidden = !prepared;
    for (const id of ["record-export-picker", "record-normalization-field", "record-attachment-picker"]) $(id).hidden = !!prepared;
    if (captured.chrome_visits_test || captured.cases.find(c => c.case_id === caseId)?.wal_task || captured.cases.find(c => c.case_id === caseId)?.artifact_format === "sqlite-wal") $("record-normalization-field").hidden = true;
    $("record-introduction").textContent = prepared
      ? "Review the verified SQLite extraction observation and original files. Save tool run explicitly records this supervised observation; evaluation is optional."
      : "Save what happened when you tested a case in Autopsy or another tool. Your export is preserved as a copy and can be evaluated against that case’s ground truth.";
    $("record-experiment").textContent = captured.experiment.experiment_id;
    $("record-case").replaceChildren(...captured.cases.map(c => {
      const option = el("option", "", `${c.role === "control" ? "Control" : `Corrupted · severity ${c.severity}`} · ${c.case_id}`);
      option.value = c.case_id; return option;
    }));
    $("record-case").value = caseId;
    const selectedCase = captured.cases.find(c => c.case_id === caseId);
    const pair = Boolean(selectedCase?.wal_task) || selectedCase?.artifact_format === "sqlite-wal";
    const input = $("record-input");
    const artifact = el("option", "", pair ? "Database and adjacent WAL artifact pair" : "Artifact file (for example, the SQLite database)");
    artifact.value = "artifact";
    const evidence = el("option", "", "Evidence package"); evidence.value = "evidence";
    const inputOptions = [artifact, evidence];
    if (pair && !prepared) {
      const prompt = el("option", "", "Choose the input actually used"); prompt.value = "";
      inputOptions.unshift(prompt);
    }
    input.replaceChildren(...inputOptions);
    input.required = Boolean(pair && !prepared);
    input.value = pair && !prepared ? "" : "artifact";
    $("record-progress").textContent = "Review your observation, then save the attempt.";
    $("record-time-help").textContent = `Time is entered in your browser’s timezone (${Intl.DateTimeFormat().resolvedOptions().timeZone}) and saved with a timezone. Leave blank if not recorded.`;
    if (prepared) {
      const record = prepared.recording, observed = record.observation;
      $("record-input").value = record.input_kind;
      $("record-tool").value = observed.tool.name;
      $("record-version").value = observed.tool.version || "";
      $("record-settings").value = JSON.stringify(observed.tool.settings, null, 2);
      $("record-outcome").value = observed.status;
      $("record-reason").value = observed.error || "";
      $("record-notes").value = observed.notes;
      const local = new Date(observed.performed_at);
      $("record-time").value = new Date(local.getTime() - local.getTimezoneOffset() * 60000).toISOString().slice(0, 19);
      $("record-time-help").textContent = `Original recorded timestamp: ${observed.performed_at}. Its full precision is preserved when saved.`;
      $("record-prepared-files").textContent = `Verified original export: ${record.results?.name || "none (failed extraction)"}. Supporting provenance: ${record.attachments.map(file => file.name).join(", ")}. Source-bound fields and files are locked; review evaluator settings below or choose Save without a score.`;
    }
    if (!dialog.open) openDialog(dialog, trigger);
    loading = true; setBusy(true);
    try {
      const options = await api("/api/recording-options");
      if (operation !== opening || !dialog.open) return false;
      catalog = options;
      $("record-evaluator").replaceChildren(el("option", "", "Save without a score"));
      $("record-evaluator").firstChild.value = "";
      catalog.evaluators.forEach(plugin => {
        const option = el("option", "", `${plugin.name} · ${plugin.version}`); option.value = plugin.name; $("record-evaluator").append(option);
      });
      // Use the captured case context even if dashboard navigation changes.
      $("record-evaluator").value = prepared ? (prepared.recording.evaluator?.name || "") : (captured.cases.find(c => c.case_id === caseId)?.wal_task?.evaluator || captured.chrome_visits_test?.evaluator || captured.extraction_test?.evaluator || "");
      $("record-options").value = JSON.stringify(prepared?.recording.evaluator?.options || {}, null, 2);
      $("record-destination").textContent = `${catalog.results_dir} / ${captured.experiment.experiment_id} / runs / <run ID>`;
      inputPreview(); outcomeChoice();
      return true;
    } catch (failure) { if (operation === opening && dialog.open) error(failure.message); return false; }
    finally { if (operation === opening) { loading = false; setBusy(false); } }
  };
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (uncertain && pending) { error(); await send(pending); return; }
    if (busy || !form.reportValidity()) return;
    error();
    const view = {opening, revision: state.revision, dialog: window.dashboardDialogs?.revision, prepared: Boolean(prepared)};
    try {
      if (!catalog || !context) throw new Error("Close and reopen the form to load the available evaluators.");
      setBusy(true);
      if (prepared) {
        const verified = await api("/api/prepare-extraction-recording", {request_id: prepared.request_id});
        if (verified.identity !== prepared.identity || verified.request_id !== prepared.request_id)
          throw new Error("The prepared extraction identity changed. Close this form and review the extraction again.");
      }
      const payload = await submission();
      submittedView = {...view, requestId: payload.request_id};
      await send(payload);
    } catch (failure) { setBusy(false); error(failure.message); }
  });
  $("record-options-file").addEventListener("change", async event => {
    const file = event.target.files[0];
    if (!file) return;
    try {
      if (file.size > 65536) throw new Error("Choose an evaluator options file no larger than 64 KiB.");
      const operation = opening, contents = await file.text();
      if (operation !== opening || !dialog.open) return;
      $("record-options").value = JSON.stringify(objectJSON(contents.replace(/^\uFEFF/, ""), "Evaluator options"), null, 2);
      error();
    } catch (failure) { error(failure.message); }
  });
  $("record-evaluator").addEventListener("change", () => {
    const original = prepared?.recording.evaluator;
    $("record-options").value = JSON.stringify(original && $("record-evaluator").value === original.name ? original.options : {}, null, 2);
    $("record-options-file").value = ""; evaluationChoice();
  });
  $("record-outcome").addEventListener("change", outcomeChoice);
  $("record-case").addEventListener("change", inputPreview);
  $("record-input").addEventListener("change", inputPreview);
  $("close-record").addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => {
    if (dialog.open) return;
    ++opening;
    if (loading) { loading = false; setBusy(false); }
  });
  poll();
})();
