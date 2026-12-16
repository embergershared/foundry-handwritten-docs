# 0002: Knowledge search with Azure AI Search, multimodal vectors and a Foundry hosted agent

- **Date:** 2026-12-13
- **Status:** proposed; partly replaced by [0003](0003-side-by-side-reader.md) (approved-only index, approval per call for the running reader only, local page, preview API)
- **Issue:** #46 (phase 1: #47)

## Overview

| Choice | Decision |
|---|---|
| What is indexed | Approved readings only (export's approval and stale-review checks); printed DI text tagged as not reviewed |
| How it gets there | Pushed from the workstation; no indexer, Blob Storage or skillset |
| Vectors | Text: `text-embedding-3-large`, regional Standard, which Search vectorizes questions with natively. Crop images: `Cohere-Embed-V5-Pro`, Global Standard |
| Search service | Basic, keys disabled, system identity, inside a network security perimeter (enforced) |
| Who asks questions | A Foundry hosted agent with a Foundry IQ knowledge base, plus a local 127.0.0.1 page that calls it |
| Idle cost | Search Basic: USD 0.101 per hour in East US 2 (public retail price, 2026-12-13), about USD 74 a month; embeddings and agent runs are billed per use |

## Findings

- The PoC already reads the handwriting better than a generic OCR skill could: the Search
  Document Layout skill would re-read the PDF and miss most of it. So records come from the PoC's
  own approved readings, pushed with their crops.
- Azure Vision multimodal embeddings are **not offered in East US 2** and Image Analysis 4.0
  **shuts down on 2028-09-25**. In East US 2 the multimodal embedding models are Cohere's
  (`embed-v-4-0`, `Cohere-Embed-V5-Fast`, `Cohere-Embed-V5-Pro`), all **Global Standard only**
  (checked with a read-only `az cognitiveservices model list` on 2026-12-13).
- Non-OpenAI Foundry Models need **Cognitive Services User** at account scope for Entra
  inference; Cognitive Services OpenAI User covers OpenAI models only.
- A Foundry agent calling a knowledge base's MCP endpoint is admitted **neither by an IP rule nor
  by the trusted-services exception** on Search. The documented options are private connectivity
  or a network security perimeter with an inbound rule for the agent's subscription.
- A knowledge base (and a vectorizer for query-time vectors) calls Foundry with the Search
  service's identity.
- Search vectorizes questions natively only for Azure OpenAI embedding models (out of preview)
  and, in preview, Cohere embed v3 and v4 from the Foundry catalog (serverless only); **no native
  vectorizer exists for Cohere Embed V5**. `text-embedding-3-large` version 1 is offered regionally
  (Standard) in East US 2, with quota available (checked 2026-12-13).

## Warnings

- **Data processing:** page crops sent to the multimodal embedding deployment, and the question
  text the local page embeds to search them, may be processed in any Azure region (Global
  Standard). Approved text is embedded by the regional text model; the vision deployment stays
  regional.
- **Foundry bypass:** Foundry's firewall changes from bypass `None` to `AzureServices` when
  knowledge search is on, so trusted Azure services (not only Search) pass its network layer;
  RBAC still applies. Only the Search identity gets a role.
- **Perimeter subscription rule:** it admits network traffic from any managed identity in the
  subscription; RBAC on Search still gates every call.
- **Preview parts:** Foundry IQ knowledge bases, the knowledge-base MCP endpoint
  (`2026-11-01-preview`), toolboxes and parts of hosted agents are preview. Not verified yet:
  whether the hosted agent's own model calls pass Foundry's IP firewall with the bypass on.
  This is checked on the first approved deployment (phase 3), with no document content.
- `Cohere-Embed-V5-Pro` version 1 lists retirement on 2027-08-10; reassess by 2027-07-01.
- **Two vector spaces:** the knowledge base searches the text vectors only. Image vectors serve the
  local page, which embeds the question with Cohere V5 itself; the agent never searches crops by
  similarity.
- `text-embedding-3-large` version 1 lists retirement on 2028-02-09.
- **Cohere route not verified live:** Microsoft Learn documents Cohere Embed V5 on Foundry only
  through an alpha client. The index stage (phase 2) calls Cohere's v2 embed API on the account's
  `/providers/cohere` path with `httpx`, with Cohere's own limits (96 inputs, 20 MB) as settings;
  the first approved run checks the route and the answer shape.
- **What "approved" means for the index:** a person's explicit approval with a binding that
  still matches (phase 2). Export's calibrated automatic path does not count.
- **Agent identity:** which identity the hosted agent uses to call the knowledge base (the project's
  system identity or the agent's own identity, as the hosted-agent quickstart does) decides who gets
  Search Index Data Reader; phase 3 settles it before any grant is added.

## Details

### Context

The customer brief promises that handwritten values become findable, each tied to its document,
page, cell and position, and that no value is changed or invented without a person seeing it.
The PoC produces reviewed readings and crops but no index. The project picks the most accurate
option and reports cost as information.

### Options

| Area | Option | For | Against |
|---|---|---|---|
| Ingestion | Push approved records from the workstation | Uses the PoC's readings and approval gate; no Storage | Index code to maintain |
| | Indexer + Blob + Layout skill + GenAI Prompt skill | Managed pipeline | Re-OCRs the scan, ignores reviews, adds Storage and service-to-service paths |
| Vectors | `text-embedding-3-large` (text, regional) + Cohere Embed V5 Pro (crops, Global Standard) | Native, GA query vectorizer for the knowledge base; image search kept; text stays regional | Two deployments, two vector spaces |
| | Cohere Embed V5 Pro for text and crops | One vector space; most accurate on offer | No native vectorizer: the knowledge base could not run vector queries |
| | Cohere `embed-v-4-0` for text and crops | One space; catalog vectorizer | Vectorizer is preview and documented for serverless deployments only |
| | Cohere V5 behind a hosted custom Web API vectorizer | One space | Code and hosting to run and secure |
| | Azure Vision in a second region | Regional | Deprecated (2028-09-25), second account and firewall |
| | Text vectors only (`text-embedding-3-large`, regional) | Regional | No image search |
| | GPT-4.1 image verbalization | Rich descriptions | Model-written, unreviewed text in the index |
| Question answering | Foundry hosted agent + knowledge base | Managed retrieval, conversations, Foundry portal | Preview parts; network changes below |
| | CLI `ask` stage | Fully local control | Not what was asked |
| Agent → Search network | Perimeter around Search; Foundry trusted-services bypass | Smallest change that the docs support | Bypass widens Foundry's network layer |
| | Perimeter around Search and Foundry | No bypass | Foundry perimeter support is preview |
| | Private networking | Production-like | VNet, private endpoints, agent network setup; much more infrastructure |

### Decision

Push approved records with `text-embedding-3-large` text vectors and Cohere Embed V5 Pro crop vectors
(the index's text vector field gets the native Azure OpenAI vectorizer) to a Basic Azure AI Search
service inside an enforced network security perimeter, and answer questions with a Foundry hosted
agent that uses a Foundry IQ knowledge base over that index; a local page calls the agent and shows
the crops. The agent grounds on indexed text; crops are shown to the person, never re-read by a model
to state a value.

### Consequences

- New opt-in feature `aiSearch` (needs `aiFoundry`): Search, the perimeter, the two embedding
  deployments, Foundry bypass `AzureServices`, Cognitive Services User for operators (they call
  the Cohere deployment) and Cognitive Services OpenAI User for the Search identity on the Foundry
  account (it calls only OpenAI models: the text vectorizer and the knowledge base's chat model;
  least privilege, as the vectorizer docs advise), and Search Service Contributor plus Search Index
  Data Contributor for operators. Profile defaults are unchanged.
- Phase 3 adds the knowledge source, knowledge base, toolbox connection, container registry,
  hosted agent and the agent identity's Search Index Data Reader grant; phase 4 the local page.
- Retrieval never feeds text back into recognition requests or readings.
- Every live call (indexing, embeddings, agent) needs its own approval-file grant, as recognition does.

### References

- [Vectorizers in Azure AI Search](https://learn.microsoft.com/azure/search/vector-search-how-to-configure-vectorizer)
- [Network security for agentic retrieval](https://learn.microsoft.com/azure/search/agentic-retrieval-network-security)
- [Connect a knowledge base to Foundry Agent Service](https://learn.microsoft.com/azure/foundry/agents/how-to/foundry-iq-connect)
- [Hosted agent with a knowledge base and a toolbox](https://learn.microsoft.com/azure/foundry/agents/quickstarts/quickstart-foundry-iq-hosted-agent)
- [Search in a network security perimeter](https://learn.microsoft.com/azure/search/search-security-network-security-perimeter)
- [Keyless authentication for Foundry Models](https://learn.microsoft.com/azure/foundry/foundry-models/how-to/configure-entra-id)
- [Image Analysis region availability and retirement](https://learn.microsoft.com/azure/ai-services/computer-vision/overview-image-analysis)
- [Migration options for image embeddings](https://learn.microsoft.com/azure/ai-services/computer-vision/migration-options)
