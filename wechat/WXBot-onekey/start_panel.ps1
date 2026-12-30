# Archive only; never start the personal account from a checkout.
throw "Panel launch disabled in this source archive"
# Start the panel detached: closing any terminal / Claude session will not kill it or break its output.
# Console output: %LOCALAPPDATA%\wxbot\panel.log   Panel: http://127.0.0.1:10001/
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
# Fail closed before doing anything to the panel. Keep this script ASCII for Windows PowerShell 5.
$data = Join-Path (Split-Path -Parent (Split-Path -Parent $root)) 'xiaohei\data'
$flag = Join-Path $data (-join [char[]](0x4e2a,0x4eba,0x5fae,0x4fe1,0x505c,0x7528))
try {
    if (!(Test-Path -LiteralPath $data -PathType Container -ErrorAction Stop) -or (Test-Path -LiteralPath $flag -ErrorAction Stop)) {
        'Personal WeChat disabled'; exit 1
    }
} catch { 'Cannot verify personal WeChat status'; exit 1 }
$logs = Join-Path $env:LOCALAPPDATA 'wxbot'
New-Item -ItemType Directory -Force $logs | Out-Null
$busy = Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like '*web_server.py*' }
if ($busy) { "already running: $($busy.ProcessId)"; exit 1 }
# Started from the WSL helper, the environment holds both Path and PATH, and Start-Process refuses duplicates. Merge them.
$all = @(); while ($env:Path) { $all += $env:Path; [Environment]::SetEnvironmentVariable('Path', $null) }; $env:Path = $all -join ';'
$env:PYTHONUTF8 = '1'; $env:PYTHONNOUSERSITE = '1'; $env:PYTHONUNBUFFERED = '1'
$p = Start-Process -FilePath (Join-Path $root 'python_portable\python.exe') -ArgumentList 'web_server.py' `
  -WorkingDirectory (Join-Path $root 'SiverWXbot_plus') -WindowStyle Hidden -PassThru `
  -RedirectStandardOutput (Join-Path $logs 'panel.log') -RedirectStandardError (Join-Path $logs 'panel.err.log')
"started: $($p.Id)"
