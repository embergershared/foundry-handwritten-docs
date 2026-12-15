"""Side-by-side vision model readings: one offline HTML page from runs already recorded.

Each row is one place on the page: its crop, Document Intelligence's reading and every run's
reading, with the characters that differ marked. Rows come from the label file when one is
given (the owner's corrected transcription, so readings can be scored), else from the units the
runs read; without labels the page shows disagreement only, never correctness.

No service is called, nothing is written back into a run, and the page holds document text:
keep the output in ignored `artifacts/`.
"""

import base64
import io
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from html import escape
from pathlib import Path
from typing import Any

from .config import COMPARE_UNIT_OVERLAP, ServiceSettings, Settings
from .extraction import normalized, parse_di
from .models import Box, Geometry, VisionResult, Word
from .pdf import geometry, open_pdf, render
from .pipeline import protect_output
from .report import CSS, THEME_SCRIPT
from .storage import file_hash, read_json, select_pages
from .units import Unit, band_image

DI_COLUMN = "Document Intelligence"
BLANK = "?"
FILL = "<fill>"
LABEL_ROW = re.compile(r"^(R\d+) \| box=([-\d.]+),([-\d.]+),([-\d.]+),([-\d.]+) pt \| ?(.*)$")
LABEL_NEAR = re.compile(r"^(N\d+) \| near (R\d+) \| ?(.*)$")

RESULTS = {
    "all-right": "Every run right",
    "some-wrong": "Some runs wrong",
    "all-wrong": "Every run wrong",
    "blank-clean": "Blank, left blank",
    "blank-text": "Blank, but text read",
    "unlabelled": "Not in the label file",
    "same": "Every run reads the same",
    "differ": "Runs differ",
    "split": "Not a line of its own in every run",
}


@dataclass(frozen=True)
class Reading:
    """What one column reads in a row. `found` is False when it has no unit there at all."""

    text: str = ""
    found: bool = False
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class LabelRow:
    id: str
    box: Box | None
    text: str


@dataclass(frozen=True)
class RunPage:
    vision: VisionResult
    words: list[Word]


@dataclass(frozen=True)
class Run:
    name: str
    profile: str
    seconds: dict[str, float]
    pages: dict[int, RunPage]


@dataclass
class Row:
    id: str
    box: Box | None
    expected: str | None  # None: no label for this row; "": the label says nothing is written
    readings: dict[str, Reading] = field(default_factory=dict)

    def result(self, runs: Iterable[str]) -> str:
        readings = [self.readings[name] for name in runs]
        texts = [reading.text for reading in readings]
        if self.expected is None:
            if not all(reading.found for reading in readings):
                return "split"
            return "same" if len(set(texts)) == 1 else "differ"
        if not self.expected:
            return "blank-text" if any(texts) else "blank-clean"
        right = sum(text == self.expected for text in texts)
        return "all-right" if right == len(texts) else "some-wrong" if right else "all-wrong"


def parse_labels(path: Path) -> tuple[int, str, list[LabelRow]]:
    """Page, source hash and rows of a corrected label file; an unfinished file is refused."""
    page = source = None
    rows: list[LabelRow] = []
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.rstrip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("@page "):
            page = int(line.split()[1])
        elif line.startswith("@source "):
            source = line.split()[1]
        elif match := LABEL_ROW.match(line):
            x0, y0, x1, y1 = (float(v) for v in match.groups()[1:5])
            rows.append(LabelRow(match[1], Box(x0=x0, y0=y0, x1=x1, y1=y1), match[6].strip()))
        elif match := LABEL_NEAR.match(line):
            rows.append(LabelRow(match[1], None, match[3].strip()))
        else:
            raise ValueError(f"label line {number} is not a row, a header or a comment")
    if page is None or source is None:
        raise ValueError("a label file needs @page and @source")
    if any(FILL in row.text or not row.text for row in rows):
        raise ValueError("the label file still has rows to correct")
    if len({row.id for row in rows}) != len(rows):
        raise ValueError("duplicate label row IDs")
    return page, source, rows


