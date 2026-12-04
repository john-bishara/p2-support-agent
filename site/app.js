// Static review desk. The checks, the approval queue, the outbox and the audit log run in the project's own Python
// (support_agent.browser_demo and the modules it imports) inside Pyodide, loaded from this site. The model's part
// of each ticket is replayed from tickets.json. Everything is rendered with textContent, never as HTML, and nothing
// is sent anywhere.

const $ = (id) => document.getElementById(id);
const MAX_REPLY_CHARS = 5000;  // same cap as browser_demo.MAX_REPLY_CHARS
const STATUS_TEXT = { ready_to_approve: "ready to approve", needs_human: "needs a person", escalated: "escalated",
  approved: "approved", rejected: "rejected" };

let data = null;              // tickets.json
let demo = null;              // the Python module support_agent.browser_demo
const states = {};            // flow -> last state from Python
let flow = "pipeline";
let selected = null;

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (v !== false && v !== null && v !== undefined) node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c !== null && c !== undefined && c !== false) node.append(c instanceof Node ? c : String(c));
  return node;
}
const role = () => document.querySelector("input[name=role]:checked").value;
const ticketById = (id) => data.tickets.find((t) => t.id === id);
const state = () => states[flow];
const recordById = (id) => state() && state().records.find((r) => r.id === id);

function flash(message, bad = false) {
  const box = $("flash");
  box.textContent = message || "";
  box.className = `flash${bad ? " bad" : ""}`;
  box.hidden = !message;
}

async function getJson(name) {
  const r = await fetch(name);
  if (!r.ok) throw new Error(`${name}: HTTP ${r.status}`);
  return r.json();
}

async function loadEngine() {
  const { loadPyodide } = await import("./pyodide/pyodide.mjs");
  const pyodide = await loadPyodide({ indexURL: new URL("./pyodide/", document.baseURI).href });
  const r = await fetch("engine.zip");
  if (!r.ok) throw new Error(`engine.zip: HTTP ${r.status}`);
  pyodide.unpackArchive(await r.arrayBuffer(), "zip", { extractDir: "/home/pyodide/engine" });
  pyodide.runPython(`
import sys
sys.path[:0] = ["/home/pyodide/engine/api/src", "/home/pyodide/engine"]
import browser_stubs
browser_stubs.install()
`);
  return pyodide.pyimport("support_agent.browser_demo");
}

function startFlow(f) {
  const t0 = performance.now();
  states[f] = JSON.parse(demo.start(JSON.stringify(data), f));
  const ms = Math.round(performance.now() - t0);
  const same = states[f].records.filter((r) => data.build_status[f][r.id] === r.status).length;
  $("engine-status").textContent = `Checks ran in your browser: ${states[f].records.length} tickets in ${ms} ms ` +
    `(${same} of ${states[f].records.length} outcomes identical to the build).`;
}

function act(action, args, okText) {
  let out;
  try {
    out = JSON.parse(demo.call(flow, action, JSON.stringify(args)));
  } catch (err) {
    flash(`Something went wrong in the checks: ${err && err.message ? err.message.split("\n").pop() : err}`, true);
    return null;
  }
  if (out.state) states[flow] = out.state;
  if (out.result && out.result.ok === false) flash(`Refused: ${out.result.error}`, true);
  else flash(okText);
  render();
  return out.result;
}

// ---------------- rendering ----------------

function badge(status) {
  return el("span", { class: `badge ${status}` }, STATUS_TEXT[status] || status);
}

function renderHighlights() {
  // Per mode, from tickets.json: the build refuses a label that is not true for that mode.
  $("highlights-mode").textContent = `${flow} mode`;
  $("highlights").replaceChildren(...data.highlights[flow].flatMap((h) => [
    el("button", { type: "button", class: "link", onclick: () => select(h.id) }, `${h.id} (${h.label})`), " "]));
}

function renderInbox() {
  renderHighlights();
  const list = $("inbox");
  list.replaceChildren();
  const counts = {};
  for (const t of data.tickets) {
    const r = recordById(t.id);
    const status = r ? r.status : data.build_status[flow][t.id];
    counts[status] = (counts[status] || 0) + 1;
    const button = el("button", { type: "button", class: t.id === selected ? "current" : "",
      "aria-current": t.id === selected ? "true" : false, onclick: () => select(t.id) },
      el("span", { class: "mono" }, t.id), " ", el("span", { class: "lang" }, (t.language || "").toUpperCase()), " ",
      el("span", { class: "subject" }, t.subject), " ", badge(status));
    list.append(el("li", {}, button));
  }
  $("counts").textContent = `(${data.tickets.length}: ${counts.ready_to_approve || 0} ready, ` +
    `${counts.needs_human || 0} need a person, ${counts.escalated || 0} escalated)`;
}

