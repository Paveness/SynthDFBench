// Bounded DOM harness for the actual dashboard scripts. Python supplies the
// validated report; no native examiner or browser dependency is required.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { randomUUID } = require("node:crypto");

const [assets, scenario] = process.argv.slice(2);
const fixture = JSON.parse(fs.readFileSync(0, "utf8"));
const key = fixture.view?.experiment.experiment_id || "EXP-MEANING";
const control = `CASE-${key.slice(4)}-CONTROL`, variant = `CASE-${key.slice(4)}-M001`;
const otherKey = "EXP-OTHER", otherCase = "CASE-OTHER-CONTROL";
const target = "RUN-DIFFERENCES";
const settle = () => new Promise(resolve => setImmediate(resolve));
const workflowDialog = ["report", "robustness", "record", "extraction"].find(name => scenario === name + "-backdrop");
const reportViewer = ["report", "robustness"].find(name => scenario === name + "-viewer");
const exerciseWorkflows = Boolean(workflowDialog || reportViewer) || ["extraction-background", "exact-seeds"].includes(scenario);
const savedReport = {key: "REPORT-FIXTURE", report_id: "REPORT-FIXTURE", status: "current"};
const savedCombined = {key: "ROBUSTNESS-FIXTURE", report_id: "ROBUSTNESS-FIXTURE", status: "current"};

