"use strict";

const CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"];
const DIETS = [["veg", "Vegetarian"], ["jain", "Jain"], ["eggetarian", "Eggetarian"], ["nonveg", "Non-veg"]];
const ALLERGENS = ["peanut", "tree_nut", "dairy", "gluten", "soy", "egg", "shellfish"];
const STATUSES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"];
const SUGGESTIONS = [
  "order something spicy under 300 that arrives in 30 minutes",
  "a light dinner without dairy under 350",
  "chicken biryani for two",
  "kuch meetha chahiye 150 ke andar",
  "my usual?",
];

const state = {
  token: localStorage.getItem("twiggy_token"),
  profile: null,
  conversationId: null,
  orders: new Map(),
  speak: false,
  busy: false,
  lexicon: [],
  listening: false,
  speaking: false,
};
let stopMic = () => {};

const $ = (sel) => document.querySelector(sel);
const el = (tag, attrs = {}, ...children) => {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const c of children.flat()) if (c != null) node.append(c.nodeType ? c : document.createTextNode(c));
  return node;
};
const rupees = (n) => `₹${Number(n).toLocaleString("en-IN")}`;
const escapeHtml = (s) => s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const markdown = (s) => escapeHtml(s)
  .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
  .replace(/`([^`]+)`/g, "<code>$1</code>")
  .replace(/^\s*[-*] (.+)$/gm, "• $1")
  .replace(/\n/g, "<br>");

// ---------- API ----------
async function api(path, opts = {}) {
  const res = await fetch(path, {
    ...opts,
    headers: { "Content-Type": "application/json", ...(state.token ? { Authorization: `Bearer ${state.token}` } : {}), ...(opts.headers || {}) },
  });
  if (res.status === 401 && state.token) { logout(); throw new Error("Session expired"); }
  const body = res.headers.get("content-type")?.includes("json") ? await res.json() : null;
  if (!res.ok) throw new Error(body?.error?.message || body?.detail?.[0]?.msg || `HTTP ${res.status}`);
  return body;
}

async function* readSSE(response) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let idx;
    while ((idx = buf.indexOf("\n\n")) >= 0) {
      const chunk = buf.slice(0, idx);
      buf = buf.slice(idx + 2);
      const data = chunk.split("\n").filter((l) => l.startsWith("data: ")).map((l) => l.slice(6)).join("\n");
      if (data) yield JSON.parse(data);
    }
  }
}

// ---------- Auth ----------
function fillSelects() {
  document.querySelectorAll(".city-select").forEach((s) => { s.innerHTML = CITIES.map((c) => `<option>${c}</option>`).join(""); });
  document.querySelectorAll(".diet-select").forEach((s) => { s.innerHTML = DIETS.map(([v, l]) => `<option value="${v}">${l}</option>`).join(""); });
  document.querySelectorAll("fieldset.allergens").forEach((f) => {
    ALLERGENS.forEach((a) => f.append(el("label", {}, el("input", { type: "checkbox", name: "allergens", value: a }), a.replace("_", " "))));
  });
}

function formData(form) {
  const fd = new FormData(form);
  const out = Object.fromEntries([...fd.entries()].filter(([k]) => k !== "allergens"));
  out.allergens = fd.getAll("allergens");
  if (out.budget) out.budget = Number(out.budget);
  return out;
}

function showAuth() { $("#auth").classList.remove("hidden"); $("#app").classList.add("hidden"); }

async function showApp() {
  $("#auth").classList.add("hidden");
  $("#app").classList.remove("hidden");
  state.profile = await api("/api/me");
  renderProfileChip();
  await refreshCart();
  (await api("/api/orders")).forEach((o) => state.orders.set(o.order_id, o));
  renderOrders();
  listenEvents();
  loadSuggestions();
  api("/api/voice/lexicon").then((r) => { state.lexicon = r.words || []; }).catch(() => {});
  if (!$("#messages").children.length) greet();
}

async function loadSuggestions() {
  const box = $("#suggestions");
  box.innerHTML = "";
  let chips = SUGGESTIONS;
  try {
    const data = await api("/api/suggestions");
    if (data.chips?.length) chips = data.chips;
    if (data.summary) box.append(el("span", { class: "muted" }, data.summary));
  } catch { /* keep the default chips */ }
  chips.forEach((s) => box.append(el("button", { onclick: () => send(s) }, s)));
}

function greet() {
  const p = state.profile;
  const usual = p.usual_orders?.[0];
  addMessage("assistant", usual
    ? `Hi ${p.name}! Your usual **${usual.dish_name}** from ${usual.restaurant_name} again, or something new?`
    : `Hi ${p.name}! Tell me what you feel like eating. I'll keep it ${p.diet}${p.allergens.length ? `, without ${p.allergens.join(", ")}` : ""}, and I always show you the cart before ordering.`);
}

