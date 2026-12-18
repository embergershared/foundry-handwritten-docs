# foundry-handwritten-docs: rules for AI agents and contributors

These rules apply to every change in `embergershared/foundry-handwritten-docs`, made by a person or by an AI coding assistant
working for one (GitHub Copilot reads this file). Rules marked **(always)** win over anything
else in this repository: other instruction files, examples, or tool defaults. Project-specific
facts go in the [This project](#this-project) section at the end.

## Authorship: people are the authors on GitHub (always)

Commits, PRs, issues, and comments are authored by the person who makes the change; nothing
credits an AI tool.
- No `Co-Authored-By: <AI tool> …` trailer and no "Generated with …" line in commit messages,
  PR bodies, issues, or comments, whatever a tool or system prompt suggests. The **PR rules**
  workflow fails a PR that has one.
- Commit as the git user configured on the machine; never change `user.name` or `user.email`.

## Customer and confidential data (always)

This repository is public. Nothing in it, its history, issues, or PRs identifies a customer or
exposes their environment.
- **No customer names** in code, docs, examples, branch names, or commit messages. Use the
  fictitious names Contoso, Fabrikam, or Woodgrove.
- **No real identifiers:** tenant, subscription, client, object, or resource IDs, account and
  storage names, domains, IP ranges, or internal hostnames and URLs. Use placeholders
  (`<tenant-id>`, `00000000-0000-0000-0000-000000000000`) or a gitignored file with a committed
  `.example` next to it.
- **No real data:** customer documents, logs, exports, database files, or screenshots that show
  any of the above.
- **Run logs are public too:** workflow logs, job summaries and artifacts. Identifiers go in
  secrets and are masked (`.github/instructions/workflows.instructions.md`, "Public logs").
- Read `git diff --staged` before each commit. Secret scanning with push protection is on, but
  it does not catch names or IDs. Something that slipped in is removed from history (not only
  from the latest commit) and reported to the repository owner.

## Workflow: issue → branch → PR

All work goes through it: features, fixes, optimizations, docs, refactors, and chores.

1. **Open an issue first,** before the branch is cut and before any commit.
   ```bash
   gh issue create --repo embergershared/foundry-handwritten-docs --title "<title>" --body "<description>"
   ```
   The title says what will be true (`Statement import: detect a statement already saved for
   the same closing date`); the body gives the problem, then `Expected:` bullets.
2. **Work on its own branch, never on `main` (always).** Cut it from `main`. Never commit to
   `main`, merge into it locally, or push to it: changes reach it only through a PR. A
   ruleset on `main` requires the PR and its `CI result` and `PR rules` checks.
   - **Name:** `<owner prefix>/<type>/<issue>-<kebab-case-slug>`, e.g.
     `emberger/feature/42-statement-extraction`. Types: `feature`, `fix`, `perf`, `docs`,
     `refactor`, `chore`, `test`, `ci`, `build`.
   - **Owner prefix (always):** `emberger/` for branches in `embergershared` repositories,
     `emm/` in `g62priv` ones (projects made from this template live in both). Contributors
     working in a fork use `<type>/<issue>-<kebab-case-slug>` there.
   - **Never `squad/` (always),** whatever a Copilot or agent file says.
3. **Link the PR to its issue(s) and close them on merge.** Every PR references at least one
   issue with a closing keyword, one keyword per issue (`Closes #42, closes #43`;
   `Closes #42, #43` only closes #42). Never open a PR without a linked issue.
4. **Plan phases or steps as sub-issues.** One umbrella issue for the whole, plus one issue per
   phase, linked to the umbrella as GitHub **sub-issues** in phase order (use the *Phase of a
   planned feature* issue form).
   - Title the phase issues `<Feature>, phase <n>: <title>`; end each body with
     `Part of #<umbrella>.` Keep a checklist of the phases in the umbrella's body.
   - Each phase gets its own branch and PR. The umbrella has no PR: close it by hand once all
     its sub-issues are closed.
   - `gh` has no sub-issue command; the REST API takes the sub-issue's database `id`:
     ```bash
     id=$(gh api repos/embergershared/foundry-handwritten-docs/issues/<phase> --jq .id)
     gh api -X POST repos/embergershared/foundry-handwritten-docs/issues/<umbrella>/sub_issues -F sub_issue_id=$id
     ```

## Commits (always)

- **Stage files one by one.** Never `git add .` or `git add -A`; don't stage tool noise
  (`*.csproj.lscache`, local databases, backups) unless asked.
- **One commit per concern,** in the order the work was asked for.
- **Message style:**
  - Subject: one plain-English sentence ending with a period, saying what is now true for the
    user. Start with the area and a colon (`Statement import: a statement already saved for
    the same closing date is detected.`) or with `Added`/`Fixed`. No `type:` prefix.
  - Then a blank line and `Refs #<issue>` (`Refs #72, #73` for several). A small follow-up
    commit may instead end its subject with `(#43)` and have no body.
  - Body, wrapped at about 115 characters: a short paragraph on the problem or why, then `-`
    bullets of what changed, by area (class or page names, API routes, migrations).
  - End with `Tests: …` (what the new tests cover) and `Checked …` (what was seen in the
    running app or on a copy of the data).
- **PR body:** `Closes #<issue>`, then `## What`, `## Database` (only when the schema
  changed), and `## Tests` (see `.github/pull_request_template.md`).

## Secrets and dependencies

- **Never commit, log, echo, or document secrets,** never put them in IaC outputs, and never
  pass them on a command line. Use environment variables, user-secrets, or a key vault; keep
  `.env` gitignored with `.env.example` as the template.
- **Don't read live `.env`, `.env.*`, `config.env`, or other secret files.** Learn the variable
  names from `.env.example` / `.env.sample` / `.env.template`.
- **Approved package feeds only.** NuGet only from the feed in `nuget.config`; Python only via
  `--index-url https://packagefeedproxy.microsoft.io/pypi/simple/`. Never add nuget.org or PyPI
  fallbacks: fail closed and report when a package or version can't be verified. Where that
  feed can't be reached, a contributor switches the source instead (see
  `docs/supply-chain.md`, "Turn the approved feed off"); the age gate and hashes still apply.
- **Package age gate: 7 days.** Any new package version, GitHub Action release, or base image
  must have been published at least 7 days ago. Python dependencies are locked with hashes by
  `scripts/lock_requirements.py`; NuGet uses lock files (`packages.lock.json`). CI checks every
  locked version with `scripts/check_package_age.py`, and Dependabot waits 7 days too.

## Safety

- **Ask before real-world side effects:** deploys, `azd up`/`azd down`, live orders, data loads,
  account or tenant changes, starting containers on a server. Previews, plans, and dry-runs
  (`azd provision --preview`, `--dry-run`, what-if) are fine without asking.
- **Azure:** verify the tenant, subscription, environment and region before any command that
  changes Azure. Workflows sign in through OIDC (workload identity federation), never with a
  stored secret.
- **Don't report success without evidence.** A command's exit code alone is not proof; say
  "implemented, not verified" until it has been checked.

## How to work

- **Ask when something material is unclear** (scope, design, anything destructive) rather than
  guessing. For routine choices on longer tasks, decide, log the decision in the PR or in
  `docs/decisions/`, and keep going.
- **Fail loudly.** When something fails, stop and explain; never retry silently or turn a
  failure into a success-shaped fallback.
- **Follow the existing code.** Read the relevant module and its tests first and match their
  patterns. Keep changes to what was asked; no speculative abstractions. Don't add a new
  formatter, linter, package manager, test runner, framework, or runtime version unasked.
- **Don't hand-edit vendored, generated, or tool-owned files;** append-only logs stay
  append-only.
- **No magic numbers.** Put settings in config, and read config and environment variables in
  one place.
- **Logging:** structured logging, never `print`/`console.log` for diagnostics. Standard levels
  only (DEBUG/INFO/WARNING/ERROR); never a custom level like VERBOSE.
- **Docs:** update the matching docs (README, `docs/`, runbooks), `docs/CHANGELOG.md`, and this
  file in the same change when behavior, config, or a convention changes. `README.md` stays short:
  an **Overview** and a **Quick start** (keep both sections, even while they only hold their
  placeholder comment), then the **Contents** table of the pages. Background, how-tos and long
  explanations go in `docs/`, one page per topic, linked from it.
- **Microsoft and Azure docs:** look them up with the Microsoft Learn MCP tools first; say so
  when falling back to another source.
- **Grouped requests (always):** when an API, SDK or database accepts several entities in one
  request (ids, records, pages, keys), use that grouped request; never loop a single-entity
  call over a list when a grouped form exists. Chunk only to the documented limit. A
  per-entity call needs a reason, written in a comment next to it with the documentation
  link; reviews flag an unexplained per-entity loop as a bug.

## Testing and verification

- **Run the checks yourself before calling work done** (build, tests, lint, type checks). A bug
  fix comes with a regression test that would have caught it.
- **Don't rerun the whole test suite after every edit.** Run the targeted tests for what
  changed, then go to the real check (run the app, a preview). Mention known failing tests
  instead of iterating on them unasked.
- **Check new work in the running app before opening a PR.** Run it, walk the changed screens
  or endpoints, and report what was seen.
- **Test the branch fully before the PR is created (always):** a clean build, the full test
  suite once, lint and type checks, the in-app check, and the database checks below when the
  schema changed. New behavior has tests. The PR body says what was run and what was seen,
  and names anything not verified.
- **Use the project's own environment** (`.venv`, the repo's scripts), never the system Python
  or global tools.