class Element {
  constructor(tag = "div", id = "") {
    this.tagName = tag.toUpperCase();
    this.id = id;
    this.value = this.className = this._text = "";
    this.attributes = new Map();
    this.children = [];
    this.events = {};
    this.dataset = {};
    this.files = [];
    this.hidden = this.disabled = this.open = false;
  }
  get textContent() { return [this._text, ...this.children.map(child => child.textContent)].join(" ").trim(); }
  set textContent(text) {
    this._text = String(text);
    for (const child of this.children) child.parentElement = null;
    this.children = [];
  }
  get firstChild() { return this.children[0]; }
  get isConnected() { return this.attached || !!this.parentElement?.isConnected; }
  setAttribute(name, value) { this.attributes.set(name, String(value)); }
  getAttribute(name) { return this.attributes.get(name) ?? null; }
  append(...children) {
    for (const child of children) { child.parentElement = this; this.children.push(child); }
  }
  prepend(...children) {
    for (const child of children) child.parentElement = this;
    this.children.unshift(...children);
  }
  replaceChildren(...children) { this.textContent = ""; this.append(...children); }
  replaceWith(node) {
    if (!this.parentElement) return;
    node.parentElement = this.parentElement;
    node.parentElement.children[node.parentElement.children.indexOf(this)] = node;
    this.parentElement = null;
  }
  *descendants() {
    for (const child of this.children) { yield child; yield* child.descendants(); }
  }
  querySelectorAll(selector) {
    const predicate = selector.startsWith(".") ? n => n.className.split(" ").includes(selector.slice(1))
      : selector.startsWith("#") ? n => n.id === selector.slice(1)
      : selector === "input:checked" ? n => n.tagName === "INPUT" && n.checked
      : n => n.tagName === selector.toUpperCase();
    return [...this.descendants()].filter(predicate);
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  contains(node) { return this === node || [...this.descendants()].includes(node); }
  closest(selector) {
    if (selector === "dialog" && this.tagName === "DIALOG") return this;
    return this.parentElement?.closest(selector) || null;
  }
  addEventListener(name, callback) { (this.events[name] ||= []).push(callback); }
  async fire(name, init = {}) {
    const event = { button: 0, isPrimary: true, pointerId: 1, pointerType: "mouse", target: this,
      currentTarget: this, preventDefault() { this.defaultPrevented = true; }, ...init };
    for (const callback of this.events[name] || []) await callback(event);
    return event;
  }
  getBoundingClientRect() { return {left: 100, right: 500, top: 80, bottom: 420, width: 400, height: 340}; }
  reportValidity() { return true; }
  reset() {}
  showModal() { this.open = true; }
  close() { this.open = false; void this.fire("close"); }
  focus() { this.focused = true; }
  scrollIntoView() { this.scrolled = true; }
}

function setup() {
  const nodes = new Map(), calls = [];
  function get(id) {
    const rendered = [...(nodes.get("content")?.descendants() || [])].find(node => node.id === id);
    if (rendered) return rendered;
    if (!nodes.has(id)) {
      const node = new Element(id === "modal" || id.endsWith("-dialog") ? "dialog" : "div", id);
      node.attached = true;
      nodes.set(id, node);
    }
    return nodes.get(id);
  }
  const plugin = name => ({name, version: "1.0.0", options_schema: {additionalProperties: false}});
  const recipe = Object.fromEntries(Object.entries({generator: "sqlite-demo", mutator: "sqlite-demo-title-bitflip",
    image_builder: "zip-bundle"}).map(([kind, name]) => [kind, plugin(name)]));
  const creation = {plugins: Object.fromEntries(Object.entries(recipe).map(([kind, value]) => [kind, [value]])),
    defaults: {...recipe, seed: "12345", severities: [.25]}, experiments_dir: "scratch/experiments",
    max_seed: "9223372036854775807", max_severities: 20};
  const recording = {evaluators: [plugin("generic-csv")], results_dir: "scratch/results",
    max_attachments: 5, max_upload_bytes: 10485760};
  const extractionMethod = {name: "Synthetic fixture reader", version: "1", table: "urls", scope: "Fixture rows"};
  const timers = new Map(), recordingReplies = [];
  let saved = null, releaseView = null, extraction = null, timerId = 0;
  const lateView = new Promise(resolve => { releaseView = resolve; });
  const catalog = fixture.catalog ? {...fixture.catalog, experiments: [...fixture.catalog.experiments,
    {key: otherKey, experiment_id: otherKey, case_count: 1}]} : {
    experiments: [], project_dir: "scratch", experiments_dir: "scratch/experiments",
  };
  const document = new Element("document");
  document.body = new Element("body");
  document.activeElement = document.body;
  document.getElementById = get;
  document.createElement = tag => new Element(tag);
  document.createTextNode = text => Object.assign(new Element("#text"), {textContent: text});
  document.querySelector = selector => selector === "dialog[open]" ?
    [...nodes.values()].find(node => node.tagName === "DIALOG" && node.open) : get("content").querySelector(selector);
  const sandbox = {document, Node: Element, console, location: {hash: "", pathname: "/"}, history: {},
    sessionStorage: {getItem: () => null}, crypto: {randomUUID},
    setTimeout: callback => { const id = ++timerId; timers.set(id, callback); return id; },
    clearTimeout: id => timers.delete(id), requestAnimationFrame: callback => setImmediate(callback),
    btoa: text => Buffer.from(text, "binary").toString("base64"),
    fetch: async (url, options = {}) => {
      const request = new URL(url, "http://localhost"), body = options.body ? JSON.parse(options.body) : null;
      calls.push({url: request, body});
      const routes = {
        "/api/experiments": () => catalog,
        "/api/experiment": () => {
          const selected = request.searchParams.get("key");
          if (selected === otherKey) return {...fixture.view, experiment: {...fixture.view.experiment, experiment_id: otherKey},
            cases: [{...fixture.view.cases[0], case_id: otherCase}], report: null};
          assert.equal(selected, key);
          if (saved && scenario === "late-verification") return lateView;
          if (saved && scenario === "unavailable-verification") return {...fixture.view, report: null, run_error: "Synthetic verification unavailable"};
          return reportViewer === "report" ? {...fixture.view, saved_reports: [savedReport]} : fixture.view;
        },
        "/api/creation": () => null,
        "/api/creation-options": () => creation,
        "/api/recording": () => saved,
        "/api/recording-options": () => recordingReplies.shift() ?? recording,
        "/api/reporting": () => null,
        "/api/report": () => ({...fixture.view.report, report_id: savedReport.report_id}),
        "/api/report-options": () => ({
          key, experiment_id: key, mode: "corruption", case_count: 2, tools: [], output_directory: "scratch/reports",
          cases: [{case_id: control, role: "control", severity: 0, attempts: 1, scored: 1},
            {case_id: variant, role: "corrupted", severity: .25, attempts: 1, scored: 1}],
        }),
        "/api/robustness-reporting": () => null,
        "/api/robustness-options": () => fixture.options ?? ({
          tools: [], output_directory: "scratch/robustness",
          experiments: [key, otherKey].map((id, index) => ({key: id, experiment_id: id,
            seed: index + 1, case_count: 2, attempts: 2, scored: 2, tools: []})),
        }),
        "/api/robustness-reports": () => fixture.combined_list ?? ({reports: reportViewer === "robustness" ? [savedCombined] : []}),
        "/api/robustness-report": () => fixture.combined ?? ({
          report: {...savedCombined, sources: [], summaries: [], interpretation: ["Synthetic saved results"]},
          counts: {experiments: 2, unique_cases: 2, recordings: 2, scored: 2, successful: 2,
            seeds: [1, 2], partial: 0, failed: 0, unscored: 0, missing: 0},
          status_message: "Synthetic saved combined report",
        }),
        "/api/extraction-options": () => ({
          eligible: true, experiment_id: key, case_id: request.searchParams.get("case_id"),
          input: {path: "scratch/history.sqlite", sha256: "synthetic"}, output_directory: "scratch/extractions",
          method: extractionMethod, timeout_seconds: 30, max_timeout_seconds: 300,
        }),
        "/api/extraction": () => extraction,
        "/api/run-sqlite-extraction": () => {
          assert.equal(body.experiment_key, key);
          assert.equal(body.case_id, variant);
          extraction = {key, case_id: variant, request_id: body.request_id, attempt_id: "EXTRACT-FIXTURE",
            status: "running", message: "Synthetic extraction in progress"};
          return extraction;
        },
        "/api/prepare-extraction-recording": () => ({request_id: body.request_id, identity: "fixture-bound"}),
        "/api/record-run": () => {
          assert.equal(body.experiment_key, key);
          assert.equal(body.case_id, variant);
          assert.equal(body.run_id, target);
          saved = {key, case_id: variant, run_id: target, request_id: body.request_id, status: "succeeded", message: "Saved fixture"};
          return saved;
        },
      };
      assert.ok(routes[request.pathname], `Unexpected dashboard request ${request.pathname}`);
      return {ok: true, json: async () => routes[request.pathname]()};
    }};
  sandbox.window = sandbox;
  const context = vm.createContext(sandbox);
  const html = fs.readFileSync(path.join(assets, "index.html"), "utf8");
  for (const [, asset] of html.matchAll(/<script\s+[^>]*src="\/?([^"/]+\.js)"/g)) {
    if (!exerciseWorkflows && ["reporting.js", "robustness.js", "extraction.js"].includes(asset)) continue;
    vm.runInContext(fs.readFileSync(path.join(assets, asset), "utf8"), context, {filename: asset});
  }
  async function finishExtraction() {
    assert.equal(extraction?.status, "running");
    extraction = {...extraction, status: "succeeded", extraction_status: "success", row_count: 8, csv_available: true,
      errors: [], message: "Synthetic extraction completed"};
    const polls = [...timers.values()];
    assert.ok(polls.length, "Background extraction should retain status polling");
    timers.clear();
    for (const poll of polls) await poll();
  }
  return {get, context, calls, finishExtraction, recording, recordingReplies,
    release: () => releaseView(fixture.view)};
}

