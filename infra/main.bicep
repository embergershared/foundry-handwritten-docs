targetScope = 'subscription'

import {
  abbreviations
  tenantCodeFor
  locationCodeFor
  azName
  globalName
  shortName
} from './core/naming.bicep'
import { commonTags } from './core/tags.bicep'

@description('Short azd environment name used in resource names and tags.')
@minLength(2)
@maxLength(32)
param environmentName string

@description('Azure region for the resource group and regional resources.')
param location string = 'eastus2'

@description('Stable s<N> code derived from the Azure subscription display name (or ID); see scripts/naming.ps1.')
@minLength(2)
@maxLength(5)
param subscriptionCode string

@description('Deployment profile. core deploys the resource group, tags and monitoring only. private adds the virtual network, private DNS and private Key Vault and storage. full adds Bastion, jumpbox VMs, NAT Gateway and Entra login.')
@allowed([
  'core'
  'private'
  'full'
])
param deploymentProfile string = 'core'

@description('Repository identifier applied to common tags. Seeded from the git remote by the azd preprovision hook.')
@minLength(1)
@maxLength(256)
param repository string

@description('Optional owner tag. Avoid personal data; prefer a team or service identifier.')
@maxLength(256)
param owner string = ''

@description('Optional cost-center tag.')
@maxLength(256)
param costCenter string = ''

@description('Creation timestamp seeded once by the azd preprovision hook.')
@minLength(25)
@maxLength(25)
param createdOn string

@description('Last-update timestamp refreshed by the azd preprovision hook.')
@minLength(25)
@maxLength(25)
param lastUpdatedOn string

var isPrivateOrHigher = deploymentProfile != 'core'
var isFull = deploymentProfile == 'full'

@description('Deploy the virtual network, subnets, NSGs and private DNS. Defaults on for private and full.')
param enableNetwork bool?

@description('Deploy the Key Vault catalog module. Defaults on for private and full.')
param enableKeyVault bool?

@description('Deploy the storage account catalog module. Defaults on for private and full.')
param enableStorage bool?

@description('Deploy Standard Azure Bastion. Defaults on for the full profile.')
param enableBastion bool?

@description('Deploy the Windows 11 Pro jumpbox. Defaults on for the full profile.')
param enableWindowsVm bool?

@description('Deploy the Ubuntu jumpbox. Defaults on for the full profile.')
param enableLinuxVm bool?

@description('Enable outbound internet from the jumpbox subnet through a NAT Gateway. Defaults on for full and must be disabled with Entra login for air-gapped deployments.')
param enableNatGateway bool?

@description('Install Microsoft Entra login extensions on jumpbox VMs. Defaults on for full and must match the NAT Gateway setting.')
param enableEntraLogin bool?

@description('Optional MDM application ID passed to AADLoginForWindows. Leave empty for Entra login without automatic MDM enrollment.')
@maxLength(36)
param windowsMdmId string = ''

@description('Create VM auto-shutdown schedules. Defaults on for the full profile.')
param enableShutdownSchedules bool?

@description('Create configured operator RBAC assignments. Disable when the deployer lacks roleAssignments/write.')
param enableRoleAssignments bool = true

@description('Turn on Key Vault purge protection. Off only for throwaway environments, such as pull request deployments, whose vault must be purged on teardown. It cannot be turned off on a vault that already has it.')
param enableKeyVaultPurgeProtection bool = true

@description('Base64-encoded JSON object overriding profile feature flags. Supported keys: network, keyVault, storage, bastion, windowsVm, linuxVm, natGateway, entraLogin, shutdownSchedules, roleAssignments, aiFoundry, documentIntelligence, aiSearch. AI services default off; aiSearch needs aiFoundry for its embedding deployment. natGateway and entraLogin must match.')
param featureOverridesBase64 string = 'e30='

@description('Comma-separated Entra user or group object IDs that receive VM login and private data-plane roles.')
param operatorPrincipalIdsCsv string = ''

@description('Explicitly approved AI public access. Private endpoints are not composed for AI services.')
@allowed([
  'Enabled'
  'Disabled'
])
param aiPublicNetworkAccess string = 'Disabled'

