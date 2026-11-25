# NOVA installer - small: ~250-350 MB total
$ErrorActionPreference = 'Stop'
$root = Join-Path $env:LOCALAPPDATA 'Nova'
$log  = Join-Path ([Environment]::GetFolderPath('Desktop')) 'nova-install-log.txt'
Start-Transcript -Path $log -Force | Out-Null
function Step($t) { Write-Host "`n=== $t ===" -ForegroundColor Cyan }
function Refresh-Path { $env:Path = [Environment]::ExpandEnvironmentVariables([Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [Environment]::GetEnvironmentVariable('Path','User')) }
try {
    Step "1/5  Finding Python 3.12 / 3.13"
    $py = $null
    foreach ($v in '3.12','3.13','3.11') {
        try { $p = (& py "-$v" -c "import sys;print(sys.executable)" 2>$null); if ($LASTEXITCODE -eq 0 -and $p) { $py = $p.Trim(); break } } catch {}
    }
    if (-not $py) {
        Write-Host "Installing Python 3.12 (winget)..." -ForegroundColor Yellow
        winget install --id Python.Python.3.12 --silent --accept-source-agreements --accept-package-agreements | Out-Null
        Refresh-Path
        $py = (& py -3.12 -c "import sys;print(sys.executable)").Trim()
    }
    Write-Host "Python: $py" -ForegroundColor Green

    Step "2/5  Copying Nova"
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" | Where-Object { $_.CommandLine -like '*Nova\app\*.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    New-Item -ItemType Directory -Force -Path $root | Out-Null
    if (Test-Path "$root\app") { Remove-Item "$root\app" -Recurse -Force }
    Copy-Item -Recurse -Force (Join-Path $PSScriptRoot 'app') "$root\app"

    Step "3/5  Installing libraries (2-5 min)"
    if (-not (Test-Path "$root\venv\Scripts\python.exe")) { & $py -m venv "$root\venv" }
    & "$root\venv\Scripts\python.exe" -m pip install --upgrade pip --quiet --disable-pip-version-check
    try { & "$root\venv\Scripts\python.exe" -m pip uninstall -y pywebview pythonnet *> $null } catch {}
    & "$root\venv\Scripts\python.exe" -m pip install -r "$root\app\requirements.txt" --quiet --disable-pip-version-check
    if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
    try { & "$root\venv\Scripts\python.exe" -m pip cache purge *> $null } catch {}

    Step "4/5  Downloading the small 'Nova' wake-word model (~28 MB)"
    if (-not (Test-Path "$root\vosk-model")) {
        $zip = Join-Path $env:TEMP 'vosk-small.zip'
        try { Invoke-WebRequest -UseBasicParsing 'https://github.com/procoder-manik/nova-android/releases/download/wake-model/nova-wake-model.zip' -OutFile $zip }   # slim 28 MB
        catch { Invoke-WebRequest -UseBasicParsing 'https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip' -OutFile $zip }
        Expand-Archive $zip -DestinationPath "$root\vosk-tmp" -Force
        Move-Item (Get-ChildItem "$root\vosk-tmp" -Directory | Select-Object -First 1).FullName "$root\vosk-model"
        Remove-Item "$root\vosk-tmp", $zip -Recurse -Force
    }

    Step "5/5  Creating shortcuts and the always-on listener"
    $pyw = "$root\venv\Scripts\pythonw.exe"
    $ws = New-Object -ComObject WScript.Shell
    foreach ($dir in [Environment]::GetFolderPath('Desktop'), (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs')) {
        $s = $ws.CreateShortcut((Join-Path $dir 'Nova.lnk'))
        $s.TargetPath = $pyw; $s.Arguments = "`"$root\app\listener.py`" --open"; $s.WorkingDirectory = "$root\app"
        $s.IconLocation = "$root\app\nova.ico,0"; $s.Description = 'NOVA voice assistant'; $s.Save()
    }
    # start with Windows (hidden, only the tiny listener)
    $s = $ws.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Startup')) 'Nova.lnk'))
    $s.TargetPath = $pyw; $s.Arguments = "`"$root\app\listener.py`""; $s.WorkingDirectory = "$root\app"
    $s.IconLocation = "$root\app\nova.ico,0"; $s.Save()
    # safety net: if the listener is ever closed, Windows starts it again within 5 minutes
    try {
        $act = New-ScheduledTaskAction -Execute $pyw -Argument "`"$root\app\listener.py`"" -WorkingDirectory "$root\app"
        $trg = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
        $set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
        Register-ScheduledTask -TaskName 'Nova Listener' -Action $act -Trigger $trg -Settings $set -Force | Out-Null
        Write-Host "Auto-restart safety net installed." -ForegroundColor Green
    } catch { Write-Host "(Couldn't add the auto-restart task; Nova still starts with Windows.)" -ForegroundColor Yellow }
    try { & ie4uinit.exe -show } catch {}
    $mb = [math]::Round(((Get-ChildItem $root -Recurse -File -Force | Measure-Object Length -Sum).Sum)/1MB)
    # refresh Windows icon cache so the new icon shows right away
    try { & ie4uinit.exe -show } catch {}
    Write-Host "`nNova installed! Size: $mb MB.  Double-click 'Nova' on your Desktop." -ForegroundColor Green
    Write-Host "First time: paste your free Gemini API key in Settings." -ForegroundColor Yellow
    Start-Process $pyw -ArgumentList "`"$root\app\listener.py`" --open" -WorkingDirectory "$root\app"
} catch {
    Write-Host "`nERROR: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "Tell Claude 'error' - the log is on your Desktop (nova-install-log.txt)." -ForegroundColor Yellow
} finally { Stop-Transcript | Out-Null }
