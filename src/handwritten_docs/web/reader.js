// The side-by-side reader. Document text only ever enters the page through textContent.
"use strict";
(() => {
const api = `/api/documents/${document.body.dataset.document}`;
const byId = (id) => document.getElementById(id);
const scroller = byId("pages");
const sideways = byId("sideways");
const panel = byId("panel");
const STATES = { reviewed: "Reviewed", unreviewed: "AI reading, not reviewed",
  unread: "Ink not read" };

let display; // sizes and limits, from the server's settings
let rows = []; // one per page, in order: see addRow
let zoom = 1;
let half = 1;
let wanted = null; // the ticked states, or null for all
let showAll = () => {};
let selected = null; // { row, id }
let linked = new Set(); // line IDs named by the address

const make = (tag, name = "", text = "") => {
  const element = document.createElement(tag);
  if (name) element.className = name;
  if (text) element.textContent = text;
  return element;
};
const say = (text) => { byId("message").textContent = text; };

async function ask(path, signal) {
  const response = await fetch(path, { signal });
  if (!response.ok) {
    const answer = await response.json().catch(() => ({}));
    throw new Error(answer.message || "The reader did not answer as expected.");
  }
  return response;
}

// Pages

function addRow(entry) {
  const section = make("section", "page");
  section.setAttribute("aria-label", `Page ${entry.page}`);
  section.style.setProperty("--width", entry.width);
  section.style.setProperty("--height", entry.height);
  const halves = make("div", "halves");
  const sheets = [make("div", "sheet"), make("div", "sheet")];
  for (const sheet of sheets) {
    const side = make("div", "half");
    side.append(sheet);
    halves.append(side);
  }
  section.append(make("h2", "", `Page ${entry.page}`), halves);
  const row = { entry, section, scan: sheets[0], typed: sheets[1], near: false, data: null,
    shown: null, stop: null, url: "", lines: new Map() };
  section.row = row;
  return row;
}

// The page's lines, kept while it is shown; also asked for alone, to look for the next line.
function dataOf(row) {
  row.data ??= ask(`${api}/pages/${row.entry.page}`)
    .then((response) => response.json())
    .catch((error) => { row.data = null; throw error; });
  return row.data;
}

function show(row) {
  row.shown ??= fill(row);
  return row.shown;
}

async function fill(row) {
  const stop = new AbortController();
  row.stop = stop;
  row.typed.replaceChildren(make("p", "note", row.entry.read ? "Loading…"
    : "This page is not read yet. Its scan is on the left."));
  try {
    const [data, blob] = await Promise.all([
      row.entry.read ? dataOf(row) : { lines: [] },
      ask(`${api}/pages/${row.entry.page}/image`, stop.signal).then((r) => r.blob()),
    ]);
    if (stop.signal.aborted) return;
    row.url = URL.createObjectURL(blob);
    const scan = make("img", "scan");
    scan.src = row.url;
    scan.alt = `Scan of page ${row.entry.page}`;
    row.scan.replaceChildren(scan);
    if (row.entry.read) addLines(row, data.lines);
  } catch (error) {
    if (stop.signal.aborted) return;
    const note = make("p", "note", error instanceof TypeError
      ? "The reader is not answering. Is it still running? " : `${error.message} `);
    const retry = make("button", "retry", "Try again");
    retry.type = "button";
    retry.addEventListener("click", () => { clear(row); show(row); });
    note.append(retry);
    row.typed.replaceChildren(note);
  }
}

function clear(row) {
  row.stop?.abort();
  if (row.url) URL.revokeObjectURL(row.url);
  row.scan.replaceChildren();
  row.typed.replaceChildren();
  row.lines.clear();
  Object.assign(row, { data: null, shown: null, stop: null, url: "" });
}

// A page far from view is emptied; the one holding the selected line stays.
function letGo(row) {
  if (row.shown && !row.near && selected?.row !== row) clear(row);
}

const measure = document.createElement("canvas").getContext("2d");

// The largest letters that fit the line's place, in points: on one line, wrapped between words,
// or turned for text written down the page. The style sheet keeps them readable.
function fitText(element, text, width, height) {
  const size = 100;
  measure.font = `${size}px ${getComputedStyle(document.body).fontFamily}`;
  const widthOf = (part) => Math.max(measure.measureText(part).width / size, 0.01);
  const all = widthOf(text);
  const along = (length, across) => Math.min(across * display.line_fill,
    (length * display.width_fill) / all);
  const ways = { "": along(width, height), turned: height > 2 * width ? along(height, width) : 0 };
  // Wrapped on n rows of 1.3 * f each; a row ends between words, so 0.85 of it is counted on.
  const longest = (width * display.width_fill) / Math.max(...text.split(/\s+/).map(widthOf));
  const onRows = (n) => Math.min(height / (1.3 * n), (width * n * 0.85) / all, longest);
  ways.wraps = Math.max(...[2, 3, 4, 5, 6].map(onRows));
  // One line unless another way is clearly larger.
  const way = ["turned", "wraps"].reduce(
    (best, name) => (ways[name] > ways[best] * 1.2 ? name : best), "");
  if (way) element.classList.add(way);
  element.style.setProperty("--font", Math.min(ways[way], display.largest_text_pt));
}

function put(element, [x0, y0, x1, y1]) {
  element.style.setProperty("--x", x0);
  element.style.setProperty("--y", y0);
  element.style.setProperty("--w", x1 - x0);
  element.style.setProperty("--h", y1 - y0);
}

function addLines(row, lines) {
  const list = make("div", "lines");
  list.setAttribute("role", "listbox");
  list.setAttribute("aria-label", `Typed copy of page ${row.entry.page}`);
  const spots = make("div", "spots");
  spots.setAttribute("aria-hidden", "true"); // the same lines as the list, for the pointer
  for (const line of lines) {
    const spot = make("div", "spot");
    const typed = make("div", "line");
    put(spot, line.box);
    put(typed, line.place);
    spot.dataset.line = typed.dataset.line = line.id;
    typed.dataset.state = line.state;
    typed.setAttribute("role", "option");
    typed.setAttribute("aria-selected", "false");
    typed.setAttribute("aria-label", `${line.text || "No text"}. ${STATES[line.state]}`);
    typed.tabIndex = -1;
    if (line.picture) {
      const picture = make("div", "picture");
      const image = make("img");
      image.src = row.url;
      image.alt = "";
      picture.append(image);
      typed.append(picture);
    } else {
      typed.append(make("span", "text", line.text));
      const mark = line.state === "reviewed" ? "✓ " : "";
      fitText(typed, mark + line.text, line.place[2] - line.place[0],
        line.place[3] - line.place[1]);
    }
    spots.append(spot);
    list.append(typed);
    row.lines.set(line.id, { line, spot, typed });
  }
  row.scan.append(spots);
  row.typed.replaceChildren(list);
  applyFilter(row);
  mark(row);
}

// Status filter

const passes = (line) => !wanted || wanted.has(line.state);

function applyFilter(row) {
  for (const { line, spot, typed } of row.lines.values()) {
    spot.hidden = typed.hidden = !passes(line);
  }
  // One stop for the Tab key per page; the arrow keys move inside it.
  const open = [...row.lines.values()].filter(({ line }) => passes(line));
  const stop = open.find(({ line }) => line.id === selected?.id) ?? open[0];
  for (const item of row.lines.values()) item.typed.tabIndex = item === stop ? 0 : -1;
}

function countLines() {
  if (!rows[0].entry.counts) return; // they come after the pages, see start
  let shown = 0;
  let all = 0;
  for (const { entry } of rows) {
    for (const [state, count] of Object.entries(entry.counts)) {
      all += count;
      if (!wanted || wanted.has(state)) shown += count;
    }
  }
  byId("count").textContent = shown === all ? `${all} lines` : `${shown} of ${all} lines`;
}

// Selected, linked and pointed-at lines, the same on both sides

function mark(row) {
  for (const { line, spot, typed } of row.lines.values()) {
    const isSelected = selected?.row === row && selected.id === line.id;
    for (const element of [spot, typed]) {
      element.classList.toggle("selected", isSelected);
      element.classList.toggle("linked", linked.has(line.id));
    }
    typed.setAttribute("aria-selected", String(isSelected));
  }
}

function describe(line, page) {
  panel.replaceChildren();
  if (!line) {
    panel.append(make("p", "", "Point at a line, or select it, to see its full text and both "
      + "readings here."));
    return;
  }
  const signed = line.state === "reviewed"
    ? ` by ${line.reviewer}, ${line.reviewed_at.slice(0, 10)}` : "";
  panel.append(make("p", "", `Page ${page} · ${STATES[line.state]}${signed}`),
    make("p", "full", line.text || "No text: nobody could read this ink."));
  const details = make("dl");
  const add = (name, value) => {
    if (value) details.append(make("dt", "", name), make("dd", "", value));
  };
  add("Document Intelligence", line.di || "read nothing here");
  add("Vision model", line.vision === null ? "gave no reading here"
    : line.vision || "saw no handwriting here");
  add("Other spellings", line.spellings.join("  |  "));
  add("Why it was flagged", line.reasons.join("; "));
  panel.append(details);
}

function describeSelected() {
  const item = selected?.row.lines.get(selected.id);
  describe(item?.line, selected?.row.entry.page);
}

function select(row, id, { focus = true } = {}) {
  const before = selected?.row;
  selected = { row, id };
  if (before && before !== row) { mark(before); applyFilter(before); letGo(before); }
  mark(row);
  applyFilter(row);
  describeSelected();
  if (focus) row.lines.get(id).typed.focus({ preventScroll: true });
}

function address(page, ids) {
  history.replaceState(null, "", `#page=${page}${ids.length ? `&lines=${ids.join(",")}` : ""}`);
}

// A person's own choice: the address then names that line, ready to be copied.
function choose(row, id) {
  const links = linked;
  linked = new Set();
  if (links.size) rows.filter((r) => r.lines.size).forEach(mark);
  select(row, id);
  reveal(row, id);
  address(row.entry.page, [id]);
}

// Position: what is in the middle of the view stays there when the size changes

function rowAt(y) {
  let low = 0;
  let high = rows.length - 1;
  while (low < high) {
    const middle = Math.ceil((low + high) / 2);
    if (rows[middle].section.offsetTop - scroller.offsetTop <= y) low = middle;
    else high = middle - 1;
  }
  return rows[low];
}

const topOf = (row) => row.section.offsetTop - scroller.offsetTop;
const middleRow = () => rowAt(scroller.scrollTop + scroller.clientHeight / 2);
const pointSize = (row) => (half * zoom) / row.entry.width;
let anchor = null; // { row, share }

function remember() {
  const y = scroller.scrollTop + scroller.clientHeight / 2;
  const row = rowAt(y);
  anchor = { row, share: (y - topOf(row)) / row.section.offsetHeight };
  if (document.activeElement !== byId("page")) byId("page").value = row.entry.page;
}

function resize(change = () => {}) {
  const kept = anchor;
  const span = sideways.scrollWidth - sideways.clientWidth;
  const across = span > 0 ? sideways.scrollLeft / span : 0.5;
  change();
  const side = scroller.querySelector(".half");
  half = side.clientWidth;
  scroller.style.setProperty("--half", `${half}px`);
  scroller.style.setProperty("--zoom", zoom);
  const extra = Math.max(0, half * (zoom - 1));
  sideways.hidden = extra < 1;
  sideways.firstElementChild.style.width = `${sideways.clientWidth + extra}px`;
  sideways.scrollLeft = across * extra;
  pan();
  if (kept) {
    scroller.scrollTop = topOf(kept.row) + kept.share * kept.row.section.offsetHeight
      - scroller.clientHeight / 2;
  }
  byId("zoom").textContent = `${Math.round(zoom * 100)}%`;
  byId("zoom-out").disabled = zoom <= display.zooms[0];
  byId("zoom-in").disabled = zoom >= display.zooms.at(-1);
}

function pan() {
  scroller.style.setProperty("--pan", `${sideways.hidden ? 0 : sideways.scrollLeft}px`);
}

// Brings a line into view on both sides, in the middle unless it is already visible.
function reveal(row, id, { middle = false } = {}) {
  const [x0, y0, x1, y1] = row.lines.get(id).line.box;
  const pt = pointSize(row);
  const sheet = topOf(row) + row.typed.parentElement.offsetTop - row.section.offsetTop;
  const [top, bottom] = [sheet + y0 * pt, sheet + y1 * pt];
  if (middle || top < scroller.scrollTop
      || bottom > scroller.scrollTop + scroller.clientHeight) {
    scroller.scrollTop = (top + bottom - scroller.clientHeight) / 2;
  }
  if (!sideways.hidden && (x0 * pt < sideways.scrollLeft
      || x1 * pt > sideways.scrollLeft + half)) {
    // In the middle; a line wider than its side, from its start.
    sideways.scrollLeft = Math.min(((x0 + x1) * pt - half) / 2, x0 * pt);
    pan();
  }
}

// The page of the selected line is at least partly on screen.
function selectedInView() {
  const row = selected?.row;
  return Boolean(row) && topOf(row) < scroller.scrollTop + scroller.clientHeight
    && topOf(row) + row.section.offsetHeight > scroller.scrollTop;
}

// Going somewhere: from the page box, a link, or the next and previous buttons

let trip = 0; // a newer one cancels an older one still loading

async function goTo(page, ids = []) {
  const mine = trip += 1;
  const row = rows[page - 1];
  if (!row) { say(`This document has no page ${page}.`); return; }
  const stale = linked;
  linked = new Set(ids);
  if (stale.size) rows.filter((r) => r.lines.size).forEach(mark);
  scroller.scrollTop = topOf(row);
  remember();
  say("");
  await show(row);
  if (!ids.length) return;
  if (mine !== trip) return;
  if (!row.entry.read) { say(`Page ${page} is not read yet.`); return; }
  if (!row.lines.size && row.typed.querySelector(".retry")) return; // the page says why
  const found = ids.filter((id) => row.lines.has(id));
  if (!found.length) {
    say(`The linked line is not in the present text of page ${page}. Here is the page.`);
    return;
  }
  if (found.some((id) => !passes(row.lines.get(id).line))) showAll();
  select(row, found[0]);
  reveal(row, found[0], { middle: true });
  if (found.length < ids.length) {
    say(`${found.length} of the ${ids.length} linked lines are on page ${page}.`);
  }
}

function followAddress() {
  const spot = new URLSearchParams(location.hash.slice(1));
  if (!spot.has("page")) return;
  const ids = (spot.get("lines") ?? "").split(",").filter(Boolean);
  goTo(Number(spot.get("page")), ids);
}

async function nextNotReviewed(step) {
  const mine = trip += 1;
  // From the selected line while its page is in view, else from the page in the middle.
  const start = selectedInView() ? selected.row : middleRow();
  const known = start === selected?.row;
  for (let at = rows.indexOf(start); rows[at]; at += step) {
    const row = rows[at];
    const { read, counts } = row.entry;
    if (!read || (counts && !counts.unreviewed && !counts.unread)) continue;
    let lines;
    try {
      ({ lines } = await dataOf(row));
    } catch {
      say(`Page ${row.entry.page} could not be read.`);
      return;
    }
    if (mine !== trip) return;
    const order = step > 0 ? lines : [...lines].reverse();
    const from = known && row === start ? order.findIndex((l) => l.id === selected.id) + 1 : 0;
    const next = order.slice(from).find((line) => line.state !== "reviewed");
    if (!next) { if (!row.shown) row.data = null; continue; }
    await goTo(row.entry.page, [next.id]);
    address(row.entry.page, [next.id]);
    return;
  }
  say(`No line left to review ${step > 0 ? "after" : "before"} this one.`);
}

// Pointer and keyboard

const itemOf = (element) => {
  const id = element.closest?.("[data-line]")?.dataset.line;
  const row = id && element.closest(".page").row;
  return row ? { row, id, ...row.lines.get(id) } : null;
};

let pointed = null;
function pointAt(item) {
  if (item?.id === pointed?.id) return;
  for (const element of [pointed?.spot, pointed?.typed]) element?.classList.remove("hover");
  pointed = item;
  for (const element of [item?.spot, item?.typed]) element?.classList.add("hover");
  if (item) describe(item.line, item.row.entry.page);
  else describeSelected();
}
scroller.addEventListener("pointerover", (event) => pointAt(itemOf(event.target)));
scroller.addEventListener("pointerleave", () => pointAt(null));
scroller.addEventListener("click", (event) => {
  const item = itemOf(event.target);
  if (item) choose(item.row, item.id);
});
scroller.addEventListener("focusin", (event) => {
  const item = itemOf(event.target);
  if (item && item.id !== selected?.id) {
    select(item.row, item.id, { focus: false });
    reveal(item.row, item.id);
  }
});
scroller.addEventListener("keydown", (event) => {
  const item = itemOf(event.target);
  if (!item || event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) return;
  const open = [...item.row.lines.values()].filter(({ line }) => passes(line));
  const at = open.findIndex(({ line }) => line.id === item.id);
  const next = { ArrowDown: open[at + 1], ArrowUp: open[at - 1], Home: open[0],
    End: open.at(-1) }[event.key];
  if (!next) return; // the first or last line: the page scrolls as usual
  event.preventDefault();
  choose(item.row, next.line.id);
});
scroller.addEventListener("wheel", (event) => {
  const across = event.shiftKey && !event.deltaX ? event.deltaY : event.deltaX;
  if (sideways.hidden || !across || event.ctrlKey) return;
  sideways.scrollLeft += across;
  if (event.shiftKey) event.preventDefault();
}, { passive: false });
sideways.addEventListener("scroll", pan, { passive: true });

let waiting = false;
scroller.addEventListener("scroll", () => {
  if (waiting) return;
  waiting = true;
  requestAnimationFrame(() => { waiting = false; remember(); });
}, { passive: true });

byId("goto").addEventListener("submit", (event) => {
  event.preventDefault();
  const page = Number(byId("page").value);
  address(page, []);
  goTo(page);
});
// Zooming keeps the selected line on screen, else what is in the middle.
const zoomTo = (level) => {
  const keep = selectedInView() && selected.row.lines.has(selected.id);
  resize(() => { zoom = level; });
  if (keep) reveal(selected.row, selected.id, { middle: true });
};
const zoomBy = (step) => {
  const level = step > 0 ? display.zooms.find((z) => z > zoom)
    : display.zooms.findLast((z) => z < zoom);
  if (level) zoomTo(level);
};
byId("zoom-in").addEventListener("click", () => zoomBy(1));
byId("zoom-out").addEventListener("click", () => zoomBy(-1));
byId("fit").addEventListener("click", () => zoomTo(1));
byId("next").addEventListener("click", () => nextNotReviewed(1));
byId("previous").addEventListener("click", () => nextNotReviewed(-1));
window.addEventListener("hashchange", followAddress);

async function start() {
  const listing = await (await ask(api)).json();
  display = listing.display;
  scroller.style.setProperty("--smallest", `${display.smallest_text_px}px`);
  rows = listing.pages.map(addRow);
  scroller.replaceChildren(...rows.map((row) => row.section));
  resize();
  // A narrow window opens larger than its width, so the letters can be read.
  const widths = rows.map(({ entry }) => entry.width).sort((a, b) => a - b);
  const usual = widths[Math.floor(widths.length / 2)];
  zoom = display.zooms.find((z) => z >= 1 && (half * z) / usual >= display.smallest_point_px)
    ?? display.zooms.at(-1);
  resize();
  sideways.scrollLeft = 0;
  pan();
  remember();
  describe(null);
  showAll = Controls.multiSelect(document.querySelector(".multi"), (name, states) => {
    wanted = states;
    rows.forEach(applyFilter);
    countLines();
  });
  // A page is filled a moment after it comes near, so a fast scroll past it asks for nothing.
  const near = new IntersectionObserver((entries) => {
    for (const { target, isIntersecting } of entries) {
      const { row } = target;
      row.near = isIntersecting;
      clearTimeout(row.timer);
      if (isIntersecting) row.timer = setTimeout(() => show(row), display.load_delay_ms);
      else letGo(row);
    }
  }, { root: scroller, rootMargin: `${display.near_screens * 100}% 0px` });
  rows.forEach((row) => near.observe(row.section));
  new ResizeObserver(() => resize()).observe(scroller);
  followAddress();
  // Counting opens every page of the document, so nothing waits for it.
  byId("count").textContent = "Counting lines…";
  try {
    const counts = await (await ask(`${api}/counts`)).json();
    rows.forEach((row, index) => { row.entry.counts = counts[index]; });
    countLines();
  } catch {
    byId("count").textContent = "Lines not counted";
  }
}

start().catch((error) => say(error.message));
})();
