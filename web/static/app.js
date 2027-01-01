import { Wave } from "./wave.js";

const $ = (id) => document.getElementById(id);
const TIMEOUT_S = 60, MAX_FILE = 200000;

function h(tag, props = {}, ...kids) {
  const e = Object.assign(document.createElement(tag), props);
  e.append(...kids.filter((k) => k !== null && k !== undefined));
  return e;
}

// ------------------------------------------------------------------------------------ Python worker
let worker, nextId = 1, isReady = false;
const pending = new Map();

function startWorker() {
  isReady = false;
  worker = new Worker("worker.js", { type: "module" });
  worker.onmessage = ({ data }) => {
    if (data.status) return void ($("status").textContent = data.status);
    if (data.fatal) return void ($("status").textContent = `Could not start Python: ${data.fatal}`);
    if (data.ready) {
      isReady = true;
      $("status").textContent = "Ready";
      $("footer").textContent = `Tools from commit ${data.commit}, unmodified. Python ${data.python}, Pyodide ${data.pyodide}.`;
      return void busy(false);
    }
    const p = pending.get(data.id);
    pending.delete(data.id);
    data.error ? p?.reject(new Error(data.error)) : p?.resolve(data.result);
  };
  worker.onerror = (e) => { $("status").textContent = `Could not start Python: ${e.message}`; };
}

function call(name, arg) {
  return new Promise((resolve, reject) => {
    const id = nextId++;
    pending.set(id, { resolve, reject });
    worker.postMessage({ id, name, arg });
  });
}

function restart(why) {
  worker.terminate();
  for (const p of pending.values()) p.reject(new Error(why));
  pending.clear();
  startWorker();
}

function busy(on) {
  $("run").disabled = on || !isReady;
  $("stop").hidden = !on;
}

// ------------------------------------------------------------------------------------ form
let programs = [];
let loaded = null;          // { request, form }: the example as loaded, and the form text it produced

const hex = (w) => "0x" + w.toString(16);

function setupText(setup) {
  const rows = Object.entries(setup).map(([k, v]) => `  ${JSON.stringify(k)}: ${JSON.stringify(v)}`);
  return rows.length ? `{\n${rows.join(",\n")}\n}` : "{}";
}

function smCard(sm) {
  const select = h("select", { className: "program" }, ...programs.map((p) => h("option", { value: p }, p)));
  select.value = sm.program;
  const setup = h("textarea", { className: "setup", spellcheck: false, value: setupText(sm.setup) });
  setup.rows = Math.min(Math.max(setup.value.split("\n").length, 4), 16);
  const remove = h("button", { type: "button" }, "Remove");
  const card = h("div", { className: "sm" },
    h("div", { className: "row" }, h("label", { className: "grow" }, "Program", select), remove),
    h("label", {}, "State machine setup (fields of SmSetup in tools/pio2kairos.py)", setup),
    h("div", { className: "pair" },
      h("label", {}, "TX words sent while running",
        h("input", { className: "tx mono", value: sm.tx.map(hex).join(" "), spellcheck: false })),
      h("label", {}, "TX words queued before start",
        h("input", { className: "pre mono", value: sm.pre.map(hex).join(" "), spellcheck: false }))));
  select.onchange = () => guessInto(card);
  remove.onclick = () => { card.remove(); smButtons(); };
  return card;
}

const cards = () => [...$("sms").children];

function smButtons() {
  const n = cards().length;
  $("add-sm").hidden = n >= 2 || programs.length === 0;
  for (const c of cards()) c.querySelector("button").hidden = n === 1;
}

function setSms(sms) {
  $("sms").replaceChildren(...sms.map(smCard));
  smButtons();
}

function showNotes(notes) {
  $("guess-notes").hidden = !notes.length;
  $("guess-notes").replaceChildren(...notes.map((n) => h("li", {}, n)));
}

const words = (s) => s.split(/[\s,]+/).filter(Boolean);

function readForm() {
  return {
    source: $("source").value, cycles: Number($("cycles").value), example: null, stimulus: $("stimulus").value,
    sms: cards().map((c) => ({ program: c.querySelector(".program").value, setup: c.querySelector(".setup").value,
      pre: words(c.querySelector(".pre").value), tx: words(c.querySelector(".tx").value) })),
  };
}

