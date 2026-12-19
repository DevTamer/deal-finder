// Listing text comes from strangers: only ever insert it with textContent (el() does).

const $ = (id) => document.getElementById(id);
const PAGE = 100;       // rows added at a time when one item is open
const PREVIEW = 5;      // rows per item when all items are shown
const BAR_LIMIT = 0.6;  // bars stop at 60% under or over; the number beside them is exact
const STATES = [
  ["alerted", "Good deals"], ["scored", "Low score"], ["waiting", "Not judged yet"],
  ["filtered", "Filtered out"], ["all", "All"],
];
const SITE_NAMES = { craigslist: "Craigslist", offerup: "OfferUp", shops: "Shops" };
const INTERVALS = [15, 30, 60, 120, 240, 480, 720, 1440];

const filters = { state: null, text: "", item: null, site: "", sort: "newest" };  // item null means all
let data = null;      // last /api/overview
let openKey = null;   // key of the listing in the detail pane
let openJson = "";    // what the pane shows, to skip pointless redraws
let shown = PAGE;
let editing = null;   // name of the item in the editor, or null for a new one

// ---------------------------------------------------------------- helpers

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  node.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

function svg(tag, attrs, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  if (text) node.textContent = text;
  return node;
}

const key = (l) => `${l.site}/${l.id}`;
const capital = (s) => s.charAt(0).toUpperCase() + s.slice(1);
const siteName = (s) => SITE_NAMES[s] ?? s;
const money = (n) => (n === null ? "No price" : n === 0 ? "Free" : "$" + Math.round(n).toLocaleString("en-US"));
const day = (iso) => new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric" });
const drop = (l) => (l.previousPrice !== null && l.price !== null ? Math.max(0, l.previousPrice - l.price) : 0);
/** Share above (+) or below (-) Claude's fair price, or null without both numbers. */
const gap = (l) => (l.fairPrice && l.price !== null ? (l.price - l.fairPrice) / l.fairPrice : null);

function gapText(l) {
  if (gap(l) === null) return null;
  const d = Math.round(l.price - l.fairPrice);
  return d === 0 ? "at fair price" : `${money(Math.abs(d))} ${d < 0 ? "under" : "over"}`;
}

const relative = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
function ago(iso) {
  const minutes = (new Date(iso) - Date.now()) / 60000;
  if (minutes > -1) return "just now";
  if (minutes > -60) return relative.format(Math.round(minutes), "minute");
  if (minutes > -60 * 24) return relative.format(Math.round(minutes / 60), "hour");
  return relative.format(Math.round(minutes / 1440), "day");
}

function every(minutes) {
  if (minutes === 1440) return "once a day";
  if (minutes % 60) return `every ${minutes} minutes`;
  return minutes === 60 ? "every hour" : `every ${minutes / 60} hours`;
}

let toastTimer;
function toast(message) {
  $("toast").textContent = message;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("toast").textContent = ""), 6000);
}

