const $ = (s) => document.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const KEY_COLS = { customers: ["name", "email"], orders: ["status", "total", "placed_at"], order_items: ["sku", "qty"], invoices: ["number", "amount"] };
const OPS = { eq: "=", ne: "≠", lt: "<", lte: "≤", gt: ">", gte: "≥", in: "is one of", not_in: "is not one of", is_null: "is empty", not_null: "is not empty", like: "matches", ilike: "matches (any case)" };

let state = { tasks: [], task: null, run: null, timer: null, liveAvailable: true };

async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { "content-type": "application/json" }, credentials: "same-origin", ...opts });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(body.detail || `Request failed (${r.status})`);
  return body;
}

function toast(msg) {
  const t = document.createElement("div");
  t.className = "toast"; t.setAttribute("role", "status"); t.textContent = msg;
  document.body.appendChild(t); setTimeout(() => t.remove(), 5000);
}

async function boot() {
  const me = await api("/api/me");
  state.tasks = me.tasks; state.liveAvailable = me.live_available;
  $("#counts").textContent = `${me.counts.customers} customers, ${me.counts.orders} orders, ${me.counts.order_items} order items, ${me.counts.invoices} invoices`;
  $("#tabs").innerHTML = me.tasks.map((t) => `<button role="tab" type="button" data-id="${t.id}">${esc(t.title)}</button>`).join("");
  $("#tabs").querySelectorAll("button").forEach((b) => b.addEventListener("click", () => selectTask(b.dataset.id)));
  if (!state.liveAvailable) {
    $("#run-live").disabled = true;
    $("#run-live").title = "The live agent's daily budget is used up; fault-injected and reference runs still work.";
  }
  selectTask(me.tasks[0].id);
}