def reported_model(vision: dict[str, Any]) -> str:
    """Runs recorded before named vision models hold only what the service reported per page:
    comma-joined names, with an empty one where an answer carried none."""
    names = {name for entry in vision.get("models", []) for name in entry.split(",") if name}
    return ", ".join(sorted(names))


def load_run(path: Path, source_sha256: str, pages: dict[int, Geometry], limit: int) -> Run:
    evidence = read_json(path, limit)
    if evidence["source_sha256"] != source_sha256:
        raise ValueError("a run was recorded from another source PDF")
    provenance = evidence["provenance"]
    vision = provenance.get("vision", {})
    recorded = {entry["source_page"]: entry for entry in evidence["pages"]}
    loaded = {}
    for number, geom in pages.items():
        if number not in recorded:
            raise ValueError(f"a run has no page {number}")
        result = VisionResult.model_validate(recorded[number]["vision"])
        if result.status != "complete":
            raise ValueError(f"a run did not complete page {number}")
        loaded[number] = RunPage(result, parse_di(recorded[number]["di"], geom))
    return Run(
        name=vision.get("model_profile") or reported_model(vision) or path.parent.name,
        profile=provenance.get("recognition", {}).get("profile", "profile not recorded"),
        seconds=provenance.get("usage", {}).get("seconds", {}),
        pages=loaded,
    )


def named_runs(runs: list[Run], paths: list[Path]) -> dict[str, Run]:
    """Columns by model; the profile, then the folder, is added only where names repeat."""
    names = [run.name for run in runs]
    if len(set(names)) != len(names):
        names = [f"{run.name} ({run.profile})" for run in runs]
    if len(set(names)) != len(names):
        names = [f"{run.name} [{path.parent.name}]" for run, path in zip(runs, paths, strict=True)]
    if len(set(names)) != len(names):
        raise ValueError("the same run was given twice")
    return dict(zip(names, runs, strict=True))


def di_columns(runs: dict[str, Run]) -> dict[str, Run]:
    """One DI column per recognition profile: runs of a profile send DI the same image."""
    first: dict[str, Run] = {}
    for run in runs.values():
        first.setdefault(run.profile, run)
    if len(first) == 1:
        return {DI_COLUMN: next(iter(first.values()))}
    return {f"{DI_COLUMN} ({profile})": run for profile, run in first.items()}


def inside(box: Box, other: Box) -> bool:
    x, y = (other.x0 + other.x1) / 2, (other.y0 + other.y1) / 2
    return box.x0 <= x <= box.x1 and box.y0 <= y <= box.y1


def overlap(a: Box, b: Box) -> float:
    """Intersection over union."""
    w, h = min(a.x1, b.x1) - max(a.x0, b.x0), min(a.y1, b.y1) - max(a.y0, b.y0)
    if w <= 0 or h <= 0:
        return 0.0
    shared = w * h
    return shared / ((a.x1 - a.x0) * (a.y1 - a.y0) + (b.x1 - b.x0) * (b.y1 - b.y0) - shared)


def joined(proposals: list[Any]) -> Reading:
    return Reading(
        text=normalized(" ".join(p.text for p in proposals if not p.empty)),
        found=bool(proposals),
        notes=tuple(dict.fromkeys(note for p in proposals for note in p.uncertainty)),
    )


def di_reading(words: list[Word], box: Box) -> Reading:
    found = [word.text for word in words if inside(box, word.box)]
    return Reading(normalized(" ".join(found)), bool(found))


def unit_rows(remaining: dict[str, list[Any]], prefix: str) -> list[Row]:
    """Group the runs' units one to one by best overlap; a unit no other run has is its own row."""
    rows: list[Row] = []
    for name, proposals in remaining.items():
        pairs = sorted(
            (
                (overlap(row.box, proposal.box), r, p)
                for r, row in enumerate(rows)
                for p, proposal in enumerate(proposals)
            ),
            key=lambda pair: (-pair[0], pair[1], pair[2]),
        )
        used_rows: set[int] = set()
        used: set[int] = set()
        for shared, r, p in pairs:
            if shared < COMPARE_UNIT_OVERLAP:
                break
            if r not in used_rows and p not in used:
                used_rows.add(r)
                used.add(p)
                rows[r].readings[name] = joined([proposals[p]])
        rows += [
            Row("", proposal.box, None, {name: joined([proposal])})
            for p, proposal in enumerate(proposals)
            if p not in used
        ]
    rows.sort(key=lambda row: (round(row.box.y0), row.box.x0))
    for number, row in enumerate(rows, 1):
        row.id = f"{prefix}{number:03d}"
    return rows


