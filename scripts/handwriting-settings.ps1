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
        AZURE_SEARCH_LOCATION = ''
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
    # Empty means the main region (#60).
    if ($Settings.AZURE_SEARCH_LOCATION -and $Settings.AZURE_SEARCH_LOCATION -cnotmatch '^[a-z][a-z0-9]+$') {
        throw 'AZURE_SEARCH_LOCATION must be an Azure region name or empty.'
    }
}