@description('Single approved workstation IPv4; blank keeps the default-deny firewall closed.')
@maxLength(15)
param aiAllowedClientIpv4 string = ''

param visionDeploymentName string = 'handwriting-vision'
param visionModel string = 'gpt-4.1'
param visionModelVersion string = '2025-04-14'
@description('Regional Standard capacity units (1,000 tokens per minute each). One real page can need about 10,000 image tokens in a single request.')
@minValue(1)
param visionCapacity int = 50

@description('Opt-in vision model comparison (#29): GPT-6 Astra, GPT-6.1 Sol and GPT-6.2 Astra next to the default GPT-6.2 Sol and GPT-4.1, each read by name through HANDWRITTEN_DOCS_VISION_MODEL.')
param visionComparison bool = false
@description('Deployment type for the GPT-6 models (the default GPT-6.2 Sol and the comparison ones): they are not offered as regional Standard. Prompts may be processed anywhere in the data zone.')
@allowed([
  'DataZoneStandard'
  'GlobalStandard'
])
param visionComparisonSku string = 'DataZoneStandard'
@description('Capacity units per GPT-6 deployment. A reasoning request is estimated at about 5,100 tokens (prompt plus a 4,000-token cap), so 30 requests a minute need about 153 units.')
@minValue(1)
param visionComparisonCapacity int = 200
@description('Region of the second Foundry account, for the GPT-6.2 models (the default GPT-6.2 Sol among them) the main region does not offer.')
param visionComparisonLocation string = 'eastus'
// Knowledge search embeddings (docs/decisions/0002-knowledge-search.md): a multimodal model
// for crop images, offered only as Global Standard (the one documented exception to regional
// processing), and a regional text model that Search can vectorize queries with natively.
param embeddingDeploymentName string = 'knowledge-embedding'
param embeddingModel string = 'Cohere-Embed-V5-Pro'
param embeddingModelFormat string = 'Cohere'
param embeddingModelVersion string = '1'
@description('Global Standard capacity units (one request and 1,000 tokens per minute each).')
@minValue(1)
param embeddingCapacity int = 100
param textEmbeddingDeploymentName string = 'knowledge-text-embedding'
param textEmbeddingModel string = 'text-embedding-3-large'
param textEmbeddingModelVersion string = '1'
@description('Regional Standard capacity units (1,000 tokens per minute each).')
@minValue(1)
param textEmbeddingCapacity int = 50

@description('Azure AI Search pricing tier for the knowledge search stage.')
@allowed([
  'basic'
  'standard'
])
param searchSku string = 'basic'
@description('Region of the Search service and its perimeter; empty means the main region. The embedding deployments stay in the main Foundry account (#60).')
param searchLocation string = ''

@description('VNet address space. Default subnet parameters are derived from this /22.')
param vnetAddressPrefix string = '10.42.0.0/22'

@description('Azure Bastion subnet. Azure requires /26 or larger.')
param bastionSubnetPrefix string = cidrSubnet(vnetAddressPrefix, 26, 0)

@description('Private jumpbox subnet.')
param jumpboxSubnetPrefix string = cidrSubnet(vnetAddressPrefix, 26, 1)

@description('Private endpoint subnet.')
param privateEndpointSubnetPrefix string = cidrSubnet(vnetAddressPrefix, 27, 4)

@description('Windows VM size.')
param windowsVmSize string = 'Standard_D4s_v5'

@description('Ubuntu VM size.')
param linuxVmSize string = 'Standard_D2s_v5'

@description('Windows 11 Pro Marketplace image.')
param windowsImage object = {
  publisher: 'MicrosoftWindowsDesktop'
  offer: 'windows-11'
  sku: 'win11-24h2-pro'
  version: 'latest'
}

@description('Ubuntu Server 24.04 LTS Marketplace image.')
param linuxImage object = {
  publisher: 'Canonical'
  offer: 'ubuntu-24_04-lts'
  sku: 'server'
  version: 'latest'
}

@description('Local Windows break-glass account name.')
param windowsAdminUsername string = 'azurelocaladmin'

