// Parity runner: load the built site's Pyodide and engine.zip in Node and run every case through the engine.
//   node site/parity.mjs <built_site_dir> <cases.json>   -> prints {case_id: state} as JSON
// cases.json: {case_id: {"data": <tickets.json-shaped object>, "flow": "pipeline" | "agent", "steps": [[action, args], ...]}}
// api/tests/test_static_site.py compares the output with the same engine run in CPython.
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
import path from "node:path";

const site = path.resolve(process.argv[2]);
const cases = JSON.parse(readFileSync(process.argv[3], "utf8"));
const { loadPyodide } = await import(pathToFileURL(path.join(site, "pyodide", "pyodide.mjs")).href);
const py = await loadPyodide({ indexURL: path.join(site, "pyodide") + path.sep });
py.unpackArchive(new Uint8Array(readFileSync(path.join(site, "engine.zip"))), "zip", { extractDir: "/home/pyodide/engine" });
py.runPython(`
import sys
sys.path[:0] = ["/home/pyodide/engine/api/src", "/home/pyodide/engine"]
import browser_stubs
browser_stubs.install()
`);
const demo = py.pyimport("support_agent.browser_demo");
const out = {};
for (const [id, c] of Object.entries(cases)) {
  let state = JSON.parse(demo.start(JSON.stringify(c.data), c.flow));
  const results = [];
  for (const [action, args] of c.steps || []) {
    const r = JSON.parse(demo.call(c.flow, action, JSON.stringify(args)));
    results.push(r.result);
    state = r.state;
  }
  out[id] = { state, results };
}
process.stdout.write(JSON.stringify(out));