function section(title, ...body) {
  return el("section", { class: "part" }, el("h3", {}, title), ...body);
}

function evidenceTable(facts) {
  if (!facts || !facts.length) return el("p", { class: "muted" }, "The reply states no amounts, dates, order numbers, tracking IDs or other numbers.");
  return el("table", { class: "evidence" },
    el("thead", {}, el("tr", {}, el("th", {}, "Fact in the reply"), el("th", {}, "Kind"), el("th", {}, "Found in"))),
    el("tbody", {}, facts.map((f) => el("tr", { class: f.grounded ? "ok" : "miss" },
      el("td", { class: "mono" }, f.value), el("td", {}, f.kind),
      el("td", {}, f.grounded ? `✓ ${f.source}` : "✗ not in the order data or policy")))));
}

function requestRow(a, withMessage = true) {
  const p = a.payload;
  const what = a.kind === "refund_request" ? `Refund €${p.amount_eur} for order #${p.order_id}` : `Return label for order #${p.order_id}`;
  const pending = a.status === "pending";
  return el("li", { class: "request" },
    el("span", {}, what, withMessage ? ` (${a.message_id})` : "", " · needs ", el("b", {}, a.required_role), " · ", el("span", { class: `badge ${a.status}` }, a.status)),
    pending ? el("span", { class: "buttons" },
      el("button", { type: "button", onclick: () => act("approve_request", { approval_id: a.id, role: role() }, `Request ${a.id} approved: written to the outbox, no money moved.`) }, `Approve as ${role()}`),
      el("button", { type: "button", onclick: () => act("reject_request", { approval_id: a.id, role: role() }, `Request ${a.id} rejected.`) }, "Reject")) : null);
}

function renderDetail() {
  const box = $("detail");
  if (!selected) return;
  const t = ticketById(selected);
  const r = recordById(selected);
  const parts = [el("h2", {}, `${t.id} · ${t.subject}`),
    el("p", { class: "muted small" }, `${t.channel} · ${(t.language || "").toUpperCase()} · from ${t.from_name} · ${t.received_at}`),
    el("pre", { class: "message" }, t.body)];
  if (!r) {
    parts.push(el("p", { class: "muted" }, "Build-time result: ", badge(data.build_status[flow][t.id]), ". The checks are still loading."));
    return box.replaceChildren(...parts);
  }
  parts.push(el("p", { class: "verdict" }, badge(r.status), " ", r.intent ? `intent: ${r.intent.replaceAll("_", " ")}` : ""));
  if (r.reasons.length) parts.push(el("ul", { class: "reasons" }, r.reasons.map((x) => el("li", {}, x))));
  parts.push(section("What the model sees (masked in your browser)", el("pre", { class: "masked" }, r.masked)));
  parts.push(section("Escalation keywords", el("p", {}, r.escalation_signals.keywords
    ? `Matched: the ticket goes straight to a person, with no draft (${r.reasons[0]}).`
    : "No legal threat, chargeback or strong-complaint wording found.")));
  if (r.agent_tool_calls) {
    parts.push(section("Lookups the model chose (agent mode, recorded)", r.agent_tool_calls.length
      ? el("ol", {}, r.agent_tool_calls.map((c) => el("li", { class: "mono" }, `${c.tool} ${JSON.stringify(c.args)}`)))
      : el("p", { class: "muted" }, "None.")));
  }
  const d = r.draft;
  if (d && d.reply !== null) {
    const area = el("textarea", { id: "draft-text", rows: 9, spellcheck: "false", maxlength: "5000" });
    area.value = d.reply;
    const editable = !["approved", "rejected", "escalated"].includes(r.status);
    area.disabled = !editable;
    const source = r.ai_source.draft === "edited in your browser" ? "edited in your browser"
      : flow === "pipeline" ? "scripted demo draft, replayed" : "first live API run, replayed";
    parts.push(section(`Draft reply (${d.label}; ${source})`, area,
      el("div", { class: "row" },
        el("button", { type: "button", disabled: !editable, onclick: () => {
          if (area.value.length > MAX_REPLY_CHARS) return flash(`A draft may have at most ${MAX_REPLY_CHARS.toLocaleString("en")} characters.`, true);
          const res = act("edit_reply", { message_id: t.id, reply: area.value }, "Checks re-run on your edited reply.");
          if (res && res.ok) flash(`Checks re-run on your edited reply: ${STATUS_TEXT[recordById(t.id).status]}.`);
        } }, "Re-run the checks on this text"),
        el("span", { class: "muted small" }, "Try changing a date, an amount or the order number, or promise a voucher."))));
    parts.push(section("Evidence check: every fact must be in the order data or the policy", evidenceTable(d.grounding.facts),
      el("p", { class: d.grounding.ok ? "ok-text" : "bad-text" }, d.grounding.ok ? "Grounding check passed." : `Grounding: ${d.grounding.reasons.join("; ") || "blocked"}`),
      el("p", { class: d.guard.ok ? "ok-text" : "bad-text" }, d.guard.ok ? "Policy guard passed." : `Policy guard: ${d.guard.reasons.join("; ") || "not run"}`),
      el("p", {}, "Who may approve this reply: ", el("b", {}, d.required_role))));
    const mine = state().approvals.filter((a) => a.message_id === t.id);
    parts.push(section("Proposed actions (need their own approval)", mine.length
      ? el("ul", { class: "requests" }, mine.map((a) => requestRow(a, false)))
      : el("p", { class: "muted" }, d.actions.length ? "Proposed, but not queued (outside the return window, not a refund question, or the draft was blocked)." : "None.")));
    parts.push(el("div", { class: "row decide" },
      el("button", { type: "button", class: "primary", disabled: r.status !== "ready_to_approve",
        onclick: () => act("approve_reply", { message_id: t.id, role: role() }, "Reply approved and stored in the outbox. Nothing was sent.") }, `Approve reply as ${role()}`),
      el("button", { type: "button", disabled: ["approved", "rejected"].includes(r.status),
        onclick: () => act("reject_reply", { message_id: t.id, role: role() }, "Reply rejected.") }, "Reject reply")));
  } else if (d) {
    parts.push(section("Model output (not a valid draft)", el("pre", { class: "masked" }, d.raw || "")));
  }
  box.replaceChildren(...parts);
}

