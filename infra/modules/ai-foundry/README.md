# ai-foundry

Microsoft Foundry (AIServices) account with local auth disabled, a Foundry project and serialized model deployments.

| | |
|---|---|
| Kind | `resource` |
| Profiles | `core`, `private`, `full` |
| Abbreviation | `aif`, `proj` |
| Providers | `Microsoft.CognitiveServices`, `Microsoft.Insights`, `Microsoft.Authorization` |
| Private endpoints | – |
| Feature flag | `aiFoundry` |
| Name rule | `global` for the account (custom subdomain, 64-character budget); `regional` with `proj` for the project |

## Purpose

A Microsoft Foundry (AIServices) account with key authentication disabled, a Foundry project for agents, and model deployments. Operations on one account conflict when they overlap, so the project is created first and deployments run one at a time.

Grant workloads `Cognitive Services OpenAI User` on the account for chat and Realtime, and `Azure AI User` (Foundry User) on the project to run agents. Non-OpenAI Foundry Models (such as Cohere embeddings) need `Cognitive Services User` on the account.

## Parameters

| Name | Type | Required | Notes |
|---|---|---|---|
| `name` | string | yes | Also the custom subdomain |
| `location` | string | no | Pick a region with model availability and quota |
| `tags` | object | no |  |
| `projectName` | string | yes |  |
| `projectDisplayName` | string | no |  |
| `deployments` | array | no | `[{ name, model, version, format?, sku?, capacity }]`; `format` defaults to `OpenAI`, `sku` to `GlobalStandard` |
| `publicNetworkAccess` | string | no | Default `Enabled` |
| `allowedClientIpv4` | string | no | One explicitly approved workstation IPv4; empty denies all clients |
| `operatorPrincipalIds` | array | no | Account OpenAI User and project-scoped Azure AI User |
| `enableRoleAssignments` | bool | no | Default true |
| `logAnalyticsWorkspaceId` | string | no | Enables `AllMetrics` only, never request/response logging |
| `grantModelInference` | bool | no | Default false; also grants operators `Cognitive Services User` on the account |
| `serviceInferencePrincipalIds` | array | no | Service identities (the Search identity) granted `Cognitive Services OpenAI User` on the account (OpenAI models only) |
| `networkBypass` | string | no | `None` (default) or `AzureServices`; knowledge search sets `AzureServices` so Search can call the deployments |

Network ACLs always default to Deny, without a trusted-service bypass unless
`networkBypass` is `AzureServices` (the knowledge search opt-in, ADR 0002). Public network
access alone does not grant connectivity. The root composition defaults AI services
off and public access Disabled. It explicitly uses regional Standard for handwriting;
the reusable module's historical GlobalStandard SKU default is unchanged.

See [the handwriting deployment guide](../../../docs/handwriting-azure.md) for the
approved exception and local-only environment configuration.

## Outputs

| Name | Notes |
|---|---|
| `id` | Contract output |
| `name` | Contract output |
| `openAiEndpoint` |  |
| `projectId` |  |
| `projectName` |  |
| `projectEndpoint` |  |
| `modelsEndpoint` | Foundry Models endpoint for non-OpenAI deployments |

## Wire-up

```bicep
module aiFoundry 'modules/ai-foundry/main.bicep' = {
  scope: resourceGroup
  name: 'ai-foundry'
  params: {
    name: globalName(abbreviations.aiFoundry, aiLocationCode, subscriptionCode, environmentName, shortUniqueSuffix, '-', 64)
    projectName: azName(abbreviations.aiFoundryProject, tenantCode, aiLocationCode, subscriptionCode, environmentName, '')
    location: aiLocation
    tags: tags
    deployments: [
      { name: 'chat', model: 'gpt-5.4', version: '2026-03-05', capacity: 50 }
    ]
  }
}
```