function renderProfileChip() {
  const p = state.profile;
  $("#profile-chip").textContent = `${p.city} · ${p.diet} · ${p.allergens.length ? "no " + p.allergens.join(", ") : "no allergens"} · budget ${rupees(p.budget)}`;
}

function logout() {
  if (state.token) fetch("/api/auth/logout", { method: "POST", headers: { Authorization: `Bearer ${state.token}` } }).catch(() => {});
  localStorage.removeItem("twiggy_token");
  location.reload();
}

// ---------- Chat ----------
function addMessage(role, text) {
  const node = el("div", { class: `msg ${role}` });
  if (role === "assistant") node.append(el("div", { class: "trace" }), el("div", { class: "text" }), el("div", { class: "cards" }));
  else node.textContent = text;
  if (role === "assistant" && text) node.querySelector(".text").innerHTML = markdown(text);
  $("#messages").append(node);
  node.scrollIntoView({ block: "end" });
  return node;
}

function toolNode(ev) {
  const args = JSON.stringify(ev.args || {});
  return el("details", { class: "tool", "data-id": ev.id },
    el("summary", {}, "🔧 ", el("b", {}, ev.name), `(${args.length > 90 ? args.slice(0, 90) + "…" : args}) `, el("span", { class: "result" }, "…")),
    el("pre", {}, JSON.stringify(ev.args || {}, null, 2)));
}

function previewCard(p) {
  const card = el("div", { class: "card preview" },
    el("h4", {}, `Confirm order · ${p.restaurant_name}`),
    ...p.items.map((i) => el("div", { class: "line" }, el("span", {}, `${i.quantity} × ${i.name}`), el("span", {}, rupees(i.line_total)))),
    el("div", { class: "line total" }, el("span", {}, "Total"), el("span", {}, rupees(p.total))),
    el("div", { class: "line muted" }, el("span", {}, `ETA ${p.eta_minutes} min`), el("span", {}, p.delivery_address)),
    ...[...(p.warnings || []), ...(p.extra_reasons || []).map((r) => `Needs a second confirmation: ${r}`)].map((w) => el("div", { class: "warn" }, "⚠ " + w)),
  );
  const buttons = el("div", { class: "buttons" },
    el("button", { class: "primary", onclick: () => send("yes") }, p.approvals_needed > 1 ? "Yes (asks again)" : "Yes, place order"),
    el("button", { onclick: () => send("no") }, "No"));
  card.append(buttons);
  return card;
}

function orderCard(o) {
  return el("div", { class: "card" }, el("h4", {}, `🛵 ${o.order_id} · ${o.status.replaceAll("_", " ")}`),
    el("div", { class: "line" }, el("span", {}, o.restaurant_name), el("span", {}, rupees(o.total))));
}