def page_rows(number: int, runs: dict[str, Run], labels: list[LabelRow] | None) -> list[Row]:
    remaining = {name: list(run.pages[number].vision.proposals) for name, run in runs.items()}
    rows: list[Row] = []
    for label in labels or []:
        expected = normalized(label.text.replace(" || ", " "))
        row = Row(label.id, label.box, "" if expected == BLANK else expected)
        for name, run in runs.items():
            hits = [
                p
                for p in run.pages[number].vision.proposals
                if label.box and inside(label.box, p.box)
            ]
            row.readings[name] = joined(hits)
            remaining[name] = [p for p in remaining[name] if p not in hits]
        rows.append(row)
    # With labels, what is left is a reading outside every labelled row: shown only if it has text.
    extra = unit_rows(remaining, "U")
    rows += [row for row in extra if labels is None or any(r.text for r in row.readings.values())]
    for row in rows:
        for name in runs:
            row.readings.setdefault(name, Reading())
        for name, run in di_columns(runs).items():
            row.readings[name] = (
                di_reading(run.pages[number].words, row.box) if row.box else Reading()
            )
    return rows


def distance(first: str, second: str) -> int:
    """Edit distance in characters."""
    previous = list(range(len(second) + 1))
    for i, a in enumerate(first, 1):
        current = [i]
        for j, b in enumerate(second, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (a != b)))
        previous = current
    return previous[-1]


def score(rows: list[Row], name: str) -> dict[str, int]:
    """Counts of one column against the labelled rows."""
    written = [row for row in rows if row.expected]
    blank = [row for row in rows if row.expected == ""]
    return {
        "written": len(written),
        "exact": sum(row.readings[name].text == row.expected for row in written),
        "exact_ignoring_case": sum(
            row.readings[name].text.casefold() == row.expected.casefold() for row in written
        ),
        "characters": sum(len(row.expected) for row in written),
        "errors": sum(distance(row.readings[name].text, row.expected) for row in written),
        "blank": len(blank),
        "text_on_blank": sum(bool(row.readings[name].text) for row in blank),
    }


def marked(text: str, target: str) -> str:
    """Escaped reading; <mark> is text the target does not have, <del> is text it misses."""
    parts = []
    for kind, a0, a1, b0, b1 in SequenceMatcher(None, target, text, autojunk=False).get_opcodes():
        if kind == "equal":
            parts.append(escape(text[b0:b1]))
            continue
        if a1 > a0:
            parts.append(f"<del>{escape(target[a0:a1])}</del>")
        if b1 > b0:
            parts.append(f"<mark>{escape(text[b0:b1])}</mark>")
    return "".join(parts)


