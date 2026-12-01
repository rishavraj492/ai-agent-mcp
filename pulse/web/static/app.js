"use strict";

const $ = (id) => document.getElementById(id);
const state = { run: null, theme: null, rating: "", q: "", offset: 0, data: null, labels: {} };
const PAGE = 50;

class LoginRequired extends Error {}

async function api(path, options) {
  // Relative paths: same origin locally, and through the Vercel rewrite when hosted.
  const res = await fetch(path.replace(/^\//, ""), { credentials: "same-origin", ...options });
  const body = await res.json().catch(() => ({}));
  if (res.status === 401 && !path.startsWith("/api/login")) {
    showLogin();
    throw new LoginRequired(body.detail || "Log in to continue.");
  }
  if (!res.ok && !("ok" in body)) throw new Error(body.detail || `Request failed (${res.status})`);
  return body;
}

function showLogin() {
  $("login").hidden = false;
  $("app").hidden = true;
  $("password").focus();
}

async function login(e) {
  e.preventDefault();
  const err = $("login-error");
  err.hidden = true;
  const res = await fetch("api/login", {
    method: "POST", credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ password: $("password").value }),
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    err.textContent = body.detail || "That didn't work. Try again.";
    err.hidden = false;
    return;
  }
  $("password").value = "";
  $("login").hidden = true;
  $("app").hidden = false;
  $("logout").hidden = false;
  await loadRuns();
}

let statusTimer;
async function pollStatus() {
  clearTimeout(statusTimer);
  const s = await api("/api/status").catch(() => null);
  if (!s) return;
  if (s.running) {
    notice(`This week's run is in progress${s.stage ? ` (${s.stage})` : ""}. The page updates when it finishes.`);
    statusTimer = setTimeout(pollStatus, 20000);
  } else if (s.status === "failed" && s.error) {
    notice(`The last run failed at ${s.error}`, "error");
  } else if (s.status === "ok" && state.wasRunning) {
    notice("This week's run finished.", "ok");
    await loadRuns();
  }
  state.wasRunning = Boolean(s.running);
}

function notice(text, kind = "info") {
  const el = $("notice");
  el.textContent = text;
  el.dataset.kind = kind;
  el.hidden = !text;
}

function fmtDate(iso) {
  return new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short" });
}

// ---------------------------------------------------------------- loading
async function loadRuns() {
  const { runs } = await api("/api/runs");
  const sel = $("run");
  sel.innerHTML = "";
  for (const id of runs) {
    const [year, week] = id.split("-W");
    sel.add(new Option(`Week ${Number(week)}, ${year}`, id));
  }
  if (!runs.length) {
    notice("No data yet. Run `python -m pulse ingest` and `python -m pulse clean` first.", "error");
    return;
  }
  state.run = runs[0];
  await loadRun();
}

async function loadRun() {
  const d = await api(`/api/runs/${state.run}`);
  state.data = d;
  state.theme = null;
  state.labels = Object.fromEntries((d.themes || []).map((t) => [t.id, t.label]));
  renderFigures(d);
  renderThemes(d);
  renderPulse(d);
  renderActions(d);
  await loadReviews(true);
}

async function loadReviews(reset) {
  if (reset) state.offset = 0;
  const p = new URLSearchParams({ offset: state.offset, limit: PAGE });
  if (state.theme) p.set("theme", state.theme);
  if (state.rating) p.set("rating", state.rating);
  if (state.q) p.set("q", state.q);
  const r = await api(`/api/runs/${state.run}/reviews?${p}`);
  renderReviews(r, reset);
}

// --------------------------------------------------------------- rendering
function renderFigures(d) {
  $("f-reviews").textContent = (d.clean_reviews ?? d.raw_reviews ?? 0).toLocaleString("en-IN");
  if (d.window) {
    $("f-window").textContent = `${fmtDate(d.window.start)} – ${fmtDate(d.window.end)}`;
  }
  const themes = (d.themes || []).filter((t) => !t.bucket);
  $("f-themes").textContent = themes.length || "–";
  $("f-watch").textContent = d.selection ? d.selection.watchlist : "–";
}

function renderThemes(d) {
  const list = $("theme-list");
  list.innerHTML = "";
  document.querySelector(".legend").hidden = !d.themes;
  if (!d.themes) {
    list.innerHTML = `<li class="empty">Themes appear after <code>python -m pulse theme</code> runs for this week.</li>`;
    return;
  }
  const max = Math.max(...d.themes.map((t) => t.share), 0.01);
  for (const t of d.themes) {
    const li = document.createElement("li");
    const s = t.sentiment || {};
    const total = (s.neg || 0) + (s.neu || 0) + (s.pos || 0) || 1;
    const meta = t.bucket
      ? `${t.count.toLocaleString("en-IN")} reviews, not a theme`
      : [
          `${t.count.toLocaleString("en-IN")} reviews`,
          t.avg_rating ? `avg ${t.avg_rating.toFixed(1)}★` : null,
          t.trend ? `${t.trend} vs prior 2 weeks` : null,
        ].filter(Boolean).join(", ");
    li.innerHTML = `
      <button class="theme ${t.bucket ? "theme-bucket" : ""}" type="button" aria-pressed="false">
        <span class="theme-top">
          <span class="theme-name"></span>
          <span class="theme-share">${Math.round(t.share * 100)}%</span>
        </span>
        <span class="theme-meta">${meta}${t.risk_count ? ` <span class="risk">${t.risk_count} fraud or money-lost</span>` : ""}</span>
        <span class="track"><span class="bar-fill" style="width:0">
          <span class="seg-neg" style="width:${((s.neg || 0) / total) * 100}%"></span>
          <span class="seg-neu" style="width:${((s.neu || 0) / total) * 100}%"></span>
          <span class="seg-pos" style="width:${((s.pos || 0) / total) * 100}%"></span>
        </span></span>
      </button>`;
    li.querySelector(".theme-name").textContent = t.label;
    const btn = li.querySelector("button");
    btn.title = t.description || "";
    btn.addEventListener("click", () => selectTheme(t.id, btn));
    list.appendChild(li);
    // One orchestrated moment: bars grow to their share on load.
    requestAnimationFrame(() => {
      li.querySelector(".bar-fill").style.width = `${(t.share / max) * 100}%`;
    });
  }
}

function selectTheme(id, btn) {
  const same = state.theme === id;
  state.theme = same ? null : id;
  document.querySelectorAll(".theme").forEach((b) => b.setAttribute("aria-pressed", "false"));
  if (!same) btn.setAttribute("aria-pressed", "true");
  $("clear-theme").hidden = !state.theme;
  loadReviews(true);
}

function stars(n) {
  return `<span class="stars" aria-label="${n} out of 5 stars">${"★".repeat(n)}<span class="off">${"★".repeat(5 - n)}</span></span>`;
}

function renderReviews(r, reset) {
  const list = $("review-list");
  if (reset) list.innerHTML = "";
  const label = state.theme ? state.labels[state.theme] : null;
  $("review-count").textContent = `${r.total.toLocaleString("en-IN")} ${label ? `in ${label}` : "total"}`;
  if (!r.total) {
    list.innerHTML = `<li class="empty">No reviews match these filters. Clear the search or pick another rating.</li>`;
  }
  for (const item of r.items) {
    const li = document.createElement("li");
    li.className = "review";
    const theme = item.theme_id ? state.labels[item.theme_id] || item.theme_id.replace("_", " ") : null;
    const tone = item.sentiment === "neg" ? "tag-neg" : item.sentiment === "pos" ? "tag-pos" : "";
    li.innerHTML = `
      <div class="review-head">
        ${stars(item.rating)}
        <span>${fmtDate(item.date)}</span>
        ${theme ? `<span class="tag ${tone}"></span>` : ""}
        ${item.risk ? `<span class="risk">fraud / money-lost claim</span>` : ""}
      </div>
      <p class="review-text"></p>`;
    li.querySelector(".review-text").textContent = item.text;
    if (theme) li.querySelector(".tag").textContent = theme;
    list.appendChild(li);
  }
  state.offset += r.items.length;
  $("more").hidden = state.offset >= r.total;
}

function mdToHtml(md) {
  const esc = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  const inline = (s) => esc(s).replace(/\\([\\`*_\[\]<>#|])/g, "$1")
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>").replace(/(^|\s)\*(.+?)\*(?=\s|$)/g, "$1<em>$2</em>");
  const out = [];
  let list = null;
  for (const line of md.split("\n")) {
    const li = line.match(/^\d+\.\s+(.*)/);
    if (!li && list) { out.push(`</${list}>`); list = null; }
    if (/^# /.test(line)) out.push(`<h1>${inline(line.slice(2))}</h1>`);
    else if (/^## /.test(line)) out.push(`<h2>${inline(line.slice(3))}</h2>`);
    else if (/^> /.test(line)) out.push(`<blockquote>${inline(line.slice(2))}</blockquote>`);
    else if (li) { if (!list) { out.push("<ol>"); list = "ol"; } out.push(`<li>${inline(li[1])}</li>`); }
    else if (line.trim()) out.push(`<p>${inline(line)}</p>`);
  }
  if (list) out.push(`</${list}>`);
  return out.join("\n");
}

function renderPulse(d) {
  const body = $("pulse-body");
  if (d.pulse) {
    body.innerHTML = mdToHtml(d.pulse.markdown);
    $("pulse-state").textContent = d.pulse.passed ? "passed all checks" : "did not pass checks";
  } else {
    body.innerHTML = `<p class="empty">The pulse appears after <code>python -m pulse compose</code> runs for this week.</p>`;
    $("pulse-state").textContent = "not written yet";
  }
}

function renderActions(d) {
  const doc = $("open-doc");
  doc.hidden = !d.doc_url;
  if (d.doc_url) doc.href = d.doc_url;
  const ready = Boolean(d.pulse && d.pulse.passed);
  $("add-doc").disabled = !ready || !d.doc_url;
  $("draft").disabled = !ready || !d.recipient_ready;
  $("draft").title = !ready ? "Write this week's pulse first"
    : !d.recipient_ready ? "Set PULSE_EMAIL_TO and PULSE_ALLOWED_RECIPIENTS in .env" : "";
  $("add-doc").title = !ready ? "Write this week's pulse first" : !d.doc_url ? "Set PULSE_DOC_ID in .env" : "";
}

// ----------------------------------------------------------------- actions
function confirmAction(title, text, okLabel) {
  return new Promise((resolve) => {
    const dlg = $("confirm");
    $("confirm-title").textContent = title;
    $("confirm-text").textContent = text;
    $("confirm-ok").textContent = okLabel;
    dlg.addEventListener("close", () => resolve(dlg.returnValue === "ok"), { once: true });
    dlg.showModal();
  });
}

async function deliver(step) {
  const isDraft = step === "draft";
  const ok = await confirmAction(
    isDraft ? "Create Gmail draft?" : "Add this week to the Doc?",
    isDraft
      ? "A draft with this week's pulse goes to your Gmail Drafts folder, addressed to you. Nothing is sent."
      : "This week's pulse is added to the end of your Google Doc.",
    isDraft ? "Create draft" : "Add to Doc",
  );
  if (!ok) return;
  const btn = $(isDraft ? "draft" : "add-doc");
  btn.disabled = true;
  notice(isDraft ? "Creating the draft…" : "Adding to the Doc…");
  try {
    const r = await api(`/api/runs/${state.run}/deliver`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ steps: [step], force: false }),
    });
    if (r.error) { notice(r.error, "error"); return; }
    const res = r[step];
    if (res.status === "done") {
      notice(isDraft ? "Draft created. Open Gmail › Drafts to review and send it." : "Added to the Google Doc.", "ok");
    } else if (res.status === "skipped") {
      notice(`Nothing new: ${res.detail}.`);
    } else {
      notice(res.detail || "That didn't work. Check the run log.", "error");
    }
    await loadRun();
  } catch (e) {
    notice(e.message, "error");
  } finally {
    renderActions(state.data);
  }
}

// ------------------------------------------------------------------ wiring
$("run").addEventListener("change", (e) => { state.run = e.target.value; loadRun(); });
$("clear-theme").addEventListener("click", () => {
  state.theme = null;
  document.querySelectorAll(".theme").forEach((b) => b.setAttribute("aria-pressed", "false"));
  $("clear-theme").hidden = true;
  loadReviews(true);
});
$("more").addEventListener("click", () => loadReviews(false));
$("filters").addEventListener("submit", (e) => e.preventDefault());
let timer;
$("q").addEventListener("input", (e) => {
  clearTimeout(timer);
  timer = setTimeout(() => { state.q = e.target.value.trim(); loadReviews(true); }, 250);
});
document.querySelectorAll(".stars-filter button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll(".stars-filter button").forEach((x) => x.setAttribute("aria-pressed", "false"));
  b.setAttribute("aria-pressed", "true");
  state.rating = b.dataset.rating;
  loadReviews(true);
}));
$("draft").addEventListener("click", () => deliver("draft"));
$("add-doc").addEventListener("click", () => deliver("doc"));

$("login-form").addEventListener("submit", (e) => login(e).catch((x) => notice(x.message, "error")));
$("logout").addEventListener("click", async () => {
  await fetch("api/logout", { method: "POST", credentials: "same-origin" });
  showLogin();
  $("logout").hidden = true;
});

async function boot() {
  const res = await fetch("api/session", { credentials: "same-origin" });
  if (!res.ok) {
    notice(`Can't reach the server (HTTP ${res.status}). It may still be starting; refresh in a minute.`, "error");
    return;
  }
  const s = await res.json();
  if (!s.logged_in) {
    if (s.password_required) { showLogin(); return; }
    notice("This server only answers requests from this computer. Set PULSE_UI_PASSWORD to use it remotely.", "error");
    return;
  }
  $("logout").hidden = !s.password_required;
  await loadRuns();
  await pollStatus();
}

boot().catch((e) => { if (!(e instanceof LoginRequired)) notice(e.message, "error"); });
