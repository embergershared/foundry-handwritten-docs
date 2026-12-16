# Handwriting PoC: Azure recognition resources

The local CLI stages remain offline-only. These deployment assets prepare recognition
resources for the separate, opt-in
[live recognition stage](handwriting-poc.md#live-recognition-opt-in), which reads this
environment's `AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT` output and the default vision model's
`AZURE_VISION_COMPARE_OPENAI_ENDPOINT` and `AZURE_VISION_GPT62_SOL_DEPLOYMENT` outputs. Provisioning them does **not** authorize uploading a
document, running inference or claiming recognition quality: every run needs its own
approval file. See [the deployment contract](../.azure/deployment-plan.md).

## Minimal composition

Use the existing subscription-scope azd/Bicep entry point. The `core` profile still
defaults to one resource group and monitoring only. Explicit `aiFoundry` and
`documentIntelligence` feature overrides add:

| Resource | Configuration |
|---|---|
| Foundry | AIServices S0, project, system identities, disabled key authentication |
| Default vision deployment (#29) | GPT-6.2 Sol `2026-11-17` in a second Foundry account in `AZURE_VISION_COMPARISON_LOCATION`, US Data Zone Standard, 200 capacity units |
| Earlier vision deployment | GPT-4.1 `2025-04-14` in the main account, regional Standard, 50 capacity units / 50,000 TPM |
| Comparison deployments (opt-in, #29) | GPT-6 Astra and GPT-6.1 Sol in the main account; GPT-6.2 Astra in the second account; US Data Zone Standard, 200 capacity units each |
| Document Intelligence | Single-service FormRecognizer S0, custom subdomain, Entra-only |
| Operator RBAC | Account-scoped OpenAI User, project-scoped Azure AI User, DI-scoped Cognitive Services User |
| Diagnostics | `AllMetrics` only to this environment's existing Log Analytics workspace |

Everything belongs to the **same dedicated environment resource group**. No hosting,
storage, queues, Key Vault, Bastion, NAT or VMs are needed. Search comes only with the
separate [knowledge search opt-in](#knowledge-search-opt-in). Do not initialize
another template over this repository. Existing private/full profiles are unchanged;
membership in the module catalog never enables a service.

## Explicit network exception

AI public access defaults to Disabled. The current composition has no AI private
endpoints, so opting in requires separate approval for `Enabled` and exactly one
canonical workstation public IPv4. Both service ACLs default Deny. Foundry explicitly
sets bypass None; FormRecognizer does not support trusted-service bypass and rejects
even a `bypass: None` property, so the DI module deliberately omits that property.
An empty IP never permits all networks. Preflight rejects CIDRs, IPv6, loopback and
private addresses. Validate the actual egress path; a VPN/proxy/IP change or IPv6
mismatch must fail closed, not trigger an unrestricted fallback.

A corporate VPN can route the workstation through several rotating public IPs, so the
single allowed IPv4 stops matching and every call returns HTTP 403 `Access denied due to
Virtual Network/Firewall rules`. The Global Secure Access client does the same even with no
VPN connected: its forwarding profile captures `openai.azure.com` and
`cognitiveservices.azure.com`, while ordinary sites (and so a "what is my IP" check) still
go out directly. Work with both off, check the egress IPv4 still matches the allowlist, and
run a read-only model listing before any live call. Do not
answer a 403 by adding VPN egress ranges or opening the firewall.

The existing core Azure Monitor endpoints stay public and Entra-authenticated; they
cannot use the AI account IP rules. Do not enable audit/request/response logging,
prompt/completion telemetry or document content. A subscription governance policy may
add its own diagnostic setting (for example `allLogs` to a central workspace); leave it in
place and check what it captures before processing documents. Keep target IDs, resource names,
endpoint hostnames, firewall addresses, deployment logs and ARM outputs in ignored
local state, not public workflow logs or this repository. Public CI tests use only
synthetic configuration and never deploy this workload.

## Local configuration

First approve a concrete plan, target subscription/tenant/region and network choice.
Use a new environment; confirm the computed RG does not already exist. Never switch
the global Azure CLI subscription implicitly. Exact target values stay in ignored
`.azure/` state; tenant naming entries stay in ignored `infra/core/tenant-codes.json`.

**PowerShell (workstation)**, after selecting the isolated azd environment:

```powershell
Set-Location 'C:\path\to\foundry-handwritten-docs'
azd env set DEPLOYMENT_PROFILE core
azd env set AZURE_FEATURE_OVERRIDES_JSON '{"aiFoundry":true,"documentIntelligence":true}'
azd env set AZURE_AI_PUBLIC_NETWORK_ACCESS Enabled
# Supply these locally; never commit them or dump the complete environment.
$approvedIpv4 = Read-Host 'Approved workstation public IPv4'
$operatorId = Read-Host 'Approved Entra operator object ID'
azd env set AZURE_AI_ALLOWED_CLIENT_IPV4 $approvedIpv4
azd env set AZURE_OPERATOR_PRINCIPAL_IDS $operatorId
azd env set AZURE_VISION_DEPLOYMENT handwriting-vision
azd env set AZURE_VISION_MODEL gpt-4.1
azd env set AZURE_VISION_MODEL_VERSION 2025-04-14
azd env set AZURE_VISION_CAPACITY 50
```

Capacity is a rate limit (1,000 tokens per minute per unit), not a reservation: the price
per token is the same at any capacity. A single real page can need about 10,000 image tokens
in one request (the page overview plus a few large handwriting crops at high detail), so
capacity 10 rejects it with HTTP 429 every time; 50 leaves room for one dense page and its
answer.

The existing preprovision hook encodes feature overrides and seeds naming/tags.
AI operators must be explicit, including in core; do not silently discover or grant
roles to arbitrary directory users. Preflight does not check model availability or
quota (#59): a check of free units fails a re-provision, because an existing deployment
already holds its own units. ARM reports a real shortfall when the deployment runs, and
nothing substitutes another deployment type or requests a quota increase.

## Vision model comparison

The owner decided on 2026-12-12 that accuracy comes first for the vision model: compare the
strongest vision models Foundry offers now, whatever their region or deployment type. None
of them is offered as regional Standard in East US 2. The comparison is a separate opt-in,
`AZURE_VISION_COMPARISON=true` (default `false`), except for GPT-6.2 Sol: measured the most
accurate, it is the default vision model since #29 and deploys whenever Foundry does. All of
them deploy as
`AZURE_VISION_COMPARISON_SKU` (`DataZoneStandard`, the default: prompts may be processed
anywhere in the US data zone, data at rest stays in the account's region; `GlobalStandard`
is the only other value). GPT-6 Astra and GPT-6.1 Sol go into the main account; GPT-6.2
Astra and Sol are not offered in East US 2, so a second Foundry account (Bicep module
`ai-foundry-compare`, a name kept from the comparison so nothing is replaced) is composed in
`AZURE_VISION_COMPARISON_LOCATION` (default `eastus`) with the same module: keys disabled, no
network bypass, the same single-IPv4 firewall, the same operators' roles and metrics only.
Each GPT-6 deployment gets `AZURE_VISION_COMPARISON_CAPACITY` units (default 200): a
reasoning request is estimated at about 5,100 tokens, prompt plus its 4,000-token cap, so 30
requests a minute need about 153,000 tokens a minute. Each model is pinned to its version and
deployment type, and nothing is substituted. The pinned GPT-4.1
deployment stays in the main account, one setting away
(`HANDWRITTEN_DOCS_VISION_MODEL=gpt-4.1`).

Anthropic's models in Foundry are a planned follow-up for the same comparison; they are not
available in the subscription used for this PoC, so none is composed here.

Default environment values match the Bicep parameters. Model name/version/capacity
are configurable but need the model offered and not retired in its region, and the
plan's approval; model version `latest` is forbidden. GPT-4.1, the earlier default, has an
advertised retirement on 2027-04-14; reassess by 2027-03-01. No automatic upgrade.

## Knowledge search opt-in

The `aiSearch` feature override (it needs `aiFoundry`) prepares the resources of the knowledge
search work (#46, [ADR 0002](decisions/0002-knowledge-search.md)): approved readings and their crops
in an Azure AI Search index, answered by a Foundry hosted agent. It changes nothing else.

[ADR 0003](decisions/0003-side-by-side-reader.md) changes two points, in phase 6 of the side-by-side
reader (#70): all text is indexed, marked as reviewed or not, and the perimeter gets an outbound rule
for the Foundry hosts Search calls. Without that rule, Search's own calls to the text embedding deployment
are expected to be refused; this has not been tested.

| Resource | Configuration |
|---|---|
| Azure AI Search | Basic, keys disabled, system identity, bypass `None`, semantic ranker `free` |
| Network security perimeter | Enforced; inbound rules for the approved workstation IPv4 `/32` and for this subscription (the hosted agent) |
| Text embedding deployment | `text-embedding-3-large` version `1`, regional Standard, capacity 50; Search vectorizes questions with it |
| Image embedding deployment | `Cohere-Embed-V5-Pro` version `1`, **Global Standard**, capacity 100; crop images only |
| Foundry firewall | Bypass `AzureServices` (Search calls the deployments with its identity); still one workstation IPv4 |
| RBAC | Operators: Search Service Contributor, Search Index Data Contributor, and Cognitive Services User on the Foundry account. Search identity: Cognitive Services OpenAI User on the Foundry account |

Two exceptions to the regional, no-bypass posture above, both recorded in the ADR:
- **Global processing:** the multimodal embedding model is offered only as Global Standard, so
  crops (and the question text the local page embeds to search them) may be processed in any Azure
  region; approved text goes to the regional text model. Azure Vision multimodal
  embeddings are not offered in East US 2 and shut down on 2028-09-25.
- **Agent network path:** a hosted agent reaches Search only through the perimeter's subscription
  rule (an IP rule or the trusted-services exception does not admit it). The rule admits any managed
  identity of the subscription at the network layer; RBAC still decides.

**PowerShell (workstation)**, after the recognition settings above:

```powershell
azd env set AZURE_FEATURE_OVERRIDES_JSON '{"aiFoundry":true,"documentIntelligence":true,"aiSearch":true}'
azd env set AZURE_EMBEDDING_DEPLOYMENT knowledge-embedding
azd env set AZURE_EMBEDDING_MODEL Cohere-Embed-V5-Pro
azd env set AZURE_EMBEDDING_MODEL_VERSION 1
azd env set AZURE_EMBEDDING_CAPACITY 100
azd env set AZURE_TEXT_EMBEDDING_DEPLOYMENT knowledge-text-embedding
azd env set AZURE_TEXT_EMBEDDING_MODEL text-embedding-3-large
azd env set AZURE_TEXT_EMBEDDING_MODEL_VERSION 1
azd env set AZURE_TEXT_EMBEDDING_CAPACITY 50
azd env set AZURE_SEARCH_SKU basic
azd env set AZURE_SEARCH_LOCATION eastus
```

`AZURE_SEARCH_LOCATION` places the Search service and its perimeter (#60); empty means the main
region. East US 2 had no capacity for new Search services on 2026-12-13, so the handwriting-poc
environment uses `eastus`. The embedding deployments stay in the main Foundry account; Search
reaches them across regions.

Search Basic bills about USD 0.101 an hour in East US 2 even when idle (public retail price,
2026-12-13); check the current price before provisioning. Provisioning still needs explicit
approval, and indexing or running the agent needs its own approval file.

## Validation and deployment

Follow `azure-prepare` -> `azure-validate` -> `azure-deploy`, not an ad-hoc resource
creation script. Parse changed PowerShell before execution. Run the existing full
infrastructure suite, catalog/docs checks, Bicep build/lint, Python regression checks,
packaging and a target-specific `azd provision --preview` before provisioning.
Review policy, permission to write scoped role assignments, provider registration,
regional quota, names, capacity, selected environment and proposed RG boundaries.
Capture real-target output privately and inspect it before publishing any summary.

After provisioning, verify actual states, the pinned regional model, disabled keys,
both default-deny single-IP ACLs with no bypass (Foundry: `AzureServices` with the knowledge search opt-in), the three intended RBAC scopes (plus the knowledge search grants when it is on) and metrics-only
diagnostics. Use authenticated, read-only model-list/metadata endpoints to check
access; **do not** submit document bytes, prompts or images for a smoke test.
Outputs expose DI/OpenAI/project endpoints and model/deployment metadata, never keys.

S0 DI is metered per page and Standard inference per token. No reserved model
capacity or hosted compute is selected. Monitoring ingestion may incur charges;
the daily ingestion cap is **not** a spending cap. Check current prices before a
separately approved data pilot. A partially failed deployment is not success;
retain evidence and review recovery. Deletion, purge or replacement needs separate
authorization; never invoke `azd down` as an automatic failure handler.

## Microsoft references

- [Document Intelligence authentication and Studio prerequisites](https://learn.microsoft.com/azure/ai-services/document-intelligence/quickstarts/get-started-studio)
- [Disable local authentication](https://learn.microsoft.com/azure/ai-services/disable-local-auth)
- [Azure AI virtual networks and firewalls](https://learn.microsoft.com/azure/ai-services/cognitive-services-virtual-networks)
- [Azure OpenAI deployment types](https://learn.microsoft.com/azure/ai-foundry/openai/how-to/deployment-types)
