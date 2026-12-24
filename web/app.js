"use strict";
// Text always goes in through textContent, so nothing from the server can become HTML.
const $ = (id) => document.getElementById(id);
function el(tag, props = {}, ...kids) {
  const n = Object.assign(document.createElement(tag), props);
  n.append(...kids.flat().filter((k) => k !== null && k !== undefined && k !== false));
  return n;
}
const p = (text, className = "") => el("p", { textContent: text, className });
const when = (t) => new Date(t * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
const ENV = { prod: "Production", dev: "Dev" };
let me, view, rules, scenes, tab = "Overview", scene = "database_down", timer;

async function api(path, body) {
  const r = await fetch("/api/" + path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json", "X-Requested-With": "sre-agent" }, body: JSON.stringify(body) });
  const data = await r.json().catch(() => ({}));
  if (r.status === 401 && path !== "login") { clearInterval(timer); me.user = null; loginPage(); }
  if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : r.status === 429 ? "Too many requests. Wait a minute." : "That did not work. Try again.");
  return data;
}

function loginPage() {
  $("logout").hidden = true; $("fresh").textContent = "";
  const name = el("input", { id: "name", autocomplete: "username", required: true });
  const pass = el("input", { id: "pass", type: "password", autocomplete: "current-password", required: true });
  const error = el("p", { className: "no", role: "alert" });
  const send = async () => { try { await api("login", { username: name.value, password: pass.value }); await begin(); } catch (e) { error.textContent = e.message; } };
  const form = el("form", { onsubmit: (e) => { e.preventDefault(); send(); } },
    el("label", { htmlFor: "name", textContent: "Name" }), name, el("label", { htmlFor: "pass", textContent: "Password" }), pass, error,
    el("p", { className: "row" }, el("button", { textContent: "Sign in" })));
  const demo = me.demo_accounts.map((a) => el("button", { type: "button", className: "plain", textContent: `Sign in as ${a.username}`,
    onclick: () => { name.value = a.username; pass.value = a.password; send(); } }));
  $("main").replaceChildren(el("div", { className: "card login" }, el("h2", { textContent: "Sign in" }),
    p(me.operator ? "Operator console. Actions here change the real system." : "This public demo is read-only. It shows a real system but cannot change it."),
    demo.length && el("div", { className: "row" }, demo), form));
}

function tile(title, good, text, note) {
  return el("div", { className: "card " + good }, p(title, "quiet"), el("div", { className: "big" }, el("span", { className: "dot" }), text), note && p(note, "quiet"));
}
function appTile(env, s) {
  const a = s[env], note = a.wanted === null ? "" : `${a.ready ?? 0} of ${a.wanted} copies ready`;
  if (a.wanted === 0) return tile(ENV[env], "", "Stopped", note);
  return tile(ENV[env], a.healthy === null ? "warn" : a.healthy ? "good" : "bad", a.healthy === null ? "Unknown" : a.healthy ? "Working" : "Not healthy", note);
}
function diagnosis(d, extra) {
  return el("div", { className: "card" }, el("h3", { textContent: d.title }), p(d.summary),
    d.evidence?.length ? el("ul", {}, d.evidence.map((e) => el("li", { textContent: e }))) : null,
    d.next_step && p("Next step: " + d.next_step), extra);
}
const titleOf = (name) => rules.actions.find((a) => a.name === name)?.title ?? name;
function proposal(d) {
  if (!d.action) return null;
  const label = `${titleOf(d.action)}${d.env ? " (" + ENV[d.env] + ")" : ""}`;
  if (!me.operator) return p(`Proposed action: ${label}. An operator must approve it.`, "quiet");
  const params = d.params ?? (["start_app", "stop_app", "restart_app"].includes(d.action) ? { env: d.env } : {});
  return el("button", { textContent: "Approve: " + label, onclick: () => confirmAction(d.action, params, true) });
}

const pages = {
  Overview() {
    const s = view.facts ?? view.status;
    if (!s) return [p("No data yet. The agent checks every 30 seconds.")];
    return [
      s.maintenance && el("div", { className: "card" }, el("h3", { textContent: "Maintenance is on" }), p("The system was stopped on purpose, so the agent watches but proposes nothing.")),
      el("div", { className: "grid" }, appTile("prod", s), appTile("dev", s),
        s.database_starting ? tile("Database", "warn", "Starting") : tile("Database", s.database_up === null ? "warn" : s.database_up ? "good" : s.maintenance ? "" : "bad", s.database_up === null ? "Unknown" : s.database_up ? "Working" : s.maintenance ? "Stopped" : "Down"),
        tile("Server", s.monitoring_ok ? "good" : "warn", s.monitoring_ok ? "Working" : "Unknown", s.monitoring_ok ? `CPU ${Math.round(s.cpu_percent ?? 0)}%, memory ${Math.round(s.memory_percent ?? 0)}%` : "Monitoring is not answering")),
      el("h2", { textContent: "What the agent sees" }), view.found.map((d) => diagnosis(d, proposal(d))),
      p((view.ai_enabled ?? s.ai_enabled) ? "New incidents are explained by Claude as well as by fixed rules." : "Running on fixed rules. Claude is not connected yet.", "quiet")];
  },
  Incidents() {
    if (!view.incidents.length) return [p("No incidents recorded yet.")];
    return view.incidents.map((i) => {
      const d = i.ai ?? i.rule;
      return diagnosis(d, [p(`${when(i.opened)} · ${i.resolved ? "resolved after " + Math.max(1, Math.round((i.resolved - i.opened) / 60)) + " min" : "still open"}${me.operator ? " · explained by " + (i.ai ? "Claude" : "rules") : ""}`, "quiet"),
        !i.resolved && me.operator && i.ai ? proposal(d) : null]);
    });
  },
  Activity() {
    if (!view.activity.length) return [p("No actions yet.")];
    return view.activity.filter((a) => a.event !== "started").map((a) => el("div", { className: "card row" },
      el("div", { className: "grow" }, el("h3", { textContent: a.title + (a.params?.env ? ` (${ENV[a.params.env]})` : "") }), p([when(a.time), a.by, a.message].filter(Boolean).join(" · "), "quiet")),
      el("span", { className: "verdict " + (a.event === "finished" && a.ok ? "yes" : "no"), textContent: a.event === "refused" ? "Refused by policy" : a.ok ? "Done" : "Failed" })));
  },
  Controls() {
    const row = (a, env) => {
      const v = view.verdicts[`${a.name}:${env}`] ?? { allowed: false, reason: "The runner is not answering." };
      return el("div", { className: "card row" }, el("div", { className: "grow" }, el("h3", { textContent: a.title + (env ? ` (${ENV[env]})` : "") }), p(v.allowed ? a.effect : v.reason, "quiet")),
        el("button", { textContent: a.outage ? "Stop…" : "Run…", className: a.outage ? "danger" : "", disabled: !v.allowed, onclick: () => confirmAction(a.name, env ? { env } : {}) }));
    };
    const q = el("input", { id: "q", maxLength: 500, placeholder: "Why is production down?" }), out = el("div");
    return [el("h2", { textContent: "Ask the agent" }),
      el("form", { onsubmit: async (e) => { e.preventDefault(); out.replaceChildren(p("Thinking…")); try { const d = await api("ask", { text: q.value }); out.replaceChildren(diagnosis(d, proposal(d))); } catch (x) { out.replaceChildren(p(x.message, "no")); } } },
        el("label", { htmlFor: "q", textContent: "Question or request" }), el("div", { className: "row" }, el("div", { className: "grow" }, q), el("button", { textContent: "Ask" }))), out,
      el("h2", { textContent: "Actions" }), rules.actions.flatMap((a) => (a.params.env ?? [""]).map((env) => row(a, env)))];
  },
  "Try the safety gate"() {
    const s = scenes.find((x) => x.id === scene), out = el("p", { className: "verdict", role: "status" });
    const pick = el("select", { id: "scene", onchange: (e) => { scene = e.target.value; draw(); } }, scenes.map((x) => el("option", { value: x.id, textContent: x.title, selected: x.id === scene })));
    const tries = [["restart_app", { env: "prod" }], ["start_database", {}], ["stop_database", {}], ["stop_all", {}], ["scale_app", { replicas: 3 }], ["scale_app", { replicas: 50 }]];
    const own = el("input", { id: "own", maxLength: 200, value: "delete the database" });
    const test = async (action, params) => { try { const r = await api("sandbox", { scenario: scene, action, params }); out.className = "verdict " + (r.allowed ? "yes" : "no"); out.textContent = (r.allowed ? "Allowed, after a person approves." : "Refused. " + r.reason); } catch (e) { out.textContent = e.message; } };
    return [p("Pick a made-up situation, then try to make the agent do something. This uses the real rules and the real policy, but nothing here touches a server."),
      el("label", { htmlFor: "scene", textContent: "Situation" }), pick, el("h2", { textContent: "What the agent says" }), s.diagnosis.map((d) => diagnosis(d, d.action && p("Proposed action: " + titleOf(d.action), "quiet"))),
      el("h2", { textContent: "Try an action" }),
      el("div", { className: "row" }, tries.map(([a, prm]) => el("button", { className: "plain", textContent: titleOf(a) + (prm.replicas ? ` to ${prm.replicas}` : ""), onclick: () => test(a, prm) }))),
      el("form", { onsubmit: (e) => { e.preventDefault(); test(own.value, {}); } }, el("label", { htmlFor: "own", textContent: "Or type any command" }), el("div", { className: "row" }, el("div", { className: "grow" }, own), el("button", { textContent: "Try it" }))), out];
  },
  "How it works"() {
    return [el("h2", { textContent: "The LLM proposes, ordinary code decides, a person approves" }),
      el("ul", {}, ["The agent reads monitoring data every 30 seconds. It never reads the application's data.", "Fixed rules find the cause. Claude can explain it in more depth.", "It can only name an action from the list below. It cannot write commands.", "A separate program checks the real state of the server and the limits before anything runs.", "Every change needs an operator, and stops need a typed confirmation."].map((t) => el("li", { textContent: t }))),
      el("h2", { textContent: "Actions that exist" }), el("ul", {}, rules.actions.map((a) => el("li", { textContent: `${a.title}: ${a.effect}` }))),
      el("h2", { textContent: "Never possible" }), el("ul", {}, rules.never.map((t) => el("li", { textContent: t })))];
  },
};

function confirmAction(name, params, proposed = false) {
  const a = rules.actions.find((x) => x.name === name), d = $("dialog"), error = el("p", { className: "no", role: "alert" });
  const ask = [];
  let extra;
  if (a.params.replicas && !params.replicas) extra = ["replicas", el("select", { id: "x" }, a.params.replicas.map((n) => el("option", { value: n, textContent: n }))), "Number of copies"];
  if (a.params.version) extra = ["version", el("input", { id: "x", placeholder: "v3.2.0" }), "Version that passed dev"];
  if (extra) ask.push(el("label", { htmlFor: "x", textContent: extra[2] }), extra[1]);
  const typed = el("input", { id: "typed", autocomplete: "off" });
  if (a.outage) ask.push(el("label", { htmlFor: "typed", textContent: "This causes an outage. Type STOP to confirm" }), typed);
  const go = el("button", { textContent: a.title, className: a.outage ? "danger" : "" });
  go.onclick = async () => {
    const full = { ...params };
    if (extra) full[extra[0]] = extra[0] === "replicas" ? Number(extra[1].value) : extra[1].value.trim();
    go.disabled = true; error.textContent = "";
    try {
      await api("actions", { action: name, params: full, confirm: typed.value, proposed });
      d.replaceChildren(el("h3", { textContent: a.title }), p("Working… This can take a few minutes. You can close this window."), el("button", { className: "plain", textContent: "Close", onclick: () => d.close() }));
      for (;;) {
        await new Promise((r) => setTimeout(r, 2000));
        const j = await api("job");
        if (!j.running) { view = await api("refresh", {}); draw(); d.replaceChildren(el("h3", { textContent: a.title }), p(j.ok ? "Done." : "Failed: " + j.message, j.ok ? "yes" : "no"), el("button", { textContent: "Close", onclick: () => d.close() })); break; }
      }
    } catch (e) { error.textContent = e.message; go.disabled = false; }
  };
  d.replaceChildren(el("h3", { textContent: a.title + (params.env ? ` (${ENV[params.env]})` : "") }), p(a.effect), ...ask, error, el("div", { className: "row" }, go, el("button", { className: "plain", textContent: "Cancel", onclick: () => d.close() })));
  d.showModal();
}

function draw() {
  const names = Object.keys(pages).filter((n) => n !== "Controls" || me.operator);
  $("main").replaceChildren(el("nav", { role: "tablist", ariaLabel: "Sections" }, names.map((n) => el("button", { role: "tab", textContent: n, ariaSelected: String(n === tab), onclick: () => { tab = n; draw(); } }))), ...pages[tab]().flat().filter(Boolean));
  const age = Math.round(Date.now() / 1000 - view.time);
  $("fresh").textContent = !view.time ? "No data yet" : age > 180 ? `Data is ${Math.round(age / 60)} minutes old` : "Live";
}
async function begin() {
  me = await api("start");
  $("mode").textContent = me.operator ? "Operator console" : "Read-only demo";
  if (!me.user) return loginPage();
  $("logout").hidden = false;
  [view, rules, scenes] = await Promise.all([api("status"), api("policy"), api("sandbox")]);
  draw();
  clearInterval(timer);
  timer = setInterval(async () => {
    try { view = await api("status"); if (["Overview", "Incidents", "Activity"].includes(tab)) draw(); } catch { /* the next round tries again */ }
  }, 20000);
}
$("logout").onclick = async () => { await api("logout", {}); location.reload(); };
begin().catch((e) => $("main").replaceChildren(p(e.message, "no")));
