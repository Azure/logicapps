param([string]$Rg, [string]$Ns, [string]$App, [string]$Out, [int]$Minutes = 40, [int]$Seconds = 30, [string]$QueueRg)
$az = "az"
$sub = & $az account show --query id -o tsv
if (-not (Test-Path $Out)) { "utc,active,dlq,instances" | Set-Content $Out }
if (-not $QueueRg) { $QueueRg = $Rg }
$end = (Get-Date).AddMinutes($Minutes)
while ((Get-Date) -lt $end) {
    $q = & $az servicebus queue show --subscription $sub -g $QueueRg --namespace-name $Ns -n orders -o json 2>$null | ConvertFrom-Json; $q=$q.countDetails
    $inst = & $az rest --method get --url "https://management.azure.com/subscriptions/$sub/resourceGroups/$Rg/providers/Microsoft.Web/sites/$App/instances?api-version=2023-12-01" -o json 2>$null | ConvertFrom-Json; $inst=@($inst.value).Count
    "$((Get-Date).ToUniversalTime().ToString('o')),$($q.activeMessageCount),$($q.deadLetterMessageCount),$inst" | Add-Content $Out
    Start-Sleep $Seconds
}

