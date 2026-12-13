function Assert-HandwritingClientIpv4 {
    param([Parameter(Mandatory)] [AllowEmptyString()] [string] $Value)

    $address = $null
    if (-not [Net.IPAddress]::TryParse($Value, [ref] $address) -or
        $address.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork -or
        $address.ToString() -cne $Value) {
        throw 'AZURE_AI_ALLOWED_CLIENT_IPV4 must be one canonical IPv4 address, not a CIDR, hostname or IPv6 address.'
    }
    $bytes = $address.GetAddressBytes()
    if ($bytes[0] -eq 0 -or $bytes[0] -eq 10 -or $bytes[0] -eq 127 -or $bytes[0] -ge 224 -or
        ($bytes[0] -eq 169 -and $bytes[1] -eq 254) -or
        ($bytes[0] -eq 172 -and $bytes[1] -ge 16 -and $bytes[1] -le 31) -or
        ($bytes[0] -eq 192 -and $bytes[1] -eq 168) -or
        ($bytes[0] -eq 100 -and $bytes[1] -ge 64 -and $bytes[1] -le 127)) {
        throw 'AZURE_AI_ALLOWED_CLIENT_IPV4 must be the approved public workstation egress address.'
    }
}

function Get-HandwritingDeploymentSettings {
    param([Parameter(Mandatory)] [scriptblock] $ReadValue)

    $defaults = [ordered] @{
        AZURE_AI_PUBLIC_NETWORK_ACCESS = 'Disabled'
        AZURE_AI_ALLOWED_CLIENT_IPV4 = ''
        AZURE_VISION_DEPLOYMENT = 'handwriting-vision'
        AZURE_VISION_MODEL = 'gpt-4.1'
        AZURE_VISION_MODEL_VERSION = '2025-04-14'
        AZURE_VISION_CAPACITY = '50'
        AZURE_VISION_COMPARISON = 'false'
        AZURE_VISION_COMPARISON_SKU = 'DataZoneStandard'
        AZURE_VISION_COMPARISON_CAPACITY = '200'
        AZURE_VISION_COMPARISON_LOCATION = 'eastus'
    }
    $settings = @{}
    foreach ($name in $defaults.Keys) {
        $value = & $ReadValue $name
        $settings[$name] = if ([string]::IsNullOrWhiteSpace($value)) { $defaults[$name] } else { $value.Trim() }
    }
    return $settings
}

function Assert-HandwritingDeploymentSettings {
    param(
        [Parameter(Mandatory)] [hashtable] $Settings,
        [Parameter(Mandatory)] [bool] $AssignRoles,
        [Parameter(Mandatory)] [int] $OperatorCount
    )

    if ($Settings.AZURE_AI_PUBLIC_NETWORK_ACCESS -cne 'Enabled') {
        throw 'AI opt-ins currently require explicitly approved public access. Private AI endpoints are not composed; do not enable AI services until a reachable access design is approved.'
    }
    Assert-HandwritingClientIpv4 -Value $Settings.AZURE_AI_ALLOWED_CLIENT_IPV4
    if (-not $AssignRoles -or $OperatorCount -lt 1) {
        throw 'AI opt-ins require roleAssignments and at least one explicit AZURE_OPERATOR_PRINCIPAL_IDS entry.'
    }
    if ($Settings.AZURE_VISION_DEPLOYMENT -cnotmatch '^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$') {
        throw 'AZURE_VISION_DEPLOYMENT must be a valid 1-64 character deployment name.'
    }
    if ($Settings.AZURE_VISION_MODEL -cnotmatch '^[a-z0-9][a-z0-9.-]+$' -or
        $Settings.AZURE_VISION_MODEL_VERSION -cnotmatch '^\d{4}-\d{2}-\d{2}$') {
        throw 'AI model name and pinned yyyy-MM-dd version are required; latest is not supported.'
    }
    $capacity = 0
    if (-not [int]::TryParse($Settings.AZURE_VISION_CAPACITY, [ref] $capacity) -or $capacity -lt 1) {
        throw 'AZURE_VISION_CAPACITY must be a positive integer.'
    }
    if ($Settings.AZURE_VISION_COMPARISON -cnotin @('true', 'false')) {
        throw 'AZURE_VISION_COMPARISON must be true or false.'
    }
    if ($Settings.AZURE_VISION_COMPARISON_SKU -cnotin @('DataZoneStandard', 'GlobalStandard')) {
        throw 'AZURE_VISION_COMPARISON_SKU must be DataZoneStandard or GlobalStandard.'
    }
    if (-not [int]::TryParse($Settings.AZURE_VISION_COMPARISON_CAPACITY, [ref] $capacity) -or $capacity -lt 1) {
        throw 'AZURE_VISION_COMPARISON_CAPACITY must be a positive integer.'
    }
    if ($Settings.AZURE_VISION_COMPARISON_LOCATION -cnotmatch '^[a-z][a-z0-9]+$') {
        throw 'AZURE_VISION_COMPARISON_LOCATION must be an Azure region name.'
    }
}

