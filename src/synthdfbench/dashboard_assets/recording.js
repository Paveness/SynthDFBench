/* Forms collect observations; the server's existing services own scoring. */
(() => {
  let catalog = null, context = null, busy = false, watched = null, pending = null;
  let uncertain = false, timer = null;
  const completed = new Set();
  const form = $("record-form"), dialog = $("record-dialog");
  const help = {
    "sqlite-extraction-csv": "Fixed SQLITE-ACTIVE-ROWS-001 test. Export the complete extraction_records table as UTF-8 CSV. Checks every field, significant spaces and leading-zero IDs; no options needed.",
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
  }
  function inputPreview() {
    const c = context?.cases.find(item => item.case_id === $("record-case").value);
    $("record-input-path").textContent = c ? ($("record-input").value === "artifact" ? c.artifact_file : c.evidence_file) : "";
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
    return {request_id: crypto.randomUUID(), experiment_key: context.key,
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
  async function viewCase(job) {
    state.group = "all";
    state.caseId = job.case_id;
    await selectExperiment(job.key);
    state.caseId = job.case_id;
    if (state.data) renderExperiment();
  }
  async function showJob(job) {
    if (!job) return;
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
        } else if (!completed.has(job.request_id)) {
          dialog.close();
          await viewCase(job);
        }
      }
    }
    if (job.status === "succeeded") banner.append(button("View recorded case", () => viewCase(job)));
    if (job.status !== "running") completed.add(job.request_id);
  }
  async function poll() {
    clearTimeout(timer);
    try {
      const job = await api(`/api/recording${watched ? `?request_id=${encodeURIComponent(watched)}` : ""}`);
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
      pending = null;
      uncertain = false;
      await showJob(job);
    } catch (failure) {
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
  window.openRecordingForm = async (key, caseId) => {
    if (busy || uncertain) {
      if (context && !dialog.open) dialog.showModal();
      else if (!context) notice("A tool run is being saved. Follow its status banner; the form will be available when recording finishes.");
      await poll();
      return;
    }
    error(); form.reset(); setBusy(false); watched = null; pending = null; catalog = null;
    context = {key, experiment: state.data.experiment, cases: state.data.cases};
    $("record-experiment").textContent = context.experiment.experiment_id;
    $("record-case").replaceChildren(...context.cases.map(c => {
      const option = el("option", "", `${c.role === "control" ? "Control" : `Corrupted · severity ${c.severity}`} · ${c.case_id}`);
      option.value = c.case_id; return option;
    }));
    $("record-case").value = caseId;
    $("record-progress").textContent = "Review your observation, then save the attempt.";
    $("record-time-help").textContent = `Time is entered in your browser’s timezone (${Intl.DateTimeFormat().resolvedOptions().timeZone}) and saved with a timezone. Leave blank if not recorded.`;
    dialog.showModal();
    setBusy(true);
    try {
      catalog = await api("/api/recording-options");
      $("record-evaluator").replaceChildren(el("option", "", "Save without a score"));
      $("record-evaluator").firstChild.value = "";
      catalog.evaluators.forEach(plugin => {
        const option = el("option", "", `${plugin.name} · ${plugin.version}`); option.value = plugin.name; $("record-evaluator").append(option);
      });
      // The verified fixed test declares its evaluator. Tool names and filenames
      // are never used to guess a scoring policy.
      $("record-evaluator").value = state.data.extraction_test?.evaluator || "";
      $("record-destination").textContent = `${catalog.results_dir} / ${context.experiment.experiment_id} / runs / <run ID>`;
      inputPreview(); outcomeChoice();
    } catch (failure) { error(failure.message); }
    finally { setBusy(false); }
  };
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (uncertain && pending) { error(); await send(pending); return; }
    if (busy || !form.reportValidity()) return;
    error();
    try {
      if (!catalog || !context) throw new Error("Close and reopen the form to load the available evaluators.");
      setBusy(true);
      const payload = await submission();
      await send(payload);
    } catch (failure) { setBusy(false); error(failure.message); }
  });
  $("record-options-file").addEventListener("change", async event => {
    const file = event.target.files[0];
    if (!file) return;
    try {
      if (file.size > 65536) throw new Error("Choose an evaluator options file no larger than 64 KiB.");
      $("record-options").value = JSON.stringify(objectJSON((await file.text()).replace(/^\uFEFF/, ""), "Evaluator options"), null, 2);
      error();
    } catch (failure) { error(failure.message); }
  });
  $("record-evaluator").addEventListener("change", () => { $("record-options").value = "{}"; $("record-options-file").value = ""; evaluationChoice(); });
  $("record-outcome").addEventListener("change", outcomeChoice);
  $("record-case").addEventListener("change", inputPreview);
  $("record-input").addEventListener("change", inputPreview);
  $("close-record").addEventListener("click", () => dialog.close());
  poll();
})();
