// Runs the repo's Python tools in Pyodide, off the main thread. Files come from manifest.json (see web/build.py).
const PYODIDE = "https://cdn.jsdelivr.net/pyodide/v314.0.8/full/pyodide.mjs";     // exact version, on purpose
const ROOT = "/kairos";
const GLUE = ["playground.py", "setup_guess.py"];

async function text(path) {
  const r = await fetch(path);
  if (!r.ok) throw new Error(`${path}: HTTP ${r.status}`);
  return r.text();
}

async function boot() {
  postMessage({ status: "Downloading Python (about 10 MB the first time)" });
  const manifestP = text("manifest.json").then(JSON.parse);
  const { loadPyodide } = await import(PYODIDE);
  const py = await loadPyodide();
  const manifest = await manifestP;
  postMessage({ status: "Loading the Kairos tools" });
  const files = [...Object.keys(manifest.files).map((f) => [`py/${f}`, `${ROOT}/${f}`]),
                 ...GLUE.map((f) => [f, `${ROOT}/web/${f}`])];
  const contents = await Promise.all(files.map(([from]) => text(from)));
  files.forEach(([, to], i) => {
    py.FS.mkdirTree(to.slice(0, to.lastIndexOf("/")));
    py.FS.writeFile(to, contents[i]);
  });
  py.runPython(`import sys; sys.path[:0] = ["${ROOT}/tools", "${ROOT}/web"]`);
  const call = py.pyimport("playground").call;
  postMessage({ ready: true, commit: manifest.commit, python: py.runPython("sys.version.split()[0]"),
                pyodide: py.version });
  return call;
}

const ready = boot();
ready.catch((e) => postMessage({ fatal: String(e.message || e) }));

onmessage = async ({ data: { id, name, arg } }) => {
  try {
    const call = await ready;
    postMessage({ id, result: JSON.parse(call(name, JSON.stringify(arg ?? null))) });
  } catch (e) {
    postMessage({ id, error: String(e.message || e).trim().split("\n").pop() });
  }
};
