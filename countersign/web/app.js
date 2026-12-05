const $ = (s) => document.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const KEY_COLS = { customers: ["name", "email"], orders: ["status", "total", "placed_at"], order_items: ["sku", "qty"], invoices: ["number", "amount"] };
const OPS = { eq: "=", ne: "≠", lt: "<", lte: "≤", gt: ">", gte: "≥", in: "is one of", not_in: "is not one of", is_null: "is empty", not_null: "is not empty", like: "matches", ilike: "matches (any case)", referenced_by: "is referenced by", not_referenced_by: "is not referenced by" };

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
  const L = r.labels || {};
  const name = (v) => L[String(v).toLowerCase()] ? esc(L[String(v).toLowerCase()]) : `<code>${esc(v)}</code>`;
  const list = (vals, noun) => `<details><summary>${vals.length} listed ${noun}</summary><ul class="ids">${vals.map((v) => `<li>${name(v)}</li>`).join("")}</ul></details>`;
  const TR = { trim: "trimmed", lower: "lowercased", upper: "uppercased" };
  const steps = (s) => s.map((x) => TR[x] || esc(x)).join(" and ");
  const one = (c, table) => {
    const v = c.value;
    if (c.op === "referenced_by" || c.op === "not_referenced_by") {
      const [rt, rc] = String(v).split(".");
      return `${c.op === "not_referenced_by" ? "no" : "some"} row in <code>${esc(rt)}</code> points to it (<code>${esc(rc)}</code>)`;
    }
    if (c.op === "changes_under") return `<code>${esc(c.col)}</code> would change when ${steps(v)}`;
    if (c.op === "unique_under") return `<code>${esc(c.col)}</code>, ${steps(v)}, matches no other ${esc(table)} row`;
    if (c.op === "duplicate_under") return `<code>${esc(c.col)}</code>, ${steps(v.transform)}, repeats an earlier row's (the first by ${v.keep_first_by.map(esc).join(", ")} is kept)`;
    if (c.op === "count_referencing") {
      const [rt, rc] = String(v.ref).split(".");
      const n = [v.gte != null ? `at least ${esc(v.gte)}` : "", v.lte != null ? `at most ${esc(v.lte)}` : ""].filter(Boolean).join(" and ");
      return `${n} <code>${esc(rt)}</code> rows point to it (<code>${esc(rc)}</code>)${(v.where || []).length ? ` where ${(v.where).map((x) => one(x, rt)).join(" and ")}` : ""}`;
    }
    if (c.op === "references_where") {
      const [rt] = String(v.ref).split(".");
      return `<code>${esc(c.col)}</code> points to a <code>${esc(rt)}</code> row where ${(v.where || []).map((x) => one(x, rt)).join(" and ")}`;
    }
    const isId = (x) => /^[0-9a-f-]{36}$/i.test(String(x));
    const val = v === null || v === undefined ? "" : Array.isArray(v)
      ? (v.length <= 6 && !v.some(isId) ? v.map((x) => `<code>${esc(x)}</code>`).join(", ") : list(v, c.col === "id" ? table : "values"))
      : `<code>${esc(v)}</code>`;
    return `<code>${esc(c.col)}</code> ${OPS[c.op] || esc(c.op)} ${val}`;
  };
  const cond = (w, table) => w.length ? w.map((c) => one(c, table)).join("<br>") : "<em>any row</em>";
  const rule = (a) => a.any ? `<code>${esc(a.col)}</code> → <em>any value (not constrained)</em>`
    : a.transform ? `<code>${esc(a.col)}</code> → old value, ${a.transform.map((s) => ({ trim: "whitespace trimmed", lower: "lowercased", upper: "uppercased" }[s] || esc(s))).join(", then ")}`
    : a.map ? `<code>${esc(a.col)}</code> → mapped, ${Object.keys(a.map).length} pairs<details><summary>Show the pairs</summary><ul class="ids">${Object.entries(a.map).map(([k, v]) => `<li>${name(k)}<br>→ ${name(v)}</li>`).join("")}</ul></details>`
    : `<code>${esc(a.col)}</code> → <code>${esc(a.to === null ? "NULL" : a.to)}</code>`;
  $("#intent").innerHTML = `<p class="summary">“${esc(intent.summary)}”</p>` + intent.tables.map((t) => `
    <div class="tbl"><h4>${esc(t.table)}</h4><dl>
      <dt>May</dt><dd>${t.operations.map(esc).join(", ")}</dd>
      ${(t.set || []).length ? `<dt>New values</dt><dd>${t.set.map(rule).join("<br>")}</dd>` : t.columns.length ? `<dt>Columns</dt><dd>${t.columns.map((c) => `<code>${esc(c)}</code>`).join(", ")}</dd>` : ""}
      <dt>Rows</dt><dd>${cond(t.where, t.table)}</dd>
      <dt>Scope</dt><dd>${t.exact !== false && t.operations.some((o) => o !== "insert") ? "every row that matches, and only those" : "only rows that match"}; at most ${t.max_rows}</dd>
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
  $("#verdict-text").textContent = v.ok ? `Matches the intent: ${v.total} row change${v.total === 1 ? "" : "s"}` : `Blocked: the data does not match the declared intent`;
  $("#checks").innerHTML = v.checks.map((c) => `<li class="${c.ok ? "ok" : "bad"}"><div class="t"><span class="s" aria-hidden="true">${c.ok ? "✓" : "✕"}</span><span>${esc(c.title)}</span><span class="sr">${c.ok ? "passed" : "failed"}</span></div>${c.ok && c.detail === "ok" ? "" : `<div class="d">${esc(c.detail)}</div>`}</li>`).join("");
  const x = r.explanation;
  $("#explain").innerHTML = x ? `<p><strong>${esc(x.headline)}</strong></p>${x.reasons?.length ? `<ul>${x.reasons.map((s) => `<li>${esc(s)}</li>`).join("")}</ul>` : ""}<p>${esc(x.recommendation)}</p>` : "";
  const open = r.status === "checked";
  $("#actions").hidden = !open;
  $("#approve").disabled = !v.ok;
  $("#approve").hidden = !v.ok; document.querySelector(".actions .rule").hidden = !v.ok;
  $("#retry").hidden = !(r.agent === "live" && !v.ok);
  $("#concurrency").hidden = !(open && v.ok);
  const ch = r.changes || [];
  $("#edit-row").hidden = !ch.some((c) => c.table === "orders" && c.op !== "insert");
  $("#new-order").hidden = !ch.some((c) => c.table === "customers" && c.op === "delete");
  if ($("#edit-row").hidden && $("#new-order").hidden) $("#concurrency").hidden = true;
  renderMerge(r);
}

function renderMerge(r) {
  const m = r.merge;
  const applied = (x) => Object.entries(x.applied || {}).map(([t, o]) => `${t}: ${Object.entries(o).filter(([, c]) => c).map(([k, c]) => `${c} ${k}`).join(", ")}`).join("; ");
  const firstWhy = (x) => (x.first_conflicts || []).slice(0, 2).map((c) => `${esc(c.table)} ${esc(String(Object.values(c.pk)[0] || "").slice(0, 8))}: ${esc(c.reason)}`).join("; ");
  if (r.status === "merged" && m && m.replay && m.replay.merged) {
    $("#merge").innerHTML = `<div class="box ok"><strong>Merged after a replay, without asking again.</strong>
      <p>Production changed while you were deciding (${firstWhy(m.replay)}). You countersigned the rule, so Countersign replayed the agent's statements on current production. The new change has ${m.replay.rows_after} row changes (you reviewed ${m.replay.rows_before}) and passed every check against the rule you countersigned. Post-check: ${esc(m.replay.merge.postcondition)}. ${esc(applied(m.replay.merge))}</p>
      <button type="button" class="ghost small" id="show-replay">Show the replayed change</button></div>`;
    $("#show-replay").addEventListener("click", () => follow(m.replay.run));
  } else if (r.status === "merged" && m) {
    $("#merge").innerHTML = `<div class="box ok"><strong>Merged.</strong> Production changed exactly as approved (post-check: ${esc(m.postcondition)}). ${esc(applied(m))}</div>`;
  } else if (r.status === "conflict" && m && m.replay) {
    $("#merge").innerHTML = `<div class="box bad"><strong>Production changed, and the replayed change no longer fits the rule you countersigned. Nothing was applied.</strong>
      <p>First conflict: ${firstWhy(m.replay)}. Countersign replayed the agent's statements on current production: ${m.replay.rows_after} row changes (you reviewed ${m.replay.rows_before}). It needs your decision.</p>
      <button type="button" id="show-replay">Review the replayed change</button></div>`;
    $("#show-replay").addEventListener("click", () => follow(m.replay.run));
  } else if (r.status === "conflict" && m) {
    $("#merge").innerHTML = `<div class="box bad"><strong>Merge stopped. Nothing was applied.</strong><ul>${m.conflicts.slice(0, 6).map((c) => `<li>${esc(c.table)} <code>${esc(Object.values(c.pk)[0] || "")}</code>: ${esc(c.reason)}</li>`).join("")}</ul>
      <p>Replay the agent's own statements on current production and check the same intent again.</p><button id="rebase" type="button">Replay on current production</button></div>`;
    $("#rebase").addEventListener("click", rebase);
  } else if (r.status === "rejected") {
    $("#merge").innerHTML = `<div class="box bad">Rejected. The branch was discarded; production is unchanged.</div>`;
  } else {
    $("#merge").innerHTML = "";
  }
}

