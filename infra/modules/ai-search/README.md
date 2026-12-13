# Azure AI Search

Basic Azure AI Search service for the knowledge search stage: approved readings and their
crops, pushed from the workstation with vectors it computes. Uses the shared `srch` global
naming rule. Composition is opt-in; catalog membership does not deploy this module.

`name`, `location` and `tags` follow the common module contract. `sku` is `basic` by default
(the lowest tier with semantic ranking and Entra data-plane roles) and `semanticSearch` is
`free`. Public access is disabled by default. `allowedClientIpv4` permits exactly one approved
workstation address when public access is explicitly enabled; empty means deny all clients.
The firewall bypass is `None`, API keys are disabled, and the service has no managed identity:
no indexer, skillset, vectorizer or shared private link calls out of it. Private endpoints are
not implemented by this module.

`operatorPrincipalIds` receive Search Service Contributor (index definitions) and Search Index
Data Contributor (documents and queries) on this service only when `enableRoleAssignments` is
true. `logAnalyticsWorkspaceId` enables only `AllMetrics`, never query or document logs.
Outputs are `id`, `name` and `endpoint`; no keys.

See [the handwriting deployment guide](../../../docs/handwriting-azure.md) and
[ADR 0002](../../../docs/decisions/0002-knowledge-search.md).
