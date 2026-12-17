# 0003: A side-by-side reader, local first, over all the text read

- **Date:** 2026-12-15
- **Status:** accepted by the owner, 2026-12-15
- **Issue:** #64 (phase 1: #65)

## Overview

The reader is one web tool: the scan and an editable typed copy of each page side by side, saved
corrections, search, and a chat whose citations open the cited spot.

**Decided by the owner, 2026-12-15**

| Topic | Decision |
|---|---|
| Where it runs | A local page (127.0.0.1) first; Azure is the last phase (#74) |
| What is searchable | All text, marked *reviewed* or *AI reading, not reviewed* |
| What a save means | Corrected **and** approved by that person |
| Chat | The Foundry hosted agent (#50), not direct calls to Search |
| Text side | A typed copy of the page, each line where it sits on the scan |
| First content | A section of 20 to 40 consecutive pages, then the whole document |

**Technical choices, accepted by the owner on 2026-12-15**

| Topic | Choice | Built in |
|---|---|---|
| Web stack | Starlette and uvicorn, with plain HTML, CSS and JavaScript; no front-end build | #68 |
| Store | One JSON file per page with a version number, plus an append-only history | #66, #69 |
| Authorization of a running app | One standing approval file, per service and document, with an end date | #70, #71 |
| Life of a saved text | It follows the source PDF and the place on the page, not the run that read it | #69 |
| Search to Foundry | An outbound rule on Search's perimeter for the Foundry hosts Search is set up to call | #70 |

It replaces these parts of [ADR 0002](0002-knowledge-search.md): the approved-only index, the
approval for each single call (for the running reader's own calls only), the local page of #51, and
the preview API where the generally available one covers the need. The hosted agent, the two embedding
models, the push from the workstation, and a separate approval for recognition, first indexing and
deployments stay.

## Findings

- **Approved-only search would be almost empty.** The seven pages read so far hold 594 review items,
  about 85 a page, nearly all flagged. Both readings agree on 304 of them (51%).
- **The review items cover the page.** On those pages every word Document Intelligence read is inside
  a review item, so they can be assembled into the text of the whole page.
- **Today an approval dies with its run.** Its binding includes the digest of the whole analysis,
  which includes the library versions: a package upgrade makes every approval stale. Annotation IDs
  also come from the run's proposals, so they can change between runs. `--refresh-bindings` resets
  **every** decision to pending, which rules out saving one line at a time.
- **Today's approval file does not fit a running app.** It names one PDF, its pages and an endpoint,
  for one command. The reader embeds text at each save, and a chat question belongs to no page.
- **Search's perimeter has no outbound rule.** Microsoft documents that a vectorizer or a knowledge
  base in an enforced perimeter reaches a Foundry account outside it only through an outbound rule
  on the account's host name; inside the same perimeter, calls with a managed identity need no rule.
- **The knowledge base API is generally available** (REST `2026-10-01`): planning, answers with
  citations, several turns. Its chat models are GPT-5.x; GPT-4.1 is deprecated there and preview
  only, and GPT-6.2 Sol is not listed. The index needs a semantic configuration.
- **Package cost:** Starlette and uvicorn add three packages to the lock (with `click`); FastAPI adds
  six (dry run against the approved feed, 2026-12-15).

## Warnings

- **Unreviewed text can be wrong.** Every result, passage and answer shows its status, a "reviewed
  only" filter exists, and the scan is one click away. An unreviewed reading never counts as
  approved, for export or anything else.
- **Nothing here is built yet.** Until the phase in the table above is merged, the code keeps its
  present rules: approved readings only in the index, one approval file per live command, and a
  refresh that resets every decision.
- **Document text goes to chat models.** Retrieved passages, reviewed or not, and the questions are
  sent to the knowledge base's planning model and the agent's model. #50 names both models, their
  region and where they process data, and the document's owner accepts that before real use.
- **The outbound rule is documented, not tested.** It is checked on synthetic content in #70.
- **The agent path is not proven:** whether the agent receives enough detail to cite exact lines,
  whether a question can be limited to given documents, and which identity reaches Search. #50 checks
  them before the chat is built (#71).
- **A local name is not a proof of identity.** On the workstation the reviewer's name comes from a
  setting or the Azure sign-in, and the files can be edited by hand. Signed-in users come with #74.
- **Company logging.** A governance policy sends AI account logs to a central workspace. The records
  of the synthetic recognition runs held metadata only; agent conversations have not been checked.
  They must be, with the policy's owners, before any real question is asked.

## Details

### Context

Pages are read, checked and can be indexed, but only through command lines and JSON files on one
workstation. The need is a tool where someone looks for a piece of information, finds it, compares
the typed text with the original, and corrects it in place. Each correction also feeds the learning
engine (#34, #32).

### Options

| Area | Option | For | Against |
|---|---|---|---|
| Web stack | **Starlette and uvicorn, plain JavaScript** | Three new packages; Pydantic, already used, validates requests; nothing to compile | Routes and error answers are written by hand |
| | FastAPI | Validation and API pages built in | Six packages for a handful of routes; the API pages are not needed |
| | React or Blazor front end | Rich components | A second toolchain, feed and lock for one page |
| | Streamlit or Gradio | Fast to start | Synchronized scrolling, text at its place and line editing fight the framework |
| Store | **One JSON file per page, plus a history** | Readable, easy to back up, no schema; maps to one blob per page with an ETag in #74 | No queries across pages: Search does that |
| | SQLite | Transactions and queries | A schema to migrate, and a file database does not fit Blob Storage or several app replicas |
| | Cosmos DB or Azure SQL | Managed, several users | Cloud from day one, against the local-first decision |
| Text side | **Typed copy, lines at their place** (owner) | The eye finds the same spot on both sides | Dense pages can get cramped; shown on the first section before the next phases |
| | List of lines next to their crops | Simple, always legible | Loses the page |
| Chat | **Foundry hosted agent** (owner) | Managed conversations, Foundry portal, room for more tools | Preview parts, one more identity and network path |
| | The app calls the knowledge base itself | Fewer parts; documented citation fields | Conversations to manage in the app; fallback for citations in #50 |
| Authorization | **Standing approval with an end date** | One explicit yes, limited in scope and time; no approval at each click | Live calls happen without asking each time |
| | One approval file per call, as today | Strictest | Unusable for an app that calls at every save and question |
| | No approval in the app | Simplest | Drops the rule that document content leaves only with permission |
| Search to Foundry | **Outbound rule for the Foundry host** | Changes Search's perimeter only; Foundry keeps its firewall and its callers are not touched | Foundry keeps the `AzureServices` bypass that lets Search in |
| | Foundry in the same perimeter | No outbound rule, no bypass; generally available for this account kind | Enforced rules replace Foundry's firewall for every caller: recognition, embeddings, the agent. Whether one perimeter takes accounts from two regions was not confirmed |
| | Private endpoints | Strongest isolation | A virtual network and agent network setup; nothing here needs it yet |

### Web application

- It is its own entry point in `src/handwritten_docs/`. `cli.py` stays offline and never imports it.
- It listens on 127.0.0.1 only. It checks the `Host` header, accepts changes only from its own pages,
  limits request sizes, and sends a content security policy that allows no outside script.
- Document text, readings and agent answers are data: always escaped, never run or obeyed.
- Reading and editing work offline. Search and chat are added on top and can be off.
- Logs never hold document text, questions, answers or names.

### Document store

One folder per document under the ignored `local-data/`: the title and page list, one image and one
JSON file per page, and one history file per page.

- Each line has a lasting ID, its box, its current text and status, both readings, the alternatives
  and the reasons it was flagged.
- A save names the version it was made from. An older version is refused and the newer text shown;
  saves are never merged silently.
- The history is append-only: text before and after, who, when, what was done. An undo is a new
  entry. The history entry is written first and the page file is then replaced atomically, so a save
  cut short can be completed from the history and is never lost.
- A backup command copies the store and checks the copy; its restore is tested (#69).
- In Azure (#74) a page becomes a blob: the version check becomes an ETag condition.

### What a save means, and how long it lasts

A save sets the line to *reviewed*, with the person's name and the time. It approves the **text
only**. Numbers are always confirmed one by one.

| Change since the save | The saved text |
|---|---|
| Another run, model, prompt, setting or library version | Stays approved, and is applied again to the new run |
| The new run reads that line differently | Stays approved; the new reading is kept as an alternative |
| The line can't be matched to one place on the page | Is listed for a person to place; never dropped, never guessed |
| Another source PDF (its SHA-256 differs) | Does not apply |

**Same place** means the same PDF, the same page, and one line of the new run whose box matches the
saved box, one to one. Two candidates, or none, is not a match. The overlap required is a setting:
0.7, measured in #69 on runs of the same pages.

This changes the documented rule that any change makes an approval stale, **for text only**. Export
keeps its full gate: `review.json` is produced from the saves with bindings computed on the current
run, and with `cleanup_reviewed` always false. No ink is removed until a person has inspected the
cleanup on that run: export already leaves an approved line "pending" without it (`eligibility` in
`export.py`). #69 adds the test that a save alone never replaces anything.

### Standing approval

One file in the ignored `local-data/`, written by the document's owner or with their permission, with
one entry per service. An entry holds the exact endpoint, the references recorded today, an end date,
and what it covers:

| Service | Used when | Bound to |
|---|---|---|
| Text embedding | A saved edit changes a passage | Document SHA-256 and pages |
| Image embedding | A line added by hand gets a crop; accepts global processing | Document SHA-256 and pages |
| Search | Changed passages are pushed; the search box is used | Document SHA-256 and pages; queries are filtered to them |
| Agent | A chat question is asked; accepts the processing location of both chat models | The set of documents it may answer from, each by SHA-256 |

- It is checked at startup **and** before every call. Without a valid entry that service is off, the
  page says so, and reading and editing go on.
- The end date is required, at most 90 days ahead (a setting). Nothing renews it automatically.
- If the agent can't be limited to given documents (checked in #50), chat stays off unless every
  document in the index is in its entry.
- A failed call never blocks a save: the page shows that search is behind, and a retry catches up.
- It never covers recognition, the first indexing of a document or any deployment. Those keep their
  own approval, each time.

### Search

- The index holds passages with their line IDs, boxes, page, document title and status, in a new
  index with a semantic configuration (#70). Rejected lines are not indexed.
- The knowledge base uses REST `2026-10-01`. Each preview part that remains is listed in #50 with its
  reason, among them the tool through which an agent calls a knowledge base.
- Retrieval never feeds a recognition request or a reading, as before.

### Search to Foundry

Phase 6 (#70) adds one outbound rule to the perimeter in `infra/modules/ai-search`. It lists the exact
hosts Search is set up to call, built in Bicep from the Foundry account; no wildcard. A Foundry account
answers on several host names, so the rule follows the one in the vectorizer's setting. The planning
model of #50 goes in the same account if a supported model is offered there; otherwise its host is
added to the rule. Foundry's firewall, its `AzureServices` bypass and the Search identity's role do not
change.

It is checked with a question on synthetic content. If calls are still refused, the same-perimeter
option is reassessed, starting in transition mode, which logs without blocking.

### Path to Azure

#74 runs the same application on Container Apps with Microsoft Entra sign-in, the store in Blob
Storage, and managed identities. The network is decided again there: with Storage added, one
perimeter around all the services may become the simpler option.

### Consequences

- Everything read can be found from the first load, and corrections improve it one line at a time.
- A library upgrade no longer throws away a person's work.
- Two rules protect people now: text approval is durable, ink removal is not. Code and documentation
  must keep them apart.
- The app can call Azure without asking each time, inside the scope and dates of the approval.
- Still open, before #74: a "whole page checked" action, who may edit or only read, and how long
  pages, edits and questions are kept.

### References

- [Add a Search service to a network security perimeter](https://learn.microsoft.com/azure/search/search-security-network-security-perimeter#outbound-access-to-microsoft-foundry-resources)
- [Add Microsoft Foundry to a network security perimeter](https://learn.microsoft.com/azure/foundry/how-to/add-foundry-to-network-security-perimeter)
- [Network security for agentic retrieval](https://learn.microsoft.com/azure/search/agentic-retrieval-network-security)
- [Create a knowledge base](https://learn.microsoft.com/azure/search/agentic-retrieval-how-to-create-knowledge-base)
- [What is a network security perimeter?](https://learn.microsoft.com/azure/private-link/network-security-perimeter-concepts)