function request() {
  const form = readForm();
  if (loaded && JSON.stringify(form) === loaded.form) return loaded.request;     // example, untouched
  for (const sm of form.sms) {
    try { sm.setup = JSON.parse(sm.setup || "{}"); }
    catch (e) { throw new Error(`The setup of ${sm.program} is not valid JSON: ${e.message}`); }
  }
  return form;
}

async function guessInto(card, program = card.querySelector(".program").value) {
  try {
    const g = await call("guess", { source: $("source").value, program });
    const fresh = smCard({ program, ...g });
    card.replaceWith(fresh);
    smButtons();
    if (cards().length === 1) { $("stimulus").value = g.stimulus; $("cycles").value = g.cycles; }
    else if (!$("stimulus").value.startsWith("example") && g.stimulus) {
      $("stimulus").value = [...new Set([...$("stimulus").value.split("\n"), ...g.stimulus.split("\n")])].filter(Boolean).join("\n");
    }
    showNotes(g.notes);
  } catch (e) { showNotes([`No guess for ${program}: ${e.message}`]); }
}

async function sourceChanged() {
  const source = $("source").value;
  const names = await call("programs", source);
  if (source !== $("source").value) return;             // typed on while waiting
  if (names.join("\n") === programs.join("\n") && cards().length) return;
  const chosen = cards().map((c) => c.querySelector(".program").value).filter((p) => names.includes(p));
  const keep = chosen.length === cards().length && chosen.length > 0;
  programs = names;
  if (!names.length) { setSms([]); return showNotes(source.trim() ? ["No .program line found in the source."] : []); }
  if (keep) {
    for (const c of cards()) {
      const s = c.querySelector(".program"), v = s.value;
      s.replaceChildren(...names.map((p) => h("option", { value: p }, p)));
      s.value = v;
    }
    return smButtons();
  }
  setSms([{ program: names[0], setup: {}, pre: [], tx: [] }]);
  await guessInto(cards()[0], names[0]);
}

async function loadSource(text) {
  loaded = null;
  programs = [];
  $("source").value = text;
  $("stimulus").value = "";
  setSms([]);
  await sourceChanged();
}

async function loadExample(name) {
  const req = await call("example", name);
  programs = await call("programs", req.source);
  $("source").value = req.source;
  $("stimulus").value = req.stimulus;
  $("cycles").value = req.cycles;
  setSms(req.sms);
  showNotes([]);
  loaded = { request: req, form: JSON.stringify(readForm()) };
}

// ------------------------------------------------------------------------------------ GitHub
function rawUrl(text) {
  let u;
  try { u = new URL(text.trim()); } catch { throw new Error("That is not a URL."); }
  if (u.protocol === "https:" && u.hostname === "github.com") {
    const m = u.pathname.match(/^\/([^/]+)\/([^/]+)\/(?:blob|raw)\/(.+)$/);
    if (m) return `https://raw.githubusercontent.com/${m[1]}/${m[2]}/${m[3]}`;
  }
  if (u.protocol === "https:" && ["raw.githubusercontent.com", "gist.githubusercontent.com"].includes(u.hostname)) return u.href;
  throw new Error("Use a link to a file on github.com or raw.githubusercontent.com.");
}

async function fetchPio(text) {
  const url = rawUrl(text);
  const r = await fetch(url, { credentials: "omit" }).catch(() => { throw new Error(`Could not reach ${url}`); });
  if (!r.ok) throw new Error(`${url} answered HTTP ${r.status}.`);
  const body = await r.text();
  if (body.length > MAX_FILE) throw new Error("That file is too large to be a PIO program.");
  await loadSource(body);
}

// ------------------------------------------------------------------------------------ results
const wave = new Wave($("wave"), $("readout"), (w) => {
  $("scroll").max = Math.max(0, Math.ceil(w.sim.cycles - w.span));
  $("scroll").value = w.t0;
});
const VERDICT = { exact: "✓ Identical", shifted: "✓ Same waveform, different start", decoded: "✓ Same data, different timing",
  gap: "✕ Differs: known gap in Kairos", diverges: "✕ Differs", unsupported: "✕ Kairos can't run this program" };
