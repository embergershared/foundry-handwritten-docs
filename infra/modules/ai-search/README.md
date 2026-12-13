# Azure AI Search

Basic Azure AI Search service for the knowledge search stage: approved readings and their
crops, pushed from the workstation with vectors it computes. Uses the shared `srch` global
naming rule. Composition is opt-in; catalog membership does not deploy this module.

`name`, `location` and `tags` follow the common module contract. `sku` is `basic` by default
(the lowest tier with semantic ranking and Entra data-plane roles) and `semanticSearch` is
`free`. API keys are disabled and the service firewall bypass is `None`.

Network access goes through a network security perimeter (`perimeterName`) in enforced mode,
because a Foundry hosted agent calling the knowledge base MCP endpoint is admitted neither by an
IP rule nor by the trusted-services exception. Its profile has two inbound rules: the approved
`allowedClientIpv4` as a `/32` (no rule when empty) and, when `agentSubscriptionId` is set, the
managed identities of that subscription. RBAC on the service still decides every call. Public
access is `SecuredByPerimeter` when `publicNetworkAccess` is `Enabled`, otherwise `Disabled`.
Private endpoints are not implemented by this module.

The service has a system identity, output as `principalId`: the composition grants it
`Cognitive Services OpenAI User` on the Foundry account for query vectors and knowledge-base planning
(OpenAI models only; it never calls the Cohere deployment).

`operatorPrincipalIds` receive Search Service Contributor (index definitions) and Search Index
Data Contributor (documents and queries) on this service only when `enableRoleAssignments` is
true. `logAnalyticsWorkspaceId` enables only `AllMetrics`, never query or document logs.
Outputs are `id`, `name`, `principalId` and `endpoint`; no keys.

See [the handwriting deployment guide](../../../docs/handwriting-azure.md) and
[ADR 0002](../../../docs/decisions/0002-knowledge-search.md).
