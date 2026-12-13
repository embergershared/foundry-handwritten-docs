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
Readings of ink DI did not read, and DI-only handwriting, are review-only. Refusals,
truncation, invalid enums/spans/geometry and unknown schema fields fail explicitly.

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
| `144dpi` (default) | 144 dpi | none |
| `300dpi-ocrhighres` | 300 dpi | `ocrHighResolution` (paid add-on) |

Both scored well on the first measured page, each better on different rows (see
[Recognition inputs measured](#recognition-inputs-measured)), so tuning runs a page with one,
then the other, into two output folders and compares them. The profile, render dpi and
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
$env:HANDWRITTEN_DOCS_RECOGNITION_PROFILE = '300dpi-ocrhighres'
.venv\Scripts\python -m handwritten_docs.recognize local-data\<file>.pdf --pages 1 --authorization local-data\approval.json --output artifacts\<run>-300dpi-ocrhighres
.venv\Scripts\python -m handwritten_docs analyze local-data\<file>.pdf --pages 1 --evidence artifacts\<run>-300dpi-ocrhighres\evidence.json --output artifacts\<run>-300dpi-ocrhighres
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
  so does `empty` with text. Not `empty` with no text means the model sees marks it cannot
  read: it is recorded as a reading with no text and the reason "vision saw marks it could
  not read", so DI's text (or the missed-ink flag) stays for review and nothing is filled in. The earlier single request carrying the overview
  and every crop answered for a sample and skipped most of a dense page, which is why each
  unit gets its own request.
- **Pacing.** Requests are spaced evenly at `vision_requests_per_minute` (30): Azure counts
  `max_tokens` (`vision_max_output_tokens`, 400) in each request's token estimate, so with
  about 1,500 estimated tokens a request, tokens per minute bind before requests per minute
  on the 50-unit deployment. A 429 was not processed, so it is resent after the wait the
  service asks for (`retry-after-ms`), at most `vision_rate_limit_retries` (4) times and
  never more than `vision_rate_limit_max_wait_seconds` (60) each wait; every wait is logged.
  About 80 units take 3 minutes or so.
- **No page overview.** The model no longer sees the whole page, so it no longer proposes
  protected boxes (signatures, stamps, drawings): protection comes only from the reviewer's
  `local_review`. Handwriting that DI did not read and that is too large for the missed-ink
  detector (`ink_spot_max_*`) is not read by the model either.
- `max_units_per_page` (150) stops a page with more units before any vision request.

Each completed page is saved under `<output>\recognition\` and reused on a rerun without
any service call; a different page image, render dpi, DI add-ons, prompt, deployment, API
version or unit setting needs a new output directory. DI's result and each unit's answer
are saved as they arrive (`page-<n>-di.json`, `page-<n>-units\`), so a rerun after a failed
unit sends only the units still missing. A page with any unit unanswered is not saved as
complete and no `evidence.json` is written. A unit whose outcome is unknown (connection
lost, timeout, cancellation) leaves a submission marker (`<unit>-submission.json`): the next
run stops instead of sending it again. Check the service usage first, then delete the marker
deliberately. `evidence.json`
records page counts, token totals and seconds per page, but no endpoint or tenant ID.
Logs never contain endpoints, tenant IDs, file names or document text.

#### Recognition inputs measured

One dense scanned handwritten page (84 reference rows: 79 written, 5 blank) was recognized four times with the same prompt and deployment, and each run scored
against the owner's corrected transcription. A row is exact when DI's words in its box
match the reference exactly.

| Render dpi, DI add-ons | Exact rows | Character accuracy | Text on blank rows | Single-letter cells read | Prompt tokens |
|---|---|---|---|---|---|
| 144, none (profile `144dpi`, default) | **65/79** | **97.1%** | 1/5 | 0/6 | 10,463 |
| 200, none | 49/79 | 94.5% | 1/5 | 0/6 | 9,763 |
| 300, none | 63/79 | 96.6% | 3/5 | 0/6 | 11,474 |
| 300, `ocrHighResolution` (profile `300dpi-ocrhighres`) | 63/79 | 96.8% | **0/5** | **2/6** | 11,511 |

- 200 dpi is clearly worse, and 300 dpi without the add-on puts the most text on blank areas.
- 144 dpi and 300 dpi with `ocrHighResolution` differ by two rows, each reading rows the
  other misses; neither is better everywhere. 144 dpi reads the most rows exactly; 300 dpi
  with the add-on is the only one that read any of the single-letter cells DI otherwise
  leaves empty, the only one that put no text on blank areas, and left the fewest table cells
  empty where the page has writing (4, against 7 at 144 dpi). Both are kept as profiles, with
  144 dpi as the default, so later changes can be measured with each.
- Eleven rows are wrong in both: four single-letter cells left empty and the same word-level
  misreads. Changing the image does not fix them; the per-line vision pass (#27) is meant to.
- The reference was pre-filled from the 144 dpi run, so where a misreading was not noticed it
  favours that run. One page is a small sample: re-measure on more pages.

#### Vision pass measured

The same page and reference, with the per-unit vision pass (`gpt-4.1-2025-04-14`). A row is
exact when the vision readings centred in its box match the reference exactly; "agree" counts
rows where DI and vision read the same, and how many of those are right.

| Prompt, profile | Units | Vision rows exact | Ignoring case | DI or vision exact | Agree (right) | Vision text on blank rows | Prompt tokens | Seconds |
|---|---|---|---|---|---|---|---|---|
| `literal-v2` single request, `144dpi` | 12 proposals | 0/79 | 0/79 | 65/79 | 6 (0) | 0/5 | 10,463 | 16 |
| `literal-v3`, `144dpi` | 80 | 48/79 | 55/79 | 71/79 | 43 (42) | 3/5 | 79,040 | 169 |
| `literal-v3`, `300dpi-ocrhighres` | 75 | 50/79 | 58/79 | 69/79 | 45 (44) | 3/5 | 86,850 | 161 |
| `literal-v4`, `144dpi` | 82 | 53/79 | 58/79 | **72/79** | 47 (46) | 4/5 | 85,936 | 171 |
| `literal-v4`, `300dpi-ocrhighres` | 82 | **57/79** | **64/79** | 70/79 | **51 (50)** | 3/5 | 99,876 | 173 |

- Reading each unit on its own turns the vision model from no usable second reading into one
  that is right on most rows, and fixes rows DI misreads; together, one of the two is right on
  70 to 72 rows, against 63 to 65 for DI alone.
- Agreement is a strong signal: when DI and vision agree they are right on all rows but one.
  Disagreements go to the reviewer, as every reading does.
- `literal-v4` (keep letter case, nothing from outside the box, every DI line read) gained 5
  and 7 rows. At 300 dpi with `ocrHighResolution`, DI labels short marks printed; reading every
  line recovered them.
- Still open: the model still writes some capitals in mixed case (5 to 7 rows), still adds
  text from just outside the box on a few rows, and reads text in 3 to 4 of the 5 blank rows
  (margin spots near other writing). Single digits remain its weakest point. A stronger model
  (#29) and the band's height are the next things to measure.
- Each page takes about 3 minutes (paced to 30 requests a minute, no 429 seen) and about
  86,000 to 100,000 prompt tokens, against about 10,500 for the single request.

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

#### Vision models compared

The same page, prompt `literal-v4`, units and bands, profile `300dpi-ocrhighres`, scored
against the owner's reference as corrected on 2026-12-12 (GPT-4.1's run is re-scored against it,
so its figures differ slightly from the table above). DI reads 60 of 79 rows exactly in each run.

| Vision model | Vision rows exact | Ignoring case | Vision characters | DI or vision exact | Agree (right) | Vision text on blank rows | Prompt / completion tokens | Seconds |
|---|---|---|---|---|---|---|---|---|
| `gpt-4.1` (earlier default) | 59/79 | 64/79 | 77.8% | 69/79 | 51 (50) | 3/5 | 99,876 / 2,978 | 173 |
| `gpt-6-astra` | 64/79 | 65/79 | 90.1% | 71/79 | 55 (53) | 3/5 | 68,232 / 8,998 | resumed |
| `gpt-6.2-astra` | 64/79 | 66/79 | 93.8% | 73/79 | 53 (51) | 3/5 | 60,854 / 3,540 | resumed |
| **`gpt-6.2-sol`** (default) | **70/79** | **70/79** | **98.2%** | **73/79** | **58 (57)** | **1/5** | 60,854 / 4,169 | 180 |
| `gpt-6.1-sol` | incomplete | | | | | | | |

- GPT-6.2 Sol reads 11 more rows exactly than GPT-4.1 on the same inputs, keeps letter case
  (no row differs only by case), and writes text on 1 of the 5 blank rows instead of 3. Most
  of its 9 misses are punctuation or spacing (a dash for a dot, `1/2` for `½`, spaces around a
  dash); one is a two-digit number, one a single small letter it left unread.
- Reasoning models sometimes answer a blank margin spot or a faint line with no text and not
  `empty`: they see marks they cannot read. These runs refused such answers, so a page
  stopped, and a rerun into the same folder resent only the missing units: GPT-6 Astra and
  GPT-6.2 Astra completed on the second run; GPT-6.1 Sol answered the first blank spot that
  way three times in a row and is left incomplete (76 of 82 units). Such an answer is now
  recorded as unreadable (see the answer contract above), so a page completes; `empty` with
  text is still refused.
- The GPT-6 models need about 40% fewer prompt tokens for the same images; their completions
  include some hidden reasoning (GPT-6 Astra the most). "Resumed" runs were finished in two
  sittings, so their time is not comparable.
- On the `144dpi` profile (DI 59/79 in both runs), GPT-6.2 Sol reads 67/79 rows exactly
  (97.5% of characters) against 55/79 (81.9%) for GPT-4.1, one of DI or vision is right on
  73/79 against 68/79, and when DI and vision agree (53 rows) they are always right. It wrote
  text on 2 of the 5 blank rows (GPT-4.1: 4) and gave one unreadable reading. Its prompt
  tokens drop to 46,576 for the page (GPT-4.1: 85,936).
- One page is a small sample, but the gap (11 and 12 rows on the two profiles) is far beyond
  the few rows of run-to-run noise seen so far. On this evidence the owner made GPT-6.2 Sol
  the default on 2026-12-13; re-check it on more pages with a reference.

Follow-up: Anthropic's models, which Foundry also offers, are worth evaluating the same way,
but they are not available in the subscription used for this PoC.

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
pypdf/ReportLab/NumPy use BSD-style licenses and Pillow uses HPND. Review each shipped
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
