import { initializeApp } from "https://www.gstatic.com/firebasejs/10.12.2/firebase-app.js";
import {
  getAuth, GoogleAuthProvider, onAuthStateChanged, signInWithPopup, signOut,
} from "https://www.gstatic.com/firebasejs/10.12.2/firebase-auth.js";
import { firebaseConfig, API_BASE } from "./config.js";
import { parseSse, renderReply } from "./render.js";
import { renderDealCards, renderDealCheck, renderOffers } from "./cards.js";

const $ = (id) => document.getElementById(id);
const views = ["view-signin", "view-location", "view-chat"];
const show = (id) => views.forEach((v) => { $(v).hidden = v !== id; });

const auth = getAuth(initializeApp(firebaseConfig));
let sessionId = null;
let busy = false;

// ---------- API ----------

async function api(path, body) {
  const token = await auth.currentUser.getIdToken();
  const resp = await fetch(API_BASE + path, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: JSON.stringify(body),
  });
  if (!resp.ok) {
    let detail = "Something went wrong. Try again.";
    try { detail = (await resp.json()).detail || detail; } catch { /* keep default */ }
    throw new Error(typeof detail === "string" ? detail : "Check what you entered and try again.");
  }
  return resp;
}

// ---------- Sign-in ----------

$("btn-signin").addEventListener("click", async () => {
  $("signin-error").textContent = "";
  try {
    await signInWithPopup(auth, new GoogleAuthProvider());
  } catch {
    $("signin-error").textContent = "Sign-in did not finish. Try again.";
  }
});

$("btn-signout").addEventListener("click", () => signOut(auth));

onAuthStateChanged(auth, (user) => {
  sessionId = null;
  $("messages").replaceChildren();
  show(user ? "view-location" : "view-signin");
});

// ---------- Location ----------

async function startSession(body) {
  $("location-error").textContent = "";
  try {
    const data = await (await api("/api/session", body)).json();
    sessionId = data.session_id;
    $("location-label").textContent = data.location ? `Near ${data.location}` : "Online deals only";
    show("view-chat");
    addMessage("notice", "Tell me what you're shopping for, or start with your sizes.");
    $("input").focus();
  } catch (err) {
    $("location-error").textContent = err.message;
  }
}

$("btn-geo").addEventListener("click", () => {
  if (!navigator.geolocation) {
    $("location-error").textContent = "This browser can't share location. Enter a ZIP code instead.";
    return;
  }
  navigator.geolocation.getCurrentPosition(
    (pos) => startSession({ lat: pos.coords.latitude, lng: pos.coords.longitude }),
    () => { $("location-error").textContent = "Location wasn't shared. Enter a ZIP code instead."; },
    { maximumAge: 600000, timeout: 10000 },
  );
});

$("form-zip").addEventListener("submit", (e) => {
  e.preventDefault();
  const value = $("zip").value.trim();
  if (value) startSession({ typed_location: value });
});

$("btn-skip").addEventListener("click", () => startSession({}));

// ---------- Chat ----------

function addMessage(kind, text) {
  const el = document.createElement("div");
  el.className = `msg ${kind}`;
  el.textContent = text;
  $("messages").append(el);
  el.scrollIntoView({ block: "end" });
  return el;
}

async function send(text) {
  busy = true;
  $("btn-send").disabled = true;
  addMessage("user", text);
  const bubble = addMessage("bot", "…");
  let reply = "";
  let gotCards = false;
  try {
    const resp = await api("/api/chat", { session_id: sessionId, message: text });
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      const parsed = parseSse(buffer + decoder.decode(value, { stream: true }));
      buffer = parsed.rest;
      for (const ev of parsed.events) {
        if (ev.type === "deals") {
          // Cards go above the model's reply bubble.
          bubble.before(renderDealCards(ev, showStores, checkDeal));
          gotCards = true;
        } else if (ev.type === "deal_check") {
          bubble.before(renderDealCheck(ev));
          gotCards = true;
        } else if (ev.type === "text") {
          reply += ev.text;
          bubble.innerHTML = renderReply(reply);
          bubble.scrollIntoView({ block: "end" });
        } else if (ev.type === "error") {
          throw new Error(ev.message);
        }
      }
    }
    if (!reply && gotCards) bubble.remove();
    else if (!reply) bubble.textContent = "No answer came back. Try again.";
  } catch (err) {
    bubble.className = "msg notice";
    bubble.textContent = err.message || "Something went wrong. Try again.";
  } finally {
    busy = false;
    $("btn-send").disabled = false;
  }
}

// "Good deal?" on a card asks the agent to run check_deal on that deal's ref.
function checkDeal(deal) {
  if (busy || !sessionId) return;
  send(`Is ${deal.ref} a good deal? (${deal.title}, ${deal.store})`);
}

// Card tap: fetch the store's own page and every store's price for that item.
async function showStores(deal, button) {
  const card = button.closest(".card");
  const existing = card.querySelector(".offers");
  if (existing) { existing.remove(); return; }
  button.disabled = true;
  const label = button.textContent;
  button.textContent = "Loading…";
  try {
    const data = await (await api("/api/offers", { session_id: sessionId, ref: deal.ref })).json();
    card.querySelector(".card-body").append(renderOffers(deal, data));
  } catch (err) {
    const note = document.createElement("div");
    note.className = "card-warn offers";
    note.textContent = err.message;
    card.querySelector(".card-body").append(note);
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

$("form-chat").addEventListener("submit", (e) => {
  e.preventDefault();
  const text = $("input").value.trim();
  if (!text || busy || !sessionId) return;
  $("input").value = "";
  send(text);
});
