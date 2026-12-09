// Review screen for trades and physical deals read from trader conversations.
//
// Everything shown comes from the API with the reviewer's token; the server enforces every
// rule (roles, segregation of duties, version checks). The page only mirrors those rules so
// it doesn't offer buttons that are bound to fail.
//
// All text from the API is inserted with textContent, never innerHTML, so a message in a chat
// can't inject markup or script into the page.

"use strict";

const TOKEN_KEY = "tradechat_token";
const state = {
  tab: "futures",
  filter: "inferred",
  items: { futures: [], physical: [] },
  selected: null, // { kind, id }
  me: null,
  flagText: {},
};

// ------------------------------------------------------------------ helpers

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "dataset") Object.assign(node.dataset, v);
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

function toast(message, isError = false) {
  const t = document.getElementById("toast");
  t.textContent = message;
  t.className = "toast" + (isError ? " error" : "");
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (t.hidden = true), isError ? 8000 : 3500);
}

class ApiError extends Error {
  constructor(status, detail) {
    super(detail);
    this.status = status;
  }
}

async function api(path, options = {}) {
  const headers = { "content-type": "application/json" };
  const token = sessionStorage.getItem(TOKEN_KEY);
  if (token) headers.authorization = "Bearer " + token;
  const res = await fetch(path, { ...options, headers });
  if (res.status === 401) {
    openSignIn();
    throw new ApiError(401, "Please sign in.");
  }
  const body = res.headers.get("content-type")?.includes("json") ? await res.json() : null;
  if (!res.ok) {
    const detail = body && typeof body.detail === "string" ? body.detail : `Request failed (${res.status})`;
    throw new ApiError(res.status, detail);
  }
  return body;
}

const money = (x) => (x === null || x === undefined ? "–" : Number(x).toLocaleString(undefined, { maximumFractionDigits: 4 }));
const signed = (x) => (x === null || x === undefined ? "–" : (x >= 0 ? "+" : "") + Number(x).toFixed(2));
const norm = (s) => s.toLowerCase().replace(/\s+/g, " ").trim();

function flagName(f) {
  return typeof f === "string" ? f : f.flag;
}

function flagList(flags) {
  if (!flags || flags.length === 0) return el("p", { class: "clean" }, "No flags: every check passed.");
  return el(
    "ul",
    { class: "flags" },
    flags.map((f) =>
      el(
        "li",
        {},
        el("b", {}, flagName(f)),
        state.flagText[flagName(f)] || flagName(f),
        typeof f === "object" && f.detail ? el("div", { class: "detail-text" }, f.detail) : null
      )
    )
  );
}

// Wrap each evidence quote found in `text` in a <mark>, tagged with the field it supports.
function highlight(text, quotes) {
  const lower = text.toLowerCase();
  const spans = [];
  for (const q of quotes) {
    const needle = q.quote.toLowerCase().trim();
    if (needle.length < 2) continue;
    let at = lower.indexOf(needle);
    while (at !== -1) {
      spans.push({ start: at, end: at + needle.length, field: q.field });
      at = lower.indexOf(needle, at + needle.length);
    }
  }
  spans.sort((a, b) => a.start - b.start);
  const frag = document.createDocumentFragment();
  let pos = 0;
  for (const s of spans) {
    if (s.start < pos) continue; // overlapping quote: keep the first
    frag.append(text.slice(pos, s.start));
    frag.append(el("mark", { dataset: { field: s.field }, title: "Supports: " + s.field }, text.slice(s.start, s.end)));
    pos = s.end;
  }
  frag.append(text.slice(pos));
  return frag;
}

// ------------------------------------------------------------------ sign-in

function openSignIn() {
  const d = document.getElementById("token-dialog");
  if (!d.open) d.showModal();
}

async function loadMe() {
  try {
    state.me = await api("/v1/me");
    const roles = state.me.roles.length ? state.me.roles.join(", ") : "no roles";
    document.getElementById("who-label").textContent = `${state.me.sub} (${roles})`;
    document.getElementById("sign-in").textContent = sessionStorage.getItem(TOKEN_KEY) ? "Switch user" : "Sign in";
    return true;
  } catch {
    return false;
  }
}

