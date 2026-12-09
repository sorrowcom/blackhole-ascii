# Installs Black Hole for the current user, no admin needed:
#   irm https://raw.githubusercontent.com/sorrowcom/blackhole-ascii/main/install.ps1 | iex
# It runs on python.org's signed Python, so Smart App Control and antivirus don't block it
# the way they can block the unsigned BlackHole.exe.
& {
$ProgressPreference = 'SilentlyContinue'  # Invoke-WebRequest is very slow in PowerShell 5.1 with the progress bar
$PyVer = '3.13.17'
$dir = Join-Path $env:LOCALAPPDATA 'BlackHole'
$tmp = Join-Path $env:TEMP 'blackhole-install'
New-Item -ItemType Directory -Force $dir, $tmp | Out-Null
function Check($what) { if ($LASTEXITCODE -ne 0) { throw "Black Hole install failed: $what (exit $LASTEXITCODE)" } }
function Test-Py($exe) { try { & $exe -c 'import sys, tkinter; assert sys.version_info >= (3, 9)' 2>$null; $LASTEXITCODE -eq 0 } catch { $false } }

Write-Host 'Finding Python...'
$base = "$dir\python\python.exe"
if (-not (Test-Py $base)) {
    $base = $null
    foreach ($c in @('py', 'python')) {
        if (Get-Command $c -ErrorAction SilentlyContinue) {
            $exe = & $c -c 'import sys; print(sys.executable)' 2>$null
            if ($LASTEXITCODE -eq 0 -and $exe -and (Test-Py $exe)) { $base = $exe; break }
        }
    }
}
if (-not $base) {
    Write-Host "Installing Python $PyVer for this user (about 30 MB)..."
    $setup = "$tmp\python-$PyVer-amd64.exe"
    Invoke-WebRequest "https://www.python.org/ftp/python/$PyVer/python-$PyVer-amd64.exe" -OutFile $setup -UseBasicParsing -ErrorAction Stop
    $p = Start-Process $setup -Wait -PassThru -ArgumentList '/quiet', 'InstallAllUsers=0', 'Include_launcher=0', 'Include_test=0',
        'Include_doc=0', 'PrependPath=0', 'Shortcuts=0', 'AssociateFiles=0', "TargetDir=`"$dir\python`""
    $base = "$dir\python\python.exe"
    if ($p.ExitCode -ne 0 -or -not (Test-Py $base)) { throw "Black Hole install failed: Python setup (exit $($p.ExitCode))" }
}

Write-Host 'Downloading Black Hole...'
Invoke-WebRequest 'https://github.com/sorrowcom/blackhole-ascii/archive/refs/heads/main.zip' -OutFile "$tmp\app.zip" -UseBasicParsing -ErrorAction Stop
Remove-Item -Recurse -Force "$tmp\src", "$dir\app" -ErrorAction SilentlyContinue
Expand-Archive "$tmp\app.zip" "$tmp\src" -Force
Move-Item "$tmp\src\blackhole-ascii-main" "$dir\app"

Write-Host 'Installing numpy and Pillow...'
if (-not (Test-Path "$dir\venv\Scripts\pythonw.exe")) { & $base -m venv "$dir\venv"; Check 'creating the venv' }
& "$dir\venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r "$dir\app\requirements.txt"; Check 'pip install'

$sh = New-Object -ComObject WScript.Shell
foreach ($folder in @([Environment]::GetFolderPath('Programs'), [Environment]::GetFolderPath('Desktop'))) {
    $lnk = $sh.CreateShortcut((Join-Path $folder 'Black Hole.lnk'))
    $lnk.TargetPath = "$dir\venv\Scripts\pythonw.exe"
    $lnk.Arguments = "`"$dir\app\blackhole.py`""
    $lnk.WorkingDirectory = "$dir\app"
    $lnk.IconLocation = "$dir\app\assets\icon.ico"
    $lnk.Save()
}
Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
Write-Host 'Done: Black Hole is on your desktop and in the Start menu. Starting it now...'
Start-Process "$dir\venv\Scripts\pythonw.exe" "`"$dir\app\blackhole.py`"" -WorkingDirectory "$dir\app"
}