COMPARE_CSS = """
body { max-width:1500px; }
.filters { position:sticky; top:0; z-index:2; display:flex; flex-wrap:wrap; gap:12px;
align-items:center; padding:12px 0; background:var(--cp-bg); }
.multi,.search { position:relative; }
.multi>button,.search input { font:inherit; color:var(--cp-text); background:var(--cp-surface);
border:1px solid var(--cp-border-strong); border-radius:8px; padding:8px 12px; }
.search input { width:17rem; padding-right:36px; }
.search button { position:absolute; right:4px; top:50%; transform:translateY(-50%); border:0;
background:none; color:var(--cp-text-muted); font-size:1.25rem; width:28px; height:28px;
cursor:pointer; }
.multi>div { position:absolute; z-index:1; top:calc(100% + 4px); left:0; min-width:100%;
width:max-content; background:var(--cp-surface); border:1px solid var(--cp-border-strong);
border-radius:8px; padding:8px; box-shadow:var(--cp-shadow); }
.multi label { display:block; padding:6px 8px; cursor:pointer; }
[hidden] { display:none !important; }
@media (max-width:640px) { .multi { position:static; }
.multi>div { left:0; right:0; width:auto; } }
:focus-visible { outline:2px solid var(--cp-link); outline-offset:2px; }
.scroll { overflow-x:auto; }
table { border-collapse:collapse; width:100%; }
th,td { text-align:left; padding:8px 12px; border-bottom:1px solid var(--cp-border); }
td { font-variant-numeric:tabular-nums; }
.row { padding:16px; margin:16px 0; }
.row h3 { margin:0 0 8px; font-size:1rem; }
.row h3 small { font-weight:normal; margin-left:8px; }
.row img { display:block; background:#fff; }
.readings { display:grid; grid-template-columns:repeat(auto-fit,minmax(210px,1fr)); gap:12px;
margin-top:12px; }
.reading { border:1px solid var(--cp-border); border-top:3px solid var(--cp-border-strong);
border-radius:8px; padding:8px 12px; }
.reading.right { border-top-color:var(--cp-success); }
.reading.wrong { border-top-color:var(--cp-danger); }
.reading header { display:flex; justify-content:space-between; gap:8px; font-size:.85rem;
color:var(--cp-text-muted); }
.reading p { margin:6px 0 0; white-space:pre-wrap; overflow-wrap:anywhere;
font-family:Consolas,"Courier New",monospace; }
.reading p.none { color:var(--cp-text-muted); font-style:italic; }
mark { background:var(--cp-highlight); color:inherit; border-bottom:2px solid var(--cp-accent); }
del { color:var(--cp-danger); }
"""

SCRIPT = """(() => {
const rows = [...document.querySelectorAll(".row")];
const text = document.getElementById("text");
const clear = document.getElementById("clear");
const chosen = {};
function apply() {
  const wanted = text.value.trim().toLowerCase();
  clear.hidden = !text.value;
  let shown = 0;
  for (const row of rows) {
    const visible = [...row.querySelectorAll(".reading")].filter((r) => {
      r.hidden = r.dataset.run !== "" && chosen.run && !chosen.run.has(r.dataset.run);
      return !r.hidden;
    });
    const found = !wanted || row.dataset.id.toLowerCase() === wanted ||
      visible.some((r) => r.dataset.text.toLowerCase().includes(wanted));
    row.hidden = !found || (chosen.page && !chosen.page.has(row.dataset.page)) ||
      (chosen.result && !chosen.result.has(row.dataset.result));
    if (!row.hidden) shown += 1;
  }
  document.getElementById("count").textContent = `${shown} of ${rows.length} rows`;
}
for (const multi of document.querySelectorAll(".multi")) {
  const button = multi.querySelector("button");
  const list = multi.querySelector("div");
  const [all, ...boxes] = multi.querySelectorAll("input");
  const open = (value) => {
    list.hidden = !value;
    button.setAttribute("aria-expanded", String(value));
  };
  const update = () => {
    const ticked = boxes.filter((b) => b.checked);
    all.checked = ticked.length === 0;
    chosen[multi.dataset.name] = ticked.length ? new Set(ticked.map((b) => b.value)) : null;
    button.querySelector("span").textContent = ticked.length === 0 ? "All"
      : ticked.length === 1 ? ticked[0].parentElement.textContent.trim()
      : `${ticked.length} selected`;
    apply();
  };
  button.addEventListener("click", () => open(list.hidden));
  all.addEventListener("change", () => {
    boxes.forEach((b) => { b.checked = false; });
    update();
  });
  boxes.forEach((b) => b.addEventListener("change", update));
  multi.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !list.hidden) { open(false); button.focus(); }
  });
  document.addEventListener("click", (event) => {
    if (!multi.contains(event.target)) open(false);
  });
  multi.addEventListener("focusout", (event) => {
    if (event.relatedTarget && !multi.contains(event.relatedTarget)) open(false);
  });
  update();
}
text.addEventListener("input", apply);
clear.addEventListener("click", () => { text.value = ""; apply(); text.focus(); });
apply();
})();"""