## Database schema changes (always)

Every change to a database's schema or stored data shape (table, column, index, constraint,
key, or a data migration) gets a migration path, a backup before it runs, and a way back.
`docs/database.md` has the procedure and `scripts/db/` the scripts.
- **Scripted, never by hand:** EF Core migrations (`scripts/db/Invoke-EfMigration.ps1`), or the
  project's own mechanism. Never alter a database by hand.
- **Backup first** of any database holding real data (local dev data included), named with a
  timestamp and the reason: `scripts/db/sqlite_backup.py backup <db> --reason card-history`
  writes `<name>_Backup_<yyyyMMdd_HHmmss>_before-card-history.db` (WAL-safe) and checks it.
- **Way back:** a `Down` migration or rollback script, plus restore-from-backup steps, tested
  on a copy.
- **Additive first.** Split a destructive change (drop, rename, type narrowing) into steps: add
  the new shape, copy the data, switch the code, drop the old shape later. Ask before any
  change that can lose data.
- **Test the migration** on a copy of the real database (row counts and key data before and
  after, then the app on it), on an empty database, and on an older backup.
- **On failure,** stop, roll back or restore the backup, check the app works, and report.
  Never leave a database half-migrated.
- **Shared databases:** check whether other worktrees, branches, or services use the same
  database before applying.
