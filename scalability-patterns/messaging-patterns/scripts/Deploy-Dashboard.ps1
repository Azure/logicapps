<#
.SYNOPSIS
Deploys a pattern's Azure Monitor workbook to the pattern resource group.

.DESCRIPTION
Uses infra/dashboard.bicep with patterns/<Pattern>/dashboard/workbook.json. The workbook links to the
Application Insights resource recorded in results/<Pattern>/deployment.json, so run Deploy-Pattern.ps1
first. Deploy-Pattern.ps1 calls this script after it deploys the infrastructure.

.EXAMPLE
./scripts/Deploy-Dashboard.ps1 -Pattern 02-batch-window
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Pattern
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Common.ps1')

$workbookFile = Join-Path (Get-PatternDir $Pattern) 'dashboard\workbook.json'
if (-not (Test-Path $workbookFile)) {
    & (Join-Path $PSScriptRoot 'New-Dashboard.ps1') -Pattern $Pattern
}

$outputs = Get-DeploymentOutputs $Pattern
$resourceGroup = $outputs.resourceGroup

$stagingDir = Join-Path (Get-KitRoot) ".staging\$Pattern"
New-Item -ItemType Directory -Path $stagingDir -Force | Out-Null
$parametersFile = Join-Path $stagingDir 'dashboard.parameters.json'
[ordered]@{
    '$schema'      = 'https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#'
    contentVersion = '1.0.0.0'
    parameters     = [ordered]@{
        patternId      = @{ value = $Pattern }
        appInsightsId  = @{ value = $outputs.appInsightsId }
        serializedData = @{ value = (Get-Content $workbookFile -Raw) }
    }
} | ConvertTo-Json -Depth 10 | Set-Content -Path $parametersFile -Encoding utf8NoBOM

Write-Host "Deploying workbook to $resourceGroup ..."
Invoke-Az deployment group create -g $resourceGroup -n "msgpat-$Pattern-dashboard" `
    --template-file (Join-Path (Get-KitRoot) 'infra\dashboard.bicep') `
    --parameters "@$parametersFile" -o none
Write-Host "Workbook deployed. Open it from the Application Insights resource under Workbooks: 'Messaging pattern - $Pattern'."