function renderQueue() {
  const all = state() ? state().approvals : [];
  $("queue").replaceChildren(all.length ? el("ul", { class: "requests" }, all.map((a) => requestRow(a))) : el("p", { class: "muted" }, "Empty."));
}

function renderOutbox() {
  const items = state() ? state().outbox : [];
  $("outbox").replaceChildren(items.length
    ? el("ol", { class: "outbox" }, items.map((o) => el("li", {}, el("p", { class: "mono small" }, o.file),
        el("pre", {}, JSON.stringify(o, null, 2)))))
    : el("p", { class: "muted" }, "Empty."));
}

function renderAudit() {
  const rows = state() ? [...state().audit].reverse().slice(0, 200) : [];
  $("audit").replaceChildren(...rows.map((a) => el("li", {}, el("span", { class: "mono small" }, a.ts), " ",
    el("b", {}, a.event), " ", el("span", { class: "mono small" }, JSON.stringify(a.detail)))));
}

function render() {
  renderInbox();
  renderDetail();
  renderQueue();
  renderOutbox();
  renderAudit();
}

function select(id) {
  selected = id;
  flash("");
  render();
  history.replaceState(null, "", `#${flow}/${id}`);
}

function switchFlow(f) {
  flow = f;
  if (demo && !states[f]) startFlow(f);
  flash("");
  render();
  if (selected) history.replaceState(null, "", `#${flow}/${selected}`);
}

function tryMessage() {
  const text = $("try-text").value;
  if (!text.trim()) return;
  const out = JSON.parse(demo.check_text(text, JSON.stringify(data.known_names)));
  $("try-out").replaceChildren(
    el("p", {}, out.escalate ? el("b", { class: "bad-text" }, `${out.reason_text} (matched: ${out.matched})`) : "Not escalated by the keyword rules."),
    el("h3", {}, "Masked text"), el("pre", { class: "masked" }, out.masked));
}

async function init() {
  document.querySelectorAll("input[name=flow]").forEach((i) => i.addEventListener("change", () => switchFlow(i.value)));
  document.querySelectorAll("input[name=role]").forEach((i) => i.addEventListener("change", render));
  $("reset").addEventListener("click", () => { startFlow(flow); flash(`${flow} mode reset.`); render(); });
  $("try-go").addEventListener("click", tryMessage);
  try {
    data = await getJson("tickets.json");
  } catch (err) {
    return flash("The sample tickets did not load. Reload the page.", true);
  }
  const [, wantFlow, wantId] = location.hash.match(/^#(pipeline|agent)\/(msg-\d+)$/) || [];
  if (wantFlow) document.querySelector(`input[name=flow][value=${wantFlow}]`).checked = true;
  flow = wantFlow || "pipeline";
  selected = wantId && ticketById(wantId) ? wantId : null;
  render();
  try {
    demo = await loadEngine();
    startFlow(flow);
    $("reset").disabled = false;
    $("try-go").disabled = false;
    render();
  } catch (err) {
    $("engine-status").textContent = "The checks could not load in this browser. Try a current Chrome, Firefox or Safari.";
    console.warn(err);
  }
}

init();
