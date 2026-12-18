# Local handwriting replacement proof of concept

The local CLI reads a scanned PDF, reconciles Document Intelligence (DI) handwriting
evidence with literal vision proposals, produces an editable review and a local HTML
report, and exports a separate derived PDF. It does not interpret engineering content,
repair arithmetic, execute document instructions, or authenticate the result.

**Current status:** the complete local/offline path is implemented and tested with
synthetic PDFs. The opt-in [live recognition stage](#live-recognition-opt-in) and the DI and
Foundry adapters have network-free contract tests with fake clients; no live service call
has been made yet. No real handwriting accuracy, protected-content detection accuracy,
model selection, or automatic threshold calibration has been established.

## Install and run offline

Python 3.13 is required. Install only hash-locked dependencies from the approved feed.
If the feed is unavailable, stop; do not silently substitute PyPI. The wheel build uses
the locked setuptools/wheel packages rather than an unrestricted build environment.

**PowerShell (workstation), repository root:**

```powershell
Set-Location <repository-root>
py -3.13 -m venv .venv
$env:PIP_INDEX_URL = 'https://packagefeedproxy.microsoft.io/pypi/simple/'
.venv\Scripts\python -m pip install --require-hashes -r requirements-dev.lock
.venv\Scripts\python -m pip install --no-deps --no-build-isolation -e .
.venv\Scripts\python -m handwritten_docs.demo --output artifacts\synthetic-input
.venv\Scripts\python -m handwritten_docs inspect artifacts\synthetic-input\synthetic.pdf --pages 1 --output artifacts\synthetic-run
.venv\Scripts\python -m handwritten_docs analyze artifacts\synthetic-input\synthetic.pdf --pages 1 --evidence artifacts\synthetic-input\evidence.json --output artifacts\synthetic-run
.venv\Scripts\python -m handwritten_docs review-report artifacts\synthetic-input\synthetic.pdf --analysis artifacts\synthetic-run\analysis.json --output artifacts\synthetic-run
```

Open `artifacts\synthetic-run\report.html` locally. The demonstration uses rendered
font text pretending to be handwriting, a deliberately stale hidden OCR string, numeric
content, a protected crossing rule/signature-like sketch, and an unchanged second page.
It is a safety/plumbing fixture, **not an OCR accuracy benchmark**.

Physical PDF pages are one-based; `--pages 2,10,36-38` is explicit. There is no implicit
whole-document option. Settings bound selected pages, input bytes, JSON bytes, rendered
pixels, words and candidates per page. Pages are rendered and released one at a time.
Defaults permit 20 selected pages, not an unattended full-document run.

## Review and export

`review.json` contains one decision per annotation. Initially every decision is pending.
For a literal transcription inspected against its source crop, set `state` to
`approved`, supply `reviewer` and a UTC `reviewed_at`, and set `cleanup_reviewed` to
`true` only after independently checking that the removable ink is isolated text and
the area contains no unmarked protected content. `rejected` preserves the region.

`analyze` also flags ink that no DI word covers, as an item with the reason "ink not
recognized by Document Intelligence" and **no text**: a pointer telling the reviewer that
something is written there (a table cell DI left empty, a letter merged away). It is
detected locally on the page image, never filled in, and stays pending until a person
reads it. Ink centred in a vision reading or a protected box is already a review item and is
not flagged again; specks, rules and borders are ignored by size. The size limits are
`ink_spot_*` settings, in display points, so they hold at any render dpi.

`analyze` then runs a **repeated-word check** across all selected pages (`repeats.py`): a word
one letter away (two letters, from `repeat_long_length` letters) from a spelling that both
readings agree on in **another** item gets the reason "spelled differently where both readings
agree elsewhere in the selected pages", with that spelling offered as an alternative. It
catches a misread a confidence threshold cannot: the wrong reading of a repeated word can be
the more confident one. Nothing is corrected, and no model request ever sees another reading.
- Only a spelling both readings agree on counts; a spelling one reader produced is never
  offered. An item whose vision reading saw nothing, or that the vision pass did not read,
  confirms nothing.
- Spellings are compared ignoring letter case (the DI/vision comparison already checks case).
  Words that differ in a digit (a row number, a date), a singular and its plural (a trailing
  `s`, `repeat_skip_plural`), and words shorter than `repeat_min_length` are not compared.
- When both readings got the same word wrong the same way and the right spelling is agreed
  on elsewhere, both items are flagged, each offered the other's spelling.
- It compares single words; repeated phrases are not grouped yet.

The report lists each item's alternatives (the vision model's and this check's) under its
reasons, so the reviewer sees every spelling on offer.

If you edit `text`, refresh the content-bound digest first:

**PowerShell (workstation), repository root:**

```powershell
Set-Location <repository-root>
.venv\Scripts\python -m handwritten_docs review-report artifacts\synthetic-input\synthetic.pdf --analysis artifacts\synthetic-run\analysis.json --output artifacts\synthetic-run --refresh-bindings
```

This keeps literal text edits but resets **all decisions** to pending and clears
cleanup attestations. Inspect the new review, then supply fresh approvals. It never
silently reapproves changed text. Do not edit `analysis.json` to bypass a safety finding.
Analysis changes require fresh review and invalidate existing approval hashes.

Lines corrected in the [side-by-side reader](#correct-and-approve-lines) can make the `review.json`
instead. Their text stays approved across runs, but export's gate does not change: the bindings are
computed on the present analysis, and the cleanup inspection stays a separate one.

**PowerShell (workstation), repository root:**

```powershell
Set-Location <repository-root>
.venv\Scripts\python -m handwritten_docs review-report local-data\<file>.pdf --analysis artifacts\<run>\analysis.json --document local-data\documents\<name> --output artifacts\<run>
```

- A reviewed line becomes `approved` with its text, reviewer and date; "nothing written here" becomes
  `rejected`; every other line stays pending. `cleanup_reviewed` is always `false`: a saved text never
  removes ink from a page.
- The document must show each page as that run read it, else the command stops.
- A `review.json` that already holds decisions or cleanup checks the reader does not know is not overwritten.
- A line drawn by hand has no reading in the run, so it is counted and left out.

**PowerShell (workstation), repository root:**

```powershell
Set-Location <repository-root>
.venv\Scripts\python -m handwritten_docs export artifacts\synthetic-input\synthetic.pdf --analysis artifacts\synthetic-run\analysis.json --output artifacts\synthetic-run
```

| Output | Meaning |
|---|---|
| `replacement.pdf` | Separate derived document; original source is never overwritten |
| `analysis.json` | Versioned source, geometry, runtime, service provenance and annotation evidence |
| `review.json` | Literal text, approval state, reviewer and source-bound digest |
| `manifest.json` | Replaced, preserved, pending and blocked regions with explicit reasons |
| `report.html`, `assets/` | Escaped local overview/before/after evidence; export reports show actual rendered PDF crops |
| `cleaned-<page>.png` | Working raster for changed pages, before typed vector placement |
| `font-license.txt` | Font notice, also embedded as an attachment in the derived PDF |
| `pages/`, `checkpoints/`, `cache/` | Ignored local rendered inputs and content-addressed checkpoints |

Keep the source **outside** the output directory. Review data and caches are private
local data, not a tamper-proof signature/audit system. Hash binding prevents accidental
stale approval; it does not defend against an operator deliberately rewriting all records.
Use a private working directory with appropriate local access controls and retention.

### Document for the reader

The side-by-side reader ([ADR 0003](decisions/0003-side-by-side-reader.md)) shows one text version
per page, whatever run it was read in. `document` builds it from finished runs of one PDF. It is
offline and never changes a run.

**PowerShell (workstation), repository root:**

```powershell
Set-Location <repository-root>
.venv\Scripts\python -m handwritten_docs document local-data\<file>.pdf --run artifacts\<run-a> --run artifacts\<run-b> --title "<title>" --output local-data\documents\<name>
```

| File | Holds |
|---|---|
| `document.json` | Title, source hash, and every page of the PDF with its size, image hash and whether it was read |
| `repeats.json` | The repeated-word check over every page read: the lines flagged and the spellings offered |
| `pages\0005.png` | The page's image, 200 dpi (`--image-dpi`); pages not read yet have one too |
| `pages\0005.json` | The page's lines in reading order, its version number, and the run, model and profile they come from |
| `edits\0005.jsonl` | Every save of that page, oldest first, only ever added to (after the first save) |

A run folder needs its `analysis.json` and the `evidence.json` it was made from. Run the command again
with more runs to add pages; `--title` is then optional. A folder of `handwritten_docs.batch` counts
as all its finished pages. Pages already in the document stay as they are.

- **Each line** has an ID, kept when the page is taken from another run if its place is the same, its box,
  its text, both readings, the alternatives, the reasons it was flagged, its table cells and its
  status, `unreviewed` at first. The vision reading is the model's own answer: empty where it looked
  and saw nothing, `null` where it gave none.
- **Every word is in exactly one line.** A page where a word is missing or repeated stops the build
  before anything is written. Runs from the first versions of the vision pass fail this check: read
  those pages again.
- **Ink nobody could read** is a line with no text, at its place.
- **Reading order** is Document Intelligence's, with each table as one block, cells row by row. A line
  across several cells keeps them all and is read in the first. Unread ink comes after the line just
  before it on the page: to its left, else the closest above; a mark beside a table comes after the
  whole table. This is a rule of position, not a reading.
- **A page held by two runs** stops the build until one is named: `--use 5=<run>`, with at least seven
  characters of the run ID the message shows; the lines above it say which `--run` each ID is. A page
  already in the document counts as a run.
- **A page taken from another run keeps its saves.** A saved line goes to the new line at the same place,
  when exactly one covers at least 70% of the same area (of both boxes together). A saved line without
  one is listed for a person in the reader, never dropped or guessed. On the seven pages measured, that
  was up to 2.4% of a page's lines between runs of one recognition profile, and up to 24% between two
  profiles (3 of 5 lines on one nearly empty page), so stay on one profile once lines are saved.
- **The repeated-word check** covers the whole document, not one run, and is worked out again at
  each build. It stays out of the page files, so adding a page never changes another one. It only
  flags, and leaves reviewed lines alone.
- A library upgrade does not stop a recorded run from being used: the source, the evidence and the page
  size are checked, not package versions. Export keeps its stricter gate.
- A `review.json` is not read: decisions made there do not appear in the document. The other way works
  ([above](#review-and-export)).

### Side-by-side reader

`handwritten_docs.reader` shows a document folder in the browser: the scan on the left, the typed copy on
the right, scrolling together. Lines are corrected and approved there. It calls no service.

**PowerShell (workstation), repository root:**

```powershell
Set-Location <repository-root>
.venv\Scripts\python -m handwritten_docs.reader local-data\documents\<name>
```

Open the address it prints. Several folders can be given; `--port` changes the port (8765). Ctrl+C stops it.

| To | Do |
|---|---|
| Compare a line with the scan | Point at it or reach it with Tab: both sides are marked, and the panel below shows its full text, both readings and why it was flagged |
| Move between lines | Arrow keys, Home and End inside a page; **Next not reviewed** and **Previous** across pages |
| See closer | **+** and **−**: both sides grow and move sideways together, so the scan stays in view |
| Show some lines only | The **Status** filter: not reviewed, reviewed, ink not read |
| Share a spot | Select a line and copy the address: `/documents/<id>#page=57&lines=<line id>,<line id>` |

- **Typed lines sit at their place on the scan** and never hide each other: boxes that overlap are cut
  apart. Letters shrink to fit, down to 9 pixels; what still does not fit is cut, and the panel has it all.
- **Drawings, signatures and ink nobody could read** show their image.
- **Each status has its own mark**, not only a colour: dotted line, tick and solid line, dashed frame.
- **A page not read yet** shows its scan and says so.
- **A link names lines by their ID**, which can change if the page is taken from another run. The reader then
  shows the page and says the line is not in its present text. The ID in the address is the start of the PDF's hash.
- **This computer only.** It listens on 127.0.0.1, refuses other host names, serves nothing but the pages of
  the folders given, loads nothing from the internet, and asks the browser to keep no copy on disk. There is
  no sign-in: anyone using this computer's session can open it while it runs.
- The browser's own search (Ctrl+F) finds only the pages near the view; searching the document comes with #70.

The folder holds document text and page images: keep it in ignored `local-data/`.

#### Correct and approve lines

A save means one thing: a person read that line on the scan, and this is its text. It is signed with a
name, fixed when the reader starts: the `HANDWRITTEN_DOCS_REVIEWER` variable, else the account the Azure
CLI is signed in with. Without either, the pages are read only. The name is stored with each save,
never logged.

**PowerShell (workstation), repository root:**

```powershell
Set-Location <repository-root>
$env:HANDWRITTEN_DOCS_REVIEWER = '<your name>'
.venv\Scripts\python -m handwritten_docs.reader local-data\documents\<name>
```

| To | Do |
|---|---|
| Correct a line | Click it, or press Enter on it: its part of the scan, both readings and the other spellings open below. One click takes a reading. Enter saves, Escape cancels |
| Confirm a line as it is | Enter in the open line; **Ctrl+Enter** also opens the next one not reviewed |
| Say there is no text | **Nothing written here** |
| Add a line nobody found | **Add a line**, then drag a box on the scan, or click two corners. From the keyboard: arrow keys move the box, Shift with them changes its size, Enter accepts it |
| Remove an added line | **Remove this line**. It stays listed at the top of the page, to bring back |
| Undo | **Earlier versions**, then **Bring back**: a new version, the others stay |
| Place saved lines after a new run | **… to place**: put each on a line, draw its box, or discard it |

- **One line at a time.** A save changes that line only. Text not saved yet asks before it is left.
- **Two tabs or two people.** If the line changed meanwhile, the second save is refused: the newer text is
  shown, and the typed one stays in the field.
- **Nothing is lost if the reader stops.** A save is first written whole to the page's history, then to the
  page; a save cut short is completed the next time the page opens.
- **Only the reader's own page can save,** in requests of at most 32 KB. Another program run by the same
  person on this computer still could: there is no sign-in before the Azure version (#74).

Copy the saves regularly: they are the only part that a new build cannot make again. The copy is read
back before the command says it is done.

**PowerShell (workstation), repository root:**

```powershell
Set-Location <repository-root>
.venv\Scripts\python -m handwritten_docs backup-saves local-data\documents\<name> --output <backup-folder>
```

To bring them back, also into a document built again from another run, name the `saves_Backup_…` folder
the first command shows:

```powershell
.venv\Scripts\python -m handwritten_docs restore-saves local-data\documents\<name> --backup <backup-folder>\saves_Backup_<time>
```

Folders from before editing open unchanged, and nothing in them changes until the first save or
the first page added. After that, an older version of this tool cannot open the folder. To go back to one, use a copy of the folder from
before, or build the document again from its runs with that version; the saves stay in their backup, for
the day you return.

Saves made since the backup are kept. If a page went another way since, nothing is restored. A backup can
run while the reader is open; stop the reader before a restore or a new build.

## Conservative replacement policy

| Gate | Effect |
|---|---|
| Source/config/font/runtime/geometry/content/mask changed | Existing review is rejected as stale |
| Numbers, identifiers, dates, units, equations or uncertain text | Require explicit literal text approval; never infer or calculate |
| Signatures, drawings, unknown content, formulas | Blocked in this version, including when approved |
| Missing local protection or complete-OCR attestation | Blocked; a model cannot supply human attestation |
| Printed words, protected boxes or other candidates overlap | Blocked |
| Grid/rule contact, uncertain boundary, colored ink, nonuniform/non-white background | Blocked |
| Missing glyph, multiline/vertical layout, or unreadable font size | Blocked |
| Uniform, locally inspected isolated ink and successful text fit | Remove only the pixel mask, never an entire rectangle |

The local operator must inventory signatures, drawings, stamps, printed matter and
other protected regions in the evidence. The uniform-background/boundary tests are
**not** a general signature/print classifier. An incomplete or dishonest local inspection
can defeat that assumption; do not mark complex scan regions safe merely because a
service finds text. Black handwriting touching black printed material cannot be safely
separated here. Formula evidence is retained literally, but all formula replacement is
explicitly blocked rather than executing arbitrary LaTeX or pretending layout is solved.

Automatic replacement is off by default (`calibration_id: null`). Supplying a local
calibration reference only enables the conservative plain-prose policy: DI/vision
whitespace-only agreement, strong individual OCR/style evidence, no uncertainty or
alternatives, grounded geometry, locally attested protection and cleanup, successful
masking and typography. Reviewable numbers, dates and unit-like text are excluded.
The lexical filters are conservative heuristics, not semantic proof; no class should
be enabled until labeled pilot evidence supports it without wrong automatic replacements.

Changed pages consist only of the cleaned raster, visible embedded-font replacements,
and rebuilt invisible OCR for retained DI words. Original changed-page streams are not
merged underneath; replaced words are omitted from hidden OCR. The complete-OCR
attestation matters: missing retained words would otherwise disappear from search.
Unchanged pages keep original streams without rasterization. Page count, MediaBox,
CropBox and rotation are checked before the derived PDF is published. Labels and basic
bookmark titles/page targets are preserved; bookmark view positions normalize to Fit.
Encrypted, form/signed, interactive-annotation and nonstandard UserUnit inputs are
rejected rather than implying those features or signature validity survive.

## Local evidence contract

`analyze` currently **imports** local service responses; it does not itself call Azure.
The synthetic generator is the executable example of the import contract.
Top-level evidence has exactly `schema_version: "1"`, `source_sha256`, `provenance`,
and `pages`. Each page entry has:

| Field | Contract |
|---|---|
| `source_page` | Original physical PDF page, not printed label |
| `di` | Raw GA `2024-11-30` `prebuilt-layout` result for one rendered page, pageNumber 1, explicit `stringIndexType: unicodeCodePoint` |
| `vision` | `VisionResult` schema: complete/refused/truncated status, one literal reading per unit (text, `empty`, kind, alternatives, uncertainty), its box and the DI `word_indexes` it covers, and protected regions |
| `local_review` | Identified local reviewer, JSON boolean `protection_complete` and `ocr_complete`, plus protected display-point boxes |

Vision boxes and all review geometry use displayed CropBox points, top-left origin. A
reading is bound to DI words by `word_indexes`, never by box overlap: on a dense page a
line's box overlaps the words of the lines next to it. Indexes must be in range, handwritten
and claimed by one reading only, or `analyze` fails. An `empty` reading over DI words keeps
DI's text and adds a review reason, so approving it can never erase the line; an `empty`
reading over ink DI did not read adds nothing, and the missed-ink item stays.
DI pixels/inches are scaled against that exact rendered page, with aspect/orientation
validation. Code-point spans are checked against word content, including non-BMP text;
partial handwriting spans do not provide full-word strong style evidence.
Table row/column/cell context and literal formula records are retained separately.
Readings of ink DI did not read, and DI-only handwriting, are review-only. Refusals, invalid
enums/spans/geometry and unknown schema fields fail explicitly. Three unit answers are not
failures, since at temperature 0 the same answer comes back on every rerun and would stop every
run at that unit (a reasoning model, not run at temperature 0, was seen repeating the same
contradiction three times too):
an answer whose `empty` flag and text disagree is read by its text (text means not empty), and an
answer cut off at the output limit (a repeating answer) or a request the content filter blocks
(HTTP 400 `content_filter` or `content_policy_violation`, or a filtered answer) is no vision
reading. Both are saved, so they are never sent again, and the item goes to review
with the reason; a line item keeps DI's text.

The import envelope preserves raw responses through the evidence digest; retain the
original private evidence file alongside outputs. Model/API/prompt versions and usage
must come from the original service response, not a fabricated unified confidence.
The DI/vision input and output are untrusted recognition evidence, not authoritative text.
Checksummed page checkpoints resume interrupted local analysis. Cache keys cover source,
evidence, selected pages, configuration, font bytes, package/runtime versions and algorithm.
Corrupt checkpoints fail rather than being silently reused.

## Azure gate and adapters

No Azure provisioning or sample uploads are needed to run the synthetic pipeline.
`services.py` supplies injectable async adapters for one-page DI layout and a Foundry
vision reading of one unit (a DI line or a missed-ink spot) per request. DI requests use code-point offsets
and optionally `formulas`/`ocrHighResolution`. Vision uses strict structured output,
literal-only prompts and explicit refusal/truncation rejection.

There is deliberately no `--live` switch on the offline stages: they never construct these
clients or credentials, and a test checks they do not even import them. Live calls go
through the separate stage below.

### Live recognition (opt-in)

`handwritten_docs.recognize` renders each selected page, runs DI `prebuilt-layout` on it,
then has the vision deployment read **every unit** of the page (each DI line and each missed-ink spot). The vision pass
is a required step, not an option: no setting turns it off, and a page is finished only
when every unit has an answer. It writes `evidence.json` for `analyze`. Each page's `local_review` is
written **unattested** (no reviewer, both flags `false`, no protected boxes): only a person
who inspected the page may attest it, by editing that block before `analyze`.

Before a run, record the exact target, source hash and pages, data permission,
region/residency/retention, the pinned vision model version, networking and cost approval.
Then write an approval file. It holds one grant per service, because DI and the vision
model have different endpoints; each grant must match the configured endpoint exactly:

```json
{
  "document_intelligence": {
    "source_sha256": "<sha256 of the PDF>",
    "endpoint": "<AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT>",
    "approved_pages": [1],
    "target_reference": "<where the approval is recorded>",
    "data_permission_reference": "<who allowed this data to be sent>"
  },
  "vision": { "...": "same fields, with endpoint = the vision model's endpoint (default: <AZURE_VISION_COMPARE_OPENAI_ENDPOINT>)" }
}
```

Keep the approval file, the PDF and the output in ignored `local-data/` or `artifacts/`.
Every grant is checked for every page before any client exists, so a wrong endpoint,
source or page fails before anything is billed. Having a sample is not consent.

Settings come only from the environment, read once in `config.py`: `AZURE_TENANT_ID`,
`AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT` and the selected vision model's endpoint and
deployment (for the default, `AZURE_VISION_COMPARE_OPENAI_ENDPOINT` and
`AZURE_VISION_GPT62_SOL_DEPLOYMENT`), which are the azd environment's provisioning outputs. Sign-in is
the Azure CLI's, pinned to that tenant; keys are never used.

What DI and the vision model see is a named profile, chosen with the optional
`HANDWRITTEN_DOCS_RECOGNITION_PROFILE` variable:

| Profile | Page image sent to both services | DI add-ons |
|---|---|---|
| `300dpi-ocrhighres` (default) | 300 dpi | `ocrHighResolution` (paid add-on) |
| `144dpi` | 144 dpi | none |

`300dpi-ocrhighres` reads the measured page best on every count against the corrected reference
(see [Recognition inputs measured](#recognition-inputs-measured)), so it is the default (#43). Each
still reads some rows the other misses, so tuning runs a page with one, then the other, into two
output folders and compares them. A run without the variable renders at 300 dpi with the add-on;
an output folder that already holds a page recognized with `144dpi` is refused, so use a new
folder or set `144dpi`. The profile, render dpi and
add-ons are recorded in `evidence.json` under `provenance.recognition`. A new profile is one
entry in `RECOGNITION_PROFILES` in `config.py`; an unknown name fails before any call. The
analysis raster keeps its own `dpi`: DI and vision coordinates are scaled by page size, so
the two may differ. The default changes only on measured evidence. Before each run, turn the
corporate VPN and the Global Secure Access client off, confirm the egress IPv4 still matches the allowlist and make a read-only
model listing call (see [handwriting-azure.md](handwriting-azure.md)).

**PowerShell (workstation), repository root:**

```powershell
Set-Location <repository-root>
az login --tenant <tenant-id>
azd env refresh -e <environment>          # pulls the provisioning outputs; changes nothing in Azure
foreach ($name in 'AZURE_TENANT_ID', 'AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT', 'AZURE_VISION_COMPARE_OPENAI_ENDPOINT', 'AZURE_VISION_GPT62_SOL_DEPLOYMENT') {
    Set-Item "env:$name" (azd env get-value $name -e <environment>)
}
(Get-FileHash local-data\<file>.pdf -Algorithm SHA256).Hash.ToLowerInvariant()
.venv\Scripts\python -m handwritten_docs.recognize local-data\<file>.pdf --pages 1 --authorization local-data\approval.json --output artifacts\<run>
.venv\Scripts\python -m handwritten_docs analyze local-data\<file>.pdf --pages 1 --evidence artifacts\<run>\evidence.json --output artifacts\<run>
```

To run the same page with the other profile, set it and use a new output folder (a folder
already holding the page with other inputs is refused); remove the variable to go back to
the default:

```powershell
$env:HANDWRITTEN_DOCS_RECOGNITION_PROFILE = '144dpi'
.venv\Scripts\python -m handwritten_docs.recognize local-data\<file>.pdf --pages 1 --authorization local-data\approval.json --output artifacts\<run>-144dpi
.venv\Scripts\python -m handwritten_docs analyze local-data\<file>.pdf --pages 1 --evidence artifacts\<run>-144dpi\evidence.json --output artifacts\<run>-144dpi
Remove-Item Env:HANDWRITTEN_DOCS_RECOGNITION_PROFILE
```

The model that reads each unit is also named, chosen with the optional
`HANDWRITTEN_DOCS_VISION_MODEL` variable (`VISION_MODELS` in `config.py`). The default is
`gpt-6.2-sol` since #29, measured the most accurate (see
[Vision models compared](#vision-models-compared)); `gpt-4.1`, the earlier default, stays
deployed. The other three are comparison models, only deployed when the environment opts in
with `AZURE_VISION_COMPARISON=true` (see
[handwriting-azure.md](handwriting-azure.md#vision-model-comparison)). Using `gpt-4.1` means
loading `AZURE_OPENAI_ENDPOINT` and `AZURE_VISION_DEPLOYMENT` and naming the main account's
endpoint in the approval file:

| Vision model | Endpoint and deployment (azd outputs) | Request |
|---|---|---|
| `gpt-6.2-sol` (default) | `AZURE_VISION_COMPARE_OPENAI_ENDPOINT`, `AZURE_VISION_GPT62_SOL_DEPLOYMENT` | v1 API, reasoning effort medium, `max_completion_tokens` 4,000 |
| `gpt-4.1` | `AZURE_OPENAI_ENDPOINT`, `AZURE_VISION_DEPLOYMENT` | API `2024-10-21`, temperature 0, `max_tokens` 400 |
| `gpt-6-astra` | `AZURE_OPENAI_ENDPOINT`, `AZURE_VISION_GPT6_ASTRA_DEPLOYMENT` | as the default |
| `gpt-6.1-sol` | `AZURE_OPENAI_ENDPOINT`, `AZURE_VISION_GPT61_SOL_DEPLOYMENT` | as the default |
| `gpt-6.2-astra` | `AZURE_VISION_COMPARE_OPENAI_ENDPOINT`, `AZURE_VISION_GPT62_ASTRA_DEPLOYMENT` | as the default |

Reasoning models take no temperature and count their hidden reasoning against
`max_completion_tokens`; an answer cut short is refused, never cached. The model's name,
deployment, API version and reasoning effort are part of the page cache key and recorded in
`provenance.vision`, so a folder holding another model's readings is refused. The prompt,
units and bands stay the same across models, so only the model changes. The two GPT-6.2
models live in a second Foundry account: their approval file names that account's endpoint.
A missing endpoint or deployment fails before any call, naming the model and the variables.

Clients use DI API `2024-11-30` with no automatic retries (`retry_total=0`) and the model's
OpenAI API (v1, or `2024-10-21` for GPT-4.1) with `max_retries=0`. The stage opens and
closes them itself. The vision model answers in a strict structured-output schema that holds
only what it can know; the box, word indexes, model name, token usage and prompt version are
added in code.

The vision pass (prompt `literal-v4`):

- **Units.** One per DI line, whatever DI's handwriting label, one per word in no DI line,
  and one per spot of ink no DI word covers (the missed-ink detector). Every line is read
  because, on a page written by hand, DI labels short marks (single letters, two-digit
  numbers) as printed at 300 dpi with `ocrHighResolution`; a reading that covers words DI
  labels printed stays review-only (never removal geometry). On the first measured page that is about 80 units.
- **One request per unit.** The image is the page's full-width row band at the profile's
  resolution, `band_margin_points` (12) above and below the unit, with the unit marked by a
  red rectangle `target_padding_points` (2) outside its ink, and the unit's ID. The model is
  told to transcribe only the writing inside the rectangle, literally, keeping letter case
  as written, and never to add text from around it; a single character is a valid answer,
  and `empty` means nothing is written there. DI's text is never sent,
  so the two readings stay independent. The answer must echo the unit ID, or the unit fails;
  an answer whose `empty` flag and text disagree is read by its text and sent to review (see
  above). The earlier single request carrying the overview
  and every crop answered for a sample and skipped most of a dense page, which is why each
  unit gets its own request.
- **Pacing.** Requests are spaced evenly at `vision_requests_per_minute` (30): Azure counts
  the output cap (`vision_max_output_tokens`: 4,000 for the default GPT-6.2 Sol, 400 for
  GPT-4.1) in each request's token estimate. A GPT-6.2 Sol request is estimated at about 5,100
  tokens, so 30 a minute need about 153 of its 200 units; a GPT-4.1 request at about 1,500,
  so on its 50-unit deployment tokens per minute bind before requests per minute. A 429 was not processed, so it is resent after the wait the
  service asks for (`retry-after-ms`), at most `vision_rate_limit_retries` (4) times and
  never more than `vision_rate_limit_max_wait_seconds` (60) each wait; every wait is logged.
  About 80 units take 3 minutes or so.
- **No page overview.** The model no longer sees the whole page, so it no longer proposes
  protected boxes (signatures, stamps, drawings): protection comes only from the reviewer's
  `local_review`. Handwriting that DI did not read and that is too large for the missed-ink
  detector (`ink_spot_max_*`) is not read by the model either.
- `max_units_per_page` (150) stops a page with more units before any vision request.
- **Page-type profiles** (`layout.py`, #35). A page whose title (before the table in DI's
  reading order) names a table of contents, over a DI table whose header row has a PAGE
  column, is a table of contents. Each unit is placed in its table row and column from DI's
  own cells: by word span, or for missed ink by the cell around its centre; a unit across two
  cells, in the header or outside the table gets no place. With page profiles on (the
  default, on measured evidence; `HANDWRITTEN_DOCS_PAGE_PROFILES=off` turns them off), a
  placed unit's request carries one more text part, `context:`, saying which column it is in and what such
  cells usually hold, from a fixed wording (never DI's text), ending with the instruction to
  transcribe exactly what is in the rectangle even when it does not look like that. Off,
  the request is unchanged. The switch and the profile version are recorded in
  `provenance.recognition` and are part of the page and unit keys; `usage.context_units`
  counts the units that got a context.

Each completed page is saved under `<output>\recognition\` and reused on a rerun without
any service call; a different page image, render dpi, DI add-ons, prompt, deployment, API
version, unit setting or page-profile switch needs a new output directory. DI's result and each unit's answer
are saved as they arrive (`page-<n>-di.json`, `page-<n>-units\`), so a rerun after a failed
unit sends only the units still missing. A page with any unit unanswered is not saved as
complete and no `evidence.json` is written. A unit whose outcome is unknown (connection
lost, timeout, cancellation) leaves a submission marker (`<unit>-submission.json`): the next
run stops instead of sending it again. Check the service usage first, then delete the marker
deliberately. `evidence.json`
records page counts, token totals and seconds per page, but no endpoint or tenant ID.
Logs never contain endpoints, tenant IDs, file names or document text.

#### Reading a long document

`handwritten_docs.batch` reads a page range of any length with the same two services, one page after
the other, and resumes after a stop. Without `--start` it only shows the plan (pages, expected time,
list-price cost, whether the approval covers every page): no connection is opened. Use the settings,
sign-in, approval file and network checks of the section above.

**PowerShell (workstation), repository root:**

```powershell
Set-Location <repository-root>
.venv\Scripts\python -m handwritten_docs.batch local-data\<file>.pdf --pages 41-70 --authorization local-data\approval.json --output artifacts\<section>
.venv\Scripts\python -m handwritten_docs.batch local-data\<file>.pdf --pages 41-70 --authorization local-data\approval.json --output artifacts\<section> --start
.venv\Scripts\python -m handwritten_docs document local-data\<file>.pdf --run artifacts\<section> --title "<title>" --output local-data\documents\<name>
```

- **One finished run per page** (`runs\0041\`, with `evidence.json` and `analysis.json`), so a page
  read later never changes the runs around it. `document --run` takes the whole folder.
- **Run the same command again** after any stop: pages already read are kept, and only missing
  requests are sent. Run one command at a time per folder.
- **To stop, press Ctrl+C once:** it stops after the current request and nothing is left open. A second
  Ctrl+C stops at once and can leave that request without a known outcome.
- **A page that fails is reported and skipped:** too many lines, content the service refuses, an
  unreadable page, or a request whose answer never came. That last one is never sent again by itself:
  check the service usage, delete its marker (`*-submission.json` or `page-<n>-di-operation.json` in
  `recognition\`), then run the command again.
- **The run ends early** when every page would fail the same way: refused access (sign-in, VPN, roles),
  a local disk error, or a service failure on three pages in a row (`max_service_failures`). When the
  service was down, those pages can each be left with a request to clear by hand, as above.
- **A page over `max_units_per_page`** (150 lines and marks) is skipped after its Document Intelligence
  page is billed. Read it into a new folder with `HANDWRITTEN_DOCS_MAX_UNITS_PER_PAGE` set higher, 200 at
  most (the analysis limit), then give both folders to `document` with two `--run` options.
- **One folder, one way of reading:** another PDF, model, profile or setting needs a new folder.
- `report.json` holds counts, tokens, time, list-price cost and the reason of each failed page, never
  document text. Usage counts the part a failed page used.

The estimate uses the seven pages read with the default model and profile: 82 lines and marks a page on
average, 133 on the densest. At the list prices of 2026-12-17 that is about 3 minutes and USD 0.20 a
page: 30 pages take about 1 h 30 min and USD 6, 350 pages about 17 h 30 min and USD 70. List prices are
not the bill. The pace comes from `vision_requests_per_minute` (30) and one request at a time.

#### Comparing vision models side by side

`compare` puts recorded runs next to each other on one local page, to tune the vision model and
profile. It is offline: run each model into its own folder first (above), then give `compare`
two or more `evidence.json` files of the same PDF.

**PowerShell (workstation), repository root:**

```powershell
Set-Location <repository-root>
.venv\Scripts\python -m handwritten_docs compare local-data\<file>.pdf --pages 5 --evidence artifacts\<run-a>\evidence.json --evidence artifacts\<run-b>\evidence.json --labels local-data\<set>\labels-page-5.txt --output artifacts\<comparison>
```

- **Each row** is one place on the page: the marked band the vision request carried, then every
  run's reading and Document Intelligence's. Underlined text is extra, struck text is missing.
- **With `--labels`** (optional, one file per page: the owner's corrected transcription), rows are
  the label file's and readings are scored against it: rows exact, exact ignoring case, characters
  right (1 minus the edit distance over the label's characters) and text on blank rows. A label
  file with rows still to correct, or of another source, is refused.
- **Without labels**, rows show where runs disagree, not which one is right; marks compare with
  the first run given. Profiles can split the page into different lines: a line that is not a
  unit of its own in every run is listed as such, not as a disagreement.
- **Filters:** page, result and runs (several at once), and a text or row number. Hiding a run
  does not change a row's result, which always counts every run.
- On page 5 it reproduces the figures below, except vision text on blank rows, where it counts one
  more for some models (the earlier count was by hand).

`compare.html` holds document text and crops in one file: keep it in ignored `artifacts/`.

#### Recognition inputs measured

One dense scanned handwritten page (84 reference rows: 79 written, 5 blank) was recognized four times with the same prompt and deployment, and each run scored
against the owner's corrected transcription (six rows corrected again on 2026-12-12, see the last
point below; all scores here are against the corrected version). A row is exact when DI's words in
its box match the reference exactly.

| Render dpi, DI add-ons | Exact rows | Character accuracy | Text on blank rows | Single-letter cells read | Prompt tokens |
|---|---|---|---|---|---|
| 144, none (profile `144dpi`) | 59/79 | 95.9% | 1/5 | 0/6 | 10,463 |
| 200, none | 45/79 | 93.6% | 1/5 | 0/6 | 9,763 |
| 300, none | **60/79** | **96.0%** | 3/5 | 0/6 | 11,474 |
| 300, `ocrHighResolution` (profile `300dpi-ocrhighres`, default) | **60/79** | **96.0%** | **0/5** | **2/6** | 11,511 |

- 200 dpi is clearly worse, and 300 dpi without the add-on puts the most text on blank areas.
- 300 dpi with `ocrHighResolution` reads one row more than 144 dpi (tied with 300 dpi without
  the add-on), is the only one that read any of the single-letter cells DI otherwise leaves
  empty, the only one that put no text on blank areas, and left the fewest table cells empty
  where the page has writing (4, against 7 at 144 dpi). Each still reads rows the other misses.
  Both are kept as profiles so later changes can be measured with each; 300 dpi with the
  add-on is the default since #43.
- Seventeen rows are wrong in both: four single-letter cells left empty and the same word-level
  misreads. Changing the image does not fix them; the per-line vision pass (#27) is meant to.
- The reference was pre-filled from the 144 dpi run. On 2026-12-12 six rows that still held that
  run's misreadings were corrected against the page (a name, a date, two descriptions, and two page
  numbers checked against the pages they point to, read locally). 144 dpi had been scored right on
  all six, which is why it led 65 to 63 rows before the correction (#40). One page is a small
  sample: re-measure on more pages.

#### Vision pass measured

The same page and reference, with the per-unit vision pass (`gpt-4.1-2025-04-14`). A row is
exact when the vision readings centred in its box match the reference exactly; "agree" counts
rows where DI and vision read the same, and how many of those are right.

| Prompt, profile | Units | Vision rows exact | Ignoring case | DI or vision exact | Agree (right) | Vision text on blank rows | Prompt tokens | Seconds |
|---|---|---|---|---|---|---|---|---|
| `literal-v2` single request, `144dpi` | 12 proposals | 0/79 | 0/79 | 59/79 | 6 (0) | 0/5 | 10,463 | 16 |
| `literal-v3`, `144dpi` | 80 | 50/79 | 57/79 | 67/79 | 43 (42) | 3/5 | 79,040 | 169 |
| `literal-v3`, `300dpi-ocrhighres` | 75 | 52/79 | 59/79 | 68/79 | 45 (44) | 3/5 | 86,850 | 161 |
| `literal-v4`, `144dpi` | 82 | 55/79 | 60/79 | 68/79 | 47 (46) | 4/5 | 85,936 | 171 |
| `literal-v4`, `300dpi-ocrhighres` | 82 | **59/79** | **65/79** | **69/79** | **51 (50)** | 3/5 | 99,876 | 173 |

- Reading each unit on its own turns the vision model from no usable second reading into one
  that is right on most rows, and fixes rows DI misreads; together, one of the two is right on
  67 to 69 rows, against 59 to 60 for DI alone.
- Agreement is a strong signal: when DI and vision agree they are right on all rows but one.
  Disagreements go to the reviewer, as every reading does.
- `literal-v4` (keep letter case, nothing from outside the box, every DI line read) gained 5
  and 7 rows. At 300 dpi with `ocrHighResolution`, DI labels short marks printed; reading every
  line recovered them.
- Still open: the model still writes some capitals in mixed case (5 to 6 rows), still adds
  text from just outside the box on a few rows, and reads text in 3 to 4 of the 5 blank rows
  (margin spots near other writing). Single digits remain its weakest point. A stronger model
  (#29) and the band's height are the next things to measure.
- Each page takes about 3 minutes (paced to 30 requests a minute, no 429 seen) and about
  86,000 to 100,000 prompt tokens, against about 10,500 for the single request.

#### Repeated-word check measured

The same page, reference and `literal-v4` runs, re-analyzed offline (no new service calls) with
the repeated-word check. A row counts as flagged when a flagged item is centred in its box.

| Profile | Items flagged | Agreed and right rows flagged | Disagreeing rows flagged | Right spelling offered | Agreed but wrong rows caught |
|---|---|---|---|---|---|
| `144dpi` | 4 | **0**/46 | 4 | **4** of 4 | 0/1 |
| `300dpi-ocrhighres` | 7 | **0**/50 | 7 | 4 of 7 | 0/1 |

- No false flag on a row both readings got right, so the check takes no row away from a
  later acceptance-without-review rule (#33). A first version that offered any close spelling,
  including one reader's misspelling, flagged 2 to 4 of those rows; offering only spellings
  both readings agree on removed them.
- It flags a short acronym that DI misread in one of its occurrences and offers the agreed
  spelling (three letters: with `repeat_min_length` at 4 it was missed, so the default is 3).
  On both profiles the one agreed-but-wrong row is not a repeated word, so nothing catches it
  here.
- At 300 dpi, both readings read the same word the same wrong way in one item, so that
  spelling is agreed on too: 3 flagged rows are offered only that wrong spelling, and 2 are
  offered both. Nothing is chosen; the reviewer decides.
- The rules (length limits, plural skip, edge punctuation) are fitted to one page: they are
  settings, and the figures are provisional until more labelled pages are scored (#32).

Use existing authorized resources first and least-privilege DI/OpenAI data-plane roles.
The opt-in azd composition in [handwriting-azure.md](handwriting-azure.md) prepares
Foundry with a pinned vision deployment and Document Intelligence. It has no AI private
endpoints: access relies on one approved workstation IPv4 with default Deny, which is
not proof of private access. Provisioning those resources does not authorize a live run.
Never widen the firewall or enable trusted-service bypass as a workaround. Read-only
data-plane access to the provisioned environment is verified from the approved IPv4 with
the Microsoft corporate VPN off; on the VPN, requests fail with HTTP 403 (see
[the deployment plan](../.azure/deployment-plan.md)). Other IaC, provisioning and any
further network exception need separate approval.

DI stores private operation continuation checkpoints. A lost submission response is
marked ambiguous and is **not** silently submitted/billed twice. Reconcile such an
operation manually before retrying. Polling retries are bounded and logged without
document content. Successful local analysis is reused without paid calls.
A synthetic-page smoke test (one page) passed end to end against the live services:
`recognize`, `analyze` and `review-report`, in about 15 s and about 1,500 tokens (see
[the deployment plan](../.azure/deployment-plan.md)). Its "handwriting" is a regular font, so
DI found no handwritten words and no crops were sent. A first real handwritten page then ran
end to end with five crops (about 10,500 prompt tokens in one request, which is why the
vision deployment needs more than 10 capacity units). DI found 172 handwritten words, but
the vision model returned only 30 words in 12 short proposals, none agreeing with DI, so
every word stayed pending review. That single request is replaced by the per-unit pass
above (`literal-v4`); service-side retention remains unverified.

#### Page-type profiles measured

The `analyze` stage applies the table-of-contents profile whatever the recognize switch: it
puts the readings back together as rows in `analysis.json` (`pages[].layout`: the page type,
the profile version, and per DI table row its indent level and the annotation IDs of its
DESCRIPTION, REVISION and PAGE cells, so a reviewer's correction is what the row shows), and
adds a review reason to a reading that breaks its column's rule: a REVISION cell that is not
one letter, more than one reading in one REVISION cell, a PAGE cell that is not a page number
(digits with an optional letter, roman numerals, a list of those, an optional trailing dot),
or a page number lower than in a row above. `N/A` is allowed in both. A flag never changes the
text; any reason already keeps a reading from automatic replacement.

On the measured page, applied to the two `literal-v4` runs above (no new service call), scored
against the corrected reference:

| Run | Page type found | Rows | Flags on wrong readings | Flags on right readings | Wrong REVISION/PAGE readings not flagged |
|---|---|---|---|---|---|
| `literal-v4`, `144dpi` | table of contents | 21 | 4 | 0 | 2 |
| `literal-v4`, `300dpi-ocrhighres` | table of contents | 21 | 5 | 1 | 0 |

- The flags catch letters read for digits in PAGE cells and a symbol read for a revision
  letter; the one false flag is a right reading sharing its REVISION cell with a stray mark.
- Not caught: a plausible wrong number (a page number still increasing), and a missing
  trailing dot or second letter.
- Applied to the owner's corrected text itself, the rules flag 2 of 41 REVISION and PAGE
  cells: a REVISION cell holding two letters, and a page number that is lower than in a row
  above as written on the page. An order flag on a right reading points at the document, not
  at the reading; in both runs that cell was misread anyway and flagged as not being a page
  number.

The context line in the vision request was then measured live on 2026-12-12: the measured
page four times in a row, each profile with `HANDWRITTEN_DOCS_PAGE_PROFILES` off then on
(`literal-v4`, `gpt-4.1-2025-04-14`, 82 units each; 62 units got a context at 144 dpi, 64 at
300 dpi). Scored as in [Vision pass measured](#vision-pass-measured):

| Profile, page profiles | Vision rows exact | Ignoring case | DI or vision exact | Agree (right) | Flags on wrong / right readings | Prompt tokens | Seconds |
|---|---|---|---|---|---|---|---|
| `144dpi`, off | 54/79 | 59/79 | 68/79 | 46 (45) | 4 / 0 | 85,936 | 171 |
| `144dpi`, on | **57/79** | **60/79** | 69/79 | 47 (47) | 2 / 2 | 89,866 | 171 |
| `300dpi-ocrhighres`, off | 59/79 | **65/79** | **69/79** | 50 (50) | 5 / 1 | 99,876 | 173 |
| `300dpi-ocrhighres`, on | **60/79** | 64/79 | 68/79 | **52 (52)** | 4 / 2 | 103,926 | 178 |

| Column (rows) | `144dpi` wrong→right / right→wrong | `300dpi-ocrhighres` wrong→right / right→wrong |
|---|---|---|
| DESCRIPTION (21) | 2 / 0 | 2 / 1 |
| REVISION (20) | 1 / 0 | 0 / 0 |
| PAGE (21) | 1 / 2 | 1 / 1 |
| Outside the table, no context (17) | 1 / 0 | 0 / 0 |

- The context gains 3 and 1 exact rows. The same rows move in both profiles, so it is not only
  run-to-run noise: section titles in capitals are kept in capitals, a three-digit page number
  read as letters is read right, and a two-letter REVISION cell is read whole.
- It also costs rows, in the PAGE column: a page number 1 read as a roman numeral in both
  profiles, and a 2 read as a letter. The wording mentions roman numerals, which pulls single
  digits toward them.
- A wrong reading that now fits the pattern escapes the checks: flags on wrong readings drop
  from 4 to 2 and from 5 to 4. The flags on right readings are the page number that is out of
  order on the page itself, now read right, and the two-letter REVISION cell (or, at 300 dpi,
  a right letter sharing its cell with a stray mark).
- About 4,000 more prompt tokens a page (about 5%), no change in time. The row "outside the
  table" moving with no change in its requests shows the noise of one run: about one row.
- All scores here are against the reference as corrected on 2026-12-12 (#40). DI read 59 and 60
  rows exactly in these runs, as in the corrected [Recognition inputs measured](#recognition-inputs-measured);
  the runs with the context off (54 and 59 vision rows) are within a row of the recorded
  `literal-v4` runs (55 and 59).

The PAGE wording was then cut to "usually hold a page number" (profile `toc-v2`, no roman
numerals) and the two runs with the context were repeated (the 144 dpi run met 429s from
another approved run on the same deployment, stopped after its retries, and was resumed:
27 answers reused, the other 55 sent):

| Profile, page profiles | Vision rows exact | Ignoring case | DI or vision exact | Agree (right) | Flags on wrong / right readings | Prompt tokens |
|---|---|---|---|---|---|---|
| `144dpi`, off | 54/79 | 59/79 | 68/79 | 46 (45) | 4 / 0 | 85,936 |
| `144dpi`, on, `toc-v2` | **60/79** | **63/79** | **70/79** | **49 (49)** | 1 / 2 | 89,614 |
| `300dpi-ocrhighres`, off | 59/79 | **65/79** | **69/79** | 50 (50) | 5 / 1 | 99,876 |
| `300dpi-ocrhighres`, on, `toc-v2` | 59/79 | 64/79 | 67/79 | **52 (52)** | 3 / 2 | 103,674 |

| Column (rows) | `144dpi` wrong→right / right→wrong | `300dpi-ocrhighres` wrong→right / right→wrong |
|---|---|---|
| DESCRIPTION (21) | 3 / 0 | 1 / 2 |
| REVISION (20) | 1 / 0 | 0 / 0 |
| PAGE (21) | 2 / 0 | 1 / 0 |
| Outside the table, no context (17) | 0 / 0 | 0 / 0 |

- The PAGE column no longer loses rows: single digits stay digits, and a page number with a
  letter is now read right at 144 dpi.
- At 144 dpi, the default profile, the context gains 6 exact rows and loses none, and every
  other column rises too. At 300 dpi the result is mixed: even on exact rows (59), one row
  fewer ignoring case (64 against 65) and two fewer where DI or vision is right (67 against
  69). Two DESCRIPTION rows are lost there (a symbol dropped from a title in both runs with
  the context, so reproducible and likely the wording, and a letter read as a digit) against
  two gained.
- Fewer wrong readings are left to flag; the two flags on right readings are the same as with
  the first wording (the out-of-order page number, and a REVISION cell).
- **Page profiles are on by default** (`toc-v2`): a clear gain at 144 dpi, the default
  profile, and a mixed result at 300 dpi. One page and one run of each is a small sample (about
  one row of noise); re-measure on more tables of contents, and with the DESCRIPTION wording,
  before relying on it at 300 dpi.

#### Vision models compared

The same page, prompt `literal-v4`, units and bands, profile `300dpi-ocrhighres`, page-type
profiles off (these runs predate them), scored against the owner's reference as corrected on
2026-12-12. GPT-4.1's figures are its `literal-v4` run in
[Vision pass measured](#vision-pass-measured). DI reads 60 of 79 rows exactly in each run.

| Vision model | Vision rows exact | Ignoring case | Vision characters | DI or vision exact | Agree (right) | Vision text on blank rows | Prompt / completion tokens | Seconds |
|---|---|---|---|---|---|---|---|---|
| `gpt-4.1` (earlier default) | 59/79 | 65/79 | 77.8% | 69/79 | 51 (50) | 3/5 | 99,876 / 2,978 | 173 |
| `gpt-6-astra` | 64/79 | 65/79 | 90.1% | 71/79 | 55 (53) | 3/5 | 68,232 / 8,998 | resumed |
| `gpt-6.2-astra` | 64/79 | 66/79 | 93.8% | 73/79 | 53 (51) | 3/5 | 60,854 / 3,540 | resumed |
| **`gpt-6.2-sol`** (default) | **70/79** | **70/79** | **98.2%** | **73/79** | **58 (57)** | **1/5** | 60,854 / 4,169 | 180 |
| `gpt-6.1-sol` | incomplete | | | | | | | |

- GPT-6.2 Sol reads 11 more rows exactly than GPT-4.1 on the same inputs, keeps letter case
  (no row differs only by case), and writes text on 1 of the 5 blank rows instead of 3. Most
  of its 9 misses are punctuation or spacing (a dash for a dot, `1/2` for `½`, spaces around a
  dash); one is a two-digit number, one a single small letter it left unread.
- Reasoning models sometimes answer a blank margin spot or a faint line with no text and not
  `empty`. These runs predate #42, which now keeps such an answer by its text and sends it to
  review; then it stopped the page, and a rerun into the same folder resent only the missing
  units: GPT-6 Astra and GPT-6.2 Astra completed on the second run; GPT-6.1 Sol answered the
  first blank spot that way three times in a row and is left incomplete (76 of 82 units).
- The GPT-6 models need about 40% fewer prompt tokens for the same images; their completions
  include some hidden reasoning (GPT-6 Astra the most). "Resumed" runs were finished in two
  sittings, so their time is not comparable.
- On the `144dpi` profile (DI 59/79 in both runs), GPT-6.2 Sol reads 67/79 rows exactly
  (97.5% of characters) against 55/79 (81.9%) for GPT-4.1, one of DI or vision is right on
  73/79 against 68/79, and when DI and vision agree (53 rows) they are always right. It wrote
  text on 2 of the 5 blank rows (GPT-4.1: 4) and once answered with no text and not `empty`. Its prompt
  tokens drop to 46,576 for the page (GPT-4.1: 85,936).
- One page is a small sample, but the gap (11 and 12 rows on the two profiles) is far beyond
  the few rows of run-to-run noise seen so far. On this evidence the owner made GPT-6.2 Sol
  the default on 2026-12-13; re-check it on more pages with a reference.
- The default as shipped (GPT-6.2 Sol, `300dpi-ocrhighres`, page-type profiles on with
  `toc-v2`, #42's answer handling) was run live on 2026-12-13: 64 of 82 units got a column
  context, and it scores the same as without it: 70/79 rows exact (70 ignoring case), 98.1% of
  characters, 73/79 where DI or vision is right, 58 agree (57 right), text on 1 of 5 blank
  rows. One answer contradicted itself and went to review; the page completed in one pass, in
  186 s, with 64,652 prompt and 4,421 completion tokens (the context adds about 3,800).

Follow-up: Anthropic's models, which Foundry also offers, are worth evaluating the same way,
but they are not available in the subscription used for this PoC.

### Knowledge index (opt-in)

`handwritten_docs.index` puts one analysed PDF's **approved** readings into the Azure AI Search
index of knowledge search (#46, [ADR 0002](decisions/0002-knowledge-search.md)); it needs the
`aiSearch` feature provisioned. It runs on the workstation, pushes records and never uses an
indexer. It will hold all the text read, marked as reviewed or not, with the reader's phase 6 (#70,
[ADR 0003](decisions/0003-side-by-side-reader.md)); today it takes approved readings only.

What becomes a record (built offline by `corpus.py`, no network):

| Record | Comes from | Text vector | Image vector |
|---|---|---|---|
| `handwriting-approved` | a decision with `state` `approved` whose binding still matches, the reviewer's text | yes | yes (the reading's crop, rendered at 300 dpi) |
| `printed-unreviewed` | DI words labelled printed that no annotation covers, in reading order, cut under 8,000 bytes | yes | no |

On live analyses the vision pass makes every DI line a review item, so in practice almost no
printed words are left uncovered (none on the six measured pages): the index then holds the
approved readings only.

- The gate is export's own (`checked_decisions` and `bound_annotations` in `pipeline.py`): same
  source, settings and analysis, decisions matching every annotation, and each binding recomputed
  from the rendered mask. A stale approval stops the run. Export's cleanup check and its
  calibrated automatic path are about replacing pixels, so they do not count here: only a person's
  approval does. Pending, rejected and blank approved readings are left out, and so are their DI
  words, so unreviewed handwriting never enters as printed text.
- Keys are hashes of the source and the annotation ID (or page and chunk), so a rerun overwrites.
  Each run makes the index hold exactly this document's current records: unchanged records are
  skipped, new or changed ones embedded and uploaded, and records no longer produced (a reading
  set back to pending) deleted, only once every upload succeeded and only on the pages this
  analysis covers, so an analysis of other pages of the same PDF keeps its records.
- The stage creates or updates the index: `text_vector` (3,072 dimensions) carries Search's native
  Azure OpenAI vectorizer on the text deployment, called with the Search identity; `image_vector`
  (2,048, Cohere's largest) has none, so the local page embeds image questions itself.
- Requests are grouped to each service's documented limit (`IndexSettings` in `config.py`, with
  links): text embeddings 2,048 inputs and 300,000 tokens (UTF-8 bytes count as an upper bound),
  Cohere 96 inputs and 20 MB (Cohere's own reference; Microsoft Learn gives none for Foundry),
  Search 1,000 documents or 16 MB. A 429 is retried a bounded number of times; any other failure,
  a partial batch, or an answer whose count or size differs from the request stops the run.
  Each group's vectors are saved under `<output>\index\vectors` as soon as it answers, so a
  rerun after a failure never pays for them again.
- Cohere Embed v5 is called through Cohere's v2 embed API on the account's models endpoint
  (`/providers/cohere/v2/embed`, `input_type` `search_document`), with `httpx` and an Entra
  token: Microsoft's only client for it is an alpha package. **Not verified against a live
  service yet**: the route, the response shape and the request limits are checked on the first
  approved run.

The approval file holds one grant per service, each with the fields recognition uses; the image
grant must also accept global processing, since Cohere runs as Global Standard:

```json
{
  "text_embedding": { "source_sha256": "<sha256 of the PDF>", "endpoint": "<AZURE_OPENAI_ENDPOINT>", "approved_pages": [1], "target_reference": "<...>", "data_permission_reference": "<...>" },
  "image_embedding": { "...": "same fields, endpoint = <AZURE_AI_MODELS_ENDPOINT>", "global_processing": true },
  "search": { "...": "same fields, endpoint = <AZURE_SEARCH_ENDPOINT>" }
}
```

Every grant is checked for every analysed page before any client exists (the image grant only for
pages with approved crops). Settings come from the environment, read in `config.py`
(`load_index_settings`): `AZURE_TENANT_ID`, `AZURE_SEARCH_ENDPOINT`, `AZURE_OPENAI_ENDPOINT`,
`AZURE_TEXT_EMBEDDING_DEPLOYMENT`, `AZURE_TEXT_EMBEDDING_MODEL`, `AZURE_TEXT_EMBEDDING_MODEL_VERSION`,
`AZURE_AI_MODELS_ENDPOINT`, `AZURE_EMBEDDING_DEPLOYMENT`, `AZURE_EMBEDDING_MODEL` and
`AZURE_EMBEDDING_MODEL_VERSION`; the optional `HANDWRITTEN_DOCS_SEARCH_INDEX` names the index
(default `handwritten-docs`). The run writes `<output>\index\manifest.json` with the counts.

**PowerShell (workstation), repository root:**

```powershell
Set-Location <repository-root>
az login --tenant <tenant-id>
azd env refresh -e <environment>          # pulls the provisioning outputs; changes nothing in Azure
foreach ($name in 'AZURE_TENANT_ID', 'AZURE_SEARCH_ENDPOINT', 'AZURE_OPENAI_ENDPOINT', 'AZURE_TEXT_EMBEDDING_DEPLOYMENT', 'AZURE_TEXT_EMBEDDING_MODEL', 'AZURE_TEXT_EMBEDDING_MODEL_VERSION', 'AZURE_AI_MODELS_ENDPOINT', 'AZURE_EMBEDDING_DEPLOYMENT', 'AZURE_EMBEDDING_MODEL', 'AZURE_EMBEDDING_MODEL_VERSION') {
    Set-Item "env:$name" (azd env get-value $name -e <environment>)
}
.venv\Scripts\python -m handwritten_docs.index local-data\<file>.pdf --analysis artifacts\<run>\analysis.json --review artifacts\<run>\review.json --authorization local-data\index-approval.json --output artifacts\<run>
```

## Validation and empirical limitations

**PowerShell (workstation), repository root:**

```powershell
Set-Location <repository-root>
.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m ruff check .
.venv\Scripts\python -m ruff format --check .
.venv\Scripts\python -m compileall -q src
.venv\Scripts\python -m pip wheel --no-build-isolation --no-deps . --wheel-dir artifacts\dist
```

Tests generate synthetic PDFs/images locally: masked raster equality outside approved
ink is exact; PDFium final renders outside candidate placement bounds allow at most
one intensity level of recomposition rounding. Tests cover rotation/crop roundtrips,
stale/duplicate OCR removal, protected rules, numeric approval, glyph/fit rejection,
malformed/refused/truncated evidence, cache/approval invalidation, retry/resume and CLI stages.
No new static type checker is configured; public contracts have type annotations and
runtime schema validation, and compile/import checks are not claimed as static type checking.

No attached document, real crop, real output or confidential identifier belongs in git,
GitHub issues, logs, or CI artifacts. `local-data/` and `artifacts/` are ignored, but an
ignore rule is not an access-control boundary. Public CI runs synthetic tests only.

After separate Azure/data authorization, build a labeled pilot before enabling any
automatic class: report region precision/recall, character/word error, exact numeric/sign/unit
accuracy, formula correctness, protected-content changes, wrong automatic replacements,
coverage/abstentions, latency and actual billed usage. Zero errors on a small pilot is
not production proof. The current implementation intentionally makes no empirical
accuracy claim.

## Dependencies and fonts

Runtime packages are age-gated and hash-locked from the approved index. Azure SDKs and
Pydantic use MIT licenses, OpenAI and PDFium bindings use permissive Apache/BSD licensing,
pypdf/ReportLab/NumPy/HTTPX use BSD-style licenses and Pillow uses HPND. Review each shipped
dependency's license notices when distributing an application bundle.

The default is ReportLab's bundled Bitstream Vera TTF, embedded in derived PDFs.
Its `fonts/bitstream-vera-license.txt` ships with ReportLab; no font binary is copied into
this repository. It supports the synthetic Latin fixtures, not arbitrary mathematical
or multilingual content. A locally licensed Unicode font can be supplied in configuration
(`font_path`) or `HANDWRITTEN_DOCS_FONT`; the bytes are hashed into provenance and approval
bindings. A custom font also requires `font_license_path` pointing to its embedding and
redistribution notice; that notice accompanies the PDF. Check rights and glyph coverage before using another
font. Unsupported glyphs or formula layouts remain unchanged, not substituted with boxes.

## References

- [DI response and code-point spans](https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/concept/analyze-document-response?view=doc-intel-4.0.0)
- [Layout](https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/prebuilt/layout?view=doc-intel-4.0.0)
- [Formula/high-resolution add-ons](https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/concept/add-on-capabilities?view=doc-intel-4.0.0)
- [Structured output](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/structured-outputs)