const KIND = { exact: "exact", timing: "timing may differ", expanded: "expanded", unsupported: "unsupported" };

function showError(msg, trace) {
  $("error").hidden = !msg;
  $("error").replaceChildren(msg || "");
  if (trace) $("error").append(h("details", {}, h("summary", {}, "Python traceback"), h("pre", {}, trace)));
}

function table(head, rows, empty) {
  if (!rows.length) return h("p", { className: "hint" }, empty);
  return h("div", { className: "scroll-x" }, h("table", {}, h("thead", {}, h("tr", {}, ...head.map((c) => h("th", {}, c)))),
    h("tbody", {}, ...rows)));
}

function list(title, items) {
  return items.length ? h("div", {}, h("h3", {}, title), h("ul", { className: "notes" }, ...items.map((n) => h("li", {}, n)))) : null;
}

function reportSection(t) {
  const size = t.ok ? `${t.pio_words} PIO words became ${t.kairos_words} Kairos words. ` +
      (t.timing_preserved ? "Timing is preserved." : "Timing can differ; see the notes.")
    : `${t.pio_words} PIO words. Not translatable.`;
  const copy = h("button", { type: "button" }, "Copy");
  copy.onclick = () => navigator.clipboard.writeText(t.kasm).then(() => { copy.textContent = "Copied"; },
    () => { copy.textContent = "Copy failed"; });
  return h("div", {},
    h("h2", {}, `Translation of ${t.name}`), h("p", {}, size),
    list("Unsupported", t.unsupported),
    table(["Addr", "PIO", "Kairos", "Result", "Note"], t.mappings.map((m) => h("tr", {},
      h("td", {}, String(m.addr)), h("td", { className: "mono" }, m.pio), h("td", { className: "mono" }, m.kasm.join("\n") || "none"),
      h("td", { className: `kind ${m.kind}` }, KIND[m.kind] + (m.kind === "expanded" ? ` (${m.kasm.length} words)` : "")),
      h("td", { className: "note" }, m.note))), "No instructions."),
    t.prologue.length ? h("div", {}, h("h3", {}, "Added start-up code (stands in for the C init)"), h("pre", {}, t.prologue.join("\n"))) : null,
    list("Notes", t.notes),
    h("details", {}, h("summary", {}, "Kairos assembly"), copy, h("pre", {}, t.kasm)),
    t.listing.length ? h("details", {}, h("summary", {}, "Machine code"), h("pre", {}, t.listing.join("\n"))) : null,
    h("details", {}, h("summary", {}, "Report as printed by pio2kairos.py"), h("pre", {}, t.report)));
}

function firstText(sim, view) {
  if (!sim.views.length) return "";
  const where = view.shift ? `With Kairos drawn ${view.shift} clock${view.shift > 1 ? "s" : ""} later. ` : "";
  return where + (view.first ? `First difference at clock ${view.first.clock}. ${view.first.detail}.` : "No difference.");
}

function simTables(sim, view) {
  const spans = sim.lanes.flatMap((ln) => (view?.spans[ln.id] ?? []).map(([a, b]) => [a, b, ln.label])).sort((a, b) => a[0] - b[0]);
  const rx = [["PIO", sim.pops.ref], ["Kairos", sim.pops.kai ?? []]].flatMap(([who, p]) => p.map(([c, e, v]) => [c, who, e, v]))
    .sort((a, b) => a[0] - b[0]);
  const row = (...c) => h("tr", {}, ...c.map((x) => h("td", {}, String(x))));
  const cut = (n) => (n > 200 ? ` (first 200 of ${n})` : "");
  return [h("div", {}, h("h3", {}, "Differences" + cut(spans.length)), table(["From clock", "To clock", "Signal"],
      spans.slice(0, 200).map(([a, b, l]) => row(a, b - 1, l)), "None.")),
    h("div", {}, h("h3", {}, "RX words" + cut(rx.length)), table(["Clock", "Side", "State machine", "Word"],
      rx.slice(0, 200).map(([c, w, e, v]) => row(c, w, e, hex(v))), "None."))];
}

function showView() {
  const sim = wave.sim, view = sim.views[wave.align];
  $("first").textContent = firstText(sim, view);
  $("go-first").disabled = !view?.first;
  $("tables").querySelector("div").replaceChildren(...simTables(sim, view));
}