function setupSignIn() {
  const dialog = document.getElementById("token-dialog");
  document.getElementById("sign-in").addEventListener("click", openSignIn);
  document.getElementById("token-cancel").addEventListener("click", () => dialog.close());
  document.getElementById("token-form").addEventListener("submit", async (e) => {
    const value = document.getElementById("token-input").value.trim();
    if (!value) return;
    sessionStorage.setItem(TOKEN_KEY, value.replace(/^Bearer\s+/i, ""));
    document.getElementById("token-input").value = "";
    if (await loadMe()) await start();
    else toast("That token wasn't accepted.", true);
  });
}

// ------------------------------------------------------------------ queue

function itemSummary(kind, x) {
  if (kind === "futures") {
    const what = `${x.side ?? "?"} ${money(x.volume_lots)} ${x.product ?? "?"} ${x.tenor ?? ""}`;
    return { id: x.trade_id, title: what, sub: `${x.counterparty ?? x.counterparty_trader ?? "unknown"} @ ${money(x.price)}`, flags: x.flags };
  }
  const t = x.terms || {};
  const qty = t.quantity ? `${money(t.quantity)} ${t.quantity_unit ?? ""}` : "";
  return {
    id: x.deal_id,
    title: `${t.side ?? "?"} ${x.grade ?? "?"} ${t.incoterm ?? ""}`,
    sub: `${x.counterparty ?? "unknown"} · ${qty} · laycan ${t.laycan_start ?? "?"}`,
    flags: x.flags,
  };
}

async function loadQueue() {
  // "live" = waiting or confirmed: the trades endpoint's default; physical is filtered here.
  const live = state.filter === "live";
  const q = live ? "" : `?state=${encodeURIComponent(state.filter)}`;
  const [futures, allPhysical] = await Promise.all([api("/v1/trades" + q), api("/v1/physical-deals" + q)]);
  const physical = live ? allPhysical.filter((d) => d.state === "inferred" || d.state === "confirmed") : allPhysical;
  state.items = { futures, physical };
  document.getElementById("count-futures").textContent = futures.length;
  document.getElementById("count-physical").textContent = physical.length;
  renderQueue();
}

function renderQueue() {
  const list = document.getElementById("queue-list");
  const items = state.items[state.tab];
  list.replaceChildren(
    ...(items.length
      ? items.map((x) => {
          const s = itemSummary(state.tab, x);
          const n = (s.flags || []).length;
          const current = state.selected && state.selected.id === s.id;
          return el(
            "li",
            {},
            el(
              "button",
              { type: "button", "aria-current": current ? "true" : null, onclick: () => openItem(state.tab, s.id) },
              el("div", { class: "item-top" }, el("span", { class: "item-title" }, s.title), el("span", { class: "flagcount" + (n ? "" : " none") }, n ? `${n} flag${n > 1 ? "s" : ""}` : "clean")),
              el("div", { class: "item-sub" }, s.id + " · " + s.sub)
            )
          );
        })
      : [el("li", { class: "empty" }, "Nothing here.")])
  );
}

// ------------------------------------------------------------------ detail

function termsTable(rows, evidenceFields) {
  return el(
    "table",
    { class: "terms" },
    rows.map(([label, value, field]) =>
      el(
        "tr",
        {
          class: field && evidenceFields.has(field) ? "has-quote" : null,
          dataset: field ? { field } : {},
          onmouseenter: field ? () => focusQuote(field, true) : null,
          onmouseleave: field ? () => focusQuote(field, false) : null,
        },
        el("th", {}, label),
        el("td", {}, value ?? "–")
      )
    )
  );
}

function focusQuote(field, on) {
  const marks = document.querySelectorAll(`mark[data-field="${CSS.escape(field)}"], mark[data-field^="${CSS.escape(field)}."]`);
  marks.forEach((m) => m.classList.toggle("active", on));
  if (on && marks[0]) marks[0].scrollIntoView({ block: "nearest", behavior: "smooth" });
}

function topicBadges(doc) {
  const topics = Object.keys((doc && doc.topics) || {});
  if (!topics.length) return null;
  return el("div", { class: "topics" }, "Topics: ", topics.map((t) => el("span", { class: "badge", title: doc.topics[t] }, t.replace(/_/g, " "))));
}