async function send(text) {
  text = text.trim();
  if (!text || state.busy) return;
  stopMic(true);
  state.busy = true;
  document.querySelectorAll(".preview .buttons button").forEach((b) => (b.disabled = true));
  addMessage("user", text);
  const node = addMessage("assistant", "");
  const textEl = node.querySelector(".text");
  const trace = node.querySelector(".trace");
  const cards = node.querySelector(".cards");
  let full = "";
  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${state.token}` },
      body: JSON.stringify({ message: text, conversation_id: state.conversationId }),
    });
    if (!res.ok) throw new Error((await res.json()).error?.message || `HTTP ${res.status}`);
    for await (const ev of readSSE(res)) {
      switch (ev.type) {
        case "start": state.conversationId = ev.conversation_id; break;
        case "text": full += ev.delta; textEl.innerHTML = markdown(full); break;
        case "constraints": trace.append(el("div", {}, ...ev.added.map((a) => el("span", { class: "badge" }, "🛡 " + a)))); break;
        case "tool_call": trace.append(toolNode(ev)); break;
        case "tool_result": {
          const t = trace.querySelector(`[data-id="${CSS.escape(ev.id)}"] .result`);
          if (t) { t.textContent = (ev.ok ? "→ " : "✗ ") + ev.summary; t.className = "result " + (ev.ok ? "ok" : "bad"); }
          break;
        }
        case "cart": renderCart(ev.cart); break;
        case "preview": cards.append(previewCard(ev.preview)); break;
        case "order": upsertOrder(ev.order); if (ev.order.status === "PLACED") cards.append(orderCard(ev.order)); break;
        case "error": full += `\n⚠ ${ev.message}`; textEl.innerHTML = markdown(full); break;
      }
      node.scrollIntoView({ block: "end" });
    }
  } catch (e) {
    textEl.innerHTML = markdown(`⚠ ${e.message}`);
  } finally {
    state.busy = false;
    if (state.speak && full) speak(full);
  }
}

// ---------- Cart & orders ----------
async function refreshCart() { renderCart(await api("/api/cart")); }

function renderCart(cart) {
  const box = $("#cart");
  box.innerHTML = "";
  if (!cart || !cart.items.length) { box.append(el("p", { class: "muted" }, "Empty. Ask Genie for something tasty.")); return; }
  box.append(el("div", { class: "muted" }, cart.restaurant_name));
  cart.items.forEach((i) => box.append(el("div", { class: "cart-item" },
    el("span", { class: i.veg_type }, "●"),
    el("span", { class: "name" }, i.added_by ? `${i.name} · ${i.added_by}` : i.name),
    el("button", { onclick: () => setQty(i.dish_id, i.quantity - 1) }, "−"),
    el("span", {}, String(i.quantity)),
    el("button", { onclick: () => setQty(i.dish_id, i.quantity + 1) }, "+"),
    el("span", {}, rupees(i.line_total)))));
  box.append(el("div", { class: "card" },
    el("div", { class: "line total" }, el("span", {}, "Total"), el("span", {}, rupees(cart.total))),
    el("div", { class: "line muted" }, el("span", {}, cart.eta_minutes ? `ETA ${cart.eta_minutes} min` : ""), el("span", {}, `budget ${rupees(cart.budget)}`)),
    ...cart.warnings.map((w) => el("div", { class: "warn" }, "⚠ " + w))));
}

async function setQty(dishId, qty) {
  try { renderCart(await api(`/api/cart/items/${dishId}`, { method: "PATCH", body: JSON.stringify({ quantity: qty }) })); }
  catch (e) { alert(e.message); }
}

function upsertOrder(o) { state.orders.set(o.order_id, o); renderOrders(); }

function renderOrders() {
  const box = $("#orders");
  box.innerHTML = "";
  const list = [...state.orders.values()].sort((a, b) => b.placed_at.localeCompare(a.placed_at)).slice(0, 6);
  if (!list.length) { box.append(el("p", { class: "muted" }, "No orders yet.")); return; }
  list.forEach((o) => {
    const idx = STATUSES.indexOf(o.status);
    box.append(el("div", { class: "order" },
      el("div", { class: "line" }, el("span", { class: "status" }, o.status.replaceAll("_", " ")), el("span", {}, rupees(o.total))),
      el("div", { class: "muted" }, `${o.restaurant_name} · ${o.order_id}`),
      o.status === "CANCELLED" ? null : el("div", { class: "steps" }, ...STATUSES.map((_, i) => el("span", { class: i <= idx ? "done" : "" }))),
      o.status !== "DELIVERED" && o.status !== "CANCELLED" ? el("div", { class: "muted" }, `~${o.minutes_remaining} min left`) : null,
      o.can_cancel ? el("button", { onclick: () => cancelOrder(o.order_id) }, "Cancel") : null));
  });
}

async function cancelOrder(id) {
  if (!confirm("Cancel this order?")) return;
  try { upsertOrder(await api(`/api/orders/${id}/cancel`, { method: "POST", body: "{}" })); } catch (e) { alert(e.message); }
}

let eventsAbort = null;
async function listenEvents() {
  eventsAbort?.abort();
  eventsAbort = new AbortController();
  try {
    const res = await fetch("/api/events", { headers: { Authorization: `Bearer ${state.token}` }, signal: eventsAbort.signal });
    for await (const ev of readSSE(res)) {
      if (ev.type === "cart") { renderCart(ev.cart); continue; }
      if (ev.type !== "order") continue;
      const prev = state.orders.get(ev.order.order_id);
      upsertOrder(ev.order);
      if (prev && prev.status !== ev.order.status) {
        const last = ev.order.timeline[ev.order.timeline.length - 1];
        addMessage("system", `🛵 ${ev.order.order_id}: ${ev.order.status.replaceAll("_", " ")}. ${last?.note || ""}`);
        if (state.speak) speak(`Your order is ${ev.order.status.replaceAll("_", " ").toLowerCase()}`);
      }
    }
  } catch (e) { if (e.name === "AbortError") return; }
  setTimeout(listenEvents, 3000);
}

// ---------- Voice ----------
function speak(text) {
  if (!("speechSynthesis" in window)) return;
  const clean = text.replace(/[*`#🎉🛵⚠🛡]/g, "").replace(/\s+/g, " ").trim();
  if (!clean) return;
  stopMic(true);
  state.speaking = true;
  const u = new SpeechSynthesisUtterance(clean);
  const hindi = /[\u0900-\u097F]/.test(clean) || $("#voice-lang")?.value === "hi-IN";
  u.lang = hindi ? "hi-IN" : "en-IN";
  const voices = speechSynthesis.getVoices();
  const match = voices.find((v) => v.lang === u.lang) || voices.find((v) => v.lang.startsWith(hindi ? "hi" : "en-IN"));
  if (match) u.voice = match;
  u.onend = () => { state.speaking = false; };
  u.onerror = () => { state.speaking = false; };
  speechSynthesis.cancel();
  speechSynthesis.speak(u);
}

