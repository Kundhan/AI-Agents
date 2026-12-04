// Deal cards and the store-offers sheet. Everything shown here comes straight
// from tool data (find_deals, /api/offers), never from the model's text.
// All values are inserted with textContent or validated URLs; no innerHTML.

const money = (n) =>
  typeof n === "number" ? n.toLocaleString("en-US", { style: "currency", currency: "USD" }) : "";

function safeUrl(url) {
  try {
    const u = new URL(url);
    return u.protocol === "https:" || u.protocol === "http:" ? u.href : null;
  } catch {
    return null;
  }
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

function linkEl(url, text, className) {
  const href = safeUrl(url);
  if (!href) return null;
  const a = el("a", className, text);
  a.href = href;
  a.target = "_blank";
  a.rel = "noopener noreferrer nofollow";
  return a;
}

export function timeAgo(iso) {
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return "";
  const mins = Math.max(0, Math.round((Date.now() - t) / 60000));
  if (mins < 1) return "checked just now";
  if (mins < 60) return `checked ${mins} min ago`;
  const hours = Math.round(mins / 60);
  return `checked ${hours} hr ago`;
}

function storeInfoBlock(info) {
  const box = el("div", "store-info");
  const line = [];
  if (info.in_mall) line.push("In this mall");
  if (info.open_now === true) line.push("Open now");
  if (info.open_now === false) line.push("Closed now");
  if (line.length) box.append(el("div", "store-status", line.join(" · ")));
  if (info.address) box.append(el("div", "store-address", info.address));
  const actions = el("div", "store-actions");
  if (info.phone) {
    const tel = el("a", "chip", `Call ${info.phone}`);
    tel.href = `tel:${info.phone.replace(/[^\d+]/g, "")}`;
    actions.append(tel);
  }
  const map = info.maps_link && linkEl(info.maps_link, "Map", "chip");
  if (map) actions.append(map);
  if (actions.childElementCount) box.append(actions);
  return box;
}

export function renderDealCards(payload, onShowStores, onCheckDeal) {
  const wrap = el("div", "cards");
  if (payload.mall) wrap.append(el("div", "cards-heading", `At ${payload.mall}`));

  for (const deal of payload.deals || []) {
    const card = el("article", "card");

    // Only sources licensed to display images (e.g. affiliate feeds) send one;
    // Google Shopping thumbnails are never shown.
    const img = safeUrl(deal.image);
    if (img) {
      const pic = el("img", "card-img");
      pic.src = img;
      pic.alt = "";
      pic.loading = "lazy";
      card.append(pic);
    }

    const body = el("div", "card-body");
    if (deal.wishlist_match) body.append(el("div", "badge", "On your wishlist"));
    body.append(el("h3", "card-title", deal.title));

    const price = el("div", "card-price");
    price.append(el("span", "now", money(deal.price)));
    if (deal.previous_price && deal.previous_price > deal.price) {
      price.append(el("span", "was", money(deal.previous_price)));
    }
    if (deal.discount_percent) price.append(el("span", "off", `${deal.discount_percent}% off`));
    body.append(price);

    const meta = [deal.store];
    if (deal.nearby) meta.push(deal.distance_miles ? `in store, ~${deal.distance_miles} mi` : "in store nearby");
    if (deal.delivery) meta.push(deal.delivery);
    body.append(el("div", "card-meta", meta.filter(Boolean).join(" · ")));

    if (deal.store_info) body.append(storeInfoBlock(deal.store_info));
    else if (deal.branch_confirmed === false) {
      body.append(el("div", "card-warn", "Couldn't confirm this store's branch nearby"));
    }

    const actions = el("div", "card-actions");
    if (deal.comparable && deal.ref) {
      const btn = el("button", "primary small", "Store page & prices");
      btn.type = "button";
      btn.addEventListener("click", () => onShowStores(deal, btn));
      actions.append(btn);
    }
    if (deal.ref && deal.comparable && onCheckDeal) {
      const check = el("button", "small", "Good deal?");
      check.type = "button";
      check.addEventListener("click", () => onCheckDeal(deal));
      actions.append(check);
    }
    const view = linkEl(deal.link, deal.comparable ? "Google Shopping" : "View deal", "chip");
    if (view) actions.append(view);
    body.append(actions);

    body.append(el("div", "card-foot", `${timeAgo(deal.fetched_at)} · confirm your size with the store`));
    card.append(body);
    wrap.append(card);
  }
  return wrap;
}

const PRICE_VERDICT_LABEL = {
  lowest_price: "Lowest price we found",
  fair_price: "Fair price",
  cheaper_elsewhere: "Cheaper elsewhere",
  unknown: "Not enough stores to compare",
};

// Comparison card for check_deal. The verdict words come from the agent's
// reply; this card shows only the price facts the tool returned.
export function renderDealCheck(data) {
  const card = el("article", "card check");
  const body = el("div", "card-body");
  body.append(el("div", "badge", PRICE_VERDICT_LABEL[data.price_verdict] || "Price check"));
  body.append(el("h3", "card-title", data.product || "This item"));

  const l = data.listing || {};
  const rows = el("div", "check-rows");
  const row = (label, value) => {
    if (!value) return;
    const r = el("div", "check-row");
    r.append(el("span", "check-label", label), el("span", "check-value", value));
    rows.append(r);
  };
  row("This listing", [money(l.total ?? l.price), l.store].filter(Boolean).join(" at "));
  if (data.lowest_new) row("Lowest new", `${money(data.lowest_new.total)} at ${data.lowest_new.store}`);
  if (data.saving_elsewhere) row("You'd save", money(data.saving_elsewhere));
  if (l.previous_price) row("'Was' price", money(l.previous_price));
  if (data.cheaper_resale) row("Possibly used", `${money(data.cheaper_resale.total)} at ${data.cheaper_resale.store}`);
  body.append(rows);

  for (const s of data.signals || []) body.append(el("div", "card-meta", s));

  if (data.stores && data.stores.length) {
    body.append(renderOffers({ title: data.product }, { title: "Every store we found", stores: data.stores, fetched_at: data.fetched_at }));
  }

  const confidence = data.confidence ? `confidence ${data.confidence}` : "";
  body.append(el("div", "card-foot", [timeAgo(data.fetched_at), `${data.stores_compared || 0} stores compared`, confidence].filter(Boolean).join(" · ")));

  if (navigator.share) {
    const share = el("button", "small", "Share");
    share.type = "button";
    share.addEventListener("click", () => {
      const lines = [data.product, PRICE_VERDICT_LABEL[data.price_verdict] || ""];
      if (data.lowest_new) lines.push(`Lowest new: ${money(data.lowest_new.total)} at ${data.lowest_new.store}`);
      navigator.share({
        title: data.product || "Deal check",
        text: lines.filter(Boolean).join("\n"),
        url: data.lowest_new && safeUrl(data.lowest_new.link) ? data.lowest_new.link : location.href,
      }).catch(() => {});
    });
    body.append(share);
  }
  card.append(body);
  return card;
}

export function renderOffers(deal, data) {
  const box = el("div", "offers");
  box.append(el("div", "offers-title", data.title || deal.title));
  if (!data.stores || !data.stores.length) {
    box.append(el("div", "card-warn", "No store links found for this item."));
    const fallback = linkEl(deal.link, "Open on Google Shopping", "chip");
    if (fallback) box.append(fallback);
    return box;
  }
  const list = el("ol", "offers-list");
  data.stores.forEach((s, i) => {
    const row = el("li", "offer");
    const top = el("div", "offer-top");
    const name = linkEl(s.link, s.store, "offer-store");
    top.append(name || el("span", "offer-store", s.store));
    top.append(el("span", "offer-price", s.total_text || money(s.total ?? s.price)));
    row.append(top);
    const notes = [];
    if (i === 0 && data.stores.length > 1) notes.push("Lowest");
    if (s.shipping) notes.push(s.shipping);
    notes.push(...(s.details || []));
    if (notes.length) row.append(el("div", "offer-notes", notes.join(" · ")));
    const go = linkEl(s.link, "Go to store page", "chip");
    if (go) row.append(go);
    list.append(row);
  });
  box.append(list);
  box.append(el("div", "card-foot", `${timeAgo(data.fetched_at)} · stock and sizes: confirm with the store`));
  return box;
}