def multi_select(name: str, label: str, options: dict[str, str]) -> str:
    """The page's one multi-select filter: All, then one checkbox per value."""
    boxes = "".join(
        f'<label><input type="checkbox" value="{escape(value)}"> {escape(title)}</label>'
        for value, title in options.items()
    )
    return (
        f'<div class="multi" data-name="{name}"><button type="button" aria-expanded="false" '
        f'aria-controls="{name}-list">{escape(label)}: <span>All</span> ▾</button>'
        f'<div id="{name}-list" role="group" aria-label="{escape(label)}" hidden>'
        f'<label><input type="checkbox" checked> All</label>{boxes}</div></div>'
    )


def overview(
    number: int, rows: list[Row], runs: dict[str, Run], di_names: Iterable[str], labelled: bool
) -> str:
    head = ["Reading", "Profile", "Units", "Read as empty"]
    if labelled:
        head += ["Rows exact", "Ignoring case", "Characters right", "Text on blank rows"]
    head += ["Prompt / completion tokens", "Seconds"]
    body = []
    for name in [*runs, *di_names]:
        run = runs.get(name)
        if run:
            vision, usage = run.pages[number].vision, run.pages[number].vision.usage
            cells = [
                run.profile,
                str(len(vision.proposals)),
                str(sum(p.empty for p in vision.proposals)),
            ]
            tokens = [usage.get("prompt_tokens"), usage.get("completion_tokens")]
            # A resumed page's time covers only its last sitting.
            seconds = run.seconds.get(str(number))
            cost = [
                " / ".join("–" if t is None else f"{t:,}" for t in tokens),
                "resumed" if usage.get("reused_units") else f"{seconds:.0f}" if seconds else "–",
            ]
        else:
            cells, cost = ["", "", ""], ["", ""]
        if labelled:
            s = score(rows, name)
            right = max(0.0, 1 - s["errors"] / s["characters"]) if s["characters"] else 0.0
            cells += [
                f"{s['exact']}/{s['written']}",
                f"{s['exact_ignoring_case']}/{s['written']}",
                f"{right:.1%}",
                f"{s['text_on_blank']}/{s['blank']}",
            ]
        body.append(
            f'<tr><th scope="row">{escape(name)}</th>'
            + "".join(f"<td>{escape(cell)}</td>" for cell in [*cells, *cost])
            + "</tr>"
        )
    return (
        f'<h2>Page {number}</h2><div class="scroll"><table><thead><tr>'
        + "".join(f'<th scope="col">{title}</th>' for title in head)
        + f"</tr></thead><tbody>{''.join(body)}</tbody></table></div>"
    )


def reading_card(name: str, reading: Reading, row: Row, target: str, run: str) -> str:
    css = status = ""
    if row.expected is not None:
        right = reading.text == row.expected
        css, status = (" right", "Right") if right else (" wrong", "Wrong")
    if reading.text:
        body = f"<p>{marked(reading.text, target)}</p>"
    else:
        nothing = "read as empty" if reading.found else "no line of its own here"
        body = f'<p class="none">{nothing}</p>'
    notes = f"<small>{escape('; '.join(reading.notes))}</small>" if reading.notes else ""
    return (
        f'<div class="reading{css}" data-run="{escape(run)}" data-text="{escape(reading.text)}">'
        f"<header><strong>{escape(name)}</strong><span>{status}</span></header>{body}{notes}</div>"
    )