function find(node, predicate) { return [node, ...node.descendants()].find(predicate); }
function caption(node, text) { return find(node, child => child.textContent === text); }
function card(h, id) {
  const entry = find(h.get("content"), node => node.tagName === "ARTICLE" && caption(node, id));
  assert.ok(entry, `Saved attempt ${id} should be visible`);
  return entry;
}
function meaning(node) {
  const section = node.querySelector(".run-meaning");
  const heading = caption(node, "What this run means");
  assert.ok(heading, `Missing run explanation from ${node.textContent}`);
  return (section || heading.parentElement).textContent;
}
function selectCase(h, id) {
  const button = find(h.get("content"), node => node.getAttribute("aria-label") === `Inspect ${id}`);
  assert.ok(button, `Case selector for ${id}`);
  return button.fire("click");
}

function repeatedKeyRows(text) {
  assert.match(text, /rows (?:sharing a|with a repeated) (?:record )?key\W+1\b/i);
  assert.doesNotMatch(text, /\bduplicate export rows\b/i);
}

async function verifySavedMeanings(h) {
  await selectCase(h, variant);
  const text = meaning(card(h, target));
  assert.match(text, /(?:6\s+(?:of|exact|match|expected)|matched\s+6)/i);
  assert.match(text, /\b8 expected records\b/);
  assert.match(text, /\b9 export rows evaluated\b/);
  assert.match(text, /\bRUN-CONTROL\b/);
  assert.match(text, /(?:lower|below|−0\.29|-0\.29)/i);
  assert.match(text, /absent\W+1\b/i);
  assert.match(text, /unexpected keys\W+1\b/i);
  assert.match(text, /different field values\W+2\b/i);
  repeatedKeyRows(text);
  assert.ok(text.includes(`ID ${fixture.missing}`), "Example of a genuinely absent identity");
  assert.ok(text.includes(`ID ${fixture.changed} differs in`), "Example of a present but mismatched identity");
  assert.ok(text.includes("unknown-test-key"), "Example of an unexpected key");
  assert.match(text, /title/);

  assert.match(meaning(card(h, "RUN-NO-CONTROL")), /no\s+(?:compatible|matching|comparable|scored)/i);
  assert.match(meaning(card(h, "RUN-NO-METADATA")), /metadata|version|settings/i);
  assert.match(meaning(card(h, "RUN-AMBIGUOUS")), /(?:more than one|multiple|ambiguous|several)/i);

  const failed = meaning(card(h, "RUN-FAILED"));
  assert.match(failed, /fail/i);
  assert.match(failed, /Synthetic read error/);
  assert.doesNotMatch(failed, /F1\s*(?:=|:)\s*0/);
  assert.match(meaning(card(h, "RUN-UNSCORED")), /without a score|not scored|no (?:evaluation|score)|unscored/i);
  const empty = meaning(card(h, "RUN-EMPTY-PARTIAL"));
  assert.match(empty, /partial|limitation/i);
  assert.match(empty, /Synthetic header-only output/);
  assert.match(empty, /\b0\b/);
  assert.doesNotMatch(empty, /no (?:score|usable export)/i);
  const legacy = meaning(card(h, "RUN-LEGACY"));
  assert.match(legacy, /\b2 expected records did not match\b/i);
  assert.match(legacy, /\b2 output rows were not counted as matches\b/i);
  assert.doesNotMatch(legacy, /\b(?:absent|missing) (?:record|ID|key)s?:? \d/i);
  const keyOnly = meaning(card(h, "RUN-KEY-ONLY-NO-SAMPLES"));
  assert.match(keyOnly, /(?:only|identifier|key)/i);
  assert.doesNotMatch(keyOnly, /unknown-test-key/);

  await selectCase(h, control);
  assert.match(meaning(card(h, "RUN-CONTROL")), /control|unchanged/i);
  await selectCase(h, variant);
  assert.equal(meaning(card(h, target)), text);
}

