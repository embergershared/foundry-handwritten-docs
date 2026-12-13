// Microsoft Foundry account
//
// Contract (enforced by tests/catalog.tests.ps1):
//   params  : name, location, tags
//   outputs : id, name
//
// AIServices account with key authentication disabled (callers use Entra ID),
// a Foundry project for agents, and model deployments. Operations on one
// account conflict when they overlap, so the project is created first and the
// deployments one at a time.
//
// The account name is also its custom subdomain, which must be globally unique:
// build it with globalName(abbreviations.aiFoundry, ..., '-', 64).

@description('Account name and custom subdomain.')
@minLength(2)
@maxLength(64)
param name string

@description('Azure region; choose one where the requested models and quota are available.')
param location string = resourceGroup().location

@description('Common tags from infra/core/tags.bicep.')
param tags object = {}

@description('Foundry project name. Build it with azName(abbreviations.aiFoundryProject, ...).')
@minLength(2)
@maxLength(64)
param projectName string

@description('Project display name.')
param projectDisplayName string = projectName

@description('Model deployments: [{ name, model, version, format?, sku?, capacity }]. format defaults to OpenAI, sku to GlobalStandard.')
param deployments array = []

@description('Public network access. Private endpoints are not configured by this module.')
@allowed([
  'Enabled'
  'Disabled'
])
param publicNetworkAccess string = 'Enabled'

@description('Single explicitly approved workstation IPv4. Empty means deny all clients.')
@maxLength(15)
param allowedClientIpv4 string = ''

param operatorPrincipalIds array = []
param enableRoleAssignments bool = true
param logAnalyticsWorkspaceId string = ''

@description('Also grant operators Cognitive Services User on the account, which non-OpenAI Foundry Models (such as the Cohere embedding deployment) require for Entra inference.')
param grantModelInference bool = false

@description('Service identities (the Azure AI Search system identity) granted Cognitive Services OpenAI User on the account, for query vectors and knowledge-base planning with OpenAI models only.')
param serviceInferencePrincipalIds array = []

@description('Firewall bypass. AzureServices admits trusted Azure services such as Azure AI Search calling with its managed identity; None admits only the allowed client IPv4.')
@allowed([
  'None'
  'AzureServices'
])
param networkBypass string = 'None'

resource account 'Microsoft.CognitiveServices/accounts@2025-06-01' = {
  name: name
  location: location
  tags: tags
  kind: 'AIServices'
  sku: {
    name: 'S0'
  }
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    customSubDomainName: name
    allowProjectManagement: true
    publicNetworkAccess: publicNetworkAccess
    disableLocalAuth: true
    networkAcls: {
      defaultAction: 'Deny'
      bypass: networkBypass
      ipRules: empty(allowedClientIpv4)
        ? []
        : [
            {
              value: allowedClientIpv4
            }
          ]
      virtualNetworkRules: []
    }
  }
}

resource project 'Microsoft.CognitiveServices/accounts/projects@2025-06-01' = {
  parent: account
  name: projectName
  location: location
  tags: tags
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    displayName: projectDisplayName
  }
}

@batchSize(1)
resource modelDeployments 'Microsoft.CognitiveServices/accounts/deployments@2025-06-01' = [
  for deployment in deployments: {
    parent: account
    name: deployment.name
    sku: {
      name: deployment.?sku ?? 'GlobalStandard'
      capacity: deployment.capacity
    }
    properties: {
      model: {
        format: deployment.?format ?? 'OpenAI'
        name: deployment.model
        version: deployment.version
      }
      versionUpgradeOption: 'NoAutoUpgrade'
    }
    dependsOn: [
      project
    ]
  }
]

resource inferenceUsers 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for principalId in (enableRoleAssignments ? operatorPrincipalIds : []): {
    name: guid(account.id, principalId, '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd')
    scope: account
    properties: {
      principalId: principalId
      roleDefinitionId: subscriptionResourceId(
        'Microsoft.Authorization/roleDefinitions',
        '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'
      )
    }
  }
]

// Cognitive Services OpenAI User covers OpenAI models only; Foundry Models from
// other providers need Cognitive Services User at account scope.
// https://learn.microsoft.com/azure/foundry/foundry-models/how-to/configure-entra-id
resource modelInferenceUsers 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for principalId in (enableRoleAssignments && grantModelInference ? operatorPrincipalIds : []): {
    name: guid(account.id, principalId, 'a97b65f3-24c7-4388-baec-2e87135dc908')
    scope: account
    properties: {
      principalId: principalId
      roleDefinitionId: subscriptionResourceId(
        'Microsoft.Authorization/roleDefinitions',
        'a97b65f3-24c7-4388-baec-2e87135dc908'
      )
    }
  }
]

// The Search identity calls only OpenAI models (the text vectorizer and the knowledge base's
// chat model), so it gets the least-privilege Cognitive Services OpenAI User.
// https://learn.microsoft.com/azure/search/vector-search-vectorizer-azure-open-ai
resource serviceInferenceUsers 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for principalId in (enableRoleAssignments ? serviceInferencePrincipalIds : []): {
    name: guid(account.id, principalId, '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd')
    scope: account
    properties: {
      principalId: principalId
      principalType: 'ServicePrincipal'
      roleDefinitionId: subscriptionResourceId(
        'Microsoft.Authorization/roleDefinitions',
        '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'
      )
    }
  }
]

resource projectUsers 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for principalId in (enableRoleAssignments ? operatorPrincipalIds : []): {
    name: guid(project.id, principalId, '53ca6127-db72-4b80-b1b0-d745d6d5456d')
    scope: project
    properties: {
      principalId: principalId
      roleDefinitionId: subscriptionResourceId(
        'Microsoft.Authorization/roleDefinitions',
        '53ca6127-db72-4b80-b1b0-d745d6d5456d'
      )
    }
  }
]

resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = if (!empty(logAnalyticsWorkspaceId)) {
  name: 'metrics'
  scope: account
  properties: {
    workspaceId: logAnalyticsWorkspaceId
    metrics: [
      {
        category: 'AllMetrics'
        enabled: true
      }
    ]
    logs: []
  }
}

@description('Resource ID.')
output id string = account.id

@description('Resource name.')
output name string = account.name

@description('Azure OpenAI-compatible endpoint, for example https://<name>.openai.azure.com.')
output openAiEndpoint string = 'https://${account.name}.openai.azure.com'

@description('Foundry project resource ID.')
output projectId string = project.id

@description('Foundry project name.')
output projectName string = project.name

@description('Foundry Models endpoint, for example https://<name>.services.ai.azure.com, for non-OpenAI model deployments.')
output modelsEndpoint string = 'https://${account.name}.services.ai.azure.com'

@description('Foundry project endpoint for agents and the Responses API.')
output projectEndpoint string = 'https://${account.name}.services.ai.azure.com/api/projects/${project.name}'
