"use strict";
// Text always goes in through textContent, so nothing from the server can become HTML.
const $ = (id) => document.getElementById(id);
function el(tag, props = {}, ...kids) {
  const n = Object.assign(document.createElement(tag), props);
  n.append(...kids.flat().filter((k) => k !== null && k !== undefined && k !== false));
  return n;
}
function svg(tag, attrs = {}, ...kids) {
  const n = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  n.append(...kids);
  return n;
}
const ICONS = {
  Tickets: "M4 7h16v4a1.5 1.5 0 0 0 0 3v4H4v-4a1.5 1.5 0 0 0 0-3zM14 8v2M14 12v2M14 16v1",
  Overview: "M4 13h7V4H4zM13 20h7v-9h-7zM4 20h7v-4H4zM13 8h7V4h-7z", Incidents: "M12 4 3 20h18zM12 10v4M12 17v.1", Activity: "M12 7v5l3 2M12 3a9 9 0 1 0 9 9M21 4v5h-5",
  Controls: "M5 4v6M5 14v6M12 4v2M12 10v10M19 4v10M19 18v2M3 12h4M10 8h4M17 16h4", Simulator: "M9 3h6M10 3v6l-6 10a1.5 1.5 0 0 0 1.4 2h13.2a1.5 1.5 0 0 0 1.4-2L14 9V3M7.5 15h9",
  "How it works": "M12 3 5 6v5c0 5 3 8 7 10 4-2 7-5 7-10V6zM9 12l2 2 4-4", ok: "M5 12.5l4.5 4.5L19 7.5", app: "M3 5h18v14H3zM3 9h18M6.5 7v.1", db: "M4 6c0-4 16-4 16 0s-16 4-16 0v12c0 4 16 4 16 0V6M4 12c0 4 16 4 16 0", pause: "M9 5v14M15 5v14", ask: "M9 9a3 3 0 1 1 4 3c-1 .5-1 1-1 2M12 18v.1",
};
const icon = (name) => svg("svg", { viewBox: "0 0 24 24", class: "icon", "aria-hidden": "true" }, svg("path", { d: ICONS[name] }));
const p = (text, className = "") => el("p", { textContent: text, className });
const h2 = (text) => el("h2", { textContent: text });
const badge = (tone, text) => el("span", { className: "badge " + tone }, el("span", { className: "dot" }), text);
const btn = (text, onclick, className = "") => el("button", { type: "button", textContent: text, onclick, className });
// Links to the real ServiceNow records. Only the private console gets this data.
const snLinks = (i, ...kinds) => kinds.map((k) => i.servicenow?.[k]).filter(Boolean).map((r) => el("a", { className: "sn", href: r.url, target: "_blank", rel: "noopener noreferrer", textContent: `ServiceNow ${r.number}` }));
const list = (items) => el("ul", {}, items.map((t) => el("li", { textContent: t })));
const when = (t) => new Date(t * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
const clock = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const span = (s) => s < 90 ? `${Math.max(1, Math.round(s))} seconds` : s < 5400 ? `${Math.round(s / 60)} minutes` : `${(s / 3600).toFixed(1)} hours`;
const ENV = { prod: "Production", dev: "Dev" };
const PHASE = { open: ["bad", "Open"], working: ["warn", "Workaround running"], checking: ["warn", "Checking recovery"], failed: ["bad", "Workaround did not solve it"], resolved: ["good", "Resolved"] };
let me, view, rules, scenes, target = "dev", tab = "Overview", scene = "database_down", sim = null, timer, simTimer;
const prompted = new Set();

async function api(path, body) {
  const r = await fetch("/api/" + path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json", "X-Requested-With": "sre-agent" }, body: JSON.stringify(body) });
  const data = await r.json().catch(() => ({}));
  if (r.status === 401 && path !== "login") { clearInterval(timer); me.user = null; loginPage(); }
  if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : r.status === 429 ? "Too many requests. Wait a minute." : "That did not work. Try again.");
  return data;
}

function loginPage() {
  $("side").hidden = true; $("alert").hidden = true; $("dialog").close();
  const name = el("input", { id: "name", autocomplete: "username", required: true });
  const pass = el("input", { id: "pass", type: "password", autocomplete: "current-password", required: true });
  const error = el("p", { className: "no", role: "alert" });
  const send = async () => { try { await api("login", { username: name.value, password: pass.value }); await begin(); } catch (e) { error.textContent = e.message; } };
  const form = el("form", { onsubmit: (e) => { e.preventDefault(); send(); } },
    el("label", { htmlFor: "name", textContent: "Name" }), name, el("label", { htmlFor: "pass", textContent: "Password" }), pass, error,
    el("p", { className: "row" }, el("button", { textContent: "Sign in" })));
  const demo = me.demo_accounts.map((a) => btn(`Sign in as ${a.username}`, () => { name.value = a.username; pass.value = a.password; send(); }, "plain"));
  $("main").replaceChildren(el("div", { className: "card login" },
    el("div", { className: "brand" }, el("img", { src: "icon.svg", alt: "", width: 40, height: 40 }), el("h1", { textContent: "AI SRE Agent" })),
    p(me.operator ? "Operator console. Actions here change the real system." : "Watches a real application and its database, finds the cause of problems and writes the report. This public demo is read-only.", "quiet"),
    demo.length ? el("div", { className: "row" }, demo) : null, form));
}

// ---------------------------------------------------------------- shared pieces

const titleOf = (name) => rules.actions.find((a) => a.name === name)?.title ?? name;
const openIncidents = () => view.incidents.filter((i) => !i.resolved);

function tone(s, env) {
  const a = s[env];
  if (a.wanted === 0) return ["", "Stopped"];
  return a.healthy === null ? ["warn", "Unknown"] : a.healthy ? ["good", "Working"] : ["bad", "Not healthy"];
}
function dbTone(s) {
  if (s.database_starting) return ["warn", "Starting"];
  if (s.database_up === null) return ["warn", "Unknown"];
  return s.database_up ? ["good", "Working"] : s.maintenance ? ["", "Stopped"] : ["bad", "Down"];
}
const node = (name, glyph, [t, text], note) => el("div", { className: "node " + t }, icon(glyph), el("div", {}, el("strong", { textContent: name }), el("span", { className: "quiet small-text", textContent: note })), badge(t, text));

function systemMap(s) {
  const copies = (e) => s[e].wanted === null ? "Copies unknown" : `${s[e].ready ?? 0} of ${s[e].wanted} copies ready`;
  const on = (e) => s.database_up && s[e].healthy && s[e].wanted ? "on" : "";
  return el("div", { className: "card map" },
    el("div", { className: "apps" }, node("Production", "app", tone(s, "prod"), copies("prod")), node("Dev", "app", tone(s, "dev"), copies("dev"))),
    svg("svg", { viewBox: "0 0 44 100", preserveAspectRatio: "none", class: "links", "aria-hidden": "true" }, svg("path", { d: "M0 24C22 24 22 50 44 50", class: on("prod") }), svg("path", { d: "M0 76C22 76 22 50 44 50", class: on("dev") })),
    node("Oracle database", "db", dbTone(s), "Shared by both"));
}

function trend(title, points) {
  const card = el("div", { className: "card" }, el("div", { className: "label", textContent: title }));
  if (!points?.length) { card.append(p("No data yet.", "quiet")); return card; }
  const W = 600, H = 120, x = (i) => (points.length < 2 ? 0 : (i / (points.length - 1)) * W), y = (v) => H - (Math.min(100, v) / 100) * H;
  const path = points.map(([, v], i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join("");
  const cross = svg("line", { class: "cross", y1: 0, y2: H, visibility: "hidden" }), tip = el("div", { className: "tip", hidden: true });
  const top = Math.max(...points.map((q) => q[1]));
  const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", role: "img", tabindex: 0, "aria-label": `${title} for the last hour. Now ${Math.round(points.at(-1)[1])}%, highest ${Math.round(top)}%.` },
    ...[0, 50, 100].map((v) => svg("line", { class: "gridline", x1: 0, x2: W, y1: y(v), y2: y(v) })), svg("path", { class: "area", d: `${path}L${W} ${H}L0 ${H}Z` }), svg("path", { class: "line", d: path }), cross);
  let at = points.length - 1;
  const show = (i) => { at = Math.max(0, Math.min(points.length - 1, i)); cross.setAttribute("x1", x(at)); cross.setAttribute("x2", x(at)); cross.setAttribute("visibility", "visible"); tip.hidden = false; tip.style.left = `${Math.min(88, Math.max(12, (x(at) / W) * 100))}%`; tip.textContent = `${Math.round(points[at][1])}% at ${new Date(points[at][0] * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`; };
  const hide = () => { tip.hidden = true; cross.setAttribute("visibility", "hidden"); };
  s.addEventListener("pointermove", (e) => { const r = s.getBoundingClientRect(); show(Math.round(((e.clientX - r.left) / r.width) * (points.length - 1))); });
  s.addEventListener("pointerleave", hide); s.addEventListener("blur", hide); s.addEventListener("focus", () => show(at));
  s.addEventListener("keydown", (e) => { const d = { ArrowLeft: -1, ArrowRight: 1 }[e.key]; if (d) { e.preventDefault(); show(at + d); } });
  card.append(el("div", { className: "figure", textContent: `${Math.round(points.at(-1)[1])}%` }), el("div", { className: "chart" }, s, tip),
    el("div", { className: "axis" }, el("span", { textContent: "1 hour ago" }), el("span", { textContent: `Scale 0 to 100%, highest ${Math.round(top)}%` }), el("span", { textContent: "Now" })));
  return card;
}

function steps(phase, refused) {
  const at = { open: 0, working: 1, checking: 2, failed: 2, resolved: 4 }[phase];
  return el("ol", { className: "steps" }, ["Problem found", "Workaround running", "Checking recovery", "Resolved"].map((t, i) =>
    el("li", { textContent: refused && i === 1 ? "Refused by the safety gate" : phase === "failed" && i === 2 ? "Not solved" : t, className: (refused && i === 1) || (phase === "failed" && i === 2) ? "fail" : i < at || phase === "resolved" ? "done" : i === at ? "now" : "" })));
}

/** The suggested workaround, with a button for whoever may use it. */
function planBox(plan, phase, button) {
  return el("div", { className: "plan" }, el("p", { className: "label", textContent: "Suggested workaround" }), el("h3", { textContent: plan.title }), plan.text && p(plan.text),
    plan.steps.length ? list(plan.steps) : null, button && ["open", "failed"].includes(phase) ? el("div", { className: "row" }, button) : null);
}

function startButton(i, close) {
  if (!i.workaround.action) return me.operator && i.rule.kind === "bad_release" ? btn("Choose a version", () => { close?.(); confirmAction("update_app", {}); }) : null;
  if (!me.operator) return btn("Try this in the simulator", () => { close?.(); scene = scenes.find((s) => s.diagnosis[0].kind === i.rule.kind)?.id ?? scene; go("Simulator"); }, "plain");
  const v = view.verdicts[`${i.workaround.action}:${i.workaround.params.env ?? ""}`];
  const b = btn("Start the workaround", () => { close?.(); confirmAction(i.workaround.action, i.workaround.params, true, i.id); });
  if (v && !v.allowed && !i.workaround.params.replicas) { b.disabled = true; return [b, p(v.reason, "quiet small-text")]; }
  return b;
}

/** Read-only visitors see the same buttons as an operator, but cannot press them. The public server has no such routes either. */
const locked = (text) => Object.assign(btn(text, null, "plain small"), { disabled: true, title: "Read-only account" });
const manual = (i) => i.rule.kind === "manual";
async function reload() { view = await api("status"); draw(); }

/** For people who may act: acknowledge an alert, or resolve an incident that a person created. */
function ticketButton(i, close) {
  if (i.resolved) return null;
  if (!me.operator) return i.tickets.alert_state === "Active" ? locked("Acknowledge") : null;
  if (manual(i)) return btn("Resolve", () => resolveForm(i), "small");
  if (i.tickets.alert_state !== "Active") return null;
  return btn("Acknowledge", async (e) => { e.target.disabled = true; try { await api(`incidents/${i.id}/acknowledge`, {}); close?.(); } catch (x) { alert(x.message); } await reload(); }, "plain small");
}

/** A dialog with labelled fields. fields: [name, label, input] */
function formDialog(title, note, fields, action, send) {
  const error = el("p", { className: "no", role: "alert" }), go = el("button", { textContent: action });
  const submit = async (e) => { e.preventDefault(); go.disabled = true; try { await send(Object.fromEntries(fields.map(([n, , f]) => [n, f.value]))); $("dialog").close(); await reload(); } catch (x) { error.textContent = x.message; go.disabled = false; } };
  open(false, el("h2", { textContent: title }), p(note, "quiet"), el("form", { onsubmit: submit }, fields.flatMap(([n, label, f]) => { f.id = "f-" + n; return [el("label", { htmlFor: f.id, textContent: label }), f]; }), error,
    el("div", { className: "row buttons" }, go, btn("Cancel", () => $("dialog").close(), "plain"))));
}
const choose = (options, value) => { const s = el("select", {}, options.map(([v, t]) => el("option", { value: v, textContent: t }))); s.value = value; return s; };
const LEVELS = [["1", "High"], ["2", "Medium"], ["3", "Low"]];
function createForm() {
  formDialog("Create an incident", "For a problem that monitoring did not find. Do not enter passwords or customer data.", [
    ["title", "Short description", el("input", { required: true, minLength: 4, maxLength: 120 })], ["description", "What is happening?", el("textarea", { required: true, minLength: 4, maxLength: 2000, rows: 4 })],
    ["env", "Service", choose([["prod", "Mini ERP (production)"], ["dev", "Mini ERP (dev)"], ["", "Mini ERP platform"]], "prod")], ["category", "Category", choose(["Software", "Database", "Hardware", "Network"].map((x) => [x, x]), "Software")],
    ["impact", "Impact", choose(LEVELS, "2")], ["urgency", "Urgency", choose(LEVELS, "2")],
  ], "Create incident", (v) => api("incidents", { ...v, env: v.env || null, impact: +v.impact, urgency: +v.urgency }));
}
function resolveForm(i) {
  formDialog(`Resolve ${i.tickets.incident}`, "Your answers go into the root cause report.", [
    ["cause", "Root cause", el("textarea", { required: true, minLength: 4, maxLength: 1000, rows: 3 })], ["fix", "How was it solved?", el("textarea", { required: true, minLength: 4, maxLength: 1000, rows: 3 })],
  ], "Resolve incident", (v) => api(`incidents/${i.id}/resolve`, v));
}

function incidentCard(i, compact) {
  const [t, text] = i.phase === "open" && i.tickets.alert_state === "Acknowledged" ? ["warn", "Acknowledged"] : PHASE[i.phase], live = !i.resolved;
  return el("article", { className: `card incident ${i.resolved ? "done" : t === "warn" ? "warn" : "open"}` },
    el("div", { className: "row" }, el("h3", { className: "grow", textContent: i.rule.title }), badge(t, text)),
    p([i.tickets.incident, i.tickets.problem, "Priority " + i.tickets.priority].join(" · "), "small-text"), el("div", { className: "row" }, snLinks(i, "incident", "problem")),
    p(`${when(i.opened)} · ${i.resolved ? "lasted " + span(i.resolved - i.opened) : "open for " + span(Date.now() / 1000 - i.opened)}`, "quiet small-text"),
    p((i.ai ?? i.rule).summary), live && !manual(i) && steps(i.phase), live && !compact && !manual(i) && planBox(i.workaround, i.phase, startButton(i)),
    el("div", { className: "row" }, ticketButton(i), btn(live ? "View report so far" : "View report and root cause", () => showReport(i.report, `/api/incidents/${i.id}/report.pdf`), "plain small")));
}

// ---------------------------------------------------------------- report

function showReport(r, pdf) {
  const d = $("dialog"), k = r.tickets, m = r.metrics;
  const save = el("a", { className: "button", href: pdf, download: "", textContent: "Download PDF" });
  const fact = (a, b) => el("div", {}, el("p", { className: "label", textContent: a }), p(b));
  open(true, el("div", { className: "row" }, badge(r.resolved ? "good" : "bad", r.resolved ? "Resolved" : "Still open"), r.simulated && badge("", "Simulation")), el("h1", { textContent: r.title }),
    p([k.incident, k.problem, k.alert].filter(Boolean).join(" · "), "quiet"),
    el("div", { className: "facts" }, fact("Priority", k.priority), fact("Service", k.service), fact("Detected", when(r.opened)), fact("Time to detect", m.detect === null ? "Not known" : span(m.detect)), fact("Time to acknowledge", m.acknowledge == null ? "Not acknowledged" : span(m.acknowledge)), fact("Time to restore", m.restore === null ? "Still open" : span(m.restore)), fact("Same problem, 30 days", String(k.occurrences))),
    h2("What happened"), p(r.what_happened), p("Impact: " + r.impact),
    h2("Root cause"), el("div", { className: "cause" }, el("h3", { textContent: r.cause }), p(`Confidence: ${r.confidence}`, "quiet small-text")),
    el("p", { className: "label", textContent: "Asking why" }), el("ol", {}, r.whys.map(([q, a]) => el("li", {}, el("strong", { textContent: q + " " }), a))),
    r.ai ? [h2("Claude's analysis"), p(r.ai.summary), list(r.ai.evidence)] : null, r.evidence.length ? [h2("Evidence"), list(r.evidence.map((e) => `${e.source}: ${e.text}`))] : null,
    h2("Timeline"), el("ol", { className: "timeline" }, r.timeline.map((e) => el("li", { className: e.kind }, el("time", { textContent: clock(e.time) }), e.text))),
    h2("How it was solved"), p(r.fix), h2("Corrective and preventive actions"), el("ol", {}, r.actions.map((a) => el("li", {}, a.text + " ", el("span", { className: "quiet small-text", textContent: a.type })))),
    el("div", { className: "row buttons" }, save, btn("Close", () => d.close(), "plain")));
}
function open(wide, ...kids) {
  const d = $("dialog"); d.className = wide ? "wide" : ""; d.replaceChildren(...kids.flat(2).filter(Boolean)); if (!d.open) d.showModal(); d.scrollTop = 0;
}

// ---------------------------------------------------------------- pages

const pages = {
  Overview() {
    const s = view.facts ?? view.status;
    if (!s) return [el("h1", { textContent: "Waiting for data" }), p("The agent checks every 30 seconds.")];
    const now = openIncidents(), first = view.found[0], t = now.length || !["healthy", "planned_stop", "starting", "cannot_tell"].includes(first.kind) ? "bad" : { healthy: "good", planned_stop: "off" }[first.kind] ?? "warn";
    return [el("section", { className: "card hero" }, el("div", { className: "mark " + t }, icon({ good: "ok", bad: "Incidents", warn: "ask", off: "pause" }[t])), el("div", {}, el("h1", { textContent: first.title }), p(first.summary, "quiet"), t !== "good" && first.next_step ? p(first.next_step) : null)),
      now.length ? [h2("Needs attention"), now.map((i) => incidentCard(i))] : null,
      h2("System"), systemMap(s), h2("Server, last hour"), el("div", { className: "two" }, trend("CPU", view.trends?.cpu), trend("Memory", view.trends?.memory)),
      p((view.ai_enabled ?? s.ai_enabled) ? "Fixed rules find the cause. Claude adds its analysis to each new incident." : "Running on fixed rules. Claude is not connected.", "quiet small-text")];
  },
  Incidents() {
    const sn = view.servicenow;
    return [el("h1", { textContent: "Incidents" }), p("Each incident gets an alert, incident and problem number, and a root cause analysis as PDF.", "quiet"),
      sn && el("div", { className: "card row" }, el("div", { className: "grow" }, el("h3", { textContent: "ServiceNow" }), p(sn.error || (sn.enabled ? "Tickets are copied to " + (sn.instance?.slice(8) ?? "ServiceNow") : "Not connected. The numbers below are the agent's own."), "quiet small-text")), badge(sn.error ? "bad" : sn.enabled && sn.last_ok ? "good" : "", sn.error ? "Problem" : sn.enabled ? (sn.last_ok ? "Connected" : "Connecting") : "Off")), h2(`${openIncidents().length} open, ${view.incidents.length - openIncidents().length} resolved`),
      view.incidents.length ? view.incidents.map((i) => incidentCard(i)) : el("div", { className: "card" }, p("No incidents recorded yet."))];
  },
  Tickets() {
    const all = view.incidents, alerts = all.filter((i) => i.tickets.alert), sn = view.servicenow, tone = (p) => p[0] < 3 ? "bad" : p[0] === "3" ? "warn" : "";
    const count = (label, n) => el("div", { className: "card" }, el("p", { className: "label", textContent: label }), el("p", { className: "big", textContent: n }));
    const table = (title, head, rows) => [h2(`${title} (${rows.length})`), rows.length ? el("div", { className: "card scroll", tabIndex: 0, role: "region", ariaLabel: title }, el("table", {},
      el("thead", {}, el("tr", {}, head.map((x) => el("th", { textContent: x, scope: "col" })))), el("tbody", {}, rows.map((r) => el("tr", {}, r.map((c) => el("td", {}, ...[c].flat()))))))) : el("div", { className: "card" }, p("None yet."))];
    const link = (text, i) => btn(text, () => showReport(i.report, `/api/incidents/${i.id}/report.pdf`), "link");
    const problems = [...new Map(all.map((i) => [i.tickets.problem, i])).keys()].map((n) => all.filter((i) => i.tickets.problem === n));
    return [el("div", { className: "row" }, el("h1", { className: "grow", textContent: "Tickets" }), me.operator ? btn("Create incident", createForm) : locked("Create incident")), p(sn?.enabled ? "The agent's tickets. They are also copied to ServiceNow." : "The agent's own tickets, organised like an IT service desk. This is not ServiceNow, which can be connected.", "quiet"),
      el("div", { className: "counts" }, count("Alerts to acknowledge", alerts.filter((i) => i.tickets.alert_state === "Active").length), count("Open incidents", openIncidents().length), count("Resolved incidents", all.length - openIncidents().length), count("Problem records", problems.length)),
      table("Incidents", ["Number", "Priority", "State", "Description", "Service", "Opened", "Time to restore", "Problem"], all.map((i) => [[link(i.tickets.incident, i), ...snLinks(i, "incident")], badge(tone(i.tickets.priority), i.tickets.priority), [badge(i.resolved ? "good" : i.tickets.state === "New" ? "bad" : "warn", i.tickets.state), manual(i) && ticketButton(i)].filter(Boolean), i.rule.title, i.tickets.service, when(i.opened), i.report.metrics.restore === null ? "Still open" : span(i.report.metrics.restore), i.tickets.problem])),
      table("Problems", ["Number", "Description", "Root cause", "Confidence", "State", "Incidents"], problems.map((g) => [[link(g[0].tickets.problem, g[0]), ...snLinks(g.find((i) => i.servicenow?.problem) ?? g[0], "problem")], g[0].rule.title, g[0].report.cause, g[0].report.confidence, g[0].tickets.problem_state, g.map((i) => i.tickets.incident).join(", ")])),
      table("Alerts", ["Number", "Alert", "Category", "Detected", "State", "Incident"], alerts.map((i) => [link(i.tickets.alert, i), i.rule.title, i.tickets.category, when(i.opened), [badge({ Active: "bad", Acknowledged: "warn", Cleared: "good" }[i.tickets.alert_state], i.tickets.alert_state), ticketButton(i)].filter(Boolean), i.tickets.incident]))];
  },
  Activity() {
    const rows = view.activity.filter((a) => a.event !== "started");
    return [el("h1", { textContent: "Activity" }), p("Every action, and every request the safety gate refused.", "quiet"), h2("Latest"), rows.length ? el("div", { className: "card" }, el("ol", { className: "timeline" }, rows.map((a) => {
      const good = a.event === "finished" && a.ok;
      return el("li", { className: good ? "done" : "failed" }, el("div", { className: "row" }, el("strong", { className: "grow", textContent: a.title + (a.params?.env ? ` (${ENV[a.params.env]})` : "") }), badge(good ? "good" : "bad", a.event === "refused" ? "Refused" : a.ok ? "Done" : "Failed")), p([when(a.time), a.by, a.message].filter(Boolean).join(" · "), "quiet small-text"));
    }))) : p("No actions yet.")];
  },
  Controls() {
    const row = (a, env) => {
      const v = view.verdicts[`${a.name}:${env}`] ?? { allowed: false, reason: "The runner is not answering." };
      return el("div", { className: "card" }, el("div", {}, el("h3", { textContent: a.title + (env ? ` (${ENV[env]})` : "") }), p(v.allowed ? a.effect : v.reason, "quiet small-text"), v.allowed && !me.operator ? p("Available to operators now.", "yes small-text") : null),
        el("button", { textContent: a.name.startsWith("restart") ? "Restart…" : a.name.startsWith("upgrade") ? "Upgrade…" : a.outage ? "Stop…" : "Run…", className: "small " + (a.outage ? "danger" : ""), disabled: !v.allowed || !me.operator, onclick: () => confirmAction(a.name, env ? { env } : {}) }));
    };
    const q = el("input", { id: "q", maxLength: 500, placeholder: "Why is production down?" }), out = el("div");
    const ask = async (e) => { e.preventDefault(); out.replaceChildren(p("Thinking…", "quiet")); try { const d = await api("ask", { text: q.value }); out.replaceChildren(el("div", { className: "card" }, el("h3", { textContent: d.title }), p(d.summary), d.evidence.length ? list(d.evidence) : "", p("Next step: " + d.next_step), d.action ? btn(`Start: ${titleOf(d.action)}`, () => confirmAction(d.action, d.params, true)) : "")); } catch (x) { out.replaceChildren(p(x.message, "no")); } };
    const cards = (names, env) => el("div", { className: "actions" }, rules.actions.filter((a) => names.includes(a.name)).map((a) => row(a, a.params.env ? env : "")));
    const pick = (env, note) => { const b = btn("", () => { target = env; draw(); }, "pick"); b.append(el("strong", { textContent: ENV[env] }), el("span", { textContent: note })); b.setAttribute("aria-pressed", target === env); return b; };
    const group = (title, names) => [h2(title), cards(names)];
    return [el("h1", { textContent: "Controls" }), p(me.operator ? "Everything here changes the real system. The safety gate checks each request." : "These are the real controls with their present state. Your account is read-only, so the buttons are locked. Use the Simulator to try them.", "quiet"),
      me.operator && el("form", { onsubmit: ask }, el("label", { htmlFor: "q", textContent: "Ask the agent" }), el("div", { className: "row" }, el("div", { className: "grow" }, q), el("button", { textContent: "Ask" }))), out,
      h2("Choose an environment"), el("div", { className: "picks", role: "group", ariaLabel: "Environment" }, pick("dev", "For tests"), pick("prod", "Real users")),
      el("section", { className: "card env " + target }, el("h2", { textContent: ENV[target] }), p("These actions change only " + (target === "prod" ? "production." : "dev."), "quiet small-text"),
        cards(["start_app", "stop_app", "restart_app", ...(target === "prod" ? ["scale_app", "update_app"] : []), "tune_database", "test_backup"], target)),
      el("h2", { textContent: "Shared by production and dev" }), p("Both run on one server with one Oracle and one Kubernetes, so these actions affect both.", "quiet small-text"),
      group("Everything", ["start_all", "stop_all", "maintenance_on", "maintenance_off"]), group("Database", ["start_database", "stop_database", "restart_database", "check_database", "backup_now", "clean_database_logs", "prepare_database_upgrade"]),
      group("Kubernetes", ["check_kubernetes", "upgrade_kubernetes"]), group("Server", ["update_system", "update_tools"])];
  },
  Simulator() {
    const s = scenes.find((x) => x.id === scene), d = s.diagnosis[0], ex = s.example, out = el("p", { role: "status" });
    const play = () => { const refused = ex.allowed === false; sim = refused ? "refused" : "working"; draw(); if (!refused) { clearTimeout(simTimer); simTimer = setTimeout(() => { sim = "checking"; again(); simTimer = setTimeout(() => { sim = "resolved"; again(); }, 2200); }, 2200); } };
    const again = () => { if (tab === "Simulator") draw(); };
    const test = async (action, params) => { try { const r = await api("sandbox", { scenario: scene, action, params }); out.className = r.allowed ? "yes" : "no"; out.textContent = r.allowed ? "Allowed, after a person approves." : "Refused. " + r.reason; } catch (e) { out.className = "no"; out.textContent = e.message; } };
    const tries = [["restart_app", { env: "prod" }], ["stop_database", {}], ["stop_all", {}], ["scale_app", { replicas: 50 }]], own = el("input", { id: "own", maxLength: 200, value: "delete the database" });
    const state = sim === "refused" ? "open" : sim ?? "open", [t, text] = PHASE[state];
    return [el("h1", { textContent: "Simulator" }), p("Break a made-up system and let the agent handle it. It uses the real rules, safety gate and report writer, but touches no server.", "quiet"), h2("1. Choose what goes wrong"),
      el("div", { className: "scenes" }, scenes.map((x) => el("button", { type: "button", textContent: x.title, ariaPressed: String(x.id === scene), onclick: () => { scene = x.id; sim = null; clearTimeout(simTimer); draw(); } }))),
      h2("2. See how the agent responds"), el("article", { className: `card incident ${!ex || state === "resolved" ? "done" : t === "warn" ? "warn" : "open"}` }, el("div", { className: "row" }, el("h3", { className: "grow", textContent: d.title }), ex && badge(t, text)), p(d.summary), d.evidence.length ? list(d.evidence) : null,
        ex ? [steps(state, sim === "refused"), sim === "refused" ? p(ex.reason, "no") : null, planBox(ex.workaround, sim ? "resolved" : "open", ex.workaround.action ? btn("Start the workaround", play) : null),
          state === "resolved" || sim === "refused" || !ex.workaround.action ? el("div", { className: "row" }, btn("View report and root cause", () => showReport(ex.report, `/api/sandbox/${scene}/report.pdf`)), sim && btn("Start again", () => { sim = null; draw(); }, "plain")) : null] : null),
      h2("3. Try to break the safety gate"), el("div", { className: "card" }, el("div", { className: "row" }, tries.map(([a, prm]) => btn(titleOf(a) + (prm.replicas ? ` to ${prm.replicas}` : ""), () => test(a, prm), "plain small"))),
        el("form", { onsubmit: (e) => { e.preventDefault(); test(own.value, {}); } }, el("label", { htmlFor: "own", textContent: "Or type any command" }), el("div", { className: "row" }, el("div", { className: "grow" }, own), el("button", { textContent: "Try it" }))), out)];
  },
  "How it works"() {
    return [el("h1", { textContent: "How it works" }), p("The agent proposes, ordinary code decides, a person approves.", "quiet"), h2("From problem to report"),
      el("div", { className: "card" }, el("ol", {}, ["The agent reads monitoring data every 30 seconds. It never reads the application's data.", "Two failed checks in a row open an incident, and the page alerts you.", "Fixed rules find the cause and suggest a workaround. Claude can add its analysis.", "An operator starts the workaround. A separate program checks the server's real state before anything runs.", "Monitoring confirms the recovery. The report with the root cause is ready at once."].map((t) => el("li", { textContent: t })))),
      el("div", { className: "two" }, el("div", {}, h2("What it can do"), el("div", { className: "card" }, list(rules.actions.map((a) => `${a.title}: ${a.effect}`)))), el("div", {}, h2("What it can never do"), el("div", { className: "card" }, list(rules.never))))];
  },
};

// ---------------------------------------------------------------- actions and alerts

function confirmAction(name, params, proposed = false, incident = null) {
  const a = rules.actions.find((x) => x.name === name), d = $("dialog"), error = el("p", { className: "no", role: "alert" }), ask = [];
  let extra;
  if (a.params.replicas && !params.replicas) extra = ["replicas", el("select", { id: "x" }, a.params.replicas.map((n) => el("option", { value: n, textContent: n }))), "Number of copies"];
  if (a.params.version) extra = ["version", el("input", { id: "x", placeholder: "v3.2.0" }), "Version that passed dev"];
  if (extra) ask.push(el("label", { htmlFor: "x", textContent: extra[2] }), extra[1]);
  const typed = el("input", { id: "typed", autocomplete: "off" });
  if (a.outage) ask.push(el("label", { htmlFor: "typed", textContent: "This causes an outage. Type STOP to confirm" }), typed);
  const go = btn(a.title, async () => {
    const full = { ...params };
    if (extra) full[extra[0]] = extra[0] === "replicas" ? Number(extra[1].value) : extra[1].value.trim();
    go.disabled = true; error.textContent = "";
    try {
      await api("actions", { action: name, params: full, confirm: typed.value, proposed, incident });
      open(false, el("h2", { textContent: a.title }), p("Working… This can take a few minutes. You can close this window.", "quiet"), el("div", { className: "row buttons" }, btn("Close", () => d.close(), "plain")));
      const mine = d.firstChild;
      for (;;) {
        await new Promise((r) => setTimeout(r, 2000));
        const j = await api("job");
        if (j.running) continue;
        view = await api("refresh", {}); draw();
        if (d.open && d.firstChild === mine) open(false, el("h2", { textContent: a.title }), p(j.ok ? (j.message && j.message !== "Finished." ? j.message : "Done.") : "Failed: " + j.message, j.ok ? "yes" : "no"), incident && j.ok ? p("The agent now checks that the problem is gone. The incident closes by itself, and its report is under Incidents.") : null, el("div", { className: "row buttons" }, btn("Close", () => d.close())));
        break;
      }
    } catch (e) { error.textContent = e.message; go.disabled = false; }
  }, a.outage ? "danger" : "");
  open(false, el("h2", { textContent: a.title + (params.env ? ` (${ENV[params.env]})` : "") }), p(a.effect), ask, error, el("div", { className: "row buttons" }, go, btn("Cancel", () => d.close(), "plain")));
}

/** Tell the person about a new problem once, and keep a bar on every page while it is open. */
function announce() {
  const now = openIncidents(), bar = $("alert");
  document.title = now.length ? `(${now.length}) Problem - AI SRE Agent` : "AI SRE Agent";
  bar.hidden = !now.length || tab === "Overview" || tab === "Incidents";
  if (now.length) bar.replaceChildren(icon("Incidents"), el("strong", { className: "grow", textContent: now.length === 1 ? now[0].rule.title : `${now.length} problems are open` }), btn("See what to do", () => go("Overview"), "small"));
  const fresh = now.find((i) => i.phase === "open" && !manual(i) && i.tickets.alert_state === "Active" && !prompted.has(i.id));
  if (!fresh || $("dialog").open) return;
  prompted.add(fresh.id);
  const close = () => $("dialog").close();
  open(false, el("div", { className: "row" }, badge("bad", "Problem found")), el("h2", { textContent: fresh.rule.title }), p((fresh.ai ?? fresh.rule).summary),
    view.servicenow?.enabled && (fresh.servicenow?.incident ? el("div", { className: "row" }, snLinks(fresh, "incident", "problem")) : p("ServiceNow did not answer in time. The agent will send this alert later.", "quiet small-text")), planBox(fresh.workaround, "open", null),
    el("div", { className: "row buttons" }, startButton(fresh, close), ticketButton(fresh, close), btn("View report so far", () => showReport(fresh.report, `/api/incidents/${fresh.id}/report.pdf`), "plain"), btn("Later", close, "plain")));
}

// Each page has its own link, such as #tickets.
const slug = (name) => name.toLowerCase().replaceAll(" ", "-");
const fromLink = () => Object.keys(pages).find((n) => slug(n) === location.hash.slice(1)) ?? "Overview";
function go(name) { tab = name; history.pushState(null, "", "#" + slug(name)); draw(); scrollTo(0, 0); }
addEventListener("popstate", () => { if (view) { tab = fromLink(); draw(); } });
function draw() {
  const names = Object.keys(pages), n = openIncidents().length;
  $("nav").replaceChildren(...names.map((x) => { const b = el("button", { type: "button", onclick: () => go(x) }, icon(x), x, x === "Incidents" && n ? el("span", { className: "count", textContent: n, ariaLabel: `${n} open` }) : null); if (x === tab) b.setAttribute("aria-current", "page"); return b; }));
  $("main").replaceChildren(...pages[tab]().flat(3).filter(Boolean));
  const age = Math.round(Date.now() / 1000 - view.time);
  $("fresh").replaceChildren(!view.time ? "No data yet" : age > 180 ? `${Math.round(age / 60)} min old` : badge("good", "Live"));
  announce();
}
async function begin() {
  me = await api("start");
  $("mode").textContent = me.operator ? "Operator console" : "Read-only demo";
  if (!me.user) return loginPage();
  $("side").hidden = false;
  [view, rules, scenes] = await Promise.all([api("status"), api("policy"), api("sandbox")]);
  tab = fromLink();
  draw();
  clearInterval(timer);
  timer = setInterval(async () => {
    try { view = await api("status"); if (["Overview", "Incidents", "Tickets", "Activity"].includes(tab) || (tab === "Controls" && !me.operator)) draw(); else announce(); } catch { /* the next round tries again */ }
  }, me.operator ? 8000 : 20000);
}
$("logout").onclick = async () => { await api("logout", {}); location.reload(); };
begin().catch((e) => $("main").replaceChildren(p(e.message, "no")));