async function api(path, body) {
  const response = await fetch(path, body && {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const reply = await response.json();
  if (!response.ok) throw new Error(reply.error);
  return reply;
}

// ---------------------------------------------------------------- top bar

function drawTop() {
  $("last-check").textContent = data.lastCheck ? `Last checked ${ago(data.lastCheck)}` : "Has not run yet";
  $("foot").textContent = `Reading ${data.database}`;

  const { minutes, minMinutes, locked } = data.schedule;
  const choices = INTERVALS.filter((m) => m >= minMinutes);
  if (minutes && !choices.includes(minutes)) choices.push(minutes);
  choices.sort((a, b) => a - b);
  $("schedule").replaceChildren(
    ...choices.map((m) => el("option", { value: m }, every(m))), el("option", { value: "" }, "only by hand"),
  );
  $("schedule").value = minutes ?? "";
  $("schedule").disabled = Boolean(locked);
  $("schedule").title = locked ?? "Each run starts up to 5 minutes late, on purpose";

  const notices = Object.entries(data.paused).map(([site, until]) => {
    const time = new Date(until).toLocaleTimeString(undefined, { weekday: "short", hour: "numeric", minute: "2-digit" });
    return el("p", {}, `${siteName(site)} showed a CAPTCHA or block page. It is paused until ${time}.`);
  });
  if (data.unsentAlerts) {
    const n = data.unsentAlerts;
    notices.push(el("p", {}, `${n} ${n === 1 ? "alert has" : "alerts have"} not reached ntfy yet. The next run tries again.`));
  }
  if (data.run === "failed") notices.push(el("p", {}, "The last check started here stopped with an error. See logs/deal-finder.log."));
  $("notices").replaceChildren(...notices);
}

function drawCheck() {
  const running = data.run === "running";
  $("check").hidden = !data.run;
  $("check").disabled = running;
  $("check").textContent = running ? "Checking…" : "Check now";
}

async function checkNow() {
  $("check").disabled = true;
  try {
    data.run = (await api("/api/run", {})).run;
    toast("Checking now. This takes about 5 minutes, and listings appear as they are found.");
  } catch (e) {
    toast(e.message);
  }
  drawCheck();
}

async function changeSchedule() {
  const select = $("schedule");
  const minutes = select.value ? Number(select.value) : null;
  select.disabled = true;
  try {
    data.schedule = await api("/api/schedule", { minutes });
    toast(minutes ? `Now checking ${every(minutes)}.` : "Automatic checks are off.");
  } catch (e) {
    toast(`Schedule not changed. ${e.message}`);
  }
  drawTop();
}

// ---------------------------------------------------------------- list

const SORTS = {
  newest: (a, b) => b.firstSeen.localeCompare(a.firstSeen),
  score: (a, b) => (b.score ?? -1) - (a.score ?? -1),
  under: (a, b) => (gap(a) ?? Infinity) - (gap(b) ?? Infinity),
  price: (a, b) => (a.price ?? Infinity) - (b.price ?? Infinity),
  drop: (a, b) => drop(b) - drop(a),
};

/** Passes the text and site filters. Status and item are left out, so their counts stay honest. */
function matching() {
  const words = filters.text.toLowerCase().split(/\s+/).filter(Boolean);
  return data.listings.filter((l) => {
    const text = `${l.title} ${l.location}`.toLowerCase();
    return (!filters.site || l.site === filters.site) && words.every((w) => text.includes(w));
  });
}

const hasState = (l) => filters.state === "all" || l.state === filters.state;
const inItem = (l) => filters.item === null || l.search === filters.item;

function visible() {
  const rows = matching().filter((l) => hasState(l) && inItem(l));
  // Infinity - Infinity is NaN, so fall back to newest for ties and missing numbers.
  return rows.sort((a, b) => SORTS[filters.sort](a, b) || SORTS.newest(a, b));
}

function bar(l) {
  const g = gap(l);
  const node = el("span", { class: "bar" });
  if (g === null) return node;
  const fill = el("i", { class: g < 0 ? "under" : "over" });
  fill.style.width = `${(Math.min(Math.abs(g), BAR_LIMIT) / BAR_LIMIT) * 50}%`;
  node.title = `Asking ${money(l.price)}, Claude's fair price ${money(l.fairPrice)}`;
  node.append(fill);
  return node;
}

function row(l) {
  const meta = [siteName(l.site), l.location, ago(l.firstSeen)];
  if (l.state === "filtered") meta.unshift(capital(l.why || "filtered out"));
  return el("li", {}, el("button", {
      class: "row", type: "button", "data-key": key(l), "aria-current": String(key(l) === openKey), onclick: () => open(key(l)),
    },
    el("span", { class: `score${(l.score ?? 0) < data.minScore ? " low" : ""}`, title: l.score === null ? "Not scored" : `Score ${l.score} out of 10` },
      l.score === null ? "–" : String(Math.round(l.score))),
    el("span", { class: "what" }, el("div", { class: "title" }, l.title), el("div", { class: "meta" }, meta.filter(Boolean).join(" · "))),
    bar(l),
    el("span", { class: "money" },
      el("strong", {}, drop(l) > 0 && el("s", {}, money(l.previousPrice)), money(l.price)),
      el("small", {}, gapText(l) ?? "")),
  ));
}

/** Tracked items in config.yaml order, then any removed ones that still have listings. */
function allItems() {
  const tracked = data.items.map((i) => i.name);
  const old = [...new Set(data.listings.map((l) => l.search))].filter((name) => !tracked.includes(name)).sort();
  return [...data.items, ...old.map((name) => ({ name, removed: true }))];
}

function typicalText(item) {
  if (item.removed) return "Not tracked any more";
  const t = item.typical;
  if (t.median !== null) return `Typically ${money(t.median)}`;
  return t.count ? `${t.count} ${t.count === 1 ? "price" : "prices"} so far` : "No prices yet";
}

function drawItems() {
  const pool = matching().filter(hasState);
  const entry = (name, label, note, count, removed) => el("li", {}, el("button", {
      type: "button", class: removed ? "item removed" : "item", "aria-pressed": String(filters.item === name), onclick: () => set("item", name),
    },
    el("span", { class: "item-name" }, label), el("span", { class: "count" }, String(count)), el("small", {}, note)));
  const items = allItems();
  if (!items.some((i) => i.name === filters.item)) filters.item = null;
  $("items").replaceChildren(
    entry(null, "All items", `${data.items.length} tracked`, pool.length),
    ...items.map((i) => entry(i.name, i.name, typicalText(i), pool.filter((l) => l.search === i.name).length, i.removed)),
  );
}

function drawFilters() {
  const pool = matching().filter(inItem);
  $("states").replaceChildren(...STATES.map(([state, label]) => el("button", {
    type: "button", "aria-pressed": String(filters.state === state), onclick: () => set("state", state),
  }, label, el("span", {}, String(state === "all" ? pool.length : pool.filter((l) => l.state === state).length)))));

  const sites = [...new Set(data.listings.map((l) => l.site))].sort();
  $("site").replaceChildren(el("option", { value: "" }, "All sites"), ...sites.map((s) => el("option", { value: s }, siteName(s))));
  $("site").value = filters.site;
}

function rangeText(item) {
  const { min_price: min, max_price: max } = item;
  if (min === null && max === null) return "any price";
  if (min === null) return `up to ${money(max)}`;
  return max === null ? `from ${money(min)}` : `${money(min)} to ${money(max)}`;
}

/** Heading above an item's listings, with what sellers usually ask for it. */
function itemHeading(item, full) {
  const t = item.typical;
  const lines = [];
  if (item.removed) lines.push("Not tracked any more. Its listings and prices are kept.");
  else if (t.median !== null) lines.push(`Typical asking price ${money(t.median)}. Half of ${t.count} listings are between ${money(t.low)} and ${money(t.high)}.`);
  else lines.push(`${t.count ? `Only ${typicalText(item)}` : "No prices yet"}. A typical price shows up from 5 listings on.`);
  if (full && !item.removed) lines.push(`Alerts for ${rangeText(item)} on ${item.sites.map(siteName).join(" and ")}.`);
  return el("header", { class: "item-head" },
    el("div", {}, el("h2", {}, item.name), lines.map((line) => el("p", { class: "muted" }, line))),
    !item.removed && el("button", { class: "quiet", type: "button", "aria-label": `Edit ${item.name}`, onclick: () => edit(item) }, "Edit"));
}

function drawList() {
  const rows = visible();
  const focused = document.activeElement?.dataset?.key;
  const group = (item, mine, limit, full) => el("section", {}, itemHeading(item, full), el("ul", {}, mine.slice(0, limit).map(row)));
  if (filters.item === null) {
    $("rows").replaceChildren(...allItems().map((item) => {
      const mine = rows.filter((l) => l.search === item.name);
      if (!mine.length) return null;
      const section = group(item, mine, PREVIEW, false);
      if (mine.length > PREVIEW) {
        section.append(el("button", { class: "all", type: "button", onclick: () => set("item", item.name) }, `Show all ${mine.length} in ${item.name}`));
      }
      return section;
    }).filter(Boolean));
  } else {
    $("rows").replaceChildren(group(allItems().find((i) => i.name === filters.item), rows, shown, true));
  }
  if (focused) rowButton(focused)?.focus({ preventScroll: true });
  $("more").hidden = filters.item === null || rows.length <= shown;
  $("more").textContent = `Show more (${rows.length - shown} left)`;

  $("empty").hidden = rows.length > 0;
  if (rows.length) return;
  const untouched = filters.item !== null && !data.listings.some((l) => l.search === filters.item);
  $("empty").replaceChildren(...(untouched
    ? [el("h2", {}, "No listings yet"), el("p", {}, `Listings for ${filters.item} show up after the next run.`)]
    : data.listings.length
    ? [el("h2", {}, "Nothing matches"), el("p", {}, "No listings fit these filters."),
       el("button", { class: "quiet", type: "button", onclick: clearFilters }, "Show all listings")]
    : [el("h2", {}, "No listings yet"), el("p", {}, "Start your first check with ", el("code", {}, "deal-finder run"), ". Results show up here as they come in.")]));
}

const rowButton = (k) => [...$("rows").querySelectorAll(".row")].find((b) => b.dataset.key === k);

function set(name, value) {
  filters[name] = value;
  shown = PAGE;
  drawItems();
  drawFilters();
  drawList();
  if (name !== "item") return;
  document.querySelector(".list").scrollTop = 0;
  const rows = visible();
  if (rows.length && !rows.some((l) => key(l) === openKey)) open(key(rows[0]), { focus: false });
}

function clearFilters() {
  Object.assign(filters, { text: "", item: null, site: "" });
  $("text").value = "";
  set("state", "all");
}

// ---------------------------------------------------------------- detail

async function open(k, { focus = true } = {}) {
  openKey = k;
  openJson = "";
  history.replaceState(null, "", `#${encodeURIComponent(k)}`);
  for (const b of $("rows").querySelectorAll(".row")) b.setAttribute("aria-current", String(b.dataset.key === k));
  if (focus) document.body.classList.add("reading");
  await loadDetail();
  $("detail").scrollTop = 0;
}

function close() {
  document.body.classList.remove("reading");
  rowButton(openKey)?.focus();
}

async function loadDetail() {
  const k = openKey;
  const slash = k.indexOf("/");
  let l;
  try {
    l = await api(`/api/listing?${new URLSearchParams({ site: k.slice(0, slash), id: k.slice(slash + 1) })}`);
  } catch (e) {
    if (k === openKey) $("detail").replaceChildren(el("p", { class: "muted" }, `Could not open this listing. ${e.message}`));
    return;
  }
  const json = JSON.stringify(l);
  if (k !== openKey || json === openJson) return;  // another row was opened meanwhile, or nothing changed
  openJson = json;
  drawDetail(l);
}

function verdictLine(l) {
  if (l.state === "filtered") return `Filtered out: ${l.why || "failed the price or word check"}.`;
  if (l.state === "waiting") return "Claude has not judged this one yet. It gets a turn in a later run.";
  if (l.score === null) return "Matched your price and words. Claude was off, so there is no score.";
  return `${Math.round(l.score)} out of 10${l.verdict ? `, ${l.verdict}` : ""}. ${l.reason ?? ""}`;
}

function drawDetail(l) {
  const g = gap(l);
  const typical = data.items.find((i) => i.name === l.search)?.typical;
  const facts = [
    ["Identified as", l.model], ["Size", l.size], ["Item", l.search],
    ["Typical price", typical?.median != null && `${money(typical.median)} across ${typical.count} ${l.search} listings`],
    ["Last seen", ago(l.lastSeen)],
  ].filter(([, v]) => v);
  $("detail").replaceChildren(...[
    el("button", { class: "quiet back", type: "button", onclick: close }, "Back to listings"),
    el("p", { class: "muted" }, [siteName(l.site), l.location, `found ${ago(l.firstSeen)}`].filter(Boolean).join(" · ")),
    el("h2", {}, l.title),
    el("div", { class: "hero" },
      el("strong", {}, money(l.price)),
      g !== null && el("p", {},
        el("b", {}, g !== 0 && el("span", { class: `key ${g < 0 ? "under" : "over"}` }), g === 0 ? "At fair price" : `${gapText(l)} fair price`),
        `Claude's estimate is ${money(l.fairPrice)}`)),
    l.url && el("a", { class: "open", href: l.url, target: "_blank", rel: "noopener noreferrer" }, l.site === "shops" ? "Open at the shop" : `Open on ${siteName(l.site)}`),
    el("h3", {}, "Claude's take"),
    el("p", { class: "prose" }, verdictLine(l)),
    el("dl", { class: "facts" }, facts.map(([k, v]) => [el("dt", {}, k), el("dd", {}, String(v))])),
    l.questions.length > 0 && [
      el("h3", {}, "Ask the seller"),
      el("ul", { class: "ask" }, l.questions.map((q) => el("li", {}, q))),
      el("button", { class: "quiet", type: "button", onclick: () => copy(l.questions.join("\n")) }, "Copy questions"),
    ],
    el("h3", {}, "Price history"),
    priceHistory(l),
    l.description && [el("h3", {}, "Listing text"), el("p", { class: "prose" }, l.description)],
  ].flat().filter(Boolean));
}

async function copy(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast("Questions copied.");
  } catch {
    toast("The browser blocked copying. Select the text instead.");
  }
}

function priceHistory(l) {
  const h = l.history;
  if (!h.length) return el("p", { class: "muted" }, "No price seen yet.");
  if (h.length === 1) return el("p", { class: "muted" }, `${money(h[0].price)} since ${day(h[0].at)}. No changes.`);
  const changes = h.map((p, i) => {
    const d = i ? p.price - h[i - 1].price : 0;
    return el("li", {}, el("span", {}, day(p.at)), el("span", {}, money(p.price)),
      el("span", { class: "muted" }, i ? `${d < 0 ? "−" : "+"}${money(Math.abs(d))}` : "first seen"));
  });
  return el("div", {}, priceChart(l), el("ul", { class: "history" }, changes.reverse()));
}

/** Round step giving about three gridlines across the range. */
function niceStep(range) {
  const rough = range / 3, power = 10 ** Math.floor(Math.log10(rough));
  return [1, 2, 5, 10].map((m) => m * power).find((s) => s >= rough);
}

function priceChart(l) {
  const W = 460, H = 190, left = 48, right = 58, top = 16, bottom = 24;
  const points = l.history.map((p) => ({ t: +new Date(p.at), price: p.price }));
  const values = points.map((p) => p.price).concat(l.fairPrice ?? []);
  const step = niceStep(Math.max(...values) - Math.min(...values) || 1);
  const lo = Math.floor(Math.min(...values) / step) * step, hi = Math.ceil(Math.max(...values) / step) * step || 1;
  const t0 = points[0].t, t1 = Math.max(+new Date(l.lastSeen), points.at(-1).t, t0 + 1);
  const x = (t) => left + ((t - t0) / (t1 - t0)) * (W - left - right);
  const y = (v) => H - bottom - ((v - lo) / (hi - lo)) * (H - top - bottom);

  const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Asking price over time. The list below has every change." });
  for (let v = lo; v <= hi + step / 2; v += step) {
    s.append(svg("line", { class: "grid", x1: left, x2: W - right, y1: y(v), y2: y(v) }),
      svg("text", { x: left - 8, y: y(v) + 4, "text-anchor": "end" }, "$" + v.toLocaleString("en-US")));
  }
  s.append(svg("text", { x: left, y: H - 4 }, day(t0)), svg("text", { x: W - right, y: H - 4, "text-anchor": "end" }, day(t1)));
  if (l.fairPrice) {
    s.append(svg("line", { class: "fair", x1: left, x2: W - right, y1: y(l.fairPrice), y2: y(l.fairPrice) }),
      svg("text", { class: "halo", x: W - right, y: y(l.fairPrice) - 6, "text-anchor": "end" }, `Claude's estimate ${money(l.fairPrice)}`));
  }
  // A step line: the price held until the day it changed.
  const path = points.map((p, i) => (i ? `H${x(p.t)}V${y(p.price)}` : `M${x(p.t)} ${y(p.price)}`)).join("") + `H${x(t1)}`;
  s.append(svg("path", { class: "line", d: path }));
  for (const p of points) s.append(svg("circle", { cx: x(p.t), cy: y(p.price), r: 5 }));
  s.append(svg("text", { class: "now", x: W - right + 8, y: y(points.at(-1).price) + 4 }, money(points.at(-1).price)));

  const cross = svg("line", { class: "cross", y1: top, y2: H - bottom, visibility: "hidden" });
  const tip = el("div", { class: "tip", hidden: true });
  s.append(cross);
  s.addEventListener("pointermove", (e) => {
    const box = s.getBoundingClientRect();
    const px = ((e.clientX - box.left) / box.width) * W;
    const p = points.reduce((a, b) => (Math.abs(x(b.t) - px) < Math.abs(x(a.t) - px) ? b : a));
    cross.setAttribute("x1", x(p.t)); cross.setAttribute("x2", x(p.t)); cross.setAttribute("visibility", "visible");
    tip.hidden = false;
    tip.textContent = `${money(p.price)} from ${day(p.t)}`;
    tip.style.left = `${(Math.max(60, Math.min(W - 60, x(p.t))) / W) * 100}%`;
  });
  s.addEventListener("pointerleave", () => { tip.hidden = true; cross.setAttribute("visibility", "hidden"); });
  return el("div", { class: "chart" }, s, tip);
}

// ---------------------------------------------------------------- item editor

const field = (name) => $("form").elements[name];
const words = (text) => text.split(",").map((w) => w.trim()).filter(Boolean);
const chosenSites = () => [...field("sites")].filter((box) => box.checked).map((box) => box.value);

/** A price as typed: null when empty, NaN when it is not a number. */
function typedPrice(text) {
  const t = text.replace(/[$,\s]/g, "");
  return t === "" ? null : Number(t);
}

function edit(item) {
  editing = item?.name ?? null;
  const like = item ?? {  // a new item starts where the others look
    name: "", query: "", min_price: null, max_price: null, criteria: "", include_any: [], exclude_any: ["wanted", "wtb"],
    sites: Object.keys(SITE_NAMES).filter((s) => s !== "shops" || data.shops.length), shop_sizes: [], craigslist_regions: data.items[0]?.craigslist_regions ?? [], craigslist_category: "sss",
  };
  $("editor-title").textContent = item ? `Edit ${item.name}` : "Add an item";
  for (const name of ["name", "query", "criteria", "craigslist_category"]) field(name).value = like[name];
  for (const name of ["min_price", "max_price"]) field(name).value = like[name] ?? "";
  for (const name of ["include_any", "exclude_any", "craigslist_regions", "shop_sizes"]) field(name).value = like[name].join(", ");
  for (const box of field("sites")) box.checked = like.sites.includes(box.value);
  $("shops-box").hidden = !data.shops.length && !like.sites.includes("shops");
  $("shops-box").querySelector("span").textContent = `Shops: ${data.shops.join(", ") || "none turned on in config.yaml"}`;

  const sharing = item?.criteria ? data.items.filter((i) => i !== item && i.criteria === item.criteria).map((i) => i.name) : [];
  $("share").hidden = !sharing.length;
  $("share").querySelector("span").textContent = `Also change it for ${new Intl.ListFormat("en").format(sharing)}, which use the same text`;
  field("share").checked = false;
  $("remove").hidden = !item;
  $("remove").textContent = "Remove item";
  $("form-error").textContent = "";
  drawCost();
  $("editor").showModal();
  $("editor").scrollTop = 0;
}

function drawCost() {
  const sites = chosenSites();
  $("craigslist-fields").hidden = !sites.includes("craigslist");
  $("shops-fields").hidden = !sites.includes("shops");
  const pages = (sites.includes("craigslist") ? words(field("craigslist_regions").value).length : 0) + (sites.includes("offerup") ? 1 : 0);
  $("cost").textContent = `Opens ${pages} search ${pages === 1 ? "page" : "pages"} per run. Fewer pages make a block less likely.`
    + (editing ? " Changes apply from the next run. Listings that already have a score keep it." : "");
}

async function saveItem(event) {
  event.preventDefault();
  const item = { sites: chosenSites() };
  for (const name of ["name", "query", "criteria", "craigslist_category"]) item[name] = field(name).value;
  for (const name of ["include_any", "exclude_any", "craigslist_regions", "shop_sizes"]) item[name] = words(field(name).value);
  for (const name of ["min_price", "max_price"]) item[name] = typedPrice(field(name).value);
  if (Number.isNaN(item.min_price) || Number.isNaN(item.max_price)) {
    $("form-error").textContent = "Write prices as plain numbers, like 1500.";
    return;
  }
  const name = item.name.trim();
  if (await send("/api/item/save", { was: editing, item, shareCriteria: field("share").checked })) {
    if (editing === null || filters.item === editing) filters.item = name;
    toast(editing === null ? `Now tracking ${name}. Listings show up after the next run.` : `Saved ${name}.`);
    await refresh();
  }
}

async function removeItem() {
  if ($("remove").textContent === "Remove item") {  // first click asks, second one does it
    $("remove").textContent = "Really remove?";
    $("form-error").textContent = "Its settings are deleted. Listings and prices seen so far are kept.";
    return;
  }
  if (await send("/api/item/remove", { name: editing })) {
    toast(`Stopped tracking ${editing}.`);
    await refresh();
  }
}

/** Returns whether it worked. Errors stay in the dialog, next to what caused them. */
async function send(path, body) {
  $("save").disabled = $("remove").disabled = true;
  try {
    await api(path, body);
    $("editor").close();
    return true;
  } catch (e) {
    $("form-error").textContent = e.message;
    return false;
  } finally {
    $("save").disabled = $("remove").disabled = false;
  }
}

// ---------------------------------------------------------------- start

async function refresh() {
  const first = data === null;
  const wasRunning = data?.run === "running";
  try {
    data = await api("/api/overview");
  } catch (e) {
    // fetch throws TypeError when nothing answers; anything else is the server explaining itself.
    $("last-check").textContent = e instanceof TypeError ? "Not connected. Is deal-finder ui still running?" : e.message;
    return;
  }
  filters.state ??= data.listings.some((l) => l.state === "alerted") ? "alerted" : "all";
  if (document.activeElement !== $("schedule")) drawTop();
  drawCheck();
  if (wasRunning && data.run === "idle") toast("The check is done.");
  drawItems();
  drawFilters();
  if (first) {
    const linked = decodeURIComponent(location.hash.slice(1));
    const known = data.listings.some((l) => key(l) === linked);
    const start = known ? linked : visible()[0] && key(visible()[0]);
    drawList();
    if (known) rowButton(linked)?.scrollIntoView({ block: "center" });
    if (start) await open(start, { focus: known });
    else $("detail").replaceChildren(el("p", { class: "muted" }, "Pick a listing to see the details."));
  } else {
    drawList();
    if (openKey) await loadDetail();
  }
}

$("schedule").addEventListener("change", changeSchedule);
$("check").addEventListener("click", checkNow);
$("text").addEventListener("input", (e) => set("text", e.target.value));
for (const id of ["site", "sort"]) $(id).addEventListener("change", (e) => set(id, e.target.value));
$("more").addEventListener("click", () => { shown += PAGE; drawList(); });
$("add").addEventListener("click", () => edit(null));
$("form").addEventListener("submit", saveItem);
$("form").addEventListener("input", drawCost);
$("remove").addEventListener("click", removeItem);
$("cancel").addEventListener("click", () => $("editor").close());
$("rows").addEventListener("keydown", (e) => {
  const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
  if (!step || !e.target.matches(".row")) return;
  const all = [...$("rows").querySelectorAll(".row")];
  const next = all[all.indexOf(e.target) + step];
  if (!next) return;
  e.preventDefault();
  next.focus();
  open(next.dataset.key, { focus: false });
});
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && document.body.classList.contains("reading")) close(); });
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
setInterval(() => { if (!document.hidden) refresh(); }, 60_000);
setInterval(() => { if (!document.hidden && data?.run === "running") refresh(); }, 10_000);
refresh();