@description('Local Ubuntu break-glass account name.')
param linuxAdminUsername string = 'azurelocaladmin'

@description('Log Analytics retention in days.')
@minValue(30)
@maxValue(730)
param logRetentionInDays int = 30

@description('Log Analytics daily ingestion cap in GB.')
@minValue(1)
param logDailyCapGb int = 1

@description('Local auto-shutdown time in HHmm format.')
@minLength(4)
@maxLength(4)
param shutdownTime string = '1900'

@description('Windows time zone ID used by Azure DevTest Lab auto-shutdown schedules.')
param shutdownTimeZone string = 'Eastern Standard Time'

// Resolved from infra/core/tenant-codes.json; an unlisted tenant fails here and in preflight.
var tenantCode = tenantCodeFor(tenant().tenantId)
var locationCode = locationCodeFor(location)
var shortUniqueSuffix = take(uniqueString(subscription().id, environmentName, location), 3)

var resourceGroupName = azName(
  abbreviations.resourceGroup,
  tenantCode,
  locationCode,
  subscriptionCode,
  environmentName,
  ''
)
var vnetName = azName(abbreviations.virtualNetwork, tenantCode, locationCode, subscriptionCode, environmentName, '')
var bastionNsgName = azName(
  abbreviations.networkSecurityGroup,
  tenantCode,
  locationCode,
  subscriptionCode,
  environmentName,
  'bastion'
)
var jumpboxNsgName = azName(
  abbreviations.networkSecurityGroup,
  tenantCode,
  locationCode,
  subscriptionCode,
  environmentName,
  'jumpboxes'
)
var privateEndpointNsgName = azName(
  abbreviations.networkSecurityGroup,
  tenantCode,
  locationCode,
  subscriptionCode,
  environmentName,
  'private-endpoints'
)
var jumpboxSubnetName = azName(
  abbreviations.subnet,
  tenantCode,
  locationCode,
  subscriptionCode,
  environmentName,
  'jumpboxes'
)
var privateEndpointSubnetName = azName(
  abbreviations.subnet,
  tenantCode,
  locationCode,
  subscriptionCode,
  environmentName,
  'private-endpoints'
)
var keyVaultName = globalName(
  abbreviations.keyVault,
  locationCode,
  subscriptionCode,
  environmentName,
  shortUniqueSuffix,
  '-',
  24
)
var keyVaultPrivateEndpointName = azName(
  abbreviations.privateEndpoint,
  tenantCode,
  locationCode,
  subscriptionCode,
  environmentName,
  'kv'
)
var keyVaultPrivateEndpointNicName = azName(
  abbreviations.privateEndpointNetworkInterface,
  tenantCode,
  locationCode,
  subscriptionCode,
  environmentName,
  'kv'
)
var storageAccountName = globalName(
  abbreviations.storageAccount,
  locationCode,
  subscriptionCode,
  environmentName,
  shortUniqueSuffix,
  '',
  24
)
var blobPrivateEndpointName = azName(
  abbreviations.privateEndpoint,
  tenantCode,
  locationCode,
  subscriptionCode,
  environmentName,
  'blob'
)
var blobPrivateEndpointNicName = azName(
  abbreviations.privateEndpointNetworkInterface,
  tenantCode,
  locationCode,
  subscriptionCode,
  environmentName,
  'blob'
)
var filePrivateEndpointName = azName(
  abbreviations.privateEndpoint,
  tenantCode,
  locationCode,
  subscriptionCode,
  environmentName,
  'file'
)
var filePrivateEndpointNicName = azName(
  abbreviations.privateEndpointNetworkInterface,
  tenantCode,
  locationCode,
  subscriptionCode,
  environmentName,
  'file'
)
var logAnalyticsName = azName(
  abbreviations.logAnalytics,
  tenantCode,
  locationCode,
  subscriptionCode,
  environmentName,
  ''
)
var appInsightsName = azName(
  abbreviations.applicationInsights,
  tenantCode,
  locationCode,
  subscriptionCode,
  environmentName,
  ''
)
var natGatewayName = azName(abbreviations.natGateway, tenantCode, locationCode, subscriptionCode, environmentName, '')
var natGatewayPublicIpName = azName(
  abbreviations.publicIp,
  tenantCode,
  locationCode,
  subscriptionCode,
  environmentName,
  'nat'
)
var bastionName = azName(abbreviations.bastion, tenantCode, locationCode, subscriptionCode, environmentName, '')
var bastionPublicIpName = azName(
  abbreviations.publicIp,
  tenantCode,
  locationCode,
  subscriptionCode,
  environmentName,
  'bastion'
)
var windowsVmName = azName(
  abbreviations.windowsVirtualMachine,
  tenantCode,
  locationCode,
  subscriptionCode,
  environmentName,
  ''
)
var windowsComputerName = shortName('w', environmentName, shortUniqueSuffix, 15)
var windowsNicName = azName(
  abbreviations.networkInterface,
  tenantCode,
  locationCode,
  subscriptionCode,
  environmentName,
  'win'
)
var linuxVmName = azName(
  abbreviations.linuxVirtualMachine,
  tenantCode,
  locationCode,
  subscriptionCode,
  environmentName,
  ''
)
var linuxNicName = azName(
  abbreviations.networkInterface,
  tenantCode,
  locationCode,
  subscriptionCode,
  environmentName,
  'lin'
)