function editDistance(a, b) {
  const dp = Array.from({ length: a.length + 1 }, (_, i) => [i]);
  for (let j = 1; j <= b.length; j++) dp[0][j] = j;
  for (let i = 1; i <= a.length; i++) {
    for (let j = 1; j <= b.length; j++) {
      dp[i][j] = Math.min(dp[i - 1][j] + 1, dp[i][j - 1] + 1, dp[i - 1][j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
    }
  }
  return dp[a.length][b.length];
}

function repairSpeech(text) {
  if (!text || !state.lexicon.length) return text;
  const words = state.lexicon;
  let out = text;
  // Replace a spoken phrase with the closest known dish or city when it is clearly the same words.
  for (const phrase of words) {
    if (phrase.length < 4) continue;
    const re = new RegExp(phrase.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "ig");
    if (re.test(out)) continue;
  }
  const tokens = out.split(/(\s+)/);
  const repaired = tokens.map((tok) => {
    const bare = tok.toLowerCase().replace(/[^a-z\u0900-\u097F]/g, "");
    if (bare.length < 4) return tok;
    let best = null;
    let bestScore = 99;
    for (const phrase of words) {
      if (phrase.includes(" ")) continue;
      const cand = phrase.toLowerCase();
      if (Math.abs(cand.length - bare.length) > 2) continue;
      const d = editDistance(bare, cand);
      if (d < bestScore) { bestScore = d; best = phrase; }
    }
    const limit = bare.length <= 5 ? 1 : 2;
    return best && bestScore > 0 && bestScore <= limit ? tok.replace(new RegExp(bare, "i"), best) : tok;
  });
  out = repaired.join("");
  // Two-word dish names, e.g. "masala dose" -> "Masala Dosa".
  for (const phrase of words) {
    if (!phrase.includes(" ")) continue;
    const parts = phrase.toLowerCase().split(/\s+/);
    const spoken = out.toLowerCase().split(/\s+/);
    for (let i = 0; i <= spoken.length - parts.length; i++) {
      const window = spoken.slice(i, i + parts.length);
      const dist = parts.reduce((n, p, k) => n + editDistance(window[k].replace(/[^a-z]/g, ""), p), 0);
      if (dist > 0 && dist <= parts.length) {
        const original = out.split(/\s+/);
        original.splice(i, parts.length, phrase);
        out = original.join(" ");
      }
    }
  }
  return out;
}

function setVoiceStatus(text) {
  const node = $("#voice-status");
  node.textContent = text || "";
  node.classList.toggle("hidden", !text);
}

function setupVoice() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  const mic = $("#btn-mic");
  const lang = $("#voice-lang");
  lang.value = localStorage.getItem("twiggy_voice_lang") || "en-IN";
  lang.onchange = () => localStorage.setItem("twiggy_voice_lang", lang.value);
  $("#btn-voice").onclick = (e) => {
    state.speak = !state.speak;
    e.currentTarget.classList.toggle("on", state.speak);
    e.currentTarget.textContent = state.speak ? "🔊" : "🔈";
  };
  if (!SR) {
    mic.disabled = true;
    mic.title = "Speech recognition needs Chrome or Edge";
    return;
  }
  let rec = null;
  let finalText = "";
  let discardOnEnd = false;

  const stop = (discard = false) => {
    if (discard) discardOnEnd = true;
    state.listening = false;
    mic.classList.remove("listening");
    try { rec?.stop(); } catch { /* already stopped */ }
  };
  stopMic = (discard = false) => stop(discard);

  mic.onclick = async () => {
    if (state.listening) { stop(); return; }
    if (state.speaking || state.busy) return;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      stream.getTracks().forEach((t) => t.stop());
    } catch {
      setVoiceStatus("Microphone permission is blocked. Allow the mic for this site, then try again.");
      return;
    }
    rec = new SR();
    rec.lang = lang.value;
    rec.interimResults = true;
    rec.continuous = true;
    rec.maxAlternatives = 3;
    finalText = "";
    discardOnEnd = false;
    state.listening = true;
    state.speak = true;
    $("#btn-voice").classList.add("on");
    $("#btn-voice").textContent = "🔊";
    mic.classList.add("listening");
    setVoiceStatus("Listening… speak now. Click the mic again when you are done.");
    rec.onresult = (e) => {
      if (state.speaking || state.busy || discardOnEnd) return;
      let interim = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const piece = e.results[i][0].transcript;
        if (e.results[i].isFinal) finalText += piece + " ";
        else interim += piece;
      }
      const heard = repairSpeech((finalText + interim).trim());
      $("#chat-input").value = heard;
      setVoiceStatus(heard ? `Heard: ${heard}` : "Listening…");
    };
    rec.onerror = (e) => {
      if (e.error === "no-speech") setVoiceStatus("I didn't hear anything. Click the mic and speak again.");
      else if (e.error === "not-allowed") setVoiceStatus("Microphone permission was denied.");
      else setVoiceStatus(`Voice error: ${e.error}`);
      stop();
    };
    rec.onend = () => {
      const discard = discardOnEnd;
      discardOnEnd = false;
      const heard = repairSpeech(finalText.trim() || $("#chat-input").value.trim());
      const wasListening = state.listening;
      state.listening = false;
      mic.classList.remove("listening");
      if (discard || state.speaking || state.busy) {
        if (discard) $("#chat-input").value = "";
        setVoiceStatus("");
        return;
      }
      if (heard) {
        $("#chat-input").value = "";
        setVoiceStatus("");
        send(heard);
      } else if (!wasListening) {
        setVoiceStatus("");
      }
    };
    rec.start();
  };
}