# GPT-6 models (#29), pinned as in infra/main.bicep; Region is 'main' (the deployment region)
# or 'compare' (AZURE_VISION_COMPARISON_LOCATION, for models the main region lacks). Default
# marks the default vision model, deployed with Foundry; the others need AZURE_VISION_COMPARISON.
$HandwritingComparisonModels = @(
    @{ Name = 'gpt-6-astra'; Version = '2026-09-03'; Region = 'main'; Default = $false }
    @{ Name = 'gpt-6.1-sol'; Version = '2026-09-29'; Region = 'main'; Default = $false }
    @{ Name = 'gpt-6.2-astra'; Version = '2026-11-17'; Region = 'compare'; Default = $false }
    @{ Name = 'gpt-6.2-sol'; Version = '2026-11-17'; Region = 'compare'; Default = $true }
)

function Assert-ModelDeploymentAvailable {
    param(
        [Parameter(Mandatory)] [object[]] $Models,
        [Parameter(Mandatory)] [object[]] $Usage,
        [Parameter(Mandatory)] [string] $Name,
        [Parameter(Mandatory)] [string] $Version,
        [Parameter(Mandatory)] [string] $Sku,
        [Parameter(Mandatory)] [int] $Capacity
    )

    $matches = @($Models | Where-Object {
        $_.kind -eq 'AIServices' -and $_.model.name -ceq $Name -and $_.model.version -ceq $Version
    })
    if ($matches.Count -ne 1) {
        throw "Model $Name $Version is unavailable or ambiguous in its region."
    }
    $model = $matches[0].model
    if ($model.lifecycleStatus -in @('Deprecated', 'Disabled') -or
        ($model.deprecation.inference -and [DateTimeOffset]::Parse($model.deprecation.inference) -le [DateTimeOffset]::UtcNow)) {
        throw "Model $Name is retired or disabled. Obtain approval for a replacement."
    }
    $skus = @($model.skus | Where-Object name -CEQ $Sku)
    if ($skus.Count -ne 1) {
        throw "Model $Name is not offered as $Sku in its region; no other deployment type is substituted."
    }
    $limits = $skus[0].capacity
    if (($null -ne $limits.minimum -and $Capacity -lt $limits.minimum) -or
        ($null -ne $limits.maximum -and $Capacity -gt $limits.maximum) -or
        ($null -ne $limits.step -and $limits.step -gt 0 -and
            (($Capacity - [int] $limits.minimum) % $limits.step) -ne 0)) {
        throw "Requested capacity for $Name does not satisfy the advertised SKU limits."
    }
    $quotas = @($Usage | Where-Object { $_.name.value -ceq $skus[0].usageName })
    if ($quotas.Count -ne 1 -or $null -eq $quotas[0].limit -or $null -eq $quotas[0].currentValue -or
        ($quotas[0].limit - $quotas[0].currentValue) -lt $Capacity) {
        throw "Quota for $Name is missing or insufficient; no automatic quota increase is permitted."
    }
}