async function verifyMissingValueKey(h) {
  await selectCase(h, variant);
  const text = meaning(card(h, "RUN-WRONG-URL"));
  assert.ok(text.includes(fixture.expected_url), "Name the missing URL which is the actual match key");
  assert.ok(text.includes(fixture.wrong_url), "Name the unexpected exported URL");
  assert.doesNotMatch(text, new RegExp(`\\bID\\s+${fixture.missing}\\b`, "i"));
}

async function verifyLimitedDiagnostic(h) {
  await selectCase(h, variant);
  const repeated = scenario === "limited-repeat";
  const text = meaning(card(h, repeated ? "RUN-LIMITED-REPEAT" : "RUN-LIMITED-ZERO"));
  assert.match(text, /\b2 expected records did not match\b/i);
  assert.match(text, new RegExp(`\\b${repeated ? 3 : 2} output rows were not counted as matches\\b`, "i"));
  assert.match(text, /(?:part of|partial).*breakdown/i);
  if (repeated) repeatedKeyRows(text);
  assert.doesNotMatch(text, /absent|missing (?:IDs?|keys?|records?)|unexpected (?:keys?|IDs?)|unknown-test-key/i);
  assert.doesNotMatch(text, /\bID\s+\d+\b/i);
}

async function startSave(h, prepared) {
  const testCase = fixture.view.cases.find(item => item.case_id === variant);
  const content = Buffer.from(`${fixture.fields.join(",")}\n`);
  const preparedSource = {request_id: randomUUID(), identity: "fixture-bound",
    context: {key, experiment_id: key, case: testCase}, recording: {experiment_key: key, case_id: variant,
      input_kind: "artifact", observation: {tool: {name: "Synthetic fixture reader", version: "1", settings: {}},
        status: "success", performed_at: "2026-01-01T00:00:00Z", error: null, notes: ""},
      results: {name: "fixture.csv", content_base64: content.toString("base64")}, attachments: [],
      evaluator: {name: "generic-csv", options: {}}}};
  assert.equal(await h.context.openRecordingForm(key, variant, prepared ? preparedSource : null), true);
  if (!prepared) {
    h.get("record-tool").value = "Synthetic fixture reader";
    h.get("record-outcome").value = "success";
    h.get("record-export").files = [{name: "fixture.csv", size: content.length, arrayBuffer: async () => content}];
  }
  h.get("record-id").value = target;
  return {submission: h.get("record-form").fire("submit")};
}

