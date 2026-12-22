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
};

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
  if (!$("#messages").children.length) greet();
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
    el("span", { class: "name" }, i.name),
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
  const u = new SpeechSynthesisUtterance(text.replace(/[*`#🎉🛵⚠]/g, ""));
  u.lang = "en-IN";
  speechSynthesis.cancel();
  speechSynthesis.speak(u);
}

function setupVoice() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  const mic = $("#btn-mic");
  if (!SR) { mic.disabled = true; mic.title = "Speech recognition not supported in this browser"; }
  else {
    const rec = new SR();
    rec.lang = "en-IN";
    rec.interimResults = false;
    rec.onresult = (e) => { const t = e.results[0][0].transcript; $("#chat-input").value = ""; send(t); };
    rec.onend = () => mic.classList.remove("listening");
    mic.onclick = () => { mic.classList.add("listening"); rec.start(); };
  }
  $("#btn-voice").onclick = (e) => { state.speak = !state.speak; e.currentTarget.classList.toggle("on", state.speak); };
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
  $("#btn-new").onclick = () => { state.conversationId = null; $("#messages").innerHTML = ""; greet(); };
  SUGGESTIONS.forEach((s) => $("#suggestions").append(el("button", { onclick: () => send(s) }, s)));
  setupVoice();
  if (state.token) showApp().catch(() => showAuth()); else showAuth();
}

boot();