function Assert-HandwritingComparisonQuota {
    param(
        [Parameter(Mandatory)] [hashtable] $Settings,
        [Parameter(Mandatory)] [object[]] $MainModels,
        [Parameter(Mandatory)] [object[]] $MainUsage,
        [Parameter(Mandatory)] [object[]] $CompareModels,
        [Parameter(Mandatory)] [object[]] $CompareUsage
    )

    $comparison = $Settings.AZURE_VISION_COMPARISON -ceq 'true'
    foreach ($entry in @($HandwritingComparisonModels | Where-Object { $_.Default -or $comparison })) {
        $models, $usage = if ($entry.Region -eq 'main') { $MainModels, $MainUsage } else { $CompareModels, $CompareUsage }
        Assert-ModelDeploymentAvailable -Models $models -Usage $usage -Name $entry.Name -Version $entry.Version `
            -Sku $Settings.AZURE_VISION_COMPARISON_SKU -Capacity ([int] $Settings.AZURE_VISION_COMPARISON_CAPACITY)
    }
}

function Assert-HandwritingModelQuota {
    param(
        [Parameter(Mandatory)] [hashtable] $Settings,
        [Parameter(Mandatory)] [object[]] $Models,
        [Parameter(Mandatory)] [object[]] $Usage
    )

    $matches = @($Models | Where-Object {
        $_.kind -eq 'AIServices' -and $_.model.name -ceq $Settings.AZURE_VISION_MODEL -and
        $_.model.version -ceq $Settings.AZURE_VISION_MODEL_VERSION
    })
    if ($matches.Count -ne 1) {
        throw 'Pinned vision model/version is unavailable or ambiguous in the selected region.'
    }
    $model = $matches[0].model
    if ($model.lifecycleStatus -in @('Deprecated', 'Disabled') -or
        ($model.deprecation.inference -and [DateTimeOffset]::Parse($model.deprecation.inference) -le [DateTimeOffset]::UtcNow)) {
        throw 'The pinned vision model is retired or disabled. Obtain approval for a replacement.'
    }
    $skus = @($model.skus | Where-Object name -CEQ 'Standard')
    if ($skus.Count -ne 1) {
        throw 'Regional Standard SKU is unavailable; no global or provisioned fallback is permitted.'
    }
    $capacity = [int] $Settings.AZURE_VISION_CAPACITY
    $limits = $skus[0].capacity
    if (($null -ne $limits.minimum -and $capacity -lt $limits.minimum) -or
        ($null -ne $limits.maximum -and $capacity -gt $limits.maximum) -or
        ($null -ne $limits.step -and $limits.step -gt 0 -and
            (($capacity - [int] $limits.minimum) % $limits.step) -ne 0)) {
        throw 'Requested capacity does not satisfy the advertised model SKU limits.'
    }
    $quotas = @($Usage | Where-Object { $_.name.value -ceq $skus[0].usageName })
    if ($quotas.Count -ne 1 -or $null -eq $quotas[0].limit -or $null -eq $quotas[0].currentValue -or
        ($quotas[0].limit - $quotas[0].currentValue) -lt $capacity) {
        throw 'Regional model quota is missing or insufficient; no automatic quota increase is permitted.'
    }
}

function Get-KnowledgeSearchSettings {
    param([Parameter(Mandatory)] [scriptblock] $ReadValue)

    $defaults = [ordered] @{
        AZURE_EMBEDDING_DEPLOYMENT = 'knowledge-embedding'
        AZURE_EMBEDDING_MODEL = 'Cohere-Embed-V5-Pro'
        AZURE_EMBEDDING_MODEL_VERSION = '1'
        AZURE_EMBEDDING_CAPACITY = '100'
        AZURE_TEXT_EMBEDDING_DEPLOYMENT = 'knowledge-text-embedding'
        AZURE_TEXT_EMBEDDING_MODEL = 'text-embedding-3-large'
        AZURE_TEXT_EMBEDDING_MODEL_VERSION = '1'
        AZURE_TEXT_EMBEDDING_CAPACITY = '50'
        AZURE_SEARCH_SKU = 'basic'
    }
    $settings = @{}
    foreach ($name in $defaults.Keys) {
        $value = & $ReadValue $name
        $settings[$name] = if ([string]::IsNullOrWhiteSpace($value)) { $defaults[$name] } else { $value.Trim() }
    }
    return $settings
}

function Assert-KnowledgeSearchSettings {
    param(
        [Parameter(Mandatory)] [hashtable] $Settings,
        [Parameter(Mandatory)] [bool] $AiFoundry
    )

    if (-not $AiFoundry) {
        throw 'aiSearch needs aiFoundry: the embedding deployment and the hosted agent live in the Foundry account.'
    }
    # AZURE_EMBEDDING_*: the multimodal model for crop images; AZURE_TEXT_EMBEDDING_*: the text model
    # Search can vectorize queries with natively (docs/decisions/0002-knowledge-search.md).
    foreach ($prefix in @('AZURE_EMBEDDING', 'AZURE_TEXT_EMBEDDING')) {
        if ($Settings["${prefix}_DEPLOYMENT"] -cnotmatch '^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$') {
            throw "${prefix}_DEPLOYMENT must be a valid 1-64 character deployment name."
        }
        # Partner and OpenAI embedding models publish integer versions ('1'), others dated ones; latest is never accepted.
        if ($Settings["${prefix}_MODEL"] -cnotmatch '^[A-Za-z0-9][A-Za-z0-9.-]+$' -or
            $Settings["${prefix}_MODEL_VERSION"] -cnotmatch '^(\d{1,4}|\d{4}-\d{2}-\d{2})$') {
            throw "${prefix}_MODEL and a pinned ${prefix}_MODEL_VERSION are required; latest is not supported."
        }
        $capacity = 0
        if (-not [int]::TryParse($Settings["${prefix}_CAPACITY"], [ref] $capacity) -or $capacity -lt 1) {
            throw "${prefix}_CAPACITY must be a positive integer."
        }
    }
    if ($Settings.AZURE_EMBEDDING_DEPLOYMENT -ceq $Settings.AZURE_TEXT_EMBEDDING_DEPLOYMENT) {
        throw 'AZURE_EMBEDDING_DEPLOYMENT and AZURE_TEXT_EMBEDDING_DEPLOYMENT must differ.'
    }
    if ($Settings.AZURE_SEARCH_SKU -cnotin @('basic', 'standard')) {
        throw 'AZURE_SEARCH_SKU must be basic or standard.'
    }
}

function Assert-EmbeddingModelQuota {
    param(
        [Parameter(Mandatory)] [hashtable] $Settings,
        [Parameter(Mandatory)] [object[]] $Models,
        [Parameter(Mandatory)] [object[]] $Usage,
        [ValidateSet('AZURE_EMBEDDING', 'AZURE_TEXT_EMBEDDING')] [string] $Prefix = 'AZURE_EMBEDDING'
    )

    # The one documented Global Standard exception (docs/decisions/0002-knowledge-search.md):
    # the multimodal embedding model is offered only as Global Standard. The text model stays regional.
    $skuName = if ($Prefix -ceq 'AZURE_EMBEDDING') { 'GlobalStandard' } else { 'Standard' }
    $matches = @($Models | Where-Object {
        $_.kind -eq 'AIServices' -and $_.model.name -ceq $Settings["${Prefix}_MODEL"] -and
        $_.model.version -ceq $Settings["${Prefix}_MODEL_VERSION"]
    })
    if ($matches.Count -ne 1) {
        throw 'Pinned embedding model/version is unavailable or ambiguous in the selected region.'
    }
    $model = $matches[0].model
    if ($model.lifecycleStatus -in @('Deprecated', 'Disabled') -or
        ($model.deprecation.inference -and [DateTimeOffset]::Parse($model.deprecation.inference) -le [DateTimeOffset]::UtcNow)) {
        throw 'The pinned embedding model is retired or disabled. Obtain approval for a replacement.'
    }
    $skus = @($model.skus | Where-Object name -CEQ $skuName)
    if ($skus.Count -ne 1) {
        throw "The approved $skuName SKU of $Prefix is unavailable in the selected region; no other SKU is permitted."
    }
    $capacity = [int] $Settings["${Prefix}_CAPACITY"]
    $limits = $skus[0].capacity
    if (($null -ne $limits.minimum -and $capacity -lt $limits.minimum) -or
        ($null -ne $limits.maximum -and $capacity -gt $limits.maximum)) {
        throw 'Requested embedding capacity does not satisfy the advertised model SKU limits.'
    }
    $quotas = @($Usage | Where-Object { $_.name.value -ceq $skus[0].usageName })
    if ($quotas.Count -ne 1 -or $null -eq $quotas[0].limit -or $null -eq $quotas[0].currentValue -or
        ($quotas[0].limit - $quotas[0].currentValue) -lt $capacity) {
        throw 'Embedding model quota is missing or insufficient; no automatic quota increase is permitted.'
    }
}
