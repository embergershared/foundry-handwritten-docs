// Azure AI Search service for the knowledge search stage
//
// Contract (enforced by tests/catalog.tests.ps1):
//   params  : name, location, tags
//   outputs : id, name
//
// Basic service with API keys disabled (callers use Entra ID) and data-plane
// roles for explicit operators. Network access goes through a network security
// perimeter in enforced mode: a Foundry hosted agent calling the knowledge base
// MCP endpoint is admitted neither by an IP rule nor by the trusted-services
// exception, only by a perimeter rule for its subscription. The perimeter admits
// the one approved workstation IPv4 and, when agentSubscriptionId is set, managed
// identities of that subscription; RBAC on the service still gates every call.
// The system identity calls Foundry for query vectors and knowledge-base
// planning; its role on Foundry is granted by the composition.
// https://learn.microsoft.com/azure/search/agentic-retrieval-network-security
//
// The name is also the endpoint host (<name>.search.windows.net), which must be
// globally unique: build it with globalName(abbreviations.searchService, ..., '-', 60).

@description('Service name and endpoint host.')
@minLength(2)
@maxLength(60)
param name string

@description('Azure region.')
param location string = resourceGroup().location

@description('Common tags from infra/core/tags.bicep.')
param tags object = {}

@description('Pricing tier. Basic is the lowest tier with semantic ranking and Entra data-plane roles.')
@allowed([
  'basic'
  'standard'
])
param sku string = 'basic'

@description('Semantic ranker plan. The free plan has a monthly request allowance.')
@allowed([
  'disabled'
  'free'
  'standard'
])
param semanticSearch string = 'free'

@description('Public network access. Private endpoints are not configured by this module.')
@allowed([
  'Enabled'
  'Disabled'
])
param publicNetworkAccess string = 'Disabled'

@description('Single explicitly approved workstation IPv4. Empty means deny all clients.')
@maxLength(15)
param allowedClientIpv4 string = ''

@description('Network security perimeter name. Build it with azName(abbreviations.networkSecurityPerimeter, ...).')
@minLength(1)
@maxLength(80)
param perimeterName string

@description('Subscription whose managed identities (the Foundry hosted agent) the perimeter admits. Empty admits none.')
param agentSubscriptionId string = ''

param operatorPrincipalIds array = []
param enableRoleAssignments bool = true
param logAnalyticsWorkspaceId string = ''

// Search Service Contributor creates and updates the index definition; Search
// Index Data Contributor uploads and queries documents. Both at service scope.
var operatorRoleIds = [
  '7ca78c08-252a-4471-8644-bb5ff32d4ba0'
  '8ebe5a00-799e-43f5-93ac-243d3dce84a7'
]

resource search 'Microsoft.Search/searchServices@2026-11-01' = {
  name: name
  location: location
  tags: tags
  identity: {
    type: 'SystemAssigned'
  }
  sku: {
    name: sku
  }
  properties: {
    replicaCount: 1
    partitionCount: 1
    hostingMode: 'Default'
    disableLocalAuth: true
    semanticSearch: semanticSearch
    // With an enforced perimeter association the perimeter rules decide; these
    // service rules stay closed so removing the association never opens it.
    publicNetworkAccess: publicNetworkAccess == 'Enabled' ? 'SecuredByPerimeter' : 'Disabled'
    networkRuleSet: {
      bypass: 'None'
      ipRules: empty(allowedClientIpv4)
        ? []
        : [
            {
              value: allowedClientIpv4
            }
          ]
    }
  }
}

resource perimeter 'Microsoft.Network/networkSecurityPerimeters@2026-03-01' = {
  name: perimeterName
  location: location
  tags: tags
  properties: {}
}

resource perimeterProfile 'Microsoft.Network/networkSecurityPerimeters/profiles@2026-03-01' = {
  parent: perimeter
  name: 'knowledge-search'
  properties: {}
}

resource workstationRule 'Microsoft.Network/networkSecurityPerimeters/profiles/accessRules@2026-03-01' = if (!empty(allowedClientIpv4)) {
  parent: perimeterProfile
  name: 'workstation'
  properties: {
    direction: 'Inbound'
    addressPrefixes: [
      '${allowedClientIpv4}/32'
    ]
  }
}

resource agentRule 'Microsoft.Network/networkSecurityPerimeters/profiles/accessRules@2026-03-01' = if (!empty(agentSubscriptionId)) {
  parent: perimeterProfile
  name: 'foundry-agent-subscription'
  properties: {
    direction: 'Inbound'
    subscriptions: [
      {
        id: '/subscriptions/${agentSubscriptionId}'
      }
    ]
  }
}

resource association 'Microsoft.Network/networkSecurityPerimeters/resourceAssociations@2026-03-01' = {
  parent: perimeter
  name: 'search'
  properties: {
    accessMode: 'Enforced'
    privateLinkResource: {
      id: search.id
    }
    profile: {
      id: perimeterProfile.id
    }
  }
  dependsOn: [
    workstationRule
    agentRule
  ]
}

resource users 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for grant in (enableRoleAssignments
    ? flatten(map(
        operatorPrincipalIds,
        principalId =>
          map(operatorRoleIds, roleId => {
            principalId: principalId
            roleId: roleId
          })
      ))
    : []): {
    name: guid(search.id, grant.principalId, grant.roleId)
    scope: search
    properties: {
      principalId: grant.principalId
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', grant.roleId)
    }
  }
]

resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = if (!empty(logAnalyticsWorkspaceId)) {
  name: 'metrics'
  scope: search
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
output id string = search.id

@description('Resource name.')
output name string = search.name

@description('Principal ID of the system identity, granted Cognitive Services OpenAI User on Foundry by the composition.')
output principalId string = search.identity.principalId

@description('Data-plane endpoint, for example https://<name>.search.windows.net.')
output endpoint string = 'https://${search.name}.search.windows.net'