var tags = commonTags(
  repository,
  tenantCode,
  environmentName,
  deploymentProfile,
  createdOn,
  lastUpdatedOn,
  owner,
  costCenter
)

// Profile defaults resolve here rather than in parameter defaults, which may
// only reference other parameters. An explicitly supplied value always wins,
// so the ladder sets the baseline and the caller keeps the final say.
var featureSettings = union(
  {
    aiFoundry: false
    documentIntelligence: false
    aiSearch: false
    network: enableNetwork ?? isPrivateOrHigher
    keyVault: enableKeyVault ?? isPrivateOrHigher
    storage: enableStorage ?? isPrivateOrHigher
    bastion: enableBastion ?? isFull
    windowsVm: enableWindowsVm ?? isFull
    linuxVm: enableLinuxVm ?? isFull
    natGateway: enableNatGateway ?? isFull
    entraLogin: enableEntraLogin ?? isFull
    shutdownSchedules: enableShutdownSchedules ?? isFull
    roleAssignments: enableRoleAssignments
  },
  json(base64ToString(featureOverridesBase64))
)
var deployBastion = bool(featureSettings.bastion)
var deployWindowsVm = bool(featureSettings.windowsVm)
var deployLinuxVm = bool(featureSettings.linuxVm)
var deployNatGateway = bool(featureSettings.natGateway)
var deployEntraLogin = bool(featureSettings.entraLogin)
var deployShutdownSchedules = bool(featureSettings.shutdownSchedules)
var assignRoles = bool(featureSettings.roleAssignments)
var deployAiFoundry = bool(featureSettings.aiFoundry)
var deployDocumentIntelligence = bool(featureSettings.documentIntelligence)
// scripts/preflight.ps1 rejects aiSearch without aiFoundry; the embedding
// deployment exists only when both are on.
var deployAiSearch = bool(featureSettings.aiSearch)
var deployEmbedding = deployAiFoundry && deployAiSearch
var searchRegion = empty(searchLocation) ? location : searchLocation
var searchLocationCode = locationCodeFor(searchRegion)
var deployAnyVm = deployWindowsVm || deployLinuxVm

// scripts/preflight.ps1 rejects inconsistent combinations with an actionable
// message. These derivations keep a direct `az deployment sub create` that
// bypasses the azd hooks from producing dangling references.
var deployNetwork = bool(featureSettings.network) || deployBastion || deployAnyVm
var deployKeyVault = bool(featureSettings.keyVault) || deployAnyVm
var deployStorage = bool(featureSettings.storage)

var operatorPrincipalIds = empty(operatorPrincipalIdsCsv)
  ? []
  : map(split(operatorPrincipalIdsCsv, ','), principalId => trim(principalId))

resource resourceGroup 'Microsoft.Resources/resourceGroups@2024-11-01' = {
  name: resourceGroupName
  location: location
  tags: tags
}

