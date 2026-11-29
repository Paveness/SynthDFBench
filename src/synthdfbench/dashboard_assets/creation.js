"use strict";
// The form submits a recipe; the Python experiment runner owns generation.
(() => {
  let catalog = null, latest = null, timer = null, pending = false;
  let submission = null, fingerprint = null, shownJob = null, watchedRequest = null, formRevision = 0;
  let submittedView = null;
  const optionReaders = {}, selectors = {};
  const form = $("creation-form"), dialog = $("create-dialog");
  const extraction = () => $("new-test-kind").value === "extraction";
  function showMode() {
    for (const id of ["recipe-section", "severity-section"]) {
      $(id).hidden = extraction(); $(id).disabled = extraction();
    }
    $("new-seed").disabled = extraction();
    $("extraction-help").hidden = !extraction();
    $("seed-help").textContent = extraction() ? "This fixture always contains the same 12 declared rows. Its seed is recorded but does not change the data." : "Keeps the starting data reproducible. Every case uses this seed. Change it to generate a different starting dataset.";
  }
  const kinds = {generator: "Artifact generator", mutator: "Corruption method", image_builder: "Evidence package builder"};
  const builderLabels = new Map([["zip-bundle", "ZIP bundle"]]);
  const recipeLabels = {
    generator: artifactGeneratorLabel,
    mutator: corruptionMethodLabel,
    image_builder: name => `${builderLabels.get(name) ?? name} (${name})`
  };
  const help = {
    "sqlite-demo": "Creates a demo visits table and its ground truth. This is a synthetic schema, not a real Chrome History profile.",
    "sqlite-chrome-wal": "Creates a Chrome-style database and adjacent WAL with distinct committed title updates. Default: 20 URL rows and 10 transactions; transactions cannot exceed records.",
    "sqlite-wal-tail-truncate": "Use with Chrome URL database + WAL. Removes the requested fraction of complete latest WAL transactions, rounded down. Try 0.5 with 10 transactions; values too small to remove one are rejected.",
    "sqlite-chrome-wal-damage": "Creates a database and WAL pair with title updates or mixed transactions. Use this fixture for WAL transaction truncation, a partial final frame or overwritten page data. Ground truth records the original fully committed state.",
    "member3-database-truncation": "Removes whole pages from the end of the database. Severity selects a fraction of the pages after the first, rounded down.",
    "member3-partial-page-overwrite": "Overwrites 64 bytes on each selected Chrome history table page. Severity selects a fraction of eligible pages, rounded down.",
    "member3-wal-tail-truncation": "Use with WAL damage fixtures. Removes a fraction of latest complete transactions, rounded down. The main database stays unchanged; severity is not a record-loss percentage.",
    "member3-wal-partial-frame": "Use with WAL damage fixtures. Removes a fraction of removable bytes in the final frame, rounded down, leaving at least one byte. Earlier committed transactions can remain readable.",
    "member3-wal-payload-overwrite": "Use with WAL damage fixtures. Writes 64 zero bytes in a fraction of eligible historical frames, rounded down. Preserve leaves checksums unchanged; recompute makes controlled checksum-valid corruption. Severity does not predict lost records.",
    "sqlite-chrome-downloads": "Creates a Chrome-style History file with downloads and redirect URL chains: completed, cancelled and interrupted downloads with Windows target paths. The records option counts downloads.",
    "sqlite-android-sms": "Creates an Android mmssms.db with sms, threads and canonical_addresses tables. Inbox and sent messages, service senders and text with commas, quotes and emoji. The records option counts messages; contacts sets the number of conversation partners.",
    "sqlite-chrome-visits": "Creates Chrome-style URL rows and individual visits, with separate pre-mutation visit ground truth. The records option counts URLs; each URL has a variable number of visits.",
    "zip-bundle": "Packages each case into a ZIP container. This is not a raw disk image or E01 file.",
    "sqlite-demo-title-bitflip": "Changes one bit in a title for a seeded fraction of records, rounded up. Severity 0.2 changes 20% of titles; all rows remain readable. This is a field-value comparison exercise.",
    "sqlite-tail-truncate": "Removes a fraction of SQLite pages after page 1, rounded up. Severity is a page-loss setting, not a record-loss percentage. The database may become unreadable and a forensic tool may fail to export."
  };
  function error(message) { $("create-error").hidden = !message; $("create-error").textContent = message; }
  function busy(value) {
    pending = value;
    $("creation-fields").disabled = value;
    $("submit-creation").disabled = value;
    $("submit-creation").textContent = value ? "Generating…" : "Generate experiment";
  }
  function levels() {
    const parts = $("new-severities").value.split(",").map(s => s.trim());
    if (!parts.length || parts.length > catalog.max_severities || parts.some(s => !/^(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(s))) throw new Error("Enter 1–20 comma-separated corruption levels, such as 0.1, 0.2, 0.4.");
    const values = parts.map(Number);
    if (values.some(v => !Number.isFinite(v) || v <= 0 || v > 1)) throw new Error("Corrupted severities must be greater than 0 and at most 1. You do not need to enter control 0.");
    if (new Set(values).size !== values.length) throw new Error("Use each corruption level once; duplicate levels are not allowed.");
    return values.sort((a, b) => a - b);
  }
  function preview() {
    if (!catalog) return;
    showMode();
    try { const values = extraction() ? [] : levels(); $("creation-summary").textContent = extraction() ? "1 clean extraction case: extraction.sqlite, table extraction_records, 12 known rows. Expected: TP 12, FP 0, FN 0 and F1 1.00 if every value is exported correctly." : `${values.length + 1} cases: 1 unchanged control + ${values.length} corrupted variant${values.length === 1 ? "" : "s"} at ${values.join(", ")}.`; }
    catch (err) { $("creation-summary").textContent = err.message; }
    $("creation-destination").textContent = `${catalog.experiments_dir} / ${$("new-experiment-id").value.trim() || "<automatic experiment ID>"}`;
    $("mutation-help").textContent = help[selectors.mutator.value] || "Severity follows this plugin’s definition. It must support an unchanged control at severity 0; compatible inputs are checked by the generator.";
  }
  function schemaInputs(kind, plugin, target, initial) {
    target.replaceChildren();
    const schema = plugin.options_schema, properties = schema.properties || {};
    const simple = !schema.$ref && !schema.anyOf && !schema.oneOf && !schema.allOf && !schema.patternProperties
      && Object.values(properties).every(p => !p.$ref && !p.anyOf && !p.oneOf && !p.allOf && ["integer", "number", "string", "boolean"].includes(p.type));
    if (!simple || (Object.keys(properties).length === 0 && schema.additionalProperties !== false)) {
      const field = el("textarea"); field.rows = 4; field.id = `${kind}-options-json`;
      field.value = JSON.stringify(initial, null, 2);
      const label = el("label", "", "Plugin options (JSON)"); label.htmlFor = field.id;
      target.append(label, field, el("small", "", "This plugin has structured options. Enter a JSON object; Python validates it against the plugin’s schema."));
      const schemaDetail = add(el("details"), el("summary", "", "Option schema"), el("pre", "", JSON.stringify(schema, null, 2))); target.append(schemaDetail);
      optionReaders[kind] = () => { const value = JSON.parse(field.value); if (!value || Array.isArray(value) || typeof value !== "object") throw new Error("Plugin options must be a JSON object."); return value; }; return;
    }
    const inputs = [];
    Object.entries(properties).forEach(([name, property]) => {
      const field = property.enum ? el("select") : el("input"); field.id = `${kind}-option-${name}`;
      const value = initial[name] ?? property.default;
      if (property.enum) property.enum.forEach(v => { const option = el("option", "", v); option.value = String(v); field.append(option); });
      else if (property.type === "boolean") field.type = "checkbox";
      else if (property.type === "integer" || property.type === "number") {
        field.type = "number"; field.step = property.type === "integer" ? "1" : "any";
        if (property.minimum !== undefined) field.min = property.minimum;
        if (property.maximum !== undefined) field.max = property.maximum;
      } else field.type = "text";
      if (property.type === "boolean") field.checked = Boolean(value);
      else if (value !== undefined) field.value = String(value);
      field.required = schema.required?.includes(name) || name === "records";
      const visitURLs = kind === "generator" && plugin.name === "sqlite-chrome-visits";
      const walDamage = kind === "generator" && plugin.name === "sqlite-chrome-wal-damage";
      const label = el("label", "", name === "records" ? (walDamage ? "Initial URL rows" : visitURLs ? "Number of URL rows" : "Number of records") : (property.title || readable(name))); label.htmlFor = field.id;
      const wrapper = add(el("div", "form-field"), label, field);
      if (name === "records") wrapper.append(el("small", "", walDamage ? "Mixed transactions need at least transactions × (updates per transaction + 1) starting URLs. Each insertion balances one deletion, so the final URL count stays the same." : visitURLs ? "Number of URLs in the original dataset; the number of individual visits varies. Every case starts from the same dataset." : "Records in the original dataset. Every control and corrupted case starts from this same dataset."));
      else if (property.description) wrapper.append(el("small", "", property.description));
      target.append(wrapper); inputs.push({name, property, field});
    });
    if (!inputs.length) target.append(el("small", "", "No additional options needed."));
    optionReaders[kind] = () => Object.fromEntries(inputs.filter(({field, property}) => property.type === "boolean" || field.value !== "").map(({name, property, field}) => {
      const value = property.type === "boolean" ? field.checked : ["integer", "number"].includes(property.type) ? Number(field.value) : field.value;
      if (property.type === "integer" && !Number.isSafeInteger(value)) throw new Error(`${name} must be a whole number that the browser can represent exactly.`);
      return [name, value];
    }));
  }
  function renderRecipes() {
    $("recipe-fields").replaceChildren();
    Object.entries(kinds).forEach(([kind, title]) => {
      const card = el("div", "recipe-card form-field"), select = el("select"); select.id = `new-${kind}`;
      const label = el("label", "", title); label.htmlFor = select.id;
      catalog.plugins[kind].forEach(plugin => {
        const option = el("option", "", recipeLabels[kind](plugin.name));
        option.value = plugin.name;
        select.append(option);
      });
      const preferred = catalog.defaults[kind];
      select.value = catalog.plugins[kind].some(p => p.name === preferred.name) ? preferred.name : catalog.plugins[kind][0]?.name || "";
      const description = el("small"), options = el("div", "plugin-options");
      const output = kind === "generator" ? el("small") : null;
      card.append(label);
      if (output) {
        output.id = "generator-output";
        output.setAttribute("aria-live", "polite");
        select.setAttribute("aria-describedby", output.id);
        card.append(output);
      }
      selectors[kind] = select; card.append(select, description, options); $("recipe-fields").append(card);
      function update(initial = {}) {
        const plugin = catalog.plugins[kind].find(p => p.name === select.value);
        if (!plugin) { error(`No ${title.toLowerCase()} is registered.`); return; }
        if (output) {
          output.textContent = artifactGenerators.get(plugin.name)?.output ?? "";
          output.hidden = !output.textContent;
        }
        description.textContent = help[plugin.name] || `Plugin version ${plugin.version}.`;
        schemaInputs(kind, plugin, options, initial);
      }
      update(select.value === preferred.name ? preferred.options : {});
      select.addEventListener("change", () => { update(); preview(); });
    });
  }
  async function openForm(event) {
    const trigger = event?.currentTarget || $("create-button");
    const revision = ++formRevision;
    error(""); $("create-button").disabled = true;
    try {
      catalog = await api("/api/creation-options");
      if (revision !== formRevision) return;
      if (!Object.keys(kinds).every(kind => catalog.plugins[kind].length)) throw new Error("Register a generator, corruption mutator and image builder before creating an experiment.");
      if (!dialog.dataset.ready) {
        $("new-seed").value = catalog.defaults.seed;
        $("new-severities").value = catalog.defaults.severities.join(", ");
        renderRecipes(); dialog.dataset.ready = "true";
      }
      preview();
      const active = latest?.status === "running" ? latest : null;
      if (active || !pending) watchedRequest = active?.request_id ?? null;
      busy(pending || Boolean(active));
      $("create-progress").textContent = active?.message ||
        (pending ? "Submitting your recipe…" : "Review your recipe, then generate the cases.");
      window.dashboardDialogs.open(dialog, trigger);
    } catch (err) { notice(err.message, true); }
    finally { $("create-button").disabled = false; }
  }
  function showJob(job) {
    latest = job;
    const banner = $("creation-status"); banner.hidden = !job;
    if (!job) return;
    banner.className = `banner creation-job ${job.status === "failed" ? "error" : ""}`;
    banner.replaceChildren(add(el("div"), el("strong", "", job.experiment_id), el("span", "", job.message)));
    if (job.status === "running") banner.prepend(el("span", "spinner"));
    if (job.status === "succeeded") banner.append(button("Open experiment", () => openCreated(job)));
    if (job.status === "failed") banner.append(button("Edit recipe", openForm));
    if (dialog.open && job.status === "running") watchedRequest = job.request_id;
    if (dialog.open && job.request_id === watchedRequest) {
      busy(job.status === "running"); $("create-progress").textContent = job.message;
      if (job.status === "failed") error(job.message);
      else if (job.request_id === submission) error("");
    }
  }
  async function openCreated(job) {
    // Discovery refreshes the sidebar before opening the server-selected result.
    $("search").value = ""; state.key = job.key; state.caseId = null; state.group = "all";
    if (dialog.open) dialog.close();
    await refresh();
  }
  async function poll() {
    clearTimeout(timer);
    try {
      const job = await api("/api/creation"); showJob(job);
      if (job?.status === "running") timer = setTimeout(poll, 1200);
      else if (job && shownJob !== job.request_id) {
        shownJob = job.request_id;
        const watching = watchedRequest === job.request_id;
        if (watching) busy(false);
        if (job.status === "succeeded") {
          if (dialog.open && watching && submittedView?.requestId === job.request_id &&
              submittedView.opening === formRevision && submittedView.navigation === state.revision &&
              submittedView.dialog === window.dashboardDialogs.revision) {
            await openCreated(job);
          } else {
            state.catalog = await api("/api/experiments");
            renderNavigation();
          }
        }
        if (job.request_id === submission) { submission = null; fingerprint = null; }
        if (watching) watchedRequest = null;
      }
    } catch (err) {
      // Do not infer failure or resubmit when the connection is uncertain.
      $("creation-status").hidden = false; $("creation-status").className = "banner warning";
      $("creation-status").textContent = `Cannot check generation status. Keep this page open to reconnect. ${err.message}`;
      timer = setTimeout(poll, 4000);
    }
  }
  form.addEventListener("input", () => {
    if (!pending) { error(""); $("create-progress").textContent = "Review your recipe, then generate the cases."; }
    preview();
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault(); if (pending) return; error(""); watchedRequest = null;
    try {
      const seed = extraction() ? "12345" : $("new-seed").value.trim();
      if (!/^\d{1,19}$/.test(seed) || BigInt(seed) > BigInt(catalog.max_seed)) throw new Error(`Seed must be a whole number between 0 and ${catalog.max_seed}.`);
      const id = $("new-experiment-id").value.trim();
      const payload = {experiment_id: id || null, seed, mode: extraction() ? "extraction" : "corruption", severities: extraction() ? [] : levels()};
      if (extraction()) Object.assign(payload, {generator: {name: "sqlite-extraction-fixture"}, mutator: {name: "noop"}, image_builder: {name: "zip-bundle"}});
      else Object.keys(kinds).forEach(kind => { payload[kind] = {name: selectors[kind].value, options: optionReaders[kind]()}; });
      const signature = JSON.stringify(payload);
      if (!submission || fingerprint !== signature) { submission = crypto.randomUUID(); fingerprint = signature; }
      watchedRequest = submission;
      submittedView = {requestId: submission, opening: formRevision,
        navigation: state.revision, dialog: window.dashboardDialogs.revision};
      busy(true); $("create-progress").textContent = "Submitting your recipe…";
      const job = await api("/api/create-experiment", {...payload, request_id: submission});
      showJob(job); shownJob = null; poll();
    } catch (err) {
      busy(false); error(err.message);
      $("create-progress").textContent = "Check the message above before retrying.";
      await poll(); // A lost response may still have started the background job.
    }
  });
  $("close-create").addEventListener("click", () => dialog.close());
  $("new-test-kind").addEventListener("change", preview);
  $("create-button").addEventListener("click", openForm);
  $("refresh-button").addEventListener("click", poll);
  poll(); // Resume observing a running job after a page reload.
})();
