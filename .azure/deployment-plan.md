# Deployment plan

This is the project's deployment contract. `azure-prepare` fills it in,
`azure-validate` records evidence against it, and `azure-deploy` changes Azure
only after the approval below is recorded. Keep it aligned with `README.md`,
`docs/`, `azure.yaml`, the hooks and the Bicep.

Status: **Provisioned and verified. Authenticated read-only data-plane requests return HTTP 200
from the approved workstation IPv4 when the Microsoft corporate VPN is off. Azure AI Search and the
two embedding deployments are provisioned; no index is on record. Only a few approved pages have
been read. Every further live run needs its own data, cost and page approval.**

## Preparation scope

Prepare the existing azd/Bicep starter for the local handwriting PoC: minimal Foundry
account/project and a pinned vision deployment, Document Intelligence, Entra-only
authentication, scoped RBAC, endpoint outputs, and existing monitoring/naming/preflight
conventions. Preserve the completed offline application. No app hosting, queues or
document storage are needed for this local workflow.

The user supplied a target subscription privately. Keep its actual identifier and
environment-specific values only in ignored local state, never in this public plan.
The user confirmed East US 2 and restricted public connectivity. Present this
concrete plan for approval before generating infrastructure.
The user subsequently requested deployment of the required resources together in one
dedicated environment resource group. This authorizes the scoped non-destructive
deployment after target decisions, plan approval and required validation; it does not
authorize document upload or unrelated services. Subsequent explicit network choices
are recorded below.

## Knowledge search extension (provisioned, no index yet)