// #region modules
module monitoring './modules/monitoring/main.bicep' = {
  name: 'monitoring'
  scope: resourceGroup
  params: {
    name: logAnalyticsName
    location: location
    tags: tags
    applicationInsightsName: appInsightsName
    retentionInDays: logRetentionInDays
    dailyCapGb: logDailyCapGb
  }
}

module aiFoundry './modules/ai-foundry/main.bicep' = if (deployAiFoundry) {
  name: 'ai-foundry'
  scope: resourceGroup
  params: {
    name: globalName(
      abbreviations.aiFoundry,
      locationCode,
      subscriptionCode,
      environmentName,
      shortUniqueSuffix,
      '-',
      64
    )
    projectName: azName(abbreviations.aiFoundryProject, tenantCode, locationCode, subscriptionCode, environmentName, '')
    location: location
    tags: tags
    publicNetworkAccess: aiPublicNetworkAccess
    allowedClientIpv4: aiAllowedClientIpv4
    operatorPrincipalIds: operatorPrincipalIds
    enableRoleAssignments: assignRoles
    logAnalyticsWorkspaceId: monitoring.outputs.logAnalyticsWorkspaceId
    grantModelInference: deployEmbedding
    // Search calls the embedding and chat deployments with its own identity
    // (query vectors, knowledge-base planning). Foundry's IP firewall admits
    // that only through the trusted-services bypass (docs/decisions/0002-knowledge-search.md).
    networkBypass: deployEmbedding ? 'AzureServices' : 'None'
    serviceInferencePrincipalIds: deployEmbedding ? [aiSearch!.outputs.principalId] : []
    deployments: concat(
      [
        {
          name: visionDeploymentName
          model: visionModel
          version: visionModelVersion
          sku: 'Standard'
          capacity: visionCapacity
        }
      ],
      visionComparison ? mainRegionComparisonDeployments : [],
      deployEmbedding
        ? [
            {
              name: embeddingDeploymentName
              model: embeddingModel
              format: embeddingModelFormat
              version: embeddingModelVersion
              sku: 'GlobalStandard'
              capacity: embeddingCapacity
            }
            {
              name: textEmbeddingDeploymentName
              model: textEmbeddingModel
              version: textEmbeddingModelVersion
              sku: 'Standard'
              capacity: textEmbeddingCapacity
            }
          ]
        : []
    )
  }
}

// GPT-6 models (#29). Names are read back as outputs by the recognize stage
// (src/handwritten_docs/config.py, VISION_MODELS); versions are pinned. GPT-6.2 Sol, the
// default vision model, deploys with Foundry; the others only with the comparison opt-in.
var mainRegionComparisonDeployments = [
  {
    name: 'handwriting-gpt-6-astra'
    model: 'gpt-6-astra'
    version: '2026-09-03'
    sku: visionComparisonSku
    capacity: visionComparisonCapacity
  }
  {
    name: 'handwriting-gpt-6-1-sol'
    model: 'gpt-6.1-sol'
    version: '2026-09-29'
    sku: visionComparisonSku
    capacity: visionComparisonCapacity
  }
]
var defaultVisionDeployment = {
  name: 'handwriting-gpt-6-2-sol'
  model: 'gpt-6.2-sol'
  version: '2026-11-17'
  sku: visionComparisonSku
  capacity: visionComparisonCapacity
}
var secondRegionComparisonDeployments = [
  {
    name: 'handwriting-gpt-6-2-astra'
    model: 'gpt-6.2-astra'
    version: '2026-11-17'
    sku: visionComparisonSku
    capacity: visionComparisonCapacity
  }
]
var deployVisionComparison = deployAiFoundry && visionComparison