async function verifySave(h, prepared) {
  const {submission} = await startSave(h, prepared);
  await submission;
  await settle();
  const banner = h.get("recording-status");
  const shown = meaning(banner);
  assert.match(shown, /\bRUN-CONTROL\b/);
  assert.ok(shown.includes(`ID ${fixture.missing}`));
  assert.doesNotMatch(shown, /\bRUN-NO-CONTROL\b|\bRUN-LEGACY\b/);
  if (prepared) card(h, "RUN-CONTROL");
  else card(h, target);
  const view = caption(banner, "View recorded case");
  assert.ok(view);
  await view.fire("click");
  assert.equal(meaning(card(h, target)), shown);
  assert.ok(find(card(h, target), node => node.scrolled || node.focused), "The link targets the exact saved attempt");
  assertSavedWithoutRetry(h);
}

function assertSavedWithoutRetry(h) {
  assert.equal(h.calls.filter(call => call.url.pathname === "/api/record-run").length, 1);
  assert.equal(h.get("record-dialog").open, false);
  assert.equal(h.get("record-error").textContent, "");
  assert.equal(h.get("submit-record").textContent, "Save tool run");
}

async function verifyFailedOrLateRead(h) {
  const {submission} = await startSave(h, false);
  await settle();
  assert.ok(h.calls.some(call => call.url.pathname === "/api/record-run"));
  const banner = h.get("recording-status");
  assert.match(banner.textContent, /Tool run saved/i);
  if (scenario === "late-verification") {
    const other = find(h.get("experiments"), node => node.tagName === "BUTTON" && node.textContent.startsWith(otherKey));
    assert.ok(other);
    await other.fire("click");
    h.release();
    await submission;
    await settle();
    assert.ok(caption(h.get("content"), otherKey), "Late description cannot navigate away from the user's new choice");
  } else {
    await submission;
    await settle();
    assert.match(banner.textContent, /unavailable|could not (?:verify|load)|not available/i);
    assert.doesNotMatch(banner.textContent, /Tool run not saved|F1\s*(?:=|:)\s*0/i);
    assert.ok(caption(banner, "View recorded case"));
  }
  assertSavedWithoutRetry(h);
}

async function verifyScoreBasis(h) {
  const derived = scenario === "derived";
  await selectCase(h, derived ? control : variant);
  const explanation = meaning(card(h, derived ? "RUN-DERIVED" : "RUN-WAL"));
  if (derived) {
    assert.match(explanation, /derived CSV/i);
    assert.match(explanation, /raw (?:CSV|export)|quote/i);
    assert.match(explanation, /clean extraction|unchanged extraction/i);
    assert.match(explanation, /\b12\b/);
  } else {
    assert.match(explanation, /WAL.*(?:retained|committed)|retained.*(?:commit|transaction)/i);
    assert.match(explanation, /\b8\b/);
  }
}

async function verifyDamageScoreBasis(h) {
  await selectCase(h, variant);
  const explanation = meaning(card(h, "RUN-WAL-DAMAGE"));
  // Complete truncation removes four commits that each changed a distinct title.
  assert.match(explanation, /\b4 of 8 expected records matched on the checked fields\b/i);
  assert.match(explanation, /\b8 export rows evaluated\b/i);
  assert.doesNotMatch(explanation, /retained(?: WAL)? (?:transactions|commits)|committed[- ]prefix/i);
}

const outer = {clientX: 20, clientY: 20}, padding = {clientX: 105, clientY: 85};

async function gesture(dialog, start = outer, end = outer, options = {}) {
  await dialog.fire("pointerdown", {...start, ...options});
  await dialog.fire("pointerup", {...end, ...options});
  return dialog.fire("click", {detail: 1, ...end, ...options});
}