function messagesList(doc, evidence) {
  if (!doc) return el("p", { class: "why-not" }, "The original conversation isn't stored for this item.");
  return el(
    "ul",
    { class: "messages" },
    doc.messages.map((m) =>
      el(
        "li",
        { class: m.channel === "email" ? "email" : null },
        el("span", { class: "meta" }, m.ts + (m.channel === "email" ? " · email" : "")),
        el("span", { class: "speaker" + (m.speaker === doc.our_trader ? " ours" : "") }, m.speaker + ":"),
        highlight(m.text, evidence)
      )
    )
  );
}

function historyList(events) {
  return el(
    "ul",
    { class: "history" },
    events.map((e) =>
      el("li", {}, el("b", {}, e.event_type), ` v${e.version} by ${e.actor}`, e.note ? ` – ${e.note}` : "", " ", el("span", { class: "when" }, new Date(e.at).toLocaleString()))
    )
  );
}

// Why this reviewer can't act, mirroring the server's rules; null if they can.
function blockedReason(item, ourTrader, kind) {
  if (!state.me) return "Sign in to review.";
  if (!state.me.roles.includes("middle_office")) return "Only middle office can confirm or reject.";
  const me = state.me.chat_handle || state.me.sub;
  if (me === ourTrader) return "You did this trade, so someone else has to review it.";
  if (item.state !== "inferred") return `Already ${item.state}.`;
  if (kind === "physical" && item.deal_status === "subject") return "Still subject to a condition; confirm once it's lifted.";
  return null;
}

function actionBar(kind, item, ourTrader) {
  const reason = blockedReason(item, ourTrader, kind);
  const note = el("textarea", { placeholder: "Reason (needed to reject)", "aria-label": "Reason", maxlength: "200" });
  const base = kind === "futures" ? `/v1/trades/${encodeURIComponent(item.trade_id)}` : `/v1/physical-deals/${encodeURIComponent(item.deal_id)}`;
  async function decide(action) {
    if (action === "reject" && !note.value.trim()) return toast("Say why you're rejecting it.", true);
    try {
      await api(`${base}/${action}`, { method: "POST", body: JSON.stringify({ version: item.version, reason: note.value.trim() || null }) });
      toast(action === "confirm" ? "Confirmed." : "Rejected.");
      await loadQueue();
      await openItem(kind, kind === "futures" ? item.trade_id : item.deal_id);
    } catch (e) {
      if (e.status === 409) toast("Someone changed this while you were looking. Reloaded the latest version; please check it again.", true);
      else toast(e.message, true);
      await openItem(kind, kind === "futures" ? item.trade_id : item.deal_id);
    }
  }
  return el(
    "div",
    { class: "actionbar" },
    note,
    el("button", { class: "btn primary", type: "button", disabled: !!reason, onclick: () => decide("confirm") }, "Confirm"),
    el("button", { class: "btn danger", type: "button", disabled: !!reason, onclick: () => decide("reject") }, "Reject"),
    reason ? el("span", { class: "why-not" }, reason) : null
  );
}

async function openItem(kind, id) {
  state.selected = { kind, id };
  if (kind !== state.tab) selectTab(kind);
  renderQueue();
  const detail = document.getElementById("detail");
  try {
    if (kind === "futures") {
      const item = await api(`/v1/trades/${encodeURIComponent(id)}`);
      const [doc, events] = await Promise.all([api(`/v1/documents/${encodeURIComponent(item.chat_id)}`).catch(() => null), api(`/v1/trades/${encodeURIComponent(id)}/history`)]);
      detail.replaceChildren(renderFutures(item, doc, events));
    } else {
      const item = await api(`/v1/physical-deals/${encodeURIComponent(id)}`);
      const [doc, events] = await Promise.all([api(`/v1/documents/${encodeURIComponent(item.thread_id)}`).catch(() => null), api(`/v1/physical-deals/${encodeURIComponent(id)}/history`)]);
      detail.replaceChildren(renderPhysical(item, doc, events));
    }
    detail.scrollTop = 0;
  } catch (e) {
    toast(e.message, true);
  }
}