Issue #46, decision [ADR 0002](../docs/decisions/0002-knowledge-search.md), partly replaced by
[ADR 0003](../docs/decisions/0003-side-by-side-reader.md). Status: **provisioned by 2026-12-14
(recorded in PR #61) and its resources checked read-only on 2026-12-15. No index, knowledge base or
agent is on record: the index stage has never run live and the agent is not built. Any index upload and any agent deployment need a separate explicit approval.**

| Component | Configuration |
|---|---|
| Feature override | `aiSearch` (requires `aiFoundry`); off in every profile |
| Azure AI Search | East US (`AZURE_SEARCH_LOCATION`; East US 2 had no capacity, #60), Basic, 1 replica/partition, semantic ranker `free`, keys disabled, system identity, firewall bypass `None` |
| Network security perimeter | Enforced association of Search; inbound rules: the approved workstation IPv4 `/32` and this subscription (the Foundry hosted agent's managed identity). Public access is `SecuredByPerimeter` only when AI public access is approved. No outbound rule yet: Search's own calls to Foundry need one (next section) |
| Text embedding deployment | `knowledge-text-embedding`: `text-embedding-3-large` version `1`, regional Standard, capacity 50, no automatic upgrade; the index's native Azure OpenAI vectorizer uses it for the knowledge base |
| Image embedding deployment | `knowledge-embedding`: `Cohere-Embed-V5-Pro` version `1`, **Global Standard** (only SKU offered; documented data-processing exception), capacity 100, no automatic upgrade; crop images only |
| Foundry firewall | Bypass `AzureServices` while knowledge search is on, so the Search identity can call the text embedding and chat deployments; still one workstation IPv4 |
| Roles | Operators: Search Service Contributor and Search Index Data Contributor on Search, Cognitive Services User on the Foundry account. Search identity: Cognitive Services OpenAI User on the Foundry account (OpenAI models only) |
| Outputs | `AZURE_SEARCH_ENDPOINT`, `AZURE_SEARCH_NAME`, `AZURE_AI_MODELS_ENDPOINT`, `AZURE_EMBEDDING_DEPLOYMENT`, `AZURE_EMBEDDING_MODEL`, `AZURE_EMBEDDING_MODEL_VERSION`, `AZURE_TEXT_EMBEDDING_DEPLOYMENT`, `AZURE_TEXT_EMBEDDING_MODEL`, `AZURE_TEXT_EMBEDDING_MODEL_VERSION`; no keys |
| Later phases | Knowledge source, knowledge base, toolbox connection, container registry, hosted agent and its Search Index Data Reader grant (#50); the side-by-side reader is the interface (#64, its chat #71, which replaces #51) |
| Idle cost | Search Basic USD 0.101/hour in East US, the same as East US 2 (public retail price checked 2026-12-15), about USD 74/month; embeddings and agent runs per use |

Preflight adds: `aiSearch` needs `aiFoundry`; for each embedding deployment a valid, distinct name,
pinned model version (never `latest`) and positive capacity; the `basic`/`standard` tier. Model
availability and quota are not prechecked (#59); each model keeps its one approved SKU (Global
Standard for the image model, regional Standard for the text model, never a fallback).

## Side-by-side reader (planned, nothing provisioned)

Issue #64, decision [ADR 0003](../docs/decisions/0003-side-by-side-reader.md). The reader runs on
the workstation until its last phase. Each Azure change below has its own preview and approval.

| Phase | Change in Azure |
|---|---|
| #65 to #69: decision, page text, batches, side-by-side view, editing | None |
| #70: all text searchable | One outbound rule on Search's perimeter for the exact Foundry hosts Search is set up to call, built in Bicep, no wildcard. A new index |
| #50: agent | A pinned chat deployment for the knowledge base (in the main account if a supported model is offered there), the knowledge base, the hosted agent and its read-only role on Search |
| #71 to #73: chat, learning, whole document | None expected |
| #74: Azure hosting | Container Apps, registry, managed identity, private Blob Storage, Entra sign-in. Its network is decided then |

Risks to clear, each on synthetic content first: Search's outbound path (documented, not tested), the
identity and network path of the agent, and what the governance policy's logs keep of agent
conversations.

To clean up: a second network perimeter in East US 2 has two inbound rules and no resource attached.
It was left by the failed East US 2 attempt (PR #61). It protects nothing and can be deleted, with
its own approval.

Plan review, 2026-12-15, before the decision was written. Findings and what was done: the new rules
must not be presented as current before their phase is merged (both are stated side by side); the
agent's approval can't be bound to pages (it names the set of documents); enforcing a perimeter on
Foundry would change every caller of the account (the outbound rule was chosen instead).

## Target

| Item | Value |
|---|---|
| azd environment | `handwriting-poc` (new, isolated environment) |
| Recipe | AZD (`recipe.type: azd`), existing modular Bicep |
| Tenant | Target subscription's tenant; exact ID/code remain in ignored local catalog/state |
| Subscription | User-supplied enabled subscription; exact ID and derived code remain local |
| Region | `eastus2` (`use2`), user selected |
| Deployment profile | `core`; preserve all other profile defaults |
| Feature overrides | Explicit `aiFoundry` and `documentIntelligence` opt-ins |
| Catalog modules | Existing `monitoring`, existing `ai-foundry`, new `document-intelligence` |
| Resource scope | One new dedicated environment RG, all workload resources inside it |
| Client | Existing workstation/local Python CLI; no hosted application |

### Resource and configuration inventory

| Component | Proposed configuration |
|---|---|
| Resource group | Existing subscription-scope naming/tags; fail before changes if the proposed group is not new |
| Foundry account/project | Reuse existing AIServices S0 module and project; system-assigned identities; keys disabled |
| Vision deployment | `handwriting-vision`: `gpt-4.1`, pinned `2025-04-14`, regional `Standard`, capacity 50 (50,000 TPM; raised from 10 on 2026-12-10, see below), no automatic upgrade |
| Document Intelligence | New single-service `FormRecognizer` S0 account; custom subdomain for Entra authentication; GA API `2024-11-30` used by the application |
| AI service firewalls | Public network enabled, ACL default Deny, exactly one approved workstation IPv4; Foundry bypass None, DI has no supported trusted-service bypass |
| Operator access | OpenAI User at Foundry account; Azure AI User at project; Cognitive Services User at DI account; explicit current operator only |
| Monitoring | Existing Log Analytics/Application Insights core module, 30-day retention and 1-GB/day ingestion cap; metrics-only AI diagnostics |
| Outputs | DI endpoint, OpenAI endpoint, Foundry project endpoint, deployment name/model/version; no keys, credentials or connection strings |
| Excluded | Storage, queues, hosting, Key Vault, Bastion, VMs, NAT and private endpoint infrastructure. Search is added only by the separate knowledge search opt-in below |

Names use the shared naming functions and catalog. Add the CAF document-intelligence
abbreviation/name rule to the shared catalog, not a second naming algorithm. Keep
actual names/endpoints/IDs/IPs only in ignored azd state and private execution evidence.
Any local tenant-catalog addition is ignored and must preserve existing entries.

### Implementation steps

1. Extend the existing Foundry module with deny-by-default ACLs, narrowly scoped
   operator roles and metrics-only diagnostics; add a matching DI catalog module.
2. Wire both as default-off feature overrides in subscription composition, azd
   parameters, hooks and preflight; preserve core/private/full behavior without opt-in.
3. Validate IPv4, required operators, provider registration and pinned model
   version/capacity settings before provisioning; model quota is not prechecked (#59). Reject empty
   or unrestricted public allowlists. Keep target-bearing output in private local logs.
4. Update docs/catalog/generated tables using the existing generators and add synthetic
   Bicep/preflight regression tests. Run local application and infrastructure checks.
5. Configure the isolated azd environment using explicit target/region and ignored
   state. Run package, ARM validation/policy/permission checks and azd what-if preview.
   Stop if resources outside the dedicated scope would change.
6. Invoke azure-validate, then azure-deploy. Provision only the reviewed environment.
   Verify actual resource states, model readiness, ACLs, auth, role assignments and
   authenticated read-only endpoints without inference or document submission.

## Decisions

Record each decision with its date, who approved it, and the alternatives and
consequences considered. A later decision supersedes an earlier one explicitly;
do not rewrite history.

- 2026-10-29, user: deploy the required resources together in one dedicated RG,
  using the existing azd/Bicep starter. This supersedes preparation-only scope;
  document upload remains unauthorized.
- 2026-10-29, user: East US 2 rather than West Europe or an automatically selected region.
- 2026-10-29, user: start with public endpoints, restricted to this workstation's
  current public IPv4. This supersedes the initially preferred private-access option
  for these two AI services only; it is not permission for unrestricted access.
- Proposed: regional Standard rather than GlobalStandard/DataZoneStandard to keep
  inference processing regional; pay-per-token rather than reserved provisioned units.
- 2026-12-12, owner: for the vision model comparison (#29), accuracy comes first, whatever
  the region or deployment type. The comparison models are deployed as US Data Zone
  Standard, opt-in only (`AZURE_VISION_COMPARISON`); the pinned GPT-4.1 stays regional.
- 2026-12-13, owner: GPT-6.2 Sol becomes the default vision model, on page 5 measured with
  both profiles (70/79 and 67/79 rows against 59/79 and 55/79 for GPT-4.1). Its second
  Foundry account (East US) and deployment now deploy with Foundry, not only with the
  comparison opt-in, so the default path processes prompts in the US data zone; GPT-4.1
  stays deployed, regional, one setting away. One page is a small sample: re-check on more
  pages.
- Proposed: GPT-4.1 provides a pinned vision/structured-output baseline compatible
  with the existing adapter. The live catalog marks it Legacy and lists inference
  retirement on 2027-04-14. This is a short-lived PoC, not a production model commitment;
  migration/calibration is required before retirement and no accuracy is claimed.
- 2026-12-02, user: the 403 comes from the Microsoft corporate VPN, which egresses through
  several rotating public IPs, so the single allowed IPv4 stops matching. The user first chose
  to allow the published Global Secure Access egress ranges, then withdrew that choice and
  works off the VPN instead. Keep the single-IPv4 allowlist; no CIDR ranges, no bypass.
- 2026-12-09, user: keep both AI accounts public-enabled with default Deny and only the user's
  current public IPv4 (re-verified that day). Leave the two monitoring resources as recorded
  under the monitoring exception: Azure Monitor cannot take IP rules, and disabling public
  ingestion or query was offered and declined.
- 2026-12-15, owner: the side-by-side reader (#64) runs on the workstation first and in Azure
  last; all text read is searchable and marked as reviewed or not; a save is an approval by that
  person; chat uses the Foundry hosted agent. The technical choices that follow are in
  ADR 0003, accepted by the owner the same day.

## Public exceptions and risks

- Foundry and DI: explicitly approved workstation-only public endpoints with Entra
  tokens, disabled key authentication and default-deny IPv4 firewalls. Discover the
  current egress IP without echoing it and store it only in local azd state. An IP
  change requires an explicit local allowlist update; never fall back to all networks.
  The Microsoft corporate VPN egresses through rotating public IPs: work with it off,
  and rerun the read-only access check before any live call.
- Monitoring: preserve starter core-profile public Azure Monitor endpoints with Entra
  authentication/resource permissions; Azure Monitor does not offer these AI-service
  IP ACLs. Enable AI metrics only, not request/response, prompt, completion or document
  content logging. No documents, images or literal recognized text in telemetry.
  This template enables metrics only. Separately, a subscription governance policy
  (found 2026-12-09) adds an `allLogs` diagnostic setting
  on both AI accounts, routed to a central governance workspace outside this environment.
  It is a company control: do not remove or override it. Confirm with the governance
  owners what those categories capture before any document is processed.
- Costs: S0 DI is metered by processed pages and the Standard model by tokens; no
  reserved throughput or always-on compute. No data calls are authorized in this
  assignment. Monitoring ingestion may still incur charges; its cap is not a hard
  spending limit. Exact regional prices and any subscription offer must be checked
  before a later data pilot; do not claim a zero-cost deployment.
- Quota: Cognitive Services reports 1,000 regional GPT-4.1 units available (0 used),
  above the proposed 10; AIServices account count is 1/100 and total accounts 1/200.
  Model advertising and quota are not a capacity reservation; deployment can still fail.
- Generic `az quota list` is blocked because Microsoft.Quota is unregistered. Do not
  register an unnecessary provider. Use the actual Cognitive Services model/usage APIs
  and record this limitation rather than claiming generic quota validation passed.
- Permissions/policy, unique names, DI account availability, diagnostic categories and
  read-only data-plane verification remain to be checked. Stop on failure; no silent
  alternate model, region, exposure or privileged grant.
- Recovery: rerun the same idempotent Bicep for incomplete non-destructive provisioning.
  A destructive teardown, purge or resource replacement requires separate consent.
  Preserve the unchanged local application and private source documents throughout.
- Independent plan review, 2026-10-29: no blocking findings. Dispositions: implement
  separate account/project role scopes and assert them in compiled-template tests;
  assert logs never echo resolved identifiers/IPs; route only `AllMetrics` to this
  same dedicated core workspace; verify IPv4 connectivity without weakening ACLs.
  IPv6/proxy mismatch must fail closed. Reassess GPT-4.1 by 2027-03-01, before retirement.
  Budget alerts are outside this minimal no-inference deployment; no spending cap
  or cost ceiling is implied by quota or the monitoring ingestion cap.

## Validation checklist

All checks must pass before a deployment. A passing PR or offline test run does
not waive any of them.

- [x] Verify the AZD installation and the `azure.yaml` schema.
- [x] Confirm the environment, tenant, subscription, region and scope.
- [x] Verify authentication, providers, quota, licensing and permissions.
- [x] Run `./tests/run-tests.ps1`.
- [x] Run preflight and `azd provision --preview -e handwriting-poc`.
- [x] Repeat Bicep build/lint and validate packaging with `azd package`.
- [x] Review effective Azure policy and static RBAC.
- [x] Assert account/project roles have distinct intended scopes.
- [x] Check captured logs/outputs for identifier/IP leakage before public reporting.
- [x] Verify `AllMetrics` only and IPv4 endpoint access with no inference/documents
  (2026-12-09; the template's setting is metrics-only, plus the governance policy's
  `allLogs` setting recorded under the monitoring exception).
- [x] Record the environment-specific evidence below.

### All validation checks pass

- [x] 1. AZD installation.
- [x] 2. Schema/configuration validation through azd packaging.
- [x] 3. Isolated environment setup.
- [x] 4. AZD authentication check.
- [x] 5. Explicit subscription/location and new dedicated group check.
- [x] 6. Aspire pre-provision checks: not applicable (no Aspire application).
- [x] 7. Target-specific provision preview.
- [x] 8. Build/full infrastructure verification.
- [x] 9. Docker context: not applicable (no hosted services or Dockerfiles).
- [x] 10. Package validation.
- [x] 11. Azure policy validation.
- [x] 12. Aspire post-provision checks: not applicable.

## Approval

- 2026-10-29: user authorized scoped deployment in the supplied subscription, one
  dedicated RG, East US 2, workstation-IPv4-restricted public AI endpoints.
- 2026-10-29: user selected "Approve this plan (Recommended)" for the concrete
  inventory/model/implementation and subsequent validated scoped deployment.
- Missing: this section has no entry for the provisioning of knowledge search (by 2026-12-14, PR #61).
  The owner is asked to confirm it in the PR of #65; nothing is recorded on their behalf.

## Evidence

Record each validation or deployment run: the date, the environment, the
commands run, and the result. Never record secrets or `.env` contents.

- 2026-10-29: read-only discovery confirmed target Enabled, AzureCloud and
  Microsoft.CognitiveServices Registered. No subscription context changed.
- 2026-10-29: `az cognitiveservices model list --location eastus2` advertised
  AIServices GPT-4.1 `2025-04-14` with Standard SKU; its nested SKU metadata supplies
  1,000 tokens/unit/minute and the retirement noted above.
- 2026-10-29: `az cognitiveservices usage list --location eastus2` supplied actual
  regional model/account usage above. `az quota list` returned
  `MissingRegistrationForResourceProvider` for Microsoft.Quota; no registration attempted.
- 2026-10-29: Foundry dependency script confirmed azd and its existing Foundry
  extension are ready; nothing installed. No provisioning or document processing.
- 2026-10-29: six new targeted infrastructure tests and all 60 Python tests passed.
  The first expanded full suite had 104 passes and five adoption-hook failures:
  the conventions payload did not yet copy the new preflight helper. Added that
  dependency to the existing payload; verification of the fix remains pending.
- 2026-10-29: isolated local `handwriting-poc` environment configured with explicit
  approved target/region, operator and one IPv4. Proposed dedicated RG does not exist.
  Target values and raw logs are ignored under `.azure/` and `artifacts/azure-private/`.
- 2026-10-29: target-specific preflight and `azd package --no-prompt --environment
  handwriting-poc` passed. DI S0 is advertised with no regional restrictions.
- 2026-10-29: effective subscription permissions cover the nine required management
  writes, including role assignments. Three policy assignments were captured privately;
  policy enforcement/target what-if remain pending. No providers registered or cloud
  resources created.
- 2026-10-29: first read-only preview failed with `NetworkAclsBypassNotSupported`:
  FormRecognizer rejects the `networkAcls.bypass` property even when None. Omit
  that unsupported DI property, retain default Deny and the one-IP allowlist,
  assert its absence in regression tests, then repeat preview. This is not a
  trusted-service exception or firewall relaxation; no resources were provisioned.
- 2026-10-29: corrected `azd provision --preview --environment handwriting-poc
  --no-prompt` passed. Seven primary creates: one RG, two AI accounts, one project,
  one model deployment, Application Insights and Log Analytics. No modifications or
  deletions of existing workload resources. RBAC/diagnostics are nested resource extensions.
- 2026-10-29: `azd auth login --check-status --no-prompt` and official MCP
  `validate_azure_yaml` passed. Bicep build/lint and offline wheel build passed.
  The adoption regression subset passed 36/36 after fixing the payload dependency.
- 2026-10-29: reviewed all 11 members of the three inherited built-in policy
  initiatives. Their DeployIfNotExists rules target SQL/Synapse/database/Arc
  resources, not the proposed AI/monitoring types. Corrected target preview passed
  provider validation; no policy bypass, assignment change or provider registration.

## Role Assignment Verification

- Status: statically verified, including compiled-template regression tests.
- Current explicitly configured operator receives account-scoped Cognitive Services
  OpenAI User, project-scoped Azure AI User and DI-account Cognitive Services User.
- No subscription/RG data-role grants, owner grants or wildcard custom roles added.
- Foundry account/project system identities are platform identities with no requested
  downstream data operations in this local-client PoC; no speculative grants added.
- Effective deployer permissions include all nine required management writes.
- Live provisioned-role and data-plane checks remain post-deployment work.

## 7. Validation Proof

| Check/command | Result |
|---|---|
| `./tests/run-tests.ps1 -Name handwriting-infra` | Passed 6/6 synthetic access/quota/profile/compiled-RBAC tests |
| `./tests/run-tests.ps1 -Name tooling` | Passed 36/36, including adopted preflight helper closure |
| `./tests/run-tests.ps1` | Final run passed 109/109; three bash/jq-dependent subprocess checks still skip when tools are absent |
| `./scripts/build-catalog.ps1 -Check` | Passed |
| `./scripts/build-docs.ps1 -Check` | Passed |
| `az bicep format --file <changed-bicep>` | Passed for all three changed/new Bicep files |
| `az bicep build --file infra/main.bicep --outfile artifacts/azure-private/main.json` | Passed build/lint; full suite also builds all modules |
| Changed PowerShell AST parse | Passed before execution |
| `.venv\Scripts\python -m pytest -q` | Passed 60/60; no real source document or cloud calls |
| `.venv\Scripts\python -m ruff check .` | Passed |
| `.venv\Scripts\python -m ruff format --check .` | Passed, 62 files |
| `.venv\Scripts\python -m pip wheel --no-index --no-deps --no-build-isolation . --wheel-dir artifacts/dist` | Passed, no package downloads |
| `azd auth login --check-status --no-prompt` | Passed |
| MCP `validate_azure_yaml` | Passed official stable schema |
| `./scripts/preflight.ps1` | Passed actual target/provider/operator/model/quota/DI S0 checks |
| `azd package --no-prompt --environment handwriting-poc` | Passed; no hosted application services |
| `azd provision --preview --environment handwriting-poc --no-prompt` | Corrected preview passed; seven primary creates in dedicated scope, no existing-resource modifications/deletions |
| Effective permission/policy inspection | Nine management writes verified; three initiatives/11 members reviewed, not applicable to proposed AI/monitoring types |
| Publishable-source privacy scan | 165 files, no actual target IDs, IP or six generated resource names found |

No new package, image or action version is introduced by this infrastructure work.
Services are standard Azure offerings under the target subscription, not marketplace
or reserved-capacity purchases. Real-target logs/ARM outputs remain ignored/private.
Provisioned role, firewall, model and read-only endpoint checks are still required
after deployment. A successful preview is not a deployment or recognition-quality claim.

## Deployment and live verification

- 2026-10-29: `azd provision --environment handwriting-poc --no-prompt` completed.
  Immediately reconfirmed explicit subscription/tenant/region, core/two AI opt-ins,
  pinned model/capacity, current IPv4 and previously nonexistent dedicated RG.
  Raw provisioning output was captured privately; only sanitized type/status progress
  was displayed. No global subscription switch or provider registration.
- Actual Foundry and DI accounts, project, model and both monitoring resources are
  Succeeded. Regional Standard model is GPT-4.1 `2025-04-14`, capacity 10,
  `NoAutoUpgrade`. Both accounts disable keys and allow exactly the approved IPv4
  with default Deny, no bypass and no VNet rules. Retention/cap are 30 days/1 GB per day.
- Live RBAC: all three exact current-operator grants exist at intended
  account/project/DI scopes. Both accounts have one `AllMetrics`-only diagnostic
  setting targeting the same dedicated workspace; no enabled request/content logs.
- Inventory contains only the two AI accounts, project and two monitoring resources;
  the model child was queried separately. No unrelated hosting/storage/VM resources.
  `azd show --environment handwriting-poc --no-prompt` passed.
- **Blocker (resolved 2026-12-09, see below):** authenticated metadata GETs to DI model listing, OpenAI
  model listing and Foundry project connection listing return HTTP 403:
  `Access denied due to Virtual Network/Firewall rules.` No content was submitted.
  A native PowerShell HTTP test with an explicitly target-bound Entra token returned
  the same DI/OpenAI error; it is not just an Azure CLI response-shape issue.
- The configured single IP matches fresh uncached public-egress checks from native
  PowerShell and Python HTTP. DI resolves IPv4 only and uses the correct custom
  subdomain. No explicit HTTP(S)/ALL_PROXY environment settings were present.
  These checks do **not** prove which source address/network identity the Azure AI
  gateway sees. Exact cause (routing, network identity or propagation) is unconfirmed.
  Do not broaden firewall rules, enable trusted-service bypass or claim usable access.
- A verification harness initially expected a wrapped diagnostic-list response;
  this CLI returns a flat list. Corrected the harness and verified actual metrics-only
  state; no infrastructure change was needed.
- Actual endpoint URLs are retained in ignored `artifacts/azure-private/endpoints.json`
  and specific azd values, never in the public plan. Raw verification/policy/role
  evidence is in the same ignored directory. No document upload/inference/paid model
  or DI processing calls, destructive cleanup, application hosting or live CLI wiring.
- 2026-12-02: the 403 still occurred with both Windows VPN profiles disconnected while
  the Global Secure Access client was running; the allowed IPv4 matched the echo-service
  egress. With user approval, the DI firewall default action was set to Allow for about
  one minute: the same read-only GET returned 200, then Deny was restored and re-verified
  (one IP rule, keys disabled). This proved the firewall was the gate. Azure Resource
  Manager logged this workstation's management calls from shared Azure addresses, not
  the home IPv4.
- 2026-12-02: with user approval, a temporary Key Vault (Standard, default Deny, no
  secrets) was created in the environment RG to read the client address Azure reports.
  Subscription policy forced its public access to Disabled, so it reported none. It was
  deleted and purged the same day and verified absent; no other resource was changed.
- 2026-12-09, user off the Microsoft VPN: the egress IPv4 was stable across 16 samples and
  matched the single allowed IP. Read-only GETs returned **HTTP 200** for DI model listing,
  OpenAI model listing and Foundry project connection listing. No firewall change was made
  for this. Both AI accounts: public Enabled, default Deny, exactly that one IPv4, no VNet
  rules, keys disabled; Foundry bypass None. Project inherits the account's rules.
- 2026-12-09: each AI account has the template's `metrics` setting (`AllMetrics` to this
  environment's workspace, no logs) and the governance policy's `allLogs` setting noted
  above. Monitoring resources keep public ingestion and query, Entra-authenticated.
- 2026-12-09: the local `.azure/handwriting-poc` azd environment folder was no longer on the
  workstation. It was rebuilt from the live resources (read-only reads, values kept in
  ignored azd state): target, region, `core` profile, both AI opt-ins, public access, the
  one allowed IPv4 read from the live rule, the one operator holding the data roles,
  the deployment name/model/version/capacity, and the resource group's `created-on` and
  `repository` tags. The tenant was added to the ignored local tenant catalog after a
  backup; existing entries were kept. `set-deployment-tags.ps1` then derived the
  subscription code, which matches the existing resource names.
- 2026-12-09: with the Azure CLI on the target subscription for the run only (restored
  after), `preflight.ps1` passed and `azd provision --preview -e handwriting-poc` succeeded:
  no creates or deletes. An ARM what-if with the same values shows only the
  `last-updated-on` tag, read-only server properties (project endpoints, current capacity,
  default content-filter policy, empty diagnostic log/retention defaults) and two known
  Application Insights what-if fields; the three role assignments are unchanged and the
  App Insights smart-detector rule is ignored. Nothing was provisioned.
- 2026-12-09: the first rebuild attempt stored a malformed allowed IPv4 (a script took one
  character of the address). The preview still succeeded and its what-if would have
  replaced the live rule; the ARM what-if `ipRules` delta caught it before any provision.
  On azd 1.40.1, `azd provision --preview` does not run the `preprovision` hook, so
  preflight's IPv4 check never ran. Always run `set-deployment-tags.ps1` and
  `preflight.ps1` explicitly before a preview, and inspect the `networkAcls` delta.
- 2026-12-09: `azd env refresh -e handwriting-poc` (read-only) restored the provisioning
  outputs to the local environment; the inputs were unchanged. The opt-in
  `handwritten_docs.recognize` stage (#19) reads the DI endpoint, OpenAI endpoint and
  vision deployment from them. It was tested with fake clients only. Offline review found
  that the original vision response schema used a free-form `usage` object and a length
  limit, which strict structured outputs reject; the stage now uses a strict wire schema.
  No live recognition call has been made. The first one is a synthetic-page smoke test,
  which needs its own approval.
- 2026-12-09: synthetic-page smoke test, approved by the owner, page 1 of the
  `handwritten_docs.demo` PDF only (no customer data; PDF, approval and outputs in ignored
  local folders). VPN off, egress IPv4 matched the single rule on both accounts, read-only
  model listings answered on both endpoints before any paid call.
  - Run 1 (prompt `literal-v1`): DI `prebuilt-layout` and the vision deployment
    (`gpt-4.1-2025-04-14`) both answered; 13.5 s for the page, 1,283 prompt and 277
    completion tokens. `analyze` rejected the evidence: the model gave boxes in pixels of
    the 144 dpi overview image (twice the display points) although the prompt asked for
    points. A rerun reused the saved page with no service call.
  - Fix (#21): the model is asked for overview-image pixels and the stage converts them to
    display points (prompt `literal-v2`).
  - Run 2 (prompt `literal-v2`): 11.8 s for the page, 1,294 prompt and 237 completion
    tokens. `analyze` and `review-report` completed: the five proposals (four text lines and
    a drawing) were matched to the right DI words and all left pending, review-only, because
    DI found no handwriting on this page.
  - Each run was one DI page and one vision call, about 1.5 US cents at list prices (not
    checked against billing). No output file holds an endpoint, tenant, subscription,
    resource group or IP.
  - Not covered: the synthetic "handwriting" is a regular font, so no crops were sent. The
    crop path and real handwriting accuracy need a page with real handwriting and its own
    approval, after checking the governance `allLogs` capture.
- 2026-12-10: first real-handwriting test, one page of an owner-supplied scanned PDF,
  approved by the owner for that page only (PDF, approval and outputs in ignored local
  folders; no document text recorded here).
  - Governance `allLogs` check: both AI accounts send Audit, RequestResponse, Azure OpenAI
    request usage and Trace logs to a governance Log Analytics workspace outside this
    environment. The 2026-12-09 synthetic runs' 34 records there hold only metadata (times,
    sizes, API path, caller object ID, model, token counts); none contains the page's words.
    This matches Microsoft Learn ("Enable diagnostic logging for Microsoft Foundry").
  - Access: with no VPN connected but the Global Secure Access client running, both accounts
    returned 403 although the egress IPv4 still matched. Its forwarding profile has DNS suffix
    rules for `openai.azure.com` and `cognitiveservices.azure.com`. With the client turned off
    by the owner, read-only listings answered 200. The firewall was not changed.
  - First attempt: DI analyzed the page (174 words, 172 handwritten, 5 context crops); the
    vision call returned 429. The request carried about 9,700 image tokens, more than the
    deployment's 10,000 tokens-per-minute capacity allows with the prompt. The DI result was
    kept through its operation token, so the page was not submitted to DI twice.
  - Capacity raised from 10 to 50 (#23): preflight (SKU limits and regional quota) passed;
    `azd provision --preview` showed `sku.capacity: 10 => 50` as the only real change, with
    the usual `last-updated-on` tags and read-only fields, no creates or deletes, and no
    firewall, role, key, public-access or diagnostics change. `azd provision` succeeded
    (about 2 minutes); afterwards the deployment shows 50,000 tokens and 50 requests per
    minute, and both firewalls still default Deny with the one IPv4 and keys disabled.
  - Rerun: vision answered in 16.4 s, 10,463 prompt and 684 completion tokens; `analyze` and
    `review-report` completed. About 3.5 US cents in all (one DI page and one vision call, at
    list prices, not checked against billing).
  - Result: all 172 handwritten words are grounded and left pending review; none is eligible
    for automatic replacement. The vision model returned only 12 short proposals (30 words)
    for the 172 handwritten words, and the 12 it placed on DI words all disagree with DI.
    On a dense real page the current prompt does not give a usable second transcription;
    that is a recognition-quality follow-up, not an infrastructure one.
- 2026-12-11: recognition-input comparison (#26), the same page, approved by the owner for
  three runs: 200 dpi, 300 dpi, and 300 dpi with the DI `ocrHighResolution` add-on. GSA and
  VPN off, egress IPv4 matched, read-only listings answered on both endpoints first.
  - All three completed (25.9 s, 36.7 s and 28.1 s for the page; 9,763, 11,474 and 11,511
    prompt tokens), and `analyze` and `review-report` completed on each. Three DI pages, one
    with the add-on, and three vision calls; not checked against billing.
  - Scores against the owner's corrected transcription are in
    [handwriting-poc.md](../docs/handwriting-poc.md#recognition-inputs-measured). The owner
    kept 144 dpi and 300 dpi with `ocrHighResolution` as two switchable profiles, 144 dpi by
    default.
- 2026-12-12: per-unit vision pass (#27), the same page, approved by the owner: one run per
  profile with prompt `literal-v3`, then one per profile with `literal-v4`. GSA and VPN off,
  egress IPv4 matched, read-only listings answered on both endpoints before each pair.
  - All four completed: 75 to 82 vision requests per page, 161 to 173 s, 79,040 to 99,876
    prompt and about 2,800 to 3,000 completion tokens per page, paced to 30 requests a minute
    with no 429. `analyze` and `review-report` completed on each. Four DI pages (two with the
    add-on); not checked against billing.
  - Scores are in
    [handwriting-poc.md](../docs/handwriting-poc.md#vision-pass-measured). No firewall, role,
    logging or capacity change.
- 2026-12-12: table-of-contents profile (#36), the same page, approved by the owner: each
  profile with page profiles off, then on (four runs in a row). GSA and VPN off, egress IPv4
  matched, a read-only model listing answered before the runs.
  - All four completed: 82 vision requests per page, 171 to 178 s, 85,936 to 103,926 prompt
    and 2,903 to 3,005 completion tokens per page, paced to 30 requests a minute with no 429.
    `analyze` completed on each. Four DI pages (two with the add-on); not checked against
    billing.
  - Scores are in
    [handwriting-poc.md](../docs/handwriting-poc.md#page-type-profiles-measured). No firewall,
    role, logging or capacity change.
- 2026-12-12/13: table-of-contents profile wording `toc-v2` (#36), the same page, approved by
  the owner: the two runs with page profiles on, again. Same checks before each start.
  - The 144 dpi run met 429s from another approved run on the same deployment (about 60
    requests a minute together against 50) and stopped after its 4 retries with 27 of 82
    answers saved; it was resumed once the other run had stopped, sending only the other 55.
    Both completed: 89,614 and 103,674 prompt tokens per page, 111 s (resumed part) and 171 s.
    Two DI pages (one with the add-on): the resumed run reused its saved DI result; not
    checked against billing.
  - Scores are in
    [handwriting-poc.md](../docs/handwriting-poc.md#page-type-profiles-measured). No firewall,
    role, logging or capacity change.
- 2026-12-12: vision model comparison (#29), approved by the owner. `azd provision` with
  `AZURE_VISION_COMPARISON=true` added GPT-6 Astra and GPT-6.1 Sol to the main account and a
  second Foundry account in East US with GPT-6.2 Astra and Sol, all US Data Zone Standard, 200
  units each (2.6 minutes; the preprovision preflight ran with an isolated CLI profile, so the
  workstation's CLI subscription was not switched). Checked after: both accounts disable keys,
  deny by default with no bypass or VNet rule and allow exactly the approved IPv4; the
  operators' OpenAI User role is on each account; all deployments Succeeded; GPT-4.1 unchanged.
  - Smoke test: one unit per new model answered (4 to 7 s). Four approved screening runs of
    the same page on `300dpi-ocrhighres` (GSA and VPN off, egress matched): three completed
    after resuming their missing units, GPT-6.1 Sol stayed incomplete. Four DI pages with the
    add-on; 60,854 to 68,232 prompt tokens per completed page. Scores are in
    [handwriting-poc.md](../docs/handwriting-poc.md#vision-models-compared).
  - One approved run of GPT-6.2 Sol on `144dpi`, completed after two resumes; 46,576 prompt
    tokens, one DI page.
  - 2026-12-13: one approved run of the merged default path (no model, profile or page-profile
    variable; GSA and VPN off, egress matched), approval naming the second account. Completed
    in one pass, 186 s, 64,652 prompt and 4,421 completion tokens, one DI page with the add-on;
    no 429. Not checked against billing.
- By 2026-12-14: knowledge search provisioned (#60, recorded in PR #61). A first `azd provision`
  failed on Search capacity in East US 2; the second, with `AZURE_SEARCH_LOCATION=eastus`, succeeded.
- 2026-12-15: read-only check through Azure Resource Manager; nothing was changed.
  - Search: Basic, East US, succeeded, keys disabled, semantic ranker `free`, `SecuredByPerimeter`.
  - Perimeter in East US: Search associated, `Enforced`, two inbound rules (workstation,
    subscription), no outbound rule. Perimeter in East US 2: the same two rules, no association.
  - Main Foundry account: `knowledge-text-embedding` and `knowledge-embedding` succeeded with the
    versions, SKUs and capacities above; bypass `AzureServices`. Second account: bypass `None`.
    Both, and Document Intelligence: default Deny, one IP rule, keys disabled.
  - No GPT-5.x deployment exists, which the knowledge base's released API needs (#50).