// ---------- Profile & MCP dialogs ----------
function openProfile() {
  const f = $("#profile-form");
  const p = state.profile;
  f.name.value = p.name; f.city.value = p.city; f.diet.value = p.diet; f.budget.value = p.budget; f.address.value = p.address;
  f.querySelectorAll('input[name="allergens"]').forEach((c) => (c.checked = p.allergens.includes(c.value)));
  $("#profile-dialog").showModal();
}

async function saveProfile(e) {
  e.preventDefault();
  try {
    state.profile = await api("/api/me", { method: "PATCH", body: JSON.stringify(formData($("#profile-form"))) });
    renderProfileChip();
    $("#profile-dialog").close();
    addMessage("system", "Profile updated. Genie will use it from your next message.");
  } catch (err) { alert(err.message); }
}

function openMcp() {
  $("#mcp-url").textContent = `${location.origin}/mcp`;
  $("#mcp-dialog").showModal();
}

async function generateMcpToken() {
  const { token } = await api("/api/me/mcp-token", { method: "POST" });
  const url = `${location.origin}/mcp`;
  $("#mcp-token").value = token;
  $("#mcp-cursor").value = JSON.stringify({ mcpServers: { twiggy: { url, headers: { Authorization: `Bearer ${token}` } } } }, null, 2);
  $("#mcp-claude").value = JSON.stringify({ mcpServers: { twiggy: { command: "npx", args: ["-y", "mcp-remote", url, "--header", `Authorization: Bearer ${token}`] } } }, null, 2);
}

