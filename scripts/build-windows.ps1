param(
    [string]$Destination,
    [string]$BuildCache,
    [string]$Python,
    [string]$InstallerCompiler
)

$ErrorActionPreference = 'Stop'
$workbenchRepo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
if (-not $Destination) { $Destination = Join-Path $workbenchRepo 'dist' }
if (-not $BuildCache) { $BuildCache = Join-Path $workbenchRepo 'build' }
$Destination = [IO.Path]::GetFullPath($Destination)
$BuildCache = [IO.Path]::GetFullPath($BuildCache)
if ($Python) {
    $builderPython = (Resolve-Path -LiteralPath $Python).Path
    $builderPrefix = @()
} else {
    $builderPython = 'py'
    $builderPrefix = @('-3.12')
}
if ($InstallerCompiler) {
    $InstallerCompiler = (Resolve-Path -LiteralPath $InstallerCompiler).Path
}

New-Item -ItemType Directory -Path $Destination,$BuildCache -Force | Out-Null
Push-Location -LiteralPath $workbenchRepo
try {
    $releaseVersion = & $builderPython @builderPrefix -c 'from trackbench import VERSION; print(VERSION)'
    if ($LASTEXITCODE -ne 0 -or $releaseVersion -notmatch '^\d+\.\d+\.\d+(?:-[a-z0-9.]+)?$') {
        throw 'Cannot read the package version.'
    }
    $appName = "TrackWorkbench-$releaseVersion"
    $licenseFolder = Join-Path $workbenchRepo 'windows/licenses'
    $hostFolder = Join-Path $BuildCache 'studio-host'
    & $builderPython @builderPrefix 'scripts/build-studio-host.py' --cache (Join-Path $BuildCache 'tools') --output $hostFolder
    if ($LASTEXITCODE -ne 0) { throw 'Could not compile the WebView2 window.' }
    $installerArgs = @(
        '-m', 'PyInstaller', '--noconfirm', '--onefile', '--console', '--hide-console', 'hide-early',
        '--icon', (Join-Path $workbenchRepo 'windows/TrackWorkbench.ico'), '--noupx', '--name', $appName, '--distpath', $Destination,
        '--workpath', (Join-Path $BuildCache 'pyinstaller'), '--specpath', $BuildCache,
        '--add-data', "${licenseFolder}:windows/licenses",
        '--add-data', "${hostFolder}:windows/studio-host",
        '--add-data', "$(Join-Path $workbenchRepo 'trackbench/studio/web'):trackbench/studio/web",
        '--add-data', "$(Join-Path $workbenchRepo 'trackbench/studio/data'):trackbench/studio/data",
        '--add-data', "$(Join-Path $workbenchRepo 'LICENSE'):.",
        '--add-data', "$(Join-Path $workbenchRepo 'NOTICE'):.",
        '--runtime-hook', (Join-Path $workbenchRepo 'windows/geos_override.py'),
        (Join-Path $workbenchRepo 'launch.py')
    )
    & $builderPython @builderPrefix @installerArgs
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller exited with $LASTEXITCODE." }
    Get-Item -LiteralPath (Join-Path $Destination "$appName.exe") | Select-Object Name,Length,FullName
    if ($InstallerCompiler) {
        & $InstallerCompiler "/DReleaseVersion=$releaseVersion" "/DStage=$Destination" 'windows/setup.iss'
        if ($LASTEXITCODE -ne 0) { throw "Inno Setup exited with $LASTEXITCODE." }
        Get-Item -LiteralPath (Join-Path $Destination "$appName-Setup.exe") | Select-Object Name,Length,FullName
    }
}
finally {
    Pop-Location
}