async function openWorkflow(h, name) {
  if (name === "robustness") return h.get("robustness-button").fire("click");
  await settle();
  const label = {report: "Generate report", record: "Record tool run", extraction: "Run SQLite extraction"}[name];
  const opener = find(h.get("content"), node => node.tagName === "BUTTON" && node.textContent === label);
  assert.ok(opener && !opener.disabled, label + " should be available");
  return opener.fire("click");
}

async function verifyWorkflowBackdrop(h, name) {
  const dialog = h.get(name + "-dialog"), form = h.get(name + "-form");
  dialog.append(form);
  await selectCase(h, variant);
  await openWorkflow(h, name);
  assert.equal(dialog.open, true);
  assert.match(h.get(name + "-progress").textContent, /review/i, "The form should have loaded");
  const inside = {...padding, target: form}, nearEdge = {clientX: 98, clientY: 85};

  const insideClick = await gesture(dialog, inside, inside);
  assert.equal(dialog.open, true, name + " should remain open during a form click");
  assert.ok(!insideClick.defaultPrevented, "Form controls remain available");
  for (const [start, end, options, description] of [
    [padding, padding, {}, "dialog padding"],
    [inside, nearEdge, {}, "drag from form to backdrop"],
    [nearEdge, padding, {}, "drag from backdrop to padding"],
    [outer, {clientX: 55, clientY: 20}, {}, "backdrop drag"],
    [outer, outer, {button: 2}, "secondary button"],
  ]) {
    await gesture(dialog, start, end, options);
    assert.equal(dialog.open, true, name + " should remain open during " + description);
  }
  await dialog.fire("pointerdown", outer);
  await dialog.fire("pointercancel", outer);
  await dialog.fire("pointerup", outer);
  await dialog.fire("click", {detail: 1, ...outer});
  assert.equal(dialog.open, true, "Cancelled gesture should not close " + name);
  await dialog.fire("pointerdown", outer);
  await dialog.fire("pointermove", inside);
  await dialog.fire("pointerup", outer);
  await dialog.fire("click", {detail: 1, ...outer});
  assert.equal(dialog.open, true, "Dragging over the form and back should not close " + name);

  await gesture(dialog, outer, {clientX: 25, clientY: 22});
  assert.equal(dialog.open, false, "Deliberate outside click dismisses " + name);
  await selectCase(h, control);
  await openWorkflow(h, name);
  await gesture(dialog, outer, outer, {pointerType: "touch"});
  assert.equal(dialog.open, false, "Deliberate outside tap dismisses reopened " + name);

  await openWorkflow(h, name);
  const cancel = await dialog.fire("cancel");
  assert.ok(!cancel.defaultPrevented, "Native Escape remains available in " + name);
  dialog.close();
  await openWorkflow(h, name);
  await h.get("close-" + name).fire("click");
  assert.equal(dialog.open, false, "Close still dismisses " + name);
  assert.equal(h.calls.filter(call => call.body).length, 0, "Gestures do not submit a form");
}

async function verifyExactSeeds(h) {
  assert.ok(caption(h.get("content"), "Seed " + fixture.selected_seed),
    "Experiment seed must display as its exact decimal value");
  await openWorkflow(h, "robustness");
  const choices = h.get("robustness-experiments");
  for (const input of choices.querySelectorAll("input")) {
    input.checked = input.value.startsWith("EXP-LARGE-");
    await input.fire("change");
  }
  for (const seed of fixture.ordered_seeds) {
    assert.ok(choices.textContent.includes("Seed " + seed + " ·"),
      "Report source options must display " + seed);
  }
  const seedSummary = "Seeds: " + fixture.ordered_seeds.join(", ") + ".";
  assert.ok(h.get("robustness-preview").textContent.includes(seedSummary),
    "Preview must distinguish adjacent large seeds and sort them numerically");
  const action = caption(h.get("robustness-saved-reports"), "Read combined report");
  assert.ok(action);
  await action.fire("click");
  const report = h.get("modal-body").textContent;
  assert.ok(report.includes(seedSummary), "Saved overview must show each exact seed");
  for (const seed of fixture.ordered_seeds) {
    assert.ok(report.includes("seed " + seed + " ·"), "Saved source must display " + seed);
  }
}

