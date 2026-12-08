# Builds dist\BlackHole.exe: one file with Python, numpy, Pillow and tkinter inside.
# Needs: pip install -r requirements.txt pyinstaller
param([string]$Work = "build", [string]$Dist = "dist")
Set-Location $PSScriptRoot   # (no ErrorActionPreference=Stop: PS 5.1 would treat PyInstaller's log on stderr as an error)

if (-not (Test-Path assets\icon.ico)) { python tools\make_icon.py }
python -m PyInstaller --noconfirm --clean --onefile --windowed `
    --name BlackHole `
    --icon "$PSScriptRoot\assets\icon.ico" `
    --add-data "$PSScriptRoot\assets\icon.png;assets" `
    --version-file "$PSScriptRoot\tools\version_info.txt" `
    --workpath $Work --distpath $Dist --specpath $Work `
    blackhole.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
Get-Item (Join-Path $Dist BlackHole.exe) | Select-Object Name, Length