// GPT-6.2 is not offered in the main region: a second account with the same single-IPv4
// firewall, Entra-only access and operator roles. It holds the default vision model, so it
// deploys with Foundry; its module name predates that and is kept so no resource is replaced.
module aiFoundryCompare './modules/ai-foundry/main.bicep' = if (deployAiFoundry) {
  name: 'ai-foundry-compare'
  scope: resourceGroup
  params: {
    name: globalName(
      abbreviations.aiFoundry,
      locationCodeFor(visionComparisonLocation),
      subscriptionCode,
      environmentName,
      shortUniqueSuffix,
      '-',
      64
    )
    projectName: azName(
      abbreviations.aiFoundryProject,
      tenantCode,
      locationCodeFor(visionComparisonLocation),
      subscriptionCode,
      environmentName,
      ''
    )
    location: visionComparisonLocation
    tags: tags
    publicNetworkAccess: aiPublicNetworkAccess
    allowedClientIpv4: aiAllowedClientIpv4
    operatorPrincipalIds: operatorPrincipalIds
    enableRoleAssignments: assignRoles
    logAnalyticsWorkspaceId: monitoring.outputs.logAnalyticsWorkspaceId
    deployments: concat([defaultVisionDeployment], visionComparison ? secondRegionComparisonDeployments : [])
  }
}

module aiSearch './modules/ai-search/main.bicep' = if (deployAiSearch) {
  name: 'ai-search'
  scope: resourceGroup
  params: {
    name: globalName(
      abbreviations.searchService,
      searchLocationCode,
      subscriptionCode,
      environmentName,
      shortUniqueSuffix,
      '-',
      60
    )
    location: searchRegion
    tags: tags
    sku: searchSku
    perimeterName: azName(
      abbreviations.networkSecurityPerimeter,
      tenantCode,
      searchLocationCode,
      subscriptionCode,
      environmentName,
      ''
    )
    agentSubscriptionId: subscription().subscriptionId
    publicNetworkAccess: aiPublicNetworkAccess
    allowedClientIpv4: aiAllowedClientIpv4
    operatorPrincipalIds: operatorPrincipalIds
    enableRoleAssignments: assignRoles
    logAnalyticsWorkspaceId: monitoring.outputs.logAnalyticsWorkspaceId
  }
}

module documentIntelligence './modules/document-intelligence/main.bicep' = if (deployDocumentIntelligence) {
  name: 'document-intelligence'
  scope: resourceGroup
  params: {
    name: globalName(
      abbreviations.documentIntelligence,
      locationCode,
      subscriptionCode,
      environmentName,
      shortUniqueSuffix,
      '-',
      64
    )
    location: location
    tags: tags
    publicNetworkAccess: aiPublicNetworkAccess
    allowedClientIpv4: aiAllowedClientIpv4
    operatorPrincipalIds: operatorPrincipalIds
    enableRoleAssignments: assignRoles
    logAnalyticsWorkspaceId: monitoring.outputs.logAnalyticsWorkspaceId
  }
}

module natGateway './modules/nat-gateway/main.bicep' = if (deployNetwork) {
  name: 'nat-gateway'
  scope: resourceGroup
  params: {
    name: natGatewayName
    publicIpName: natGatewayPublicIpName
    location: location
    tags: tags
    enabled: deployNatGateway
  }
}

module network './modules/network/main.bicep' = if (deployNetwork) {
  name: 'network'
  scope: resourceGroup
  params: {
    name: vnetName
    bastionNetworkSecurityGroupName: bastionNsgName
    jumpboxNetworkSecurityGroupName: jumpboxNsgName
    privateEndpointNetworkSecurityGroupName: privateEndpointNsgName
    jumpboxSubnetName: jumpboxSubnetName
    privateEndpointSubnetName: privateEndpointSubnetName
    location: location
    tags: tags
    vnetAddressPrefix: vnetAddressPrefix
    bastionSubnetPrefix: bastionSubnetPrefix
    jumpboxSubnetPrefix: jumpboxSubnetPrefix
    privateEndpointSubnetPrefix: privateEndpointSubnetPrefix
    enableNatGateway: deployNatGateway
    natGatewayId: deployNetwork ? natGateway!.outputs.natGatewayId : ''
  }
}

module privateDns './modules/private-dns/main.bicep' = if (deployNetwork) {
  name: 'private-dns'
  scope: resourceGroup
  params: {
    name: 'private-dns'
    location: 'global'
    tags: tags
    virtualNetworkId: deployNetwork ? network!.outputs.virtualNetworkId : ''
  }
}