def write_comparison(
    source: Path,
    evidence: list[Path],
    output: Path,
    pages: str,
    settings: Settings,
    labels: list[Path] | None = None,
) -> Path:
    """Write `compare.html`, crops embedded, for two or more recorded runs of the same PDF."""
    protect_output(source, output)
    if len(evidence) < 2:
        raise ValueError("a comparison needs two or more runs")
    source_sha256 = file_hash(source)
    reader = open_pdf(source, settings)
    numbers = select_pages(pages, len(reader.pages), settings.max_pages)
    geometries = {number: geometry(reader, number) for number in numbers}
    runs = named_runs(
        [load_run(p, source_sha256, geometries, settings.max_json_bytes) for p in evidence],
        evidence,
    )
    references: dict[int, list[LabelRow]] = {}
    for path in labels or []:
        number, label_source, rows = parse_labels(path)
        if label_source != source_sha256:
            raise ValueError("a label file belongs to another source")
        if number not in geometries or number in references:
            raise ValueError("each label file needs its own page, among the selected ones")
        references[number] = rows

    baseline = next(iter(runs))
    di_names = list(di_columns(runs))
    band = {
        key: ServiceSettings.model_fields[key].default
        for key in ("band_margin_points", "target_padding_points", "target_line_points")
    }
    tables, cards, seen = [], [], set()
    for number, geom in geometries.items():
        rows = page_rows(number, runs, references.get(number))
        tables.append(overview(number, rows, runs, di_names, number in references))
        image = render(source, geom, settings)
        for row in rows:
            result = row.result(runs)
            if number in references and row.expected is None:
                result = "unlabelled"
            seen.add(result)
            picture = "<p>No box on the page: the label file adds writing no row covers.</p>"
            if row.box:
                # The same band, with the same red rectangle, as the vision request carried.
                with band_image(image, geom, Unit(row.id, row.box), *band.values()) as crop:
                    stream = io.BytesIO()
                    crop.save(stream, "PNG")
                # Embedded, so the page is one file that shows its crops wherever it is opened.
                data = base64.b64encode(stream.getvalue()).decode("ascii")
                picture = (
                    f'<img src="data:image/png;base64,{data}" '
                    f'alt="Page {number}, row {row.id}, marked in red">'
                )
            target = row.expected if row.expected is not None else row.readings[baseline].text
            columns = [
                reading_card(name, row.readings[name], row, target, name if name in runs else "")
                for name in [*runs, *di_names]
            ]
            if row.expected is not None:
                label = escape(row.expected) if row.expected else "nothing is written here"
                columns.insert(
                    0,
                    f'<div class="reading" data-run="" data-text="{escape(row.expected)}">'
                    f"<header><strong>Correct text</strong></header><p>{label}</p></div>",
                )
            cards.append(
                f'<article class="row" data-id="{row.id}" data-page="{number}" '
                f'data-result="{result}"><h3>Page {number}, row {row.id}'
                f"<small>{RESULTS[result]}</small></h3>{picture}"
                f'<div class="readings">{"".join(columns)}</div></article>'
            )
        image.close()

    unscored = [str(number) for number in numbers if number not in references]
    note = (
        f"<p>No label file for page {', '.join(unscored)}: those rows show where runs disagree, "
        f"not which one is right. Marks compare each reading with {escape(baseline)}.</p>"
        if unscored
        else ""
    )
    html = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        "img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'\">"
        f"<script>{THEME_SCRIPT}</script><style>{CSS}{COMPARE_CSS}</style>"
        "<title>Vision model readings</title></head><body><h1>Vision model readings</h1>"
        "<p><mark>Underlined</mark> text was read but is not in the text it is compared with; "
        "<del>struck</del> text is missing from the reading.</p>"
        f"{note}{''.join(tables)}"
        '<div class="filters">'
        + multi_select("page", "Page", {str(number): str(number) for number in numbers})
        + multi_select("result", "Result", {k: v for k, v in RESULTS.items() if k in seen})
        + multi_select("run", "Runs", {name: name for name in runs})
        + '<div class="search"><input id="text" type="text" autocomplete="off" '
        'placeholder="Text or row number" aria-label="Filter by text or row number">'
        '<button id="clear" type="button" aria-label="Clear text filter" hidden>×</button></div>'
        '<span id="count" role="status"></span></div>'
        + "".join(cards)
        + f"<script>{SCRIPT}</script></body></html>"
    )
    output.mkdir(parents=True, exist_ok=True)
    path = output / "compare.html"
    path.write_text(html, encoding="utf-8")
    return path