function header(id, item, subtitle) {
  return el(
    "div",
    { class: "head" },
    el("h2", {}, id),
    el("span", { class: "pill " + item.state }, item.state === "inferred" ? "waiting for review" : item.state),
    el("span", { class: "version" }, `version ${item.version}`),
    el("span", { class: "version" }, subtitle)
  );
}

function renderFutures(t, doc, events) {
  const rows = [
    ["We", t.side],
    ["Product", t.product],
    ["Structure", t.structure],
    ["Month(s)", t.tenor],
    ["Lots", money(t.volume_lots)],
    ["Price", money(t.price)],
    ["Counterparty", `${t.counterparty ?? "unknown"} (${t.counterparty_trader ?? "?"})`],
    ["Our trader", t.our_trader],
  ];
  return el(
    "div",
    {},
    header(t.trade_id, t, `from chat ${t.chat_id}`),
    el(
      "div",
      { class: "grid" },
      el("div", {}, el("div", { class: "card" }, el("h3", {}, "Needs your attention"), flagList(t.flags)), el("div", { class: "card" }, el("h3", {}, "What was read"), termsTable(rows, new Set())), el("div", { class: "card" }, el("h3", {}, "History"), historyList(events))),
      el("div", { class: "card" }, el("h3", {}, "Original chat"), messagesList(doc, []))
    ),
    actionBar("futures", t, t.our_trader)
  );
}

function windowText(w) {
  if (!w) return "–";
  if (w.kind === "bl_window") return `${w.quotes_before}-${w.include_bl ? 1 : 0}-${w.quotes_after} around bill of lading`;
  if (w.kind === "fixed_range") return `${w.start} to ${w.end}`;
  return `${w.month} average`;
}

function renderPhysical(d, doc, events) {
  const t = d.terms || {};
  const p = t.price || {};
  const evidence = d.evidence || [];
  const covered = new Set(evidence.map((e) => e.field.split(".")[0]));
  const rows = [
    ["Status", t.status, "status"],
    ["We", t.side, "side"],
    ["Grade", t.grade, "grade"],
    ["Quantity", t.quantity ? `${money(t.quantity)} ${t.quantity_unit ?? ""}` : null, "quantity"],
    ["Tolerance", t.tolerance_pct !== null && t.tolerance_pct !== undefined ? `±${t.tolerance_pct}% ${t.tolerance_option ?? ""}'s option` : null, "tolerance_pct"],
    ["Basis", t.incoterm, "incoterm"],
    ["Load port", t.load_port, "load_port"],
    ["Discharge port", t.discharge_port, "discharge_port"],
    ["Laycan", t.laycan_start ? `${t.laycan_start} to ${t.laycan_end}` : null, "laycan_start"],
    ["Price", p.benchmark ? `${p.benchmark} ${signed(p.differential)} ${p.currency ?? ""}/${p.per ?? ""}` : null, "price"],
    ["Pricing period", windowText(p.window), "price"],
    ["Payment", t.payment_days ? `${t.payment_days} days, ${t.security ?? "?"}` : null, "payment_days"],
    ["Terms", t.gtc, "gtc"],
    ["Law", t.law, "law"],
    ["Counterparty", `${d.counterparty ?? "unknown"} (${t.counterparty_trader ?? "?"})`, null],
  ];
  return el(
    "div",
    {},
    header(d.deal_id, d, `from thread ${d.thread_id}${d.auto_book_eligible ? " · passed two-source check" : ""}`),
    el(
      "div",
      { class: "grid" },
      el(
        "div",
        {},
        el("div", { class: "card" }, el("h3", {}, "Needs your attention"), flagList(d.flags)),
        el("div", { class: "card" }, el("h3", {}, "What was read"), el("p", { class: "why-not" }, "Hover a term marked “ to see the line it came from."), termsTable(rows, covered)),
        el("div", { class: "card" }, el("h3", {}, "History"), historyList(events))
      ),
      el("div", { class: "card" }, el("h3", {}, "Original thread"), topicBadges(doc), messagesList(doc, evidence))
    ),
    actionBar("physical", d, d.our_trader)
  );
}

// ------------------------------------------------------------------ search

