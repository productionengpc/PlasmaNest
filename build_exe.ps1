# Build standalone offline Windows executable using PyInstaller
$ErrorActionPreference = "Stop"

$py = if (Test-Path ".\.venv\Scripts\python.exe") { ".\.venv\Scripts\python.exe" } else { "..\.venv\Scripts\python.exe" }

& $py -m PyInstaller `
    --noconfirm `
    --clean `
    --onedir `
    --windowed `
    --name PlasmaNest `
    --add-data "profiles;profiles" `
    --add-data "assets;assets" `
    --hidden-import pyclipper `
    --hidden-import shapely `
    --hidden-import ezdxf `
    --hidden-import reportlab `
    --collect-submodules reportlab `
    main.py

Write-Host "Build complete: dist\PlasmaNest\PlasmaNest.exe"