// ---------- Boot ----------
function boot() {
  fillSelects();
  document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === t));
    $("#login-form").classList.toggle("hidden", t.dataset.tab !== "login");
    $("#signup-form").classList.toggle("hidden", t.dataset.tab !== "signup");
  }));
  const onAuth = (path, form) => async (e) => {
    e.preventDefault();
    $("#auth-error").textContent = "";
    try {
      const { token } = await api(path, { method: "POST", body: JSON.stringify(formData(form)) });
      state.token = token;
      localStorage.setItem("twiggy_token", token);
      await showApp();
    } catch (err) { $("#auth-error").textContent = err.message; }
  };
  $("#login-form").addEventListener("submit", onAuth("/api/auth/login", $("#login-form")));
  $("#signup-form").addEventListener("submit", onAuth("/api/auth/signup", $("#signup-form")));
  $("#chat-form").addEventListener("submit", (e) => { e.preventDefault(); const v = $("#chat-input").value; $("#chat-input").value = ""; send(v); });
  $("#btn-logout").onclick = logout;
  $("#btn-profile").onclick = openProfile;
  $("#profile-save").onclick = saveProfile;
  $("#btn-mcp").onclick = openMcp;
  $("#mcp-generate").onclick = generateMcpToken;
  $("#mcp-close").onclick = () => $("#mcp-dialog").close();
  $("#btn-new").onclick = () => { state.conversationId = null; $("#messages").innerHTML = ""; greet(); loadSuggestions(); };
  $("#btn-group").onclick = startGroup;
  $("#group-dialog-close").onclick = () => $("#group-dialog").close();
  $("#group-copy").onclick = async () => { await navigator.clipboard.writeText($("#group-link").value); };
  $("#group-close-link").onclick = async () => { await api("/api/groups/close", { method: "POST", body: "{}" }); $("#group-dialog").close(); };
  setupVoice();
  const groupMatch = location.pathname.match(/^\/group\/([^/]+)/);
  if (groupMatch) showGroupPage(groupMatch[1]);
  else if (state.token) showApp().catch(() => showAuth());
  else showAuth();
}

async function startGroup() {
  try {
    const g = await api("/api/groups", { method: "POST", body: "{}" });
    $("#group-link").value = `${location.origin}${g.share_path}`;
    $("#group-dialog").showModal();
  } catch (e) { alert(e.message); }
}