async function verifyReportViewerBackdrop(h, name) {
  const combined = name === "robustness";
  if (combined) await openWorkflow(h, name);
  const area = h.get(combined ? "robustness-saved-reports" : "content");
  if (combined) h.get("robustness-dialog").append(area);
  const action = caption(area, combined ? "Read combined report" : "Read report");
  assert.ok(action, "The saved report reader is available");
  await action.fire("click");

  const viewer = h.get("modal"), body = h.get("modal-body");
  assert.equal(viewer.open, true);
  assert.equal(h.get("modal-title").textContent, combined ? savedCombined.report_id : savedReport.report_id);
  assert.match(body.textContent, combined ? /Synthetic saved results/ : /cases selected/i);
  await gesture(viewer, {...padding, target: body}, {...padding, target: body});
  assert.equal(viewer.open, true, "Reading report content leaves the viewer open");
  await gesture(viewer);
  assert.equal(viewer.open, false, "Outside click dismisses the displayed " + name);
  if (combined) {
    const form = h.get("robustness-dialog"), opener = h.get("robustness-button");
    assert.equal(form.open, true, "Dismissal affects only the foreground viewer");
    h.context.document.activeElement = h.context.document.body;
    await gesture(form);
    await settle();
    assert.equal(form.open, false);
    assert.equal(opener.focused, true, "The outer form still restores its toolbar opener after a nested viewer closes");
  }

  await h.get("help-button").fire("click");
  assert.equal(h.get("modal-title").textContent, "Your experiment workflow");
  await gesture(viewer);
  assert.equal(viewer.open, false, "Help can be dismissed after reading a saved report");
}

async function verifyRecordingQuickReopen(h) {
  await selectCase(h, variant);
  const opener = caption(h.get("content"), "Record tool run");
  const dialog = h.get("record-dialog"), submit = h.get("submit-record");
  assert.ok(opener);

  // Native close updates the open flag immediately and dispatches close later.
  const closeEvents = [];
  dialog.close = () => {
    dialog.open = false;
    closeEvents.push(() => dialog.fire("close"));
  };
  let finishFirst, finishSecond;
  h.recordingReplies.push(new Promise(resolve => { finishFirst = resolve; }),
    new Promise(resolve => { finishSecond = resolve; }));

  const first = opener.fire("click");
  await settle();
  assert.equal(dialog.open, true);
  assert.equal(submit.disabled, true);
  const optionsCalls = () => h.calls.filter(call => call.url.pathname === "/api/recording-options").length;
  assert.equal(optionsCalls(), 1);
  await gesture(dialog);
  assert.equal(dialog.open, false);
  assert.equal(closeEvents.length, 1);

  const second = opener.fire("click");
  await settle();
  assert.equal(dialog.open, true);
  assert.equal(optionsCalls(), 2, "Reopening before close dispatch starts a fresh options read");
  await closeEvents.shift()();
  finishSecond({...h.recording, results_dir: "scratch/current"});
  await second;
  assert.equal(submit.disabled, false, "A delayed close event must not lock the reopened form");
  assert.ok(h.get("record-destination").textContent.startsWith("scratch/current / "));

  finishFirst({...h.recording, results_dir: "scratch/obsolete"});
  await first;
  assert.equal(dialog.open, true);
  assert.equal(submit.disabled, false);
  assert.ok(h.get("record-destination").textContent.startsWith("scratch/current / "));
  assert.equal(h.calls.filter(call => call.body).length, 0);
}

async function verifyExtractionInBackground(h) {
  await selectCase(h, variant);
  await openWorkflow(h, "extraction");
  const dialog = h.get("extraction-dialog"), banner = h.get("extraction-status");
  await h.get("extraction-form").fire("submit");
  assert.match(banner.textContent, /SQLite extraction running/i);
  await gesture(dialog);
  assert.equal(dialog.open, false, "Closing an accepted extraction leaves its job running");
  await h.finishExtraction();
  assert.equal(dialog.open, false, "Completion does not reopen the extraction form");
  assert.match(banner.textContent, /SQLite extraction completed/i);
  const view = caption(banner, "View extraction");
  assert.ok(view);
  await view.fire("click");
  assert.equal(dialog.open, true);
  assert.match(h.get("extraction-result").textContent, /EXTRACT-FIXTURE/);
  assert.match(h.get("extraction-result").textContent, /Complete rows: 8/);
  await gesture(dialog);
  assert.equal(dialog.open, false, "Dismissal also works on the explicitly reopened result");
  assert.equal(h.calls.filter(call => call.body).length, 1, "Dismissal and viewing do not resubmit extraction");
}

