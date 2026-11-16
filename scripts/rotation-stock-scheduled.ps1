param([Parameter(Mandatory=$true)][string]$CollectorRoot,
      [Parameter(Mandatory=$true)][string]$FeatureRoot)
$ErrorActionPreference='Stop'
$process=$null
try {
    $publisher=Get-Content -LiteralPath (Join-Path $CollectorRoot 'publisher.json') -Raw | ConvertFrom-Json
    $info=New-Object Diagnostics.ProcessStartInfo
    $info.FileName=$publisher.python_path
    $info.Arguments='"'+(Join-Path $FeatureRoot 'runtime\rotation_stock_automation.py')+'" --root "'+$CollectorRoot+'" --feature-root "'+$FeatureRoot+'"'
    $info.UseShellExecute=$false; $info.CreateNoWindow=$true
    $info.RedirectStandardOutput=$true; $info.RedirectStandardError=$true
    $info.WorkingDirectory=$FeatureRoot
    $info.EnvironmentVariables['PYTHONPATH']=(Join-Path $CollectorRoot 'publisher-runtime')+';'+(Join-Path $CollectorRoot 'runtime')
    # Parent must be credential-free; refuse rather than hide unexpected inheritance.
    if ($info.EnvironmentVariables['ALPACA_DATA_KEY_ID'] -or $info.EnvironmentVariables['ALPACA_DATA_SECRET_KEY']) { throw 'Credential context' }
    $process=New-Object Diagnostics.Process; $process.StartInfo=$info
    [void]$process.Start()
    $stdout=$process.StandardOutput.ReadToEndAsync(); $stderr=$process.StandardError.ReadToEndAsync()
    if (-not $process.WaitForExit(620000)) { $process.Kill(); throw 'Cycle timeout' }
    $exitCode=$process.ExitCode
    # Diagnostics are written as allowlisted JSON by Python. Never forward raw streams.
    exit $exitCode
} catch {
    try {
        $path=Join-Path $FeatureRoot 'stock-health.json'
        $tmp=$path+'.'+[Guid]::NewGuid().ToString('N')+'.tmp'
        [IO.File]::WriteAllText($tmp,'{"status":"BLOCKED","error_code":"STOCK_SCHEDULER_UNAVAILABLE"}')
        if ([IO.File]::Exists($path)) { [IO.File]::Replace($tmp,$path,[NullString]::Value) }
        else { [IO.File]::Move($tmp,$path) }
    } catch { }
    exit 2
} finally { if ($null -ne $process) { $process.Dispose() } }