module keyVault './modules/key-vault/main.bicep' = if (deployKeyVault) {
  name: 'key-vault'
  scope: resourceGroup
  params: {
    name: keyVaultName
    privateEndpointName: keyVaultPrivateEndpointName
    privateEndpointNetworkInterfaceName: keyVaultPrivateEndpointNicName
    location: location
    tags: tags
    privateEndpointSubnetId: deployNetwork ? network!.outputs.privateEndpointSubnetId : ''
    privateDnsZoneId: deployNetwork ? privateDns!.outputs.keyVaultZoneId : ''
    logAnalyticsWorkspaceId: monitoring.outputs.logAnalyticsWorkspaceId
    enableWindowsVm: deployWindowsVm
    enableLinuxVm: deployLinuxVm
    windowsAdminUsername: windowsAdminUsername
    linuxAdminUsername: linuxAdminUsername
    enableRoleAssignments: assignRoles
    operatorPrincipalIds: operatorPrincipalIds
    enablePurgeProtection: enableKeyVaultPurgeProtection
  }
}

module storage './modules/storage/main.bicep' = if (deployStorage) {
  name: 'storage'
  scope: resourceGroup
  params: {
    name: storageAccountName
    blobPrivateEndpointName: blobPrivateEndpointName
    blobPrivateEndpointNetworkInterfaceName: blobPrivateEndpointNicName
    filePrivateEndpointName: filePrivateEndpointName
    filePrivateEndpointNetworkInterfaceName: filePrivateEndpointNicName
    location: location
    tags: tags
    privateEndpointSubnetId: deployNetwork ? network!.outputs.privateEndpointSubnetId : ''
    blobPrivateDnsZoneId: deployNetwork ? privateDns!.outputs.blobZoneId : ''
    filePrivateDnsZoneId: deployNetwork ? privateDns!.outputs.fileZoneId : ''
    logAnalyticsWorkspaceId: monitoring.outputs.logAnalyticsWorkspaceId
    enableRoleAssignments: assignRoles
    operatorPrincipalIds: operatorPrincipalIds
  }
}

module bastion './modules/bastion/main.bicep' = if (deployBastion) {
  name: 'bastion'
  scope: resourceGroup
  params: {
    name: bastionName
    publicIpName: bastionPublicIpName
    location: location
    tags: tags
    bastionSubnetId: deployNetwork ? network!.outputs.bastionSubnetId : ''
    logAnalyticsWorkspaceId: monitoring.outputs.logAnalyticsWorkspaceId
  }
}

module jumpboxes './modules/jumpboxes/main.bicep' = if (deployAnyVm) {
  name: 'jumpboxes'
  scope: resourceGroup
  params: {
    windowsVmName: windowsVmName
    windowsComputerName: windowsComputerName
    windowsNicName: windowsNicName
    linuxVmName: linuxVmName
    linuxNicName: linuxNicName
    location: location
    tags: tags
    jumpboxSubnetId: deployNetwork ? network!.outputs.jumpboxSubnetId : ''
    deployWindowsVm: deployWindowsVm
    deployLinuxVm: deployLinuxVm
    windowsVmSize: windowsVmSize
    linuxVmSize: linuxVmSize
    windowsImage: windowsImage
    linuxImage: linuxImage
    windowsAdminUsername: windowsAdminUsername
    windowsAdminPassword: deployWindowsVm ? deployedKeyVault.getSecret('windows-admin-password') : ''
    linuxAdminUsername: linuxAdminUsername
    linuxAdminPassword: deployLinuxVm ? deployedKeyVault.getSecret('linux-admin-password') : ''
    enableEntraLogin: deployEntraLogin
    windowsMdmId: windowsMdmId
    credentialRotationTag: lastUpdatedOn
    enableShutdownSchedules: deployShutdownSchedules
    shutdownTime: shutdownTime
    shutdownTimeZone: shutdownTimeZone
    enableRoleAssignments: assignRoles
    operatorPrincipalIds: operatorPrincipalIds
  }
  dependsOn: [
    keyVault
  ]
}
// #endregion modules

resource deployedKeyVault 'Microsoft.KeyVault/vaults@2024-11-01' existing = {
  name: keyVaultName
  scope: resourceGroup
}

