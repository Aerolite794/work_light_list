param([string]$Name = "LightTodo-v10")

$ErrorActionPreference = "Stop"
$buildRoot = Join-Path $env:TEMP "LightTodo-build"
New-Item -ItemType Directory -Path $buildRoot -Force | Out-Null

$icon = Join-Path $PSScriptRoot "app.ico"

python -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --name $Name `
    --icon $icon `
    --add-data "$icon;." `
    --distpath $PSScriptRoot `
    --workpath (Join-Path $buildRoot "work") `
    --specpath $buildRoot `
    (Join-Path $PSScriptRoot "app.py")

if ($LASTEXITCODE -ne 0) {
    throw "Packaging failed. Install PyInstaller with: python -m pip install pyinstaller"
}
Write-Host "Created: $(Join-Path $PSScriptRoot ($Name + '.exe'))"