function show(out) {
  $("results").hidden = false;
  const where = { input: "", translator: "The translator failed. ", pio_ref: "The PIO reference can't assemble this program. ",
    simulation: "The simulation failed. " };
  showError(out.error && where[out.error.stage] + out.error.message, out.error?.trace);
  $("report").replaceChildren(list("Notes", out.notes) ?? "", ...out.translations.map(reportSection));
  const sim = out.sim;
  $("wave-section").hidden = !sim;
  if (!sim) return;
  $("verdict").textContent = VERDICT[sim.verdict];
  $("verdict-text").textContent = sim.verdict_text;
  const two = sim.views.length > 0;
  for (const id of ["align-box", "legend-kairos", "legend-differs", "go-first"]) $(id).hidden = !two;
  $("legend-init").hidden = !sim.start;
  $("align").replaceChildren(...sim.views.map((v) => h("option", { value: v.shift },
    v.shift ? `${v.shift} clock${v.shift > 1 ? "s" : ""} later` : "as is")));
  $("wave").hidden = $("scroll").hidden = $("readout").hidden = !sim.lanes.length && !sim.pops.ref.length;
  wave.show(sim);
  showView();
}

async function run() {
  let timer;
  busy(true);
  $("status").textContent = "Running";
  try {
    if (!cards().length) throw new Error("There is no program to run. Paste one, fetch one or pick an example.");
    const req = request();
    timer = setTimeout(() => restart(`Stopped after ${TIMEOUT_S} seconds. Try fewer clocks.`), TIMEOUT_S * 1000);
    show(await call("run", req));
    $("status").textContent = "Ready";
  } catch (e) {
    $("results").hidden = false;
    $("wave-section").hidden = true;
    $("report").replaceChildren();
    showError(e.message);
    if (isReady) $("status").textContent = "Ready";
  } finally {
    clearTimeout(timer);
    busy(false);
  }
}

// ------------------------------------------------------------------------------------ wiring
let typing;
$("source").oninput = () => { clearTimeout(typing); typing = setTimeout(sourceChanged, 400); };
$("run").onclick = async () => { clearTimeout(typing); await sourceChanged().catch(() => {}); run(); };
$("stop").onclick = () => restart("Stopped.");
$("example").onchange = (e) => e.target.value && loadExample(e.target.value).then(run);
$("add-sm").onclick = async () => {
  const program = programs.find((p) => !cards().some((c) => c.querySelector(".program").value === p)) ?? programs[0];
  $("sms").append(smCard({ program, setup: {}, pre: [], tx: [] }));
  smButtons();
  await guessInto(cards()[1], program);
};
$("fetch").onsubmit = async (e) => {
  e.preventDefault();
  try {
    await fetchPio($("url").value);
    $("example").value = "";
    await run();
  } catch (err) {
    $("results").hidden = false;
    $("wave-section").hidden = true;
    $("report").replaceChildren();
    showError(err.message);
  }
};
$("go-first").onclick = () => wave.goFirst();
$("zoom-in").onclick = () => wave.zoom(0.6);
$("zoom-out").onclick = () => wave.zoom(1.6);
$("fit").onclick = () => wave.fit();
$("align").onchange = (e) => { wave.setAlign(Number(e.target.value)); showView(); };
$("scroll").oninput = (e) => wave.move(Number(e.target.value));

startWorker();
call("examples").then(async (list) => {
  $("example").append(...list.map((x) => h("option", { value: x.name },
    x.name + (x.unsupported ? " (unsupported)" : x.gap ? " (known gap)" : ""))));
  // links: #example=ws2812 or #url=https://github.com/...
  const link = new URLSearchParams(location.hash.slice(1));
  if (link.get("url")) {
    $("url").value = link.get("url");
    return $("fetch").requestSubmit();
  }
  if ($("source").value.trim()) return sourceChanged();        // pasted while Python was loading
  const name = list.some((x) => x.name === link.get("example")) ? link.get("example") : "ws2812";
  $("example").value = name;
  await loadExample(name);
  await run();
}).catch((e) => { $("status").textContent = e.message; });