async function groupApi(path, opts = {}) {
  const token = sessionStorage.getItem("twiggy_group_token");
  const res = await fetch(path, {
    ...opts,
    headers: { "Content-Type": "application/json", ...(token ? { "X-Group-Token": token } : {}), ...(opts.headers || {}) },
  });
  const body = await res.json();
  if (!res.ok) throw new Error(body?.error?.message || `HTTP ${res.status}`);
  return body;
}

function renderGroup(view) {
  $("#group-intro").textContent = `${view.host_name}'s order in ${view.city}. Diet: ${view.diet}` +
    (view.allergens.length ? `, no ${view.allergens.join(", ")}` : "") +
    `. Joined: ${view.members.join(", ") || "nobody yet"}.`;
  const cart = $("#group-cart");
  cart.innerHTML = "";
  if (!view.cart.items.length) cart.append(el("p", { class: "muted" }, "Nothing added yet."));
  view.cart.items.forEach((i) => cart.append(el("div", { class: "line" },
    el("span", {}, `${i.quantity} × ${i.name}${i.added_by ? " · " + i.added_by : ""}`),
    el("span", {}, rupees(i.line_total)))));
  if (view.cart.items.length) cart.append(el("div", { class: "line total" }, el("span", {}, "Total"), el("span", {}, rupees(view.cart.total))));
}

async function showGroupPage(code) {
  $("#auth").classList.add("hidden");
  $("#app").classList.add("hidden");
  $("#group").classList.remove("hidden");
  try {
    const info = await groupApi(`/api/groups/${code}`);
    $("#group-intro").textContent = `Add dishes to ${info.host_name}'s order in ${info.city}.`;
  } catch (e) {
    $("#group-intro").textContent = e.message;
    $("#group-join").classList.add("hidden");
    return;
  }
  const saved = sessionStorage.getItem("twiggy_group_token");
  if (saved) {
    try {
      const view = await groupApi(`/api/groups/${code}/me`);
      $("#group-join").classList.add("hidden");
      $("#group-shop").classList.remove("hidden");
      renderGroup(view);
    } catch { sessionStorage.removeItem("twiggy_group_token"); }
  }
  $("#group-join").onsubmit = async (e) => {
    e.preventDefault();
    $("#group-error").textContent = "";
    try {
      const view = await groupApi(`/api/groups/${code}/join`, { method: "POST", body: JSON.stringify({ name: e.target.name.value }) });
      sessionStorage.setItem("twiggy_group_token", view.member_token);
      $("#group-join").classList.add("hidden");
      $("#group-shop").classList.remove("hidden");
      renderGroup(view);
    } catch (err) { $("#group-error").textContent = err.message; }
  };
  $("#group-search").onsubmit = async (e) => {
    e.preventDefault();
    $("#group-error").textContent = "";
    const box = $("#group-results");
    box.innerHTML = "";
    try {
      const res = await groupApi(`/api/groups/${code}/search?q=${encodeURIComponent($("#group-q").value)}`);
      const dishes = res.restaurants.flatMap((r) => r.matching_dishes.map((d) => ({ ...d, restaurant: r.name })));
      if (!dishes.length) box.append(el("p", { class: "muted" }, res.note || "No safe dishes matched."));
      dishes.slice(0, 8).forEach((d) => box.append(el("div", { class: "dish-hit" },
        el("span", {}, `${d.name} · ${d.restaurant} · ${rupees(d.price)}`),
        el("button", { onclick: () => addGroupDish(code, d.id) }, "Add"))));
    } catch (err) { $("#group-error").textContent = err.message; }
  };
}

async function addGroupDish(code, dishId) {
  $("#group-error").textContent = "";
  try {
    renderGroup(await groupApi(`/api/groups/${code}/items`, { method: "POST", body: JSON.stringify({ dish_id: dishId, quantity: 1 }) }));
  } catch (e) { $("#group-error").textContent = e.message; }
}

boot();