async function runSearch(q) {
  const detail = document.getElementById("detail");
  try {
    const res = await api(`/v1/search?q=${encodeURIComponent(q)}&k=10`);
    state.selected = null;
    renderQueue();
    detail.replaceChildren(
      el("div", { class: "head" }, el("h2", {}, "Search"), el("span", { class: "version" }, `“${q}” · ${res.results.length} found`)),
      res.results.length
        ? el(
            "ul",
            { class: "results" },
            res.results.map((r) =>
              el(
                "li",
                {},
                el(
                  "div",
                  { class: "item-top" },
                  el("span", { class: "item-title" }, `${r.kind === "futures_chat" ? "Futures chat" : "Physical thread"} ${r.doc_id}`),
                  el("span", {}, r.matched_by.map((m) => el("span", { class: "badge" }, m === "meaning" ? "matched by meaning" : "matched words")))
                ),
                el("div", { class: "item-sub" }, `${r.trade_date} · ${r.our_trader} with ${r.counterparty ?? "unknown"}`),
                el("div", { class: "passage" }, r.passage),
                r.booked
                  ? el("button", { class: "btn", type: "button", onclick: () => openItem(r.booked.type === "trade" ? "futures" : "physical", r.booked.id) }, `Open ${r.booked.id} (${r.booked.state})`)
                  : el("span", { class: "why-not" }, "Nothing booked from this conversation.")
              )
            )
          )
        : el("p", { class: "empty" }, "No matching conversations.")
    );
  } catch (e) {
    toast(e.message, true);
  }
}

// ------------------------------------------------------------------ topics: complete lists

async function loadTopics() {
  const res = await api("/v1/topics");
  const pick = document.getElementById("topic-pick");
  pick.replaceChildren(
    el("option", { value: "" }, "List every…"),
    res.topics.map((t) => el("option", { value: t.topic, title: t.definition }, `${t.topic.replace(/_/g, " ")} (${t.count})`))
  );
}

async function showTopic(topic) {
  const detail = document.getElementById("detail");
  try {
    const res = await api(`/v1/topics/${encodeURIComponent(topic)}`);
    const c = res.coverage;
    state.selected = null;
    renderQueue();
    detail.replaceChildren(
      el("div", { class: "head" }, el("h2", {}, `Every conversation: ${topic.replace(/_/g, " ")}`)),
      el("p", {}, res.definition),
      el(
        "p",
        { class: "coverage" + (c.complete ? "" : " partial") },
        c.complete
          ? `${res.count} found. All ${c.conversations} physical conversations were checked, so this list is complete.`
          : `${res.count} found, but only ${c.checked} of ${c.conversations} conversations have been checked: the list may be missing some.`
      ),
      el(
        "ul",
        { class: "results" },
        res.conversations.map((r) =>
          el(
            "li",
            {},
            el("div", { class: "item-top" }, el("span", { class: "item-title" }, `Physical thread ${r.doc_id}`), el("span", { class: "item-sub" }, `${r.trade_date} · ${r.counterparty ?? "unknown"}`)),
            el("div", { class: "passage" }, `“${r.quote}”`),
            r.deal_id
              ? el("button", { class: "btn", type: "button", onclick: () => openItem("physical", r.deal_id) }, `Open ${r.deal_id} (${r.deal_state})`)
              : el("span", { class: "why-not" }, "No deal booked from this conversation.")
          )
        )
      )
    );
  } catch (e) {
    toast(e.message, true);
  }
}

// ------------------------------------------------------------------ wiring

function selectTab(tab) {
  state.tab = tab;
  document.querySelectorAll(".tabs button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === tab)));
  renderQueue();
}

async function start() {
  try {
    state.flagText = await api("/v1/flags");
    await Promise.all([loadQueue(), loadTopics()]);
  } catch (e) {
    if (e.status !== 401) toast(e.message, true);
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  setupSignIn();
  document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => selectTab(b.dataset.tab)));
  document.getElementById("state-filter").addEventListener("change", async (e) => {
    state.filter = e.target.value;
    await loadQueue();
  });
  document.getElementById("topic-pick").addEventListener("change", (e) => {
    if (e.target.value) showTopic(e.target.value);
  });
  document.getElementById("search-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const q = document.getElementById("search-q").value.trim();
    if (q.length >= 2) runSearch(q);
  });
  if (await loadMe()) await start();
});
