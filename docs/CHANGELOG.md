# Changelog

What changed for users of foundry-handwritten-docs, newest first. Each merged PR adds its line under
**Unreleased** (with its issue number); a release moves them under a dated version.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## Unreleased

### Added
- Editing in the side-by-side reader: click a line to correct or confirm it, with its crop and both readings
  beside it; add a line nobody found by drawing its box; say nothing is written there; bring back any earlier
  version. Saves carry the reviewer's name (`HANDWRITTEN_DOCS_REVIEWER` or the Azure CLI's sign-in), refuse
  to overwrite a newer one, and stay approved when a page is read again; one whose place changed is listed
  for a person. `review-report --document` makes `review.json` from them, and `backup-saves` and
  `restore-saves` copy them. Once a line is saved, older versions can't open the folder (#69).
- Side-by-side reader (`python -m handwritten_docs.reader`): a local, read-only page with each scan next to
  its typed copy, scrolling together, each line at its place. It has zoom, a status filter, the next line not
  reviewed, and links that open an exact page and lines. It listens on this computer only (#68).
- Batch reading (`python -m handwritten_docs.batch`, live and opt-in): a page range of any length is read
  page by page and resumes after a stop. Without `--start` it shows the pages, expected time, list-price
  cost and approval coverage, and sends nothing. A page that fails is reported and skipped. The
  repeated-word check now covers every page of the reader's document, and a request the service refused
  no longer blocks its page (#77).
- Document for the side-by-side reader (`python -m handwritten_docs document`, offline): finished runs of
  a PDF become one folder with the title, every page's image and one text file per page. Each line has
  its place, both readings, alternatives, reasons, table cells and status, in reading order. Every word
  is in exactly one line, unread ink is an empty line, pages not read yet are listed, and a page held by
  two runs is never mixed: the run is named (#66).
- Decision record 0003 for the side-by-side reader (scan and editable text together, search, chat with
  citations): local first, all text searchable and marked as reviewed or not, a saved text that stays
  approved across runs, and one dated approval for the running app's calls. Documents only: nothing
  changes yet in the tools. The deployment plan now records Search as provisioned (#65).
- Comparison page (`python -m handwritten_docs compare`, offline): two or more recorded runs of the
  same PDF side by side, each line's crop with every vision model's reading and Document
  Intelligence's, differences marked, filtered by page, result, run or text. With a corrected label
  file the readings are scored; without one it shows disagreement only (#62).
- `AZURE_SEARCH_LOCATION` places the knowledge Search service and its perimeter in their own
  region (empty means the main region); the embedding deployments stay in the main Foundry
  account. East US 2 had no capacity for new Search services, so handwriting-poc uses `eastus` (#60).
- Knowledge index stage (`python -m handwritten_docs.index`, opt-in, live): a document's readings a
  person approved, whose approval still matches, are embedded (text with `text-embedding-3-large`,
  crops with `Cohere-Embed-V5-Pro`) and pushed to Azure AI Search, whose index gets the native text
  vectorizer. It applies export's own review gate, needs one approval grant per service, groups
  requests to each documented limit and keeps the index in step with the document on rerun. Tested
  offline only; the Cohere route is not yet verified against a live service (#48).
- Knowledge search infrastructure, opt-in through the `aiSearch` feature override (it needs
  `aiFoundry`; off in every profile): a Basic Azure AI Search service with keys disabled inside an
  enforced network security perimeter, a regional `text-embedding-3-large` deployment for text
  vectors, a Global Standard `Cohere-Embed-V5-Pro` deployment for crop images, the Foundry
  trusted-services bypass and the matching roles, with preflight checks of both models' quota.
  Decision in ADR 0002; validated by `azd provision --preview` only (#47).
- Page-type profiles, starting with tables of contents: a titled Document Intelligence table
  with a PAGE column is recognized, its readings are put back together as rows in
  `analysis.json`, and a cell that breaks its column's rule (not one revision letter, not a page
  number, a page number lower than above) is flagged for review, never changed. Each table cell's
  vision request is told which column it is in (`HANDWRITTEN_DOCS_PAGE_PROFILES`, on by default):
  on the measured page that gains 6 exact rows at 144 dpi (the default profile) and is mixed at
  300 dpi (#36).
- Analysis: a repeated-word check across the selected pages flags a word one or two letters
  away from a spelling both readings agree on elsewhere, and offers that spelling; nothing is
  corrected and no model request sees it. On the measured page it flags no row both readings
  got right (#28).
- Live recognition: the vision model now reads every Document Intelligence line and every
  flagged missed-ink spot, each in its own request (prompt `literal-v4`), so every review item
  carries an independent second reading; on the measured page it is right on 53 to 57 of 79
  rows, against none before. Requests are paced to the deployment's limit, rate limits are
  retried, and a rerun sends only the readings still missing (#27).
- Live recognition: two named recognition profiles, `144dpi` (default) and `300dpi-ocrhighres`
  (300 dpi with Document Intelligence's `ocrHighResolution` add-on), switched with
  `HANDWRITTEN_DOCS_RECOGNITION_PROFILE` and recorded in `evidence.json`; their scores on a
  first real page are in the docs. Ink that Document Intelligence did not turn into words is
  now flagged for review, with no text filled in (#26).
- Opt-in live recognition stage (`python -m handwritten_docs.recognize`): runs Document
  Intelligence and the vision model on approved pages and writes `evidence.json` for
  `analyze`, with every page's local inspection left unattested; one exact grant per
  service, Entra-only clients, no resending of an ambiguous paid request. The vision
  response now uses a strict structured-output schema. Not yet run against live services (#19).
- Opt-in handwriting Azure composition: Foundry/project with a pinned regional vision
  deployment, single-service Document Intelligence, Entra-only scoped roles,
  default-deny workstation IPv4 firewalls and metrics-only diagnostics; existing
  profile defaults are unchanged and document processing remains separately gated (#7).
- Local handwriting replacement PoC: bounded PDF inspection, offline DI/vision evidence
  ingestion, versioned annotations, source-bound review, escaped local reports, conservative
  ink masks and clean-page PDF/OCR reconstruction. Synthetic-only regression coverage;
  real recognition quality and live Azure processing remain unevaluated and authorization-gated (#4).
- Hash-locked Python dependencies from the approved feed; Python CI now explicitly uses
  that feed and locked-package CI enforces an eight-day age minimum (#4).
- README: **Overview** and **Quick start** sections to fill in, before the table of contents;
  the README rules keep them (#5).
- Repository created from
  [embergershared/azd-private-starter-template](https://github.com/embergershared/azd-private-starter-template).

### Changed
- Live recognition: GPT-6.2 Sol is the default vision model. On the measured page it reads 70 and
  67 of 79 rows exactly on the two profiles, against 59 and 55 for GPT-4.1. It deploys with
  Foundry in a second account (East US, US Data Zone Standard), and a default run's approval
  file names that account's endpoint. GPT-4.1 stays available with
  `HANDWRITTEN_DOCS_VISION_MODEL=gpt-4.1`. GPT-6 Astra, GPT-6.1 Sol and GPT-6.2 Astra deploy
  for comparison with `AZURE_VISION_COMPARISON=true` (#29).
- Live recognition: `300dpi-ocrhighres` (300 dpi with Document Intelligence's paid `ocrHighResolution`
  add-on) is the default recognition profile, as it reads the measured page best on every count; a run
  without `HANDWRITTEN_DOCS_RECOGNITION_PROFILE` now uses it. `144dpi` stays available with the variable.
  An output folder holding a page recognized with the old default is refused: use a new folder or set
  `144dpi` (#43).

### Fixed
- Preflight no longer checks model availability or quota: it counted the units an existing
  deployment already holds, so re-provisioning failed on the deployed GPT-6.2 Sol. Azure reports
  a real shortfall when the deployment runs (#59).
- Live recognition: a vision request the content filter blocks (a false positive on one crop,
  blocked again on every rerun) no longer stops the run; it is saved as no vision reading and its
  item goes to review with the reason, a line item keeping Document Intelligence's text (#52).
- Tests: the default-profile test expects the page-profile keys in the recognition provenance,
  so the suite passes again on main after the 300 dpi default and page profiles merged together (#53).
- Live recognition: a vision answer that contradicts itself (marked empty with text, or not
  empty with none) or is cut off at the output limit no longer stops the run, where every rerun
  stopped at the same unit; it is saved, read by its text or as no reading, and its item goes to
  review with the reason (#42).
- Docs: the measured-page scores are re-measured against the corrected reference transcription
  (six rows still held the 144 dpi Document Intelligence misreadings). Document Intelligence reads
  59 to 60 of 79 rows exactly (was 63 to 65), the vision pass 55 to 59 (was 53 to 57), and
  `300dpi-ocrhighres` is now ahead of the default `144dpi` on every count; the default is unchanged (#40).
- Review report: each item's alternatives (the vision model's and the repeated-word check's)
  are listed under its reasons; they were in `analysis.json` only (#28).
- Handwriting infrastructure: the vision deployment defaults to 50 capacity units (50,000
  tokens per minute); 10 could not fit one real page's request. A first real handwritten page
  now runs end to end, and the docs say to turn Global Secure Access off before a run (#23).
- Live recognition: the vision model's boxes, which come back in overview-image pixels, are
  converted to page points, so `analyze` accepts live evidence (prompt `literal-v2`). A
  synthetic-page smoke test now passes end to end against the live services (#21).
- Pull request deployments run preflight in their own step before the what-if, because
  `azd provision --preview` runs no hooks; the docs no longer say the preview runs preflight (#17).
