// Chat page for the deployed service (Phase 6). Plain JS, no framework, no build step.
// It calls the same public endpoints anyone can: GET /limits and POST /ask.
// Every value from the server is written with textContent (never parsed as HTML), so an
// answer can never inject markup or script into the page.
"use strict";

const $ = (id) => document.getElementById(id);

// One conversation per page load: the server keeps short session memory under this ID.
const SESSION_ID = "web-" + Array.from(crypto.getRandomValues(new Uint8Array(8)),
  (b) => b.toString(16).padStart(2, "0")).join("");

function show(el, on) { el.hidden = !on; }

async function loadQuota() {
  const el = $("quota");
  try {
    const r = await fetch("/limits");
    if (!r.ok) throw new Error("HTTP " + r.status);
    const q = (await r.json()).real_mode;
    if (!q.available) {
      el.textContent = "Real mode is not available on this deployment; answers use mock mode.";
      $("mode-real").disabled = true;
      return;
    }
    const tokens = q.tokens_left_today.toLocaleString("en-IN");
    const yours = q.left_for_you_today;
    let text = `Real mode today (UTC): ${tokens} of ${q.daily_token_budget.toLocaleString("en-IN")} tokens left` +
      `, ${yours} real answer${yours === 1 ? "" : "s"} left for you.`;
    if (q.cooldown_s > 0) text += ` Paused for ${q.cooldown_s} s after a provider rate limit.`;
    el.textContent = text;
  } catch (e) {
    el.textContent = "Could not read today's quota (the service may still be waking up).";
  }
}

function render(a) {
  $("answer").textContent = a.answer;
  $("r-mode").textContent = a.mode === "real" ? `real LLM (${a.llm_model || "unknown model"})` : "mock";
  $("r-status").textContent = a.status + (a.grounded ? ", grounded in the sources" : "");
  $("r-sources").textContent = a.sources.length ? a.sources.join(", ") : "none";
  $("r-order").textContent = a.order
    ? `${a.order.record_id}: ${a.order.status}, ${a.order.category}, Rs ${a.order.order_value_inr.toLocaleString("en-IN")}` +
      `, placed ${a.order.days_since_created} day${a.order.days_since_created === 1 ? "" : "s"} ago` +
      (a.order.delayed_shipment ? ", delayed" : "")
    : "none";
  $("r-escalate").textContent = a.escalate ? "yes, to a human agent" : "no";
  $("r-latency").textContent = `${(a.latency_ms / 1000).toFixed(1)} s on the server`;
  $("r-trace").textContent = a.trace_id;
  $("r-traced").textContent = a.traced
    ? "(sent to Langfuse)"
    : "(no Langfuse trace for this answer: mock traffic is sampled; the ID is still in the logs)";
  const note = $("mode-note");
  note.textContent = a.mode_note || "";
  show(note, Boolean(a.mode_note));
  show($("result"), true);
}

function errorText(status, body) {
  if (status === 429) return "Too many questions in a minute. Wait a moment and try again.";
  if (status === 503) return "The server is busy with other answers. Try again in a few seconds.";
  if (status === 422) return "That question could not be accepted (it must be 1 to 2,000 characters).";
  if (status === 502 || status === 504) return "The service is waking up. Try again in a minute.";
  const detail = body && typeof body.detail === "string" ? body.detail : "";
  return `Something went wrong (HTTP ${status})${detail ? ": " + detail : ""}.`;
}

async function ask(event) {
  event.preventDefault();
  const query = $("query").value.trim();
  if (!query) return;
  const mode = document.querySelector("input[name=mode]:checked").value;
  const send = $("send");
  send.disabled = true;
  show($("busy"), true);
  show($("error"), false);
  $("busy").textContent = mode === "real"
    ? "Waiting for the real LLM (10 to 60 seconds)…"
    : "Waiting for an answer (longer if the service is waking up)…";
  try {
    const r = await fetch("/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query, session_id: SESSION_ID, mode }),
    });
    let body = null;
    try { body = await r.json(); } catch (_) { /* not JSON, e.g. the host's 502 page */ }
    if (!r.ok || !body) throw Object.assign(new Error(errorText(r.status, body)), { shown: true });
    render(body);
  } catch (e) {
    $("error").textContent = e.shown ? e.message : "Could not reach the service. Check your connection and try again.";
    show($("error"), true);
  } finally {
    send.disabled = false;
    show($("busy"), false);
    if (mode === "real") loadQuota();
  }
}

document.addEventListener("DOMContentLoaded", () => {
  $("ask").addEventListener("submit", ask);
  for (const b of $("samples").querySelectorAll("button")) {
    b.addEventListener("click", () => { $("query").value = b.textContent; $("query").focus(); });
  }
  loadQuota();
});