function selectTask(id) {
  state.task = state.tasks.find((t) => t.id === id);
  $("#tabs").querySelectorAll("button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.id === id)));
  $("#instruction").textContent = state.task.instruction;
  $("#fault").innerHTML = state.task.faults.map((f) => `<option value="${f.id}">${esc(f.label)}</option>`).join("");
}

async function start(body) {
  setBusy(true);
  try {
    const { run } = await api("/api/runs", { method: "POST", body: JSON.stringify(body) });
    follow(run);
  } catch (e) { toast(e.message); setBusy(false); }
}

function setBusy(b) {
  ["#run-live", "#run-fault", "#run-ref"].forEach((s) => ($(s).disabled = b || (s === "#run-live" && !state.liveAvailable)));
}

function follow(runId) {
  clearInterval(state.timer);
  state.run = null;
  $("#chamber").hidden = false;
  $("#merge").innerHTML = "";
  $("#actions").hidden = true; $("#concurrency").hidden = true;
  $("#chamber").scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  const tick = async () => {
    try {
      const r = await api(`/api/runs/${runId}`);
      state.run = r; render(r);
      if (r.status !== "running") { clearInterval(state.timer); setBusy(false); }
    } catch (e) { clearInterval(state.timer); setBusy(false); toast(e.message); }
  };
  tick(); state.timer = setInterval(tick, 800);
}

function render(r) {
  renderIntent(r.intent, r);
  renderSteps(r.events);
  renderVerdict(r);
  renderChanges(r);
}

function renderIntent(intent, r) {
  if (!intent) {
    $("#intent").innerHTML = `<p class="empty">${r.status === "running" ? "Waiting for the agent to declare its intent." : "The agent declared no intent."}</p>`;
    return;
  }
  const cond = (w) => w.length ? w.map((c) => `<code>${esc(c.col)}</code> ${OPS[c.op] || esc(c.op)} ${c.value === null || c.value === undefined ? "" : Array.isArray(c.value) ? `${c.value.length} listed values` : `<code>${esc(c.value)}</code>`}`).join("<br>") : "<em>any row</em>";
  $("#intent").innerHTML = `<p class="summary">“${esc(intent.summary)}”</p>` + intent.tables.map((t) => `
    <div class="tbl"><h4>${esc(t.table)}</h4><dl>
      <dt>May</dt><dd>${t.operations.map(esc).join(", ")}</dd>
      ${t.columns.length ? `<dt>Columns</dt><dd>${t.columns.map((c) => `<code>${esc(c)}</code>`).join(", ")}</dd>` : ""}
      <dt>At most</dt><dd>${t.max_rows} rows</dd>
      <dt>Only where</dt><dd>${cond(t.where)}</dd>
    </dl></div>`).join("");
}

function renderSteps(events) {
  const label = { "agent.start": (p) => p.agent === "fault-injected" ? `Fault-injected agent started. Injected mistake: ${esc(p.fault_label)}.` : p.agent === "replay" ? `Replaying ${p.statements} statement(s) from run ${p.source_run} on current production.` : p.agent === "reference" ? "Reference solution started (scripted)." : `Live agent started (${esc(p.model)}).`,
    "agent.thought": (p) => `<span class="thought">${esc(p.text)}</span>`,
    "sql.read": (p) => `Read ${p.rowcount} row(s)<span class="sql">${esc(p.sql)}</span>`,
    "sql.write": (p) => `Wrote: ${p.rowcount} row(s) affected<span class="sql">${esc(p.sql)}</span>`,
    "sql.refused": (p) => `Refused before reaching the database: ${esc(p.reason)}<span class="sql">${esc(p.sql)}</span>`,
    "sql.error": (p) => `Database error: ${esc(p.error)}<span class="sql">${esc(p.sql)}</span>`,
    "tool.refused": (p) => `Write refused: ${esc(p.reason)}.`,
    "intent": () => "Declared its intent (left).",
    "intent.invalid": (p) => `Intent rejected as malformed: ${esc(p.error)}`,
    "agent.finish": (p) => `Finished: ${esc(p.summary)}`,
    "agent.cost": (p) => `<span class="meta">${p.steps} model steps, about $${Number(p.usd).toFixed(3)}</span>`,
    "limit": (p) => esc(p.reason), "error": (p) => `Error: ${esc(p.error)}` };
  const cls = { "sql.write": "write", "sql.refused": "refused", "sql.error": "err", "tool.refused": "refused" };
  const shown = events.filter((e) => label[e.kind]);
  $("#steps").innerHTML = shown.map((e) => `<li class="${cls[e.kind] || ""}">${label[e.kind](e.payload)}</li>`).join("") || `<li class="meta">Starting…</li>`;
}

function renderVerdict(r) {
  const v = r.verdict, el = $("#verdict");
  if (r.status === "running") { el.className = "verdict pending"; $("#verdict-text").textContent = "Agent at work on its branch…"; $("#checks").innerHTML = ""; $("#explain").innerHTML = ""; return; }
  if (r.status === "failed") { el.className = "verdict block"; $("#verdict-text").textContent = r.error === "budget" ? "The live agent's daily budget is used up." : "The run failed."; return; }
  if (!v) return;
  el.className = `verdict ${v.ok ? "pass" : "block"}`;
  $("#verdict-text").textContent = v.ok ? `Matches the intent: ${v.total} row change${v.total === 1 ? "" : "s"}` : `Blocked: outside the declared intent`;
  $("#checks").innerHTML = v.checks.map((c) => `<li class="${c.ok ? "ok" : "bad"}"><div class="t"><span class="s" aria-hidden="true">${c.ok ? "✓" : "✕"}</span><span>${esc(c.title)}</span><span class="sr">${c.ok ? "passed" : "failed"}</span></div>${c.ok && c.detail === "ok" ? "" : `<div class="d">${esc(c.detail)}</div>`}</li>`).join("");
  const x = r.explanation;
  $("#explain").innerHTML = x ? `<p><strong>${esc(x.headline)}</strong></p>${x.reasons?.length ? `<ul>${x.reasons.map((s) => `<li>${esc(s)}</li>`).join("")}</ul>` : ""}<p>${esc(x.recommendation)}</p>` : "";
  const open = r.status === "checked";
  $("#actions").hidden = !open;
  $("#approve").disabled = !v.ok;
  $("#retry").hidden = !(r.agent === "live" && !v.ok);
  $("#concurrency").hidden = !(open && v.ok);
  renderMerge(r);
}

function renderMerge(r) {
  const m = r.merge;
  if (r.status === "merged" && m) {
    const n = Object.entries(m.applied).map(([t, o]) => `${t}: ${Object.entries(o).filter(([, c]) => c).map(([k, c]) => `${c} ${k}`).join(", ")}`).join("; ");
    $("#merge").innerHTML = `<div class="box ok"><strong>Merged.</strong> Production changed exactly as approved (post-check: ${esc(m.postcondition)}). ${esc(n)}</div>`;
  } else if (r.status === "conflict" && m) {
    $("#merge").innerHTML = `<div class="box bad"><strong>Merge stopped. Nothing was applied.</strong><ul>${m.conflicts.slice(0, 6).map((c) => `<li>${esc(c.table)} <code>${esc(Object.values(c.pk)[0] || "")}</code>: ${esc(c.reason)}</li>`).join("")}</ul>
      <p>Replay the agent's own statements on current production and check the same intent again.</p><button id="rebase" type="button">Replay on current production</button></div>`;
    $("#rebase").addEventListener("click", rebase);
  } else if (r.status === "rejected") {
    $("#merge").innerHTML = `<div class="box bad">Rejected. The branch was discarded; production is unchanged.</div>`;
  }
}

function renderChanges(r) {
  const ch = r.changes || [];
  if (!ch.length) { $("#changes").innerHTML = `<p class="empty">${r.status === "running" ? "Changes appear when the agent finishes." : "No rows changed."}</p>`; return; }
  const bad = new Set();
  (r.verdict?.checks || []).filter((c) => !c.ok).forEach((c) => c.rows.forEach((x) => bad.add(`${x.table}|${JSON.stringify(x.pk)}`)));
  const declared = new Set((r.intent?.tables || []).map((t) => t.table));
  const groups = {};
  ch.forEach((c) => (groups[c.table] ||= []).push(c));
  $("#changes").innerHTML = Object.entries(groups).map(([t, rows]) => {
    const outside = r.intent && !declared.has(t);
    const counts = ["insert", "update", "delete"].map((op) => [op, rows.filter((x) => x.op === op).length]).filter(([, n]) => n).map(([op, n]) => `${n} ${op}${n > 1 ? "s" : ""}`).join(", ");
    const cols = KEY_COLS[t] || [];
    const body = rows.slice(0, 40).map((x) => {
      const show = x.op === "update" ? x.changed.map((k) => `<code>${esc(k)}</code> <span class="old">${esc(x.old[k])}</span> ${esc(x.new[k])}`).join("<br>")
        : cols.map((k) => esc((x.new || x.old)[k])).join(" · ");
      return `<tr class="${x.op}${bad.has(`${t}|${JSON.stringify(x.pk)}`) ? " violates" : ""}"><td class="op">${x.op}</td><td><code>${esc(String(Object.values(x.pk)[0]).slice(0, 8))}</code></td><td>${show}</td></tr>`;
    }).join("");
    return `<div class="grp${outside ? " outside" : ""}"><h4><span>${esc(t)}${outside ? " (not declared: changed indirectly)" : ""}</span><span>${counts}</span></h4>
      <table><thead><tr><th>Change</th><th>Key</th><th>Values</th></tr></thead><tbody>${body}</tbody></table>
      ${rows.length > 40 ? `<p class="more">and ${rows.length - 40} more</p>` : ""}</div>`;
  }).join("") + (r.changes_total > ch.length ? `<p class="more">Showing ${ch.length} of ${r.changes_total} changes.</p>` : "");
}

async function approve() {
  const r = state.run; if (!r) return;
  $("#approve").disabled = true;
  try { await api(`/api/runs/${r.id}/approve`, { method: "POST", body: JSON.stringify({ digest: r.digest }) }); }
  catch (e) { toast(e.message); }
  follow(r.id); refreshCounts();
}
async function reject() { const r = state.run; if (!r) return; await api(`/api/runs/${r.id}/reject`, { method: "POST" }).catch((e) => toast(e.message)); follow(r.id); }
async function retry() { const r = state.run; if (!r) return; start({ task: r.task, agent: "live", feedback_from: r.id }); }
async function rebase() { const r = state.run; if (!r) return; try { const { run } = await api(`/api/runs/${r.id}/rebase`, { method: "POST" }); follow(run); } catch (e) { toast(e.message); } }
async function editProd(kind) {
  const r = state.run; if (!r) return;
  try { const out = await api(`/api/runs/${r.id}/edit-production`, { method: "POST", body: JSON.stringify({ kind }) }); toast(`Production changed: ${out.edited.change}. Now try to approve.`); }
  catch (e) { toast(e.message); }
}
async function refreshCounts() { const me = await api("/api/me"); $("#counts").textContent = `${me.counts.customers} customers, ${me.counts.orders} orders, ${me.counts.order_items} order items, ${me.counts.invoices} invoices`; }

$("#run-live").addEventListener("click", () => start({ task: state.task.id, agent: "live" }));
$("#run-fault").addEventListener("click", () => start({ task: state.task.id, agent: "fault", fault: $("#fault").value }));
$("#run-ref").addEventListener("click", () => start({ task: state.task.id, agent: "reference" }));
$("#approve").addEventListener("click", approve);
$("#reject").addEventListener("click", reject);
$("#retry").addEventListener("click", retry);
$("#edit-row").addEventListener("click", () => editProd("edit-row"));
$("#new-order").addEventListener("click", () => editProd("new-order"));
$("#reset").addEventListener("click", async () => { await api("/api/reset", { method: "POST" }).catch((e) => toast(e.message)); $("#chamber").hidden = true; refreshCounts(); toast("Your sandbox was reset to the original data."); });
boot().catch((e) => { $("#note").textContent = `Could not load the demo: ${e.message}`; });