output AZURE_RESOURCE_GROUP string = resourceGroup.name
output AZURE_DEPLOYMENT_PROFILE string = deploymentProfile
output AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT string = deployDocumentIntelligence
  ? documentIntelligence!.outputs.endpoint
  : ''
output AZURE_OPENAI_ENDPOINT string = deployAiFoundry ? aiFoundry!.outputs.openAiEndpoint : ''
output AZURE_AI_PROJECT_ENDPOINT string = deployAiFoundry ? aiFoundry!.outputs.projectEndpoint : ''
output AZURE_AI_FOUNDRY_NAME string = deployAiFoundry ? aiFoundry!.outputs.name : ''
output AZURE_AI_PROJECT_NAME string = deployAiFoundry ? aiFoundry!.outputs.projectName : ''
output AZURE_DOCUMENT_INTELLIGENCE_NAME string = deployDocumentIntelligence ? documentIntelligence!.outputs.name : ''
output AZURE_VISION_DEPLOYMENT string = deployAiFoundry ? visionDeploymentName : ''
output AZURE_VISION_MODEL string = deployAiFoundry ? visionModel : ''
output AZURE_VISION_MODEL_VERSION string = deployAiFoundry ? visionModelVersion : ''
output AZURE_VISION_COMPARE_OPENAI_ENDPOINT string = deployAiFoundry ? aiFoundryCompare!.outputs.openAiEndpoint : ''
output AZURE_VISION_GPT6_ASTRA_DEPLOYMENT string = deployVisionComparison ? mainRegionComparisonDeployments[0].name : ''
output AZURE_VISION_GPT61_SOL_DEPLOYMENT string = deployVisionComparison ? mainRegionComparisonDeployments[1].name : ''
output AZURE_VISION_GPT62_ASTRA_DEPLOYMENT string = deployVisionComparison
  ? secondRegionComparisonDeployments[0].name
  : ''
output AZURE_VISION_GPT62_SOL_DEPLOYMENT string = deployAiFoundry ? defaultVisionDeployment.name : ''
output AZURE_SEARCH_ENDPOINT string = deployAiSearch ? aiSearch!.outputs.endpoint : ''
output AZURE_SEARCH_NAME string = deployAiSearch ? aiSearch!.outputs.name : ''
output AZURE_AI_MODELS_ENDPOINT string = deployEmbedding ? aiFoundry!.outputs.modelsEndpoint : ''
output AZURE_EMBEDDING_DEPLOYMENT string = deployEmbedding ? embeddingDeploymentName : ''
output AZURE_EMBEDDING_MODEL string = deployEmbedding ? embeddingModel : ''
output AZURE_EMBEDDING_MODEL_VERSION string = deployEmbedding ? embeddingModelVersion : ''
output AZURE_TEXT_EMBEDDING_DEPLOYMENT string = deployEmbedding ? textEmbeddingDeploymentName : ''
output AZURE_TEXT_EMBEDDING_MODEL string = deployEmbedding ? textEmbeddingModel : ''
output AZURE_TEXT_EMBEDDING_MODEL_VERSION string = deployEmbedding ? textEmbeddingModelVersion : ''
output AZURE_VIRTUAL_NETWORK_NAME string = deployNetwork ? network!.outputs.virtualNetworkName : ''
output AZURE_KEY_VAULT_NAME string = deployKeyVault ? keyVault!.outputs.name : ''
output AZURE_STORAGE_ACCOUNT_NAME string = deployStorage ? storage!.outputs.name : ''
output AZURE_LOG_ANALYTICS_WORKSPACE_ID string = monitoring.outputs.logAnalyticsWorkspaceId
output AZURE_APPLICATION_INSIGHTS_NAME string = monitoring.outputs.applicationInsightsName
output AZURE_BASTION_NAME string = deployBastion ? bastion!.outputs.name : ''
output AZURE_WINDOWS_VM_NAME string = deployWindowsVm ? jumpboxes!.outputs.windowsVmName : ''
output AZURE_LINUX_VM_NAME string = deployLinuxVm ? jumpboxes!.outputs.linuxVmName : ''
