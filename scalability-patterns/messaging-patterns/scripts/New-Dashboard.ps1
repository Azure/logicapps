<#
.SYNOPSIS
Builds an Azure Monitor workbook from a pattern's KQL queries.

.DESCRIPTION
Reads patterns/<Pattern>/queries/*.kql, or the shared scripts/queries/*.kql when the pattern has no
queries folder, and writes patterns/<Pattern>/dashboard/workbook.json. The workbook has a time range
parameter and a workflow parameter that replace the {{startUtc}}, {{endUtc}} and {{workflowName}}
placeholders. Deploy it with scripts/Deploy-Dashboard.ps1.

.EXAMPLE
./scripts/New-Dashboard.ps1 -Pattern 02-batch-window
./scripts/New-Dashboard.ps1 -All
#>
[CmdletBinding()]
param(
    [string]$Pattern,
    [switch]$All
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Common.ps1')

function New-PatternWorkbook([string]$PatternName) {
    $patternDir = Get-PatternDir $PatternName
    $params = Get-PatternParams $PatternName
    $workflow = $params.measurement.workflowName
    if (-not $workflow) { throw "params.json for '$PatternName' has no measurement.workflowName." }

    $queryDir = Join-Path $patternDir 'queries'
    if (-not (Get-ChildItem $queryDir -Filter *.kql -ErrorAction SilentlyContinue)) {
        $queryDir = Join-Path $PSScriptRoot 'queries'
    }

    $items = [System.Collections.Generic.List[object]]::new()
    $items.Add([ordered]@{
        type    = 1
        name    = 'title'
        content = [ordered]@{
            json = "## $PatternName`n`nSet the time range to cover the test run. The workflow parameter sets the workflow that some queries measure."
        }
    })
    $items.Add([ordered]@{
        type    = 9
        name    = 'parameters'
        content = [ordered]@{
            version    = 'KqlParameterItem/1.0'
            parameters = @(
                [ordered]@{
                    id          = 'd0c6a6d4-6f3e-4b8f-9d0a-6a1e2b3c4d01'
                    version     = 'KqlParameterItem/1.0'
                    name        = 'TimeRange'
                    type        = 4
                    isRequired  = $true
                    value       = [ordered]@{ durationMs = 3600000 }
                    typeSettings = [ordered]@{
                        selectableValues = @(
                            [ordered]@{ durationMs = 1800000 },
                            [ordered]@{ durationMs = 3600000 },
                            [ordered]@{ durationMs = 14400000 },
                            [ordered]@{ durationMs = 43200000 },
                            [ordered]@{ durationMs = 86400000 }
                        )
                        allowCustom = $true
                    }
                },
                [ordered]@{
                    id         = 'd0c6a6d4-6f3e-4b8f-9d0a-6a1e2b3c4d02'
                    version    = 'KqlParameterItem/1.0'
                    name       = 'Workflow'
                    type       = 1
                    isRequired = $true
                    value      = $workflow
                }
            )
        }
    })

    foreach ($file in Get-ChildItem $queryDir -Filter '*.kql' | Sort-Object Name) {
        $query = (Get-Content $file.FullName -Raw) `
            -replace '\{\{startUtc\}\}', '{TimeRange:start}' `
            -replace '\{\{endUtc\}\}', '{TimeRange:end}' `
            -replace '\{\{workflowName\}\}', '{Workflow}'
        $query = ($query -split "`n" | Where-Object { $_ -notmatch '^// Parameters:' }) -join "`n"

        $isTimeSeries = $file.BaseName -match 'per-(minute|second|10s)|timeline|instances-per'
        $items.Add([ordered]@{
            type    = 3
            name    = $file.BaseName
            content = [ordered]@{
                version           = 'KqlItem/1.0'
                title             = $file.BaseName
                query             = $query.Trim()
                size              = 0
                queryType         = 0
                resourceType      = 'microsoft.insights/components'
                timeContextFromParameter = 'TimeRange'
                visualization     = if ($isTimeSeries) { 'linechart' } else { 'table' }
            }
        })
    }

    $workbook = [ordered]@{
        version  = 'Notebook/1.0'
        items    = $items
        isLocked = $false
    }

    $outDir = Join-Path $patternDir 'dashboard'
    New-Item -ItemType Directory -Path $outDir -Force | Out-Null
    $outFile = Join-Path $outDir 'workbook.json'
    $workbook | ConvertTo-Json -Depth 20 | Set-Content -Path $outFile -Encoding utf8NoBOM
    Write-Host "Wrote $outFile ($($items.Count - 2) queries)"
}

if ($All) {
    Get-ChildItem (Join-Path (Get-KitRoot) 'patterns') -Directory | ForEach-Object { New-PatternWorkbook $_.Name }
}
elseif ($Pattern) {
    New-PatternWorkbook $Pattern
}
else {
    throw 'Specify -Pattern <name> or -All.'
}