function renderMissing(r) {
  const c = (r.verdict?.checks || []).find((k) => k.id === "scope.complete" && !k.ok && k.rows?.length);
  if (!c) return "";
  const cols = (t) => KEY_COLS[t] || [];
  return `<div class="grp outside"><h4><span>Left unchanged, but the declared condition selects them</span><span>${esc(c.detail.split(" ")[0])} rows</span></h4>
    <table><thead><tr><th>Change</th><th>Key</th><th>Values</th></tr></thead><tbody>${c.rows.map((x) => `<tr class="missing violates"><td class="op">missing</td><td><code>${esc(String(Object.values(x.pk)[0]).slice(0, 8))}</code></td><td>${cols(x.table).map((k) => esc(x.row[k])).join(" · ")}</td></tr>`).join("")}</tbody></table></div>`;
}

function renderChanges(r) {
  const ch = r.changes || [];
  if (!ch.length) { $("#changes").innerHTML = (renderMissing(r) || "") + `<p class="empty">${r.status === "running" ? "Changes appear when the agent finishes." : "No rows changed."}</p>`; return; }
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
      const nm = (v) => { const l = (r.labels || {})[String(v).toLowerCase()]; return l ? `${esc(l.split(" <")[0])} <code>${esc(String(v).slice(0, 8))}</code>` : esc(v); };
      const show = x.op === "update" ? x.changed.map((k) => `<code>${esc(k)}</code> <span class="old">${nm(x.old[k])}</span> ${nm(x.new[k])}`).join("<br>")
        : cols.map((k) => esc((x.new || x.old)[k])).join(" · ");
      return `<tr class="${x.op}${bad.has(`${t}|${JSON.stringify(x.pk)}`) ? " violates" : ""}"><td class="op">${x.op}</td><td><code>${esc(String(Object.values(x.pk)[0]).slice(0, 8))}</code></td><td>${show}</td></tr>`;
    }).join("");
    return `<div class="grp${outside ? " outside" : ""}"><h4><span>${esc(t)}${outside ? " (not declared: changed indirectly)" : ""}</span><span>${counts}</span></h4>
      <table><thead><tr><th>Change</th><th>Key</th><th>Values</th></tr></thead><tbody>${body}</tbody></table>
      ${rows.length > 40 ? `<p class="more">and ${rows.length - 40} more</p>` : ""}</div>`;
  }).join("") + renderMissing(r) + (r.changes_total > ch.length ? `<p class="more">Showing ${ch.length} of ${r.changes_total} changes.</p>` : "");
}

async function approve() {
  const r = state.run; if (!r) return;
  $("#approve").disabled = true;
  const mode = $("#approve-rule").checked ? "rule" : "rows";
  try { await api(`/api/runs/${r.id}/approve`, { method: "POST", body: JSON.stringify({ digest: r.digest, mode }) }); }
  catch (e) { toast(e.message); }
  follow(r.id); refreshCounts();
}
async function reject() { const r = state.run; if (!r) return; await api(`/api/runs/${r.id}/reject`, { method: "POST" }).catch((e) => toast(e.message)); follow(r.id); }
async function retry() { const r = state.run; if (!r) return; start({ task: r.task, agent: "live", feedback_from: r.id }); }
async function rebase() { const r = state.run; if (!r) return; try { const { run } = await api(`/api/runs/${r.id}/rebase`, { method: "POST" }); follow(run); } catch (e) { toast(e.message); } }
async function editProd(kind) {
  const r = state.run; if (!r) return;
  try { const out = await api(`/api/runs/${r.id}/edit-production`, { method: "POST", body: JSON.stringify({ kind }) }); toast(`Production changed: ${out.edited.change}. Now try to countersign.`); }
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