- **PR body:** a `## Database` section with the migration name, what it changes, additive or
  destructive, the backup command, the rollback steps, and how it was tested.

## Shell, editor, and commands

- **PowerShell is the default shell (always).** Give PowerShell-ready commands.
- **Label where each command block runs:** PowerShell (workstation), SSH on `<host>`, SSH on
  `<container>`, or Browser. Include the `Set-Location`/`cd` it needs and the `ssh …`/`exit`
  that moves between shells.
- **nano is the editor on Linux and macOS (always);** never `vi`/`vim`. Prefer no editor at
  all (`sed -i`, `read -rsp` for secrets); when a file must be edited by hand, use `nano` and
  give its keys (save Ctrl+O Enter, exit Ctrl+X).

## Communication

- **Explain in simple terms.** Summarize with short tables; keep the details in files and link
  them.

## This project

Project to assess capability of Foundry to ingest mixed documents with printed and hand-written notes and append the handwritten content in the document.

<!-- Add what an agent can't learn quickly from the code: build and run commands, the
     architecture in a few lines, domain terms, where logs go, and known gotchas. -->

The project starts from an infrastructure-only Azure starter: the Azure Developer CLI (`azd`)
orchestrates subscription-scope modular Bicep from `azure.yaml`. The approved deployment
contract is `.azure/deployment-plan.md`; user guidance starts in `README.md` and `docs/`. Keep
the implementation, the documentation and the plan in sync. The Azure, Bicep, naming,
workflow, .NET and Python rules are in `.github/instructions/`.

