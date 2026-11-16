param([string]$CollectorRoot="$env:LOCALAPPDATA\AIMarketRadarCapitalRotation",
      [switch]$RegisterTask)
$ErrorActionPreference='Stop'
$repoRoot=Split-Path $PSScriptRoot -Parent
$feature=Join-Path $CollectorRoot 'stock-decision-v1'
$taskName='AI Market Radar Stock Drilldown Local'
$identity=[Security.Principal.WindowsIdentity]::GetCurrent()
$full=[IO.Path]::GetFullPath($CollectorRoot)
$local=[IO.Path]::GetFullPath($env:LOCALAPPDATA).TrimEnd('\')+'\'
if (-not $full.StartsWith($local,[StringComparison]::OrdinalIgnoreCase)) { throw 'LocalAppData installation required' }
if (-not (Test-Path -LiteralPath (Join-Path $feature 'runtime\rotation_stock_collector.py'))) { throw 'Existing stock runtime required' }
$publisher=Get-Content -LiteralPath (Join-Path $CollectorRoot 'publisher.json') -Raw | ConvertFrom-Json
if ($publisher.enabled -ne $true) { throw 'Existing staging publisher must be enabled' }
if ($env:ALPACA_DATA_KEY_ID -or $env:ALPACA_DATA_SECRET_KEY) { throw 'Credential-free parent required' }
$existing=Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($existing -and ($existing.Description -ne 'AI Market Radar stock research only; isolated staging task.' -or
    $existing.Principal.UserId -notin @($identity.Name,$identity.User.Value))) { throw 'Task identity conflict' }
# These copies never touch the baseline runtime/task or any secrets.
Copy-Item -LiteralPath (Join-Path $repoRoot 'rotation_stock_automation.py') -Destination (Join-Path $feature 'runtime') -Force
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'rotation-stock-scheduled.ps1') -Destination $feature -Force
$env:PYTHONPATH=(Join-Path $CollectorRoot 'publisher-runtime')+';'+(Join-Path $CollectorRoot 'runtime')
# Enabling requires a fresh reviewed universe AND matching current local/live summary.
# Refresh/bootstrap publication is a separate reviewed action, never fabricated here.
& $publisher.python_path (Join-Path $feature 'runtime\rotation_stock_automation.py') --root $CollectorRoot --feature-root $feature --enable
if ($LASTEXITCODE -ne 0) { throw 'Fresh verified E2E required before automation' }
if ($RegisterTask) {
    $taskArguments='-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "'+(Join-Path $feature 'rotation-stock-scheduled.ps1')+'" -CollectorRoot "'+$CollectorRoot+'" -FeatureRoot "'+$feature+'"'
    $action=New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -Argument $taskArguments -WorkingDirectory $feature
    $periodic=New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) -RepetitionInterval (New-TimeSpan -Minutes 15)
    $logon=New-ScheduledTaskTrigger -AtLogOn -User $identity.Name
    $principal=New-ScheduledTaskPrincipal -UserId $identity.Name -LogonType Interactive -RunLevel Limited
    $settings=New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 12) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger @($periodic,$logon) -Principal $principal -Settings $settings -Description 'AI Market Radar stock research only; isolated staging task.' -Force | Out-Null
}
Write-Output (@{status='ENABLED';task_registered=[bool]$RegisterTask} | ConvertTo-Json -Compress)