async function verifyBackdrop(h) {
  const dialog = h.get("create-dialog"), inside = h.get("creation-form");
  dialog.append(inside);
  const open = () => h.get("create-button").fire("click");
  const click = (start, end, options) => gesture(dialog, start, end, options);
  await open();
  assert.equal(dialog.open, true);
  h.get("new-experiment-id").value = "EXP-DRAFT";
  await click(padding, padding);
  assert.equal(dialog.open, true, "Dialog padding stays interactive");
  await click({...padding, target: inside}, outer);
  assert.equal(dialog.open, true, "Dragging from form to backdrop keeps the modal open");
  await click(outer, outer, {button: 2});
  assert.equal(dialog.open, true, "Secondary button does not dismiss");
  await dialog.fire("pointerdown", outer);
  await dialog.fire("pointercancel", outer);
  await dialog.fire("click", {detail: 1, ...outer});
  assert.equal(dialog.open, true, "A cancelled gesture does not dismiss");
  await click(outer, {clientX: 55, clientY: 20});
  assert.equal(dialog.open, true, "Backdrop drag does not dismiss");
  await click(outer, outer);
  assert.equal(dialog.open, false, "Deliberate backdrop click dismisses");
  await settle();
  assert.equal(h.get("create-button").focused, true, "Dismissal restores focus to the Create button");
  await open();
  assert.equal(h.get("new-experiment-id").value, "EXP-DRAFT");
  await click(outer, outer, {pointerType: "touch"});
  assert.equal(dialog.open, false, "Deliberate backdrop tap dismisses");
  await open();
  await h.get("close-create").fire("click");
  assert.equal(dialog.open, false, "Close still dismisses");
}

async function verifyHelpBackdrop(h) {
  const viewer = h.get("modal");
  const opener = h.get("help-button");
  const content = {...padding, target: h.get("modal-body")};
  for (const pointerType of ["mouse", "touch"]) {
    await opener.fire("click");
    assert.equal(viewer.open, true);
    assert.equal(h.get("modal-title").textContent, "Your experiment workflow");
    await gesture(viewer, content, content, {pointerType});
    await gesture(viewer, padding, padding, {pointerType});
    await gesture(viewer, content, outer, {pointerType});
    assert.equal(viewer.open, true, "Reading Help or dragging out of it keeps it open");
    opener.focused = false;
    await gesture(viewer, outer, outer, {pointerType});
    assert.equal(viewer.open, false, "An outside " + pointerType + " gesture dismisses Help");
    await settle();
    assert.equal(opener.focused, true, "Dismissal returns focus to How this works");
  }
  await opener.fire("click");
  await h.get("close-modal").fire("click");
  assert.equal(viewer.open, false, "The Help Close button still works");
}

(async () => {
  const h = setup();
  await settle();
  if (scenario === "meaning") await verifySavedMeanings(h);
  else if (scenario === "url-key") await verifyMissingValueKey(h);
  else if (scenario === "limited-repeat" || scenario === "limited-zero") await verifyLimitedDiagnostic(h);
  else if (scenario === "manual-save" || scenario === "prepared-save") await verifySave(h, scenario === "prepared-save");
  else if (scenario === "late-verification" || scenario === "unavailable-verification") await verifyFailedOrLateRead(h);
  else if (scenario === "derived" || scenario === "wal") await verifyScoreBasis(h);
  else if (scenario === "wal-damage") await verifyDamageScoreBasis(h);
  else if (scenario === "backdrop") await verifyBackdrop(h);
  else if (scenario === "help-backdrop") await verifyHelpBackdrop(h);
  else if (workflowDialog) await verifyWorkflowBackdrop(h, workflowDialog);
  else if (reportViewer) await verifyReportViewerBackdrop(h, reportViewer);
  else if (scenario === "extraction-background") await verifyExtractionInBackground(h);
  else if (scenario === "record-reopen") await verifyRecordingQuickReopen(h);
  else if (scenario === "exact-seeds") await verifyExactSeeds(h);
  else throw new Error(`Unknown test scenario ${scenario}`);
})().catch(error => { console.error(error); process.exitCode = 1; });