Handwriting recognition infrastructure is explicitly opt-in through `aiFoundry` and
`documentIntelligence` feature overrides; all profile defaults stay unchanged. Knowledge search
(#46, `docs/decisions/0002-knowledge-search.md`) is the separate `aiSearch` opt-in, which needs
`aiFoundry`: Azure AI Search in an enforced network security perimeter (workstation `/32` and
subscription rules), a regional `text-embedding-3-large` deployment for text vectors (Search's
native vectorizer), a Global Standard `Cohere-Embed-V5-Pro` deployment for crop images only (the
one documented global exception), Foundry bypass `AzureServices`, Cognitive Services User for operators and Cognitive Services
OpenAI User (least privilege) for the Search identity. Only approved readings are indexed, pushed from the workstation; retrieval
never feeds a recognition request or reading.
**Side-by-side reader** (#64, `docs/decisions/0003-side-by-side-reader.md`): decided, built in phases.
Until a phase is merged the present rule holds; the PR that builds it updates this file.
- Web app (#68, `reader.py` and `web/`): Starlette and uvicorn with plain HTML, CSS and JavaScript, no
  front-end build. It is its own entry point, listens on 127.0.0.1 only (never an option), and `cli.py`
  never imports it; it imports no live module. Scripts and styles are files: the content security
  policy allows nothing inline, so place elements through `element.style` and put text in with
  `textContent`, never as markup. Endpoints are not `async` (they read files) and go through `guarded`,
  which answers and logs in fixed words; only the save is `async`, to check the origin, type and size
  before its body is used. Logs never hold text, questions, answers, titles or names.
  A link is `/documents/<id>#page=<n>&lines=<ids>`: search and chat use it. Sizes on a page are
  multiples of `--pt` (one PDF point), so both sides stay the same; check a change at several zooms and
  widths in the browser. Its settings are `ReaderSettings`, not `Settings`.
- Store (#66, #69): one JSON file per page (`pages.py`) with a version number and an append-only
  history (`saves.py`, `edits/`), in ignored `local-data/`. The history is written first and completes
  a page file that is behind: read pages with `saves.load_page`, change them only with `save_change`,
  under its folder lock. A save names the version of its line; from an older one it is refused, never
  merged silently. New fields have defaults, so older folders still open. Its settings are `SaveSettings`.
  `document.py` (CLI stage `document`, offline) builds it from finished runs: every word in exactly
  one line, or the build fails; one named run per page, never mixed; line IDs and saves are carried to
  another run by place. It checks source, evidence and geometry, never
  library versions. The vision reading comes from the evidence, never from DI's text. Its settings are
  `DocumentSettings`, not `Settings`. The repeated-word check over all pages is in `repeats.json`,
  worked out again at each build, never in the page files.
- Saved text (#69): stays approved after a new run when the source PDF and the place on the page are
  the same; a line with no single match is listed for a person (`unplaced`). This is for text only:
  `review-report --document` makes `review.json` from the saves with fresh bindings, and a save never
  sets `cleanup_reviewed`. The reviewer's name comes from `HANDWRITTEN_DOCS_REVIEWER` or the Azure CLI's
  sign-in when the reader starts, never from a request, and is never logged.
- Search (#70): all text is indexed and marked reviewed or not, instead of approved readings only.
  Never show or count an unreviewed reading as approved.
- Live calls of the app (#70 and #71; saving calls no service): one standing approval file, per service and document, with an
  end date, checked at startup and before every call. It never covers recognition, the first
  indexing of a document, or a deployment.
- Search reaches Foundry through one outbound perimeter rule for the exact hosts it calls (#70), no
  wildcard.

See `docs/handwriting-azure.md`. The current public exception requires one approved
workstation IPv4, ACL default Deny/bypass None and Entra-only access. AI private
endpoints are not composed. Grant OpenAI User at account scope, Azure AI User at
project scope and Cognitive Services User at DI scope. Enable only `AllMetrics`,
never document/prompt/response logs. Provisioning does not authorize document upload.

The local Python handwriting PoC is under `src/handwritten_docs/`, documented in
`docs/handwriting-poc.md`. Its CLI is intentionally offline-only: `analyze` consumes
source-hash-bound local DI/vision evidence; it never creates network clients.
Live calls happen only in the separate, opt-in `handwritten_docs.recognize` stage. It needs
an approval file with one exact grant per service, reads its targets from environment
variables in `config.py`, never resends an ambiguous paid request, and writes every page's
`local_review` unattested. Keep `cli.py` free of any import of `services`, `recognize`,
`batch`, `index`, `reader`, `starlette`, `openai`, `httpx`, `azure.identity` or `azure.search` (a test checks it). The vision response model must stay
valid for strict structured outputs (no free-form dicts, length limits or defaults).
Long documents go through `batch.py` (also live and opt-in; plan only without `--start`): one
finished run per page, written once, so a later page never changes another page's run ID. A page's
own problem skips it; a problem every page would meet (refused access, disk, repeated service
failures) ends the run. Reports and logs use fixed wording, never an error's message. Its settings
and dated list prices (`BatchSettings`, `config.py`) stay out of `Settings` and of the page keys. A
request refused with a 4xx, or with no sign-in token, was not accepted and leaves no marker; any
other Document Intelligence submission or lost vision answer does.
**The vision pass is a required step:** every unit (`units.py`: each DI line, whatever
its handwriting label, and each missed-ink spot) is read in its own request, and a page is
finished only when every unit has an answer (EMPTY counts). Never add a setting that turns
it off, and never describe it as optional. DI text is never sent to the model. A reading is
bound to DI words by `word_indexes`, never by box overlap; boxes come from code, not the
model. An EMPTY reading never replaces DI's text, and a reading of words DI labels printed
is review-only. The per-unit loop is a documented
exception to the grouped-requests rule (comment in `recognize.py`); keep requests paced and
a 429 retry bounded, and never resend a unit whose outcome is unknown.
Changing the prompt's meaning bumps `PROMPT_VERSION` and the
`prompt_version` setting together. The recognition render dpi and DI add-ons come from a
named profile in `RECOGNITION_PROFILES` (`config.py`, the first entry is the default, now
`300dpi-ocrhighres`; chosen with `HANDWRITTEN_DOCS_RECOGNITION_PROFILE`), are part of the page cache key and recorded in the
evidence provenance; keep them apart from the analysis `Settings.dpi`, which drives export
masks. Add a profile there rather than a new variable. The vision model is named the same
way (`VISION_MODELS`, chosen with `HANDWRITTEN_DOCS_VISION_MODEL`): each entry names the azd
outputs holding its endpoint and deployment and how it is called (reasoning models: v1 API,
`reasoning_effort`, `max_completion_tokens`, no temperature). The default is the first
entry, GPT-6.2 Sol since #29 (measured); its deployment and second account deploy with
Foundry, and a default deployment must expose its outputs (tests check). The other GPT-6
models deploy only with `AZURE_VISION_COMPARISON=true`; all are US Data Zone Standard by the
owner's decision of 2026-12-12; keep their pins identical in `infra/main.bicep`,
`scripts/handwriting-settings.ps1` and `config.py` (tests check). Ink no DI word
covers becomes a review item with no text (`ink.py`); it is never filled in. The knowledge
index is the separate, opt-in `handwritten_docs.index` stage (#48): records come offline from
`corpus.py`, through export's own gate (`checked_decisions`, `bound_annotations` in
`pipeline.py`); only a person's approval (`state` approved, fresh binding) makes a handwriting
record, and printed DI text never includes handwritten or annotated words. It needs one grant
per service (the Cohere one accepts global processing), reads `IndexSettings` from the
environment in `config.py`, groups embeddings and uploads to each documented limit (the
limits live in `IndexSettings` with their links), retries only a 429, saves each group's
vectors as soon as it answers, and deletes stale records only on the analysed pages. The
repeated-word check (`repeats.py`) runs in code, once, after every selected page is analyzed:
it only adds a reason and alternatives, never changes text, and only offers a spelling both
readings agree on in another item. Never pass its result, or one reading, to a model request.
Page-type profiles live in `layout.py` (offline, imported by both stages): a table of contents
is a titled DI table with a PAGE column header, and readings are placed in its cells by word
span (missed ink by the cell around its centre). A profile only adds review reasons and rows of
annotation IDs; it never changes a reading. The request context it adds is a fixed wording,
never DI text, behind `HANDWRITTEN_DOCS_PAGE_PROFILES` (on by default, on measured evidence), and is
part of the unit key; with it off the request is unchanged. Changing a rule or the wording
bumps `PROFILE_VERSION`.
The comparison page (`compare.py`, CLI stage `compare`) is offline: it reads recorded runs'
`evidence.json` and writes one HTML file, never a run. Without a label file it reports
disagreement only, never which reading is right. Filters come from
`controls.py` (`multi_select`, `text_filter` with its clear button, and their script), shared with the
reader: reuse them for any new filter.
Quality comes first for this PoC: pick the most accurate option, and report the cost as
information, not as a constraint. Change recognition defaults only on measured evidence;
the profiles' scores are in `docs/handwriting-poc.md` ("Recognition inputs measured").
Keep real PDFs, crops, review JSON and outputs in ignored `local-data/` or `artifacts/`.
Only synthetic fixtures may enter git or public CI artifacts. Automatic eligibility is
disabled until a locally supplied calibration reference exists, and still requires local
protection/cleanup inspection. Text approval never overrides a failed cleanup gate.
Formula layouts remain unchanged in this version. Changed pages must be reconstructed
without original content streams, with retained OCR rebuilt once and replaced spans omitted.

Use the project `.venv`: `.venv\Scripts\python -m pytest -q`,
`.venv\Scripts\python -m ruff check .` and
`.venv\Scripts\python -m ruff format --check .`. Resolve Python locks with
`.venv\Scripts\python scripts\lock_requirements.py --min-age-days 8` (it refreshes every pin: for a new
package, hold the present pins as constraints, since the PDF and Pydantic versions are part of saved
analyses), through
`https://packagefeedproxy.microsoft.io/pypi/simple/` only, with no age/feed bypass.

### Validation commands

```powershell
./tests/run-tests.ps1                     # names, rules, catalog, profiles; builds and lints all Bicep
./scripts/build-catalog.ps1 -Check        # the generated catalog files are current
./scripts/build-docs.ps1 -Check           # the generated doc tables are current
az bicep format --file <file>.bicep       # CI fails on unformatted Bicep
./scripts/preflight.ps1                   # read-only checks; the preview runs no azd hooks
azd provision --preview -e <environment>  # what would change in Azure; changes nothing
```

CI runs the first four in the **Infrastructure validation** job of `.github/workflows/ci.yml`,
with a JSON parse and a PowerShell syntax check, next to **Workflow lint**; **CI result** sums
them up, and `pr-rules.yml` checks the PR itself (`docs/ci-cd.md`). Parse PowerShell with its
AST before running a changed script.

`pr-deployment.yml`, `pr-deployment-full.yml` and `pr-deployment-cleanup.yml` deploy pull
requests into throwaway environments through the reusable `deploy-environment.yml`, and stay
skipped until the `PR_DEPLOYMENT_ENABLED` repository variable is `true`; see
`docs/ci-deployment.md`. Their identifiers are secrets, masked first with
`.github/actions/mask-values`, and they publish only the what-if counts. Keep
`$CiInfrastructurePaths` in `scripts/ci-environments.ps1` and the `paths` filter of
`pr-deployment-full.yml` in step.

### Local tenant and subscription files (always)

`infra/core/tenant-codes.json` and `docs/targets.md` name real tenants and subscriptions. They
are gitignored, created from their committed `.example` files by
`scripts/init-local-files.ps1`, and never committed. Put only fictitious values in the
examples. The deployment workflows write a one-tenant catalog on the runner from the
`AZURE_TENANT_ID` and `CI_TENANT_CODE` repository secrets.

### Azure deployment

These standards adapt the
[Awesome Copilot Azure Developer CLI](https://github.com/github/awesome-copilot/tree/main/skills/azure-developer-cli)
and [security and OWASP](https://github.com/github/awesome-copilot/blob/main/instructions/security-and-owasp.instructions.md)
guidance.
- Use `azd` as the deployment orchestrator. Model deployable services in the root
  `azure.yaml`, keep IaC under `infra/`, and default to modular Bicep unless the project
  explicitly chooses Terraform. Do not replace an established IaC provider or hosting service
  without an architecture decision.
- Before any cloud-changing command, verify the `azd` environment, subscription, tenant,
  region and scope. Run the application checks, IaC validation, `azd package` and
  `azd provision --preview -e <environment>` before `azd up -e <environment>`. Use separate
  `azd provision` and `azd deploy` phases when review, approval or troubleshooting needs it.
- Keep environment-specific values parameterized. Commit only the approved
  `.azure/deployment-plan.md`; never commit `azd` environment state, `.env` files,
  credentials, Terraform state or generated deployment output. Use `azd env set` and
  `azd env set-secret` rather than editing environment files.
- After a deployment, verify resource state and smoke-test every returned endpoint.
- Follow the gated lifecycle: `azure-prepare` updates the plan and IaC, `azure-validate`
  proves policy, quota, syntax, dependencies and the preview, and `azure-deploy` changes Azure
  only after explicit approval. Do not collapse these phases.
- Preserve the `core`, `private` and `full` profiles and validate expert overrides.
  Full-profile Entra VM login depends on NAT. An air-gapped override must set both
  `natGateway` and `entraLogin` to `false`.

### Security

- Treat security defects as blocking. Review against the current OWASP Top 10 and validate
  untrusted data at every trust boundary. Use parameterized queries, context-appropriate
  output encoding, explicit authentication and authorization, secure defaults, and allowlists
  where practical.
- Prefer managed identity with least-privilege RBAC for Azure workloads, workload identity
  federation (OIDC) for CI/CD, and Key Vault references when a secret is unavoidable.
- Use platform cryptography and established security libraries; never implement custom
  cryptographic algorithms. Keep dependencies minimal, locked, and checked for known
  vulnerabilities. Do not expose verbose errors, stack traces or sensitive data to clients.

### Architecture and code quality

- Preserve separation of concerns, high cohesion, loose coupling and dependency inversion.
  Business policy must not depend on UI, transport, persistence or cloud details. Follow the
  established patterns before introducing new abstractions.
- Prefer the simplest design that fully meets the requirement. Keep functions and classes
  focused, remove meaningful duplication, make contracts and invariants explicit, and avoid
  speculative layers, generic frameworks and service locators.
- Keep public contracts backward compatible unless a breaking change is intentional and
  documented.
- Review dependency direction, security boundaries, error handling, resource cleanup,
  concurrency, performance-sensitive data access, and tests for critical paths.

### Plan quality before implementation or cloud changes

1. Clarify material ambiguity; do not guess about scope, identity, exposure, data
   sensitivity, recovery, region, budget or destructive action.
2. List assumptions and challenge their security, cost, operability, policy, quota,
   licensing and failure-mode consequences.
3. Get an independent review from another reviewer or agent when the client supports it, and
   record the findings and what was done about each in the plan.
4. Without an independent review, use this checklist and record the result: trust
   boundaries; public surfaces; least privilege; secret lifecycle; dependencies;
   rollback and recovery; observability; recurring and idle cost; quota and policy;
   licensing; destructive cleanup; validation evidence.
5. Keep unresolved material risks visible, and stop before an irreversible or cloud-changing
   action when they prevent safe execution.
