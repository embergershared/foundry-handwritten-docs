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
let reviewer = ""; // who saves are signed with; empty: read only
let editor = null; // the line being edited: see openEditor
let drawing = null; // a new line's box, while it is drawn: see startDrawing
let held = null; // a saved line waiting for a place: { row, id, text }

const make = (tag, name = "", text = "") => {
  const element = document.createElement(tag);
  if (name) element.className = name;
  if (text) element.textContent = text;
  return element;
};
const say = (text) => { byId("message").textContent = text; };
const button = (text, act) => {
  const element = make("button", "", text);
  element.type = "button";
  element.addEventListener("click", act);
  return element;
};

async function ask(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) {
    const answer = await response.json().catch(() => ({}));
    const error = new Error(answer.message || "The reader did not answer as expected.");
    error.page = answer.page; // a refused save comes with the page as it now is
    throw error;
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
  const head = make("div", "page-head");
  const notes = button("", () => showNotes(row));
  notes.hidden = true;
  head.append(make("h2", "", `Page ${entry.page}`), notes);
  section.append(head, halves);
  const row = { entry, section, notes, scan: sheets[0], typed: sheets[1], near: false, data: null,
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
      row.entry.read ? dataOf(row) : null,
      ask(`${api}/pages/${row.entry.page}/image`, { signal: stop.signal }).then((r) => r.blob()),
    ]);
    if (stop.signal.aborted) return;
    row.url = URL.createObjectURL(blob);
    const scan = make("img", "scan");
    scan.src = row.url;
    scan.alt = `Scan of page ${row.entry.page}`;
    row.scan.replaceChildren(scan);
    if (row.entry.read) addLines(row, data);
  } catch (error) {
    if (stop.signal.aborted) return;
    const note = make("p", "note", error instanceof TypeError
      ? "The reader is not answering. Is it still running? " : `${error.message} `);
    const retry = button("Try again", () => { clear(row); show(row); });
    retry.className = "retry";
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

// A page far from view is emptied; one that a person works on stays.
function letGo(row) {
  const busy = [selected, editor, drawing].some((work) => work?.row === row);
  if (row.shown && !row.near && !busy) clear(row);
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

function addLines(row, { lines, unplaced, removed }) {
  row.scan.querySelector(".spots")?.remove(); // after a save, the page is put in again
  row.lines.clear();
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
    const nothing = line.state === "reviewed" ? "Nothing written here" : "No text";
    typed.setAttribute("aria-label", `${line.text || nothing}. ${STATES[line.state]}`);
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
  const notes = [];
  if (unplaced.length) notes.push(`${lineCount(unplaced.length, "saved")} to place`);
  if (removed.length) notes.push(lineCount(removed.length, "removed"));
  row.notes.textContent = notes.join(" · ");
  row.notes.hidden = !notes.length || !reviewer;
  applyFilter(row);
  mark(row);
}

// Status filter

const lineCount = (count, kind) => `${count} ${kind} line${count === 1 ? "" : "s"}`;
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
  let waiting = 0;
  for (const { entry: { counts } } of rows) {
    waiting += counts.unplaced;
    for (const state of Object.keys(STATES)) {
      all += counts[state];
      if (!wanted || wanted.has(state)) shown += counts[state];
    }
  }
  byId("to-place").textContent = `${lineCount(waiting, "saved")} to place`;
  byId("to-place").hidden = !waiting || !reviewer;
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

function about(line, page) {
  if (line.state === "new") return `Page ${page} · New line`;
  const signed = line.state === "reviewed"
    ? ` by ${line.reviewer}, ${line.reviewed_at.slice(0, 10)}` : "";
  return `Page ${page} · ${STATES[line.state]}${signed}${line.drawn ? " · added by hand" : ""}`;
}

function describe(line, page) {
  panel.replaceChildren();
  if (!line) {
    panel.append(make("p", "", "Point at a line, or select it, to see its full text and both "
      + `readings here.${reviewer ? " Click it, or press Enter on it, to correct it." : ""}`));
    return;
  }
  panel.append(make("p", "", about(line, page)),
    make("p", "full", line.text || (line.state === "reviewed" ? "Nothing is written here."
      : "No text: nobody could read this ink.")));
  const details = make("dl");
  const add = (name, value) => {
    if (value) details.append(make("dt", "", name), make("dd", "", value));
  };
  if (!line.drawn) {
    add("Document Intelligence", line.di || "read nothing here");
    add("Vision model", line.vision === null ? "gave no reading here"
      : line.vision || "saw no handwriting here");
  }
  add("Other spellings", line.spellings.join("  |  "));
  add("Why it was flagged", line.reasons.join("; "));
  panel.append(details);
}

function describeSelected() {
  if (editor) return; // the panel holds it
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
async function choose(row, id, { edit = false } = {}) {
  if (editor?.id === id) { editor.input.focus(); return; }
  if (!await mayLeave()) return;
  const links = linked;
  linked = new Set();
  if (links.size) rows.filter((r) => r.lines.size).forEach(mark);
  select(row, id);
  if (edit) openEditor(row, row.lines.get(id).line);
  reveal(row, id);
  address(row.entry.page, [id]);
}

// Position: what is in the middle of the view stays there when the pages change size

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
  const before = half * zoom;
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
  // More or less room below, as for the editor, moves nothing.
  if (half * zoom === before) remember();
  else if (kept) {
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
  if (ids.length && !await mayLeave()) return;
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

async function nextNotReviewed(step, { edit = false } = {}) {
  if (!await mayLeave()) return;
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
    if (edit && row.lines.has(next.id) && selected?.id === next.id) {
      openEditor(row, row.lines.get(next.id).line);
      reveal(row, next.id);
    }
    return;
  }
  say(`No line left to review ${step > 0 ? "after" : "before"} this one.`);
}

// Editing: one line at a time, in the panel, so the scan stays in view

// The line's part of the scan, enlarged.
function cropOf(row, [x0, y0, x1, y1]) {
  const room = 4; // points of the page shown around the line
  const [left, top] = [Math.max(0, x0 - room), Math.max(0, y0 - room)];
  const width = Math.min(row.entry.width, x1 + room) - left;
  const height = Math.min(row.entry.height, y1 + room) - top;
  const size = Math.min(display.crop_height_px / height, (panel.clientWidth - 40) / width,
    display.zooms.at(-1));
  const crop = make("div", "crop");
  crop.style.width = `${width * size}px`;
  crop.style.height = `${height * size}px`;
  const image = make("img");
  image.src = row.url;
  image.alt = "This line on the scan";
  image.style.width = `${row.entry.width * size}px`;
  image.style.left = `${-left * size}px`;
  image.style.top = `${-top * size}px`;
  crop.append(image);
  return crop;
}

// line: one of the page, or a new one: { state: "new", id, box, text }.
function openEditor(row, line) {
  if (!reviewer) return;
  closeEditor();
  const placing = held?.row === row ? held : null;
  const isNew = line.state === "new";
  const form = make("form", "editor");
  const input = make("input", "full");
  input.type = "text";
  input.maxLength = 4000;
  input.autocomplete = "off";
  input.spellcheck = false;
  input.value = placing?.text ?? line.text;
  input.setAttribute("aria-label", "Text of this line");
  const problem = make("p", "problem");
  problem.setAttribute("role", "alert");
  editor = { row, id: line.id, line, input, form, problem, placing, isNew, saving: false };

  const choices = make("div", "choices");
  const offer = (name, text) => {
    if (!text) return;
    const use = button("", () => { input.value = text; input.focus(); });
    use.append(make("small", "", `${name} `), text);
    choices.append(use);
  };
  if (!isNew) {
    if (placing) offer("On the page now", line.text);
    offer("Document Intelligence", line.di);
    offer("Vision model", line.vision);
    line.spellings.filter((text) => text !== line.di && text !== line.vision)
      .forEach((text) => offer("Other spelling", text));
  }

  const actions = make("div", "actions");
  const save = make("button", "main", "Save");
  save.type = "submit";
  actions.append(save);
  if (!placing) actions.append(button("Save and next", () => saveText({ next: true })));
  if (!isNew && !line.drawn && !placing) {
    actions.append(button("Nothing written here", () => send({ action: "nothing" })));
  }
  if (line.drawn) actions.append(button("Remove this line", () => send({ action: "remove" })));
  if (!isNew && !placing) actions.append(button("Earlier versions", showHistory));
  actions.append(button("Cancel", cancelEditor));

  const flagged = line.reasons?.length ? `Flagged: ${line.reasons.join("; ")}. ` : "";
  editor.status = make("p", "", about(line, row.entry.page));
  form.append(editor.status, cropOf(row, line.box), input, choices,
    actions, problem, make("p", "hint", `${flagged}Enter saves and marks it reviewed by `
      + `${reviewer}. ${placing ? "" : "Ctrl+Enter also opens the next one. "}Escape cancels.`));
  form.addEventListener("submit", (event) => { event.preventDefault(); saveText(); });
  form.addEventListener("keydown", (event) => {
    if (event.isComposing) return;
    if (event.key === "Escape") { event.preventDefault(); cancelEditor(); }
    if (event.key !== "Enter") return;
    // A key held down since the last line must not approve this one.
    if (event.repeat) event.preventDefault();
    else if (event.ctrlKey && event.target === input && !placing) {
      event.preventDefault();
      saveText({ next: true });
    }
  });
  panel.classList.add("editing");
  panel.replaceChildren(form);
  resize(); // the panel took room from the pages
  input.focus();
  input.setSelectionRange(input.value.length, input.value.length);
}

const unsaved = () => Boolean(editor)
  && (editor.input.value.trim() !== editor.line.text || Boolean(editor.placing) || editor.isNew);

function closeEditor() {
  if (!editor) return;
  editor = null;
  stopDrawing();
  panel.classList.remove("editing");
  describeSelected();
  resize();
}

// Escape or Cancel: the line is as it was, and the keyboard goes back to it.
function cancelEditor() {
  const { row, id } = editor;
  held = null;
  say("");
  closeEditor();
  (row.lines.get(id) ?? row.lines.get(selected?.id))?.typed.focus({ preventScroll: true });
}

// Before anything else takes the panel: true when nothing unsaved is left behind.
async function mayLeave() {
  if (!editor) return true;
  if (editor.saving) return false;
  if (!unsaved()) { closeEditor(); return true; }
  const dialog = byId("unsaved");
  if (dialog.open) return false;
  dialog.returnValue = "";
  dialog.showModal();
  await new Promise((done) => { dialog.addEventListener("close", done, { once: true }); });
  if (dialog.returnValue === "discard") { held = null; closeEditor(); return true; }
  if (dialog.returnValue === "save") return saveText();
  editor?.input.focus();
  return false;
}

// The page after a save, from the server's answer.
function refresh(row, data) {
  row.data = Promise.resolve(data);
  const counts = { reviewed: 0, unreviewed: 0, unread: 0, unplaced: data.unplaced.length };
  for (const { state } of data.lines) counts[state] += 1;
  if (row.entry.counts) { row.entry.counts = counts; countLines(); }
  if (row.url) addLines(row, data);
}

async function post(row, change) {
  const answer = await ask(`${api}/pages/${row.entry.page}/edits`, { method: "POST",
    headers: { "Content-Type": "application/json" }, body: JSON.stringify(change) });
  return answer.json();
}

async function saveText({ next = false } = {}) {
  const { input, isNew, line, placing, problem } = editor;
  const text = input.value.trim();
  if (!text) {
    problem.textContent = isNew || line.drawn ? "Type the text of this line first."
      : "There is no text to save. If nothing is written there, use the button that says so.";
    input.focus();
    return false;
  }
  const change = { action: isNew ? "add" : "save", text };
  if (isNew) {
    const [x0, y0, x1, y1] = line.box;
    change.box = { x0, y0, x1, y1 };
  }
  if (placing) change.answers = placing.id;
  const done = await send(change);
  if (done && next) nextNotReviewed(1, { edit: true });
  return done;
}

async function send(change) {
  const mine = editor;
  const { row, id, line, isNew, form, problem } = mine;
  if (mine.saving) return false;
  mine.saving = true;
  problem.textContent = "";
  form.inert = true;
  try {
    const data = await post(row, { line: id, ...(isNew ? {} : { version: line.version }),
      ...change });
    held = null;
    closeEditor();
    refresh(row, data);
    say(change.action === "remove" ? `Removed from page ${row.entry.page}.`
      : `Saved on page ${row.entry.page}.`);
    if (row.lines.has(id)) {
      select(row, id);
      // The status filter may hide a line as soon as it is reviewed.
      if (row.lines.get(id).typed.hidden) byId("next").focus();
    } else {
      selected = null;
      describe(null);
    }
    return true;
  } catch (error) {
    problem.textContent = error instanceof TypeError
      ? "Not saved: the reader is not answering. Is it still running? Your text is still here."
      : `Not saved. ${error.message}`;
    if (error.page) showNewer(mine, error.page);
    return false;
  } finally {
    form.inert = false;
    if (editor === mine) { mine.saving = false; mine.input.focus(); }
  }
}

// Somebody else was faster: their text is shown, this person's stays in the field.
function showNewer(mine, page) {
  refresh(mine.row, page);
  const newer = mine.row.lines.get(mine.id)?.line;
  if (!newer) {
    mine.problem.textContent += " Your text is still in the field, to copy.";
    return;
  }
  const by = newer.reviewer ? `, saved by ${newer.reviewer}` : "";
  mine.problem.textContent += ` It now reads “${newer.text}”${by}. Your text is still in the `
    + "field: save again to replace theirs, or press Escape to keep it.";
  mine.status.textContent = about(newer, mine.row.entry.page);
  mine.line = newer;
  mine.isNew = false; // a new line whose answer was lost is there already: correct it from now on
}

// Earlier versions of the line being edited

async function showHistory() {
  const mine = editor;
  const { row, id, form, problem } = mine;
  const open = form.querySelector(".versions");
  if (open) { open.remove(); return; }
  let versions;
  try {
    versions = await (await ask(`${api}/pages/${row.entry.page}/lines/${id}/history`)).json();
  } catch {
    problem.textContent = "The earlier versions could not be read.";
    return;
  }
  if (editor !== mine || form.querySelector(".versions")) return;
  const list = make("ul", "versions");
  if (!versions.length) list.append(make("li", "", "This line was never changed."));
  versions.forEach(({ entry, state, by, at, action }, index) => {
    const when = entry ? `${at.slice(0, 16).replace("T", " ")} UTC, ${by}` : "At first";
    const how = [action === "restore" ? "brought back" : "",
      state?.status === "unreviewed" ? "AI reading" : ""].filter(Boolean).join(", ");
    const item = make("li");
    item.append(make("small", "", `${when}${how ? ` (${how})` : ""}: `), make("span", "",
      !state ? "Removed" : state.text || (entry ? "Nothing written here" : "No text")), " ");
    if (index === versions.length - 1) item.append(make("small", "", "· now"));
    else if (state) {
      item.append(button("Bring back", () => {
        if (unsaved()) problem.textContent = "Save or cancel your text first.";
        else send({ action: "restore", entry });
      }));
    }
    list.prepend(item); // the newest first
  });
  form.querySelector(".actions").after(list);
}

// Saved lines without a place in this run, and removed ones

async function showNotes(row) {
  if (!await mayLeave()) return;
  await show(row);
  const { unplaced, removed } = await dataOf(row);
  const list = make("ul", "versions");
  const act = async (change) => {
    try {
      refresh(row, await post(row, change));
      say(`Saved on page ${row.entry.page}.`);
    } catch (error) {
      if (error.page) refresh(row, error.page);
      say(error instanceof TypeError ? "Not saved: the reader is not answering."
        : `Not saved. ${error.message}`);
    }
    if (row.notes.hidden) describeSelected();
    else showNotes(row);
  };
  for (const { id, version, text, reviewer: by, reviewed_at: at } of unplaced) {
    const item = make("li");
    item.append(make("small", "", `Saved by ${by}, ${at.slice(0, 10)}; its place changed: `),
      make("span", "", text || "Nothing written here"), " ");
    if (text) {
      const hold = () => { held = { row, id, text }; };
      item.append(button("Put it on a line", () => {
        hold();
        say(`Click the line of page ${row.entry.page} that reads “${text}”. Escape cancels.`);
      }), button("Draw its box", (event) => { hold(); startDrawing(row, event.detail === 0); }));
    }
    item.append(button("Discard it", () => act({ action: "remove", line: id, version })));
    list.append(item);
  }
  for (const { id, version, entry, text, by, at } of removed) {
    const item = make("li");
    item.append(make("small", "", `Removed by ${by}, ${at.slice(0, 10)}: `),
      make("span", "", text || "Nothing written here"), " ",
      button("Bring back", () => act({ action: "restore", line: id, version, entry })));
    list.append(item);
  }
  panel.replaceChildren(make("p", "", `Page ${row.entry.page}`), list);
  list.querySelector("button")?.focus();
}

async function nextToPlace() {
  const from = rows.indexOf(middleRow());
  const row = [...rows.slice(from), ...rows.slice(0, from)]
    .find(({ entry }) => entry.counts?.unplaced);
  if (!row) return;
  await goTo(row.entry.page);
  await showNotes(row);
}

// Drawing the box of a line nobody found: drag, or click two corners, or use the keyboard

const isDrawing = () => scroller.classList.contains("drawing");
const largeEnough = ([x0, y0, x1, y1]) =>
  Math.min(x1 - x0, y1 - y0) >= display.smallest_box_points;

function startDrawing(row, keyboard) {
  stopDrawing();
  const { width, height, page, read } = row.entry;
  if (keyboard && (!read || !row.url)) {
    say(`Page ${page} is not read yet, so no line can be added to it.`);
    return;
  }
  drawing = { row: null, corner: null, box: null, element: null };
  scroller.classList.add("drawing");
  byId("add").setAttribute("aria-pressed", "true");
  if (!keyboard) {
    say("Draw a box around the line on the scan: drag, or click two corners. Escape cancels.");
    return;
  }
  const middle = (scroller.scrollTop + scroller.clientHeight / 2 - topOf(row)) / pointSize(row);
  const y = Math.min(Math.max(middle, 20), height - 20);
  outline(row, [width * 0.35, y - 8, width * 0.65, y + 8]);
  drawing.element.focus({ preventScroll: true });
  say("Arrow keys move the box, with Shift they change its size. Enter accepts it.");
}

function stopDrawing() {
  drawing?.element?.remove();
  drawing = null;
  scroller.classList.remove("drawing");
  byId("add").setAttribute("aria-pressed", "false");
}

function outline(row, box) {
  if (!drawing.element) {
    drawing.element = make("div", "draft");
    drawing.element.tabIndex = 0;
    drawing.element.setAttribute("role", "group");
    drawing.element.setAttribute("aria-label", "Box of the new line");
    row.scan.append(drawing.element);
  }
  Object.assign(drawing, { row, box });
  put(drawing.element, box);
}

// The outline stays until the new line is saved or given up: see closeEditor.
function acceptBox() {
  const { row, box } = drawing;
  const bytes = crypto.getRandomValues(new Uint8Array(12));
  const id = [...bytes].map((byte) => byte.toString(16).padStart(2, "0")).join("");
  scroller.classList.remove("drawing");
  byId("add").setAttribute("aria-pressed", "false");
  say("");
  // To a tenth of a point, and still on the page, whose size has more decimals.
  const tenths = box.map((edge, at) => Math.min(Math.round(edge * 10) / 10,
    at % 2 ? row.entry.height : row.entry.width));
  openEditor(row, { state: "new", id, box: tenths, text: "" });
}

function pointOn(row, event) {
  const edges = row.scan.getBoundingClientRect();
  const pt = pointSize(row);
  return [Math.min(Math.max((event.clientX - edges.left) / pt, 0), row.entry.width),
    Math.min(Math.max((event.clientY - edges.top) / pt, 0), row.entry.height)];
}

function stretch(event) {
  const [x, y] = pointOn(drawing.row, event);
  const [a, b] = drawing.corner;
  outline(drawing.row, [Math.min(a, x), Math.min(b, y), Math.max(a, x), Math.max(b, y)]);
}

scroller.addEventListener("pointerdown", (event) => {
  if (!isDrawing() || event.button) return;
  if (drawing.corner) return; // the second corner of a box drawn with two clicks
  const row = event.target.closest(".page")?.row;
  if (!row) return; // the scroll bar, or between two pages
  event.preventDefault();
  if (!row.scan.contains(event.target)) {
    say("Draw the box on the scan, on the left.");
    return;
  }
  if (!row.entry.read) { say(`Page ${row.entry.page} is not read yet.`); return; }
  if (held && held.row !== row) { say(`Draw it on page ${held.row.entry.page}.`); return; }
  Object.assign(drawing, { row, corner: pointOn(row, event) });
  scroller.setPointerCapture(event.pointerId);
});
scroller.addEventListener("pointermove", (event) => {
  if (isDrawing() && drawing.corner) stretch(event);
});
// The click that ends a drag is this box's, never a line's.
scroller.addEventListener("click", (event) => {
  if (!isDrawing()) return;
  event.stopImmediatePropagation();
  if (!drawing.corner) return;
  stretch(event);
  if (largeEnough(drawing.box)) acceptBox();
  else say("Now click the opposite corner.");
});
scroller.addEventListener("keydown", (event) => {
  if (!isDrawing() || event.target !== drawing.element) return;
  if (event.key === "Enter" && !event.repeat) { event.preventDefault(); acceptBox(); return; }
  const step = { ArrowLeft: [-2, 0], ArrowRight: [2, 0], ArrowUp: [0, -2],
    ArrowDown: [0, 2] }[event.key];
  if (!step) return;
  event.preventDefault();
  const { width, height } = drawing.row.entry;
  const least = display.smallest_box_points;
  const [dx, dy] = step;
  let [x0, y0, x1, y1] = drawing.box;
  if (event.shiftKey) {
    x1 = Math.min(Math.max(x1 + dx, x0 + least), width);
    y1 = Math.min(Math.max(y1 + dy, y0 + least), height);
  } else if (x0 + dx >= 0 && x1 + dx <= width && y0 + dy >= 0 && y1 + dy <= height) {
    [x0, y0, x1, y1] = [x0 + dx, y0 + dy, x1 + dx, y1 + dy];
  }
  outline(drawing.row, [x0, y0, x1, y1]);
});
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  // After a click on an empty place, nothing has the focus: the open line is still meant.
  if (editor) { if (event.target === document.body && !editor.saving) cancelEditor(); return; }
  if (!isDrawing() && !held) return;
  stopDrawing();
  held = null;
  say("");
});
window.addEventListener("beforeunload", (event) => { if (unsaved()) event.preventDefault(); });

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
  if (editor) return; // the panel holds it
  if (item) describe(item.line, item.row.entry.page);
  else describeSelected();
}
scroller.addEventListener("pointerover", (event) => pointAt(itemOf(event.target)));
scroller.addEventListener("pointerleave", () => pointAt(null));
scroller.addEventListener("click", (event) => {
  const item = itemOf(event.target);
  if (item) choose(item.row, item.id, { edit: true });
});
scroller.addEventListener("focusin", (event) => {
  const item = itemOf(event.target);
  if (item && !editor && item.id !== selected?.id) {
    select(item.row, item.id, { focus: false });
    reveal(item.row, item.id);
  }
});
scroller.addEventListener("keydown", (event) => {
  const item = itemOf(event.target);
  if (!item || event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) return;
  if (event.key === "Enter") {
    event.preventDefault();
    if (!event.repeat) choose(item.row, item.id, { edit: true });
    return;
  }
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
byId("to-place").addEventListener("click", nextToPlace);
byId("add").addEventListener("click", async (event) => {
  const keyboard = event.detail === 0;
  if (isDrawing()) { stopDrawing(); held = null; say(""); return; }
  if (await mayLeave()) startDrawing(middleRow(), keyboard);
});
window.addEventListener("hashchange", followAddress);

async function start() {
  const listing = await (await ask(api)).json();
  ({ display, reviewer } = listing);
  byId("who").textContent = reviewer ? `Saving as ${reviewer}`
    : "Read only: start the reader with your name to correct lines";
  byId("add").hidden = !reviewer;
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
