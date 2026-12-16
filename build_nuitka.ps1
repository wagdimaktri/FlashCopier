$ErrorActionPreference = "Stop"
Push-Location $PSScriptRoot
try {
    $distDir = Join-Path $PSScriptRoot "dist"
    if (-not (Test-Path $distDir)) {
        New-Item -ItemType Directory -Path $distDir | Out-Null
    }

    $mainOut = Join-Path $PSScriptRoot "build\nuitka_main"
    $stageDir = Join-Path $PSScriptRoot "build\inno_stage"

    foreach ($d in @($mainOut, $stageDir)) {
        if (Test-Path $d) { Remove-Item -Recurse -Force $d }
        New-Item -ItemType Directory -Path $d | Out-Null
    }

    # 1. Build single native binary (Desktop + Tray + --service) via Nuitka standalone
    Write-Host "[1/2] Building trimmed native FlashCopier.exe 1.1 (Nuitka standalone)..."
    python -m nuitka --standalone --assume-yes-for-downloads `
        --output-dir="$mainOut" `
        --enable-plugin=pyside6 `
        --noinclude-qt-plugins=tls,networkinformation,sqldrivers,qml,iconengines `
        --nofollow-import-to=tkinter,_ssl,_hashlib,unittest,pydoc,doctest,pdb,PIL,win32ui,PySide6.QtNetwork,PySide6.QtPdf,PySide6.QtSvg `
        --windows-console-mode=disable `
        --windows-icon-from-ico=assets\flashcopier.ico `
        --company-name="WagMak" `
        --product-name="FlashCopier" `
        --product-version=1.1.0.0 `
        --file-version=1.1.0.0 `
        --include-data-files=README.md=README.md `
        --include-data-files=help.html=help.html `
        --include-data-files=assets\flashcopier.ico=assets\flashcopier.ico `
        --include-data-files=assets\flashcopier_emblem.png=assets\flashcopier_emblem.png `
        --include-data-files=assets\tray_active.ico=assets\tray_active.ico `
        --include-data-files=assets\tray_inactive.ico=assets\tray_inactive.ico `
        --output-filename=FlashCopier.exe `
        main.py
    if ($LASTEXITCODE -ne 0) { throw "Nuitka failed for FlashCopier" }

    # 2. Copy to Inno staging & prune unused Qt plugins/DLLs and duplicate VC++ runtimes
    Write-Host "[2/2] Pruning unused binaries & compiling Inno Setup LZMA2/ultra64 installer..."
    Copy-Item "$mainOut\main.dist\*" $stageDir -Recurse -Force
    Copy-Item "$PSScriptRoot\assets\shell\SC2ShellExt64.dll" "$stageDir\SC2ShellExt64.dll" -Force
    Copy-Item "$PSScriptRoot\assets\shell\SC2ShellExt.dll" "$stageDir\SC2ShellExt.dll" -Force
    Copy-Item "$PSScriptRoot\LICENSE" "$stageDir\LICENSE" -Force
    Copy-Item "$PSScriptRoot\THIRD_PARTY_LICENSES.md" "$stageDir\THIRD_PARTY_LICENSES.md" -Force

    $unneededFiles = @(
        "qt6pdf.dll",
        "qt6network.dll",
        "qt6svg.dll",
        "libcrypto-3.dll",
        "libssl-3.dll",
        "win32ui.pyd",
        "PySide6\QtNetwork.pyd",
        "shiboken6\msvcp140.dll",
        "shiboken6\msvcp140_1.dll",
        "shiboken6\msvcp140_2.dll",
        "shiboken6\msvcp140_codecvt_ids.dll"
    )
    foreach ($rel in $unneededFiles) {
        $p = Join-Path $stageDir $rel
        if (Test-Path $p) { Remove-Item -Force $p }
    }

    $platDir = Join-Path $stageDir "PySide6\qt-plugins\platforms"
    if (Test-Path $platDir) {
        Get-ChildItem $platDir -File | Where-Object { $_.Name -ne "qwindows.dll" } | Remove-Item -Force
    }

    $imgDir = Join-Path $stageDir "PySide6\qt-plugins\imageformats"
    if (Test-Path $imgDir) {
        Get-ChildItem $imgDir -File | Where-Object { $_.Name -ne "qico.dll" } | Remove-Item -Force
    }

    $uncompressedMB = [math]::Round((Get-ChildItem $stageDir -Recurse -File | Measure-Object Length -Sum).Sum / 1MB, 2)
    Write-Host "Staged uncompressed payload: $uncompressedMB MB"

    $iscc = @(
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
        "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        "C:\Program Files\Inno Setup 6\ISCC.exe"
    ) | Where-Object { Test-Path $_ } | Select-Object -First 1

    if (-not $iscc) { throw "Inno Setup 6 (ISCC.exe) not found. Install via: winget install JRSoftware.InnoSetup" }

    & $iscc "$PSScriptRoot\installer.iss"
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }

    $setupExe = Join-Path $distDir "FlashCopier_1.1_Windows_x64_Setup.exe"
    $sizeMB = [math]::Round((Get-Item $setupExe).Length / 1MB, 2)
    Write-Host "Build complete: $setupExe ($sizeMB MB)"
} finally {
    Pop-Location
}
