param(
    [ValidateSet('dir', 'nsis', 'portable', 'all')]
    [string]$Target = 'all'
)

$ErrorActionPreference = 'Stop'
$clientDir = Split-Path -Parent $PSScriptRoot
$distDir = Join-Path $clientDir 'dist'
$buildDir = Join-Path $distDir '.runtime-work'
$runtimeDir = Join-Path $buildDir 'swarm-backend'
$extractDir = Join-Path $buildDir 'windows-release'
$unpackerDir = Join-Path $buildDir 'unpacker'
$version = '0.2.10'

function Get-VerifiedReleaseFile {
    param([string]$Name, [string]$Url, [string]$Sha256)

    $file = Join-Path $buildDir $Name
    if ((Test-Path -LiteralPath $file -PathType Leaf) -and (Get-FileHash -LiteralPath $file).Hash -eq $Sha256) {
        return $file
    }

    & curl.exe --fail --silent --show-error --location --retry 2 --connect-timeout 20 --output $file $Url
    if ($LASTEXITCODE -ne 0 -or (Get-FileHash -LiteralPath $file).Hash -ne $Sha256) {
        throw "Download or SHA-256 verification failed for $Name."
    }
    return $file
}

function Remove-OfficeAuthorMetadata {
    param([string]$BackendDirectory)

    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $templates = Get-ChildItem -LiteralPath $BackendDirectory -File -Recurse |
        Where-Object { $_.Extension -in '.docx', '.pptx', '.xlsx' }
    foreach ($template in $templates) {
        $zip = [IO.Compression.ZipFile]::Open($template.FullName, [IO.Compression.ZipArchiveMode]::Update)
        try {
            foreach ($propertyFile in @('docProps/core.xml', 'docProps/app.xml')) {
                $entry = $zip.GetEntry($propertyFile)
                if (-not $entry) { continue }
                $xml = New-Object System.Xml.XmlDocument
                $xml.XmlResolver = $null
                $stream = $entry.Open()
                try { $xml.Load($stream) } finally { $stream.Dispose() }

                $fields = $xml.DocumentElement.ChildNodes | Where-Object {
                    $_.LocalName -in 'creator', 'lastModifiedBy', 'Manager', 'Company' -and $_.InnerText
                }
                if (-not $fields) { continue }
                foreach ($field in $fields) { $field.InnerText = '' }

                $entry.Delete()
                $stream = $zip.CreateEntry($propertyFile).Open()
                try { $xml.Save($stream) } finally { $stream.Dispose() }
            }
        } finally {
            $zip.Dispose()
        }
    }
}

Push-Location -LiteralPath $clientDir
$ownsStage = $false
try {
    $package = Get-Content -LiteralPath 'package.json' -Raw | ConvertFrom-Json
    $releaseDir = Join-Path $distDir "windows-$($package.version)"
    if (-not (Test-Path -LiteralPath '.\node_modules\.bin\electron-builder.cmd') -or
        -not (Test-Path -LiteralPath '.\node_modules\electron\dist\electron.exe')) {
        & npm.cmd ci --no-fund --no-audit
        if ($LASTEXITCODE -ne 0) { throw 'Could not prepare Windows build dependencies.' }
    }
    New-Item -ItemType Directory -Path $distDir -Force | Out-Null
    if ((Get-Item -LiteralPath $distDir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'The build output must be a local directory.'
    }
    New-Item -ItemType Directory -Path $buildDir | Out-Null
    $ownsStage = $true

    $setupName = "WorkSwarm-$version-windows.exe"
    $setup = Get-VerifiedReleaseFile $setupName "https://github.com/openJiuwen-ai/jiuwenswarm/releases/download/v$version/$setupName" `
        '92ff7845f9f0c2ec9da900ddf8521f48c524f41e8046f6d5a7adf852d423cb52'
    $unpacker = Get-VerifiedReleaseFile 'innounp-2.zip' `
        'https://github.com/jrathlev/InnoUnpacker-Windows-GUI/releases/download/ui_2_2_14/innounp-2.zip' `
        '078ddb005aa17e669f0b5545980bff92200f7401418174172dca0d75f9e5d8f0'
    $license = Get-VerifiedReleaseFile 'LICENSE' "https://raw.githubusercontent.com/openJiuwen-ai/jiuwenswarm/v$version/LICENSE" `
        '58d1e17ffe5109a7ae296caafcadfdbe6a7d176f0bc4ab01e12a689b0499d8bd'

    Write-Host "Extracting the WorkSwarm $version Windows runtime..."
    Expand-Archive -LiteralPath $unpacker -DestinationPath $unpackerDir -Force
    & (Join-Path $unpackerDir 'innounp.exe') '-x' '-b' '-q' '-y' "-d$extractDir" `
        $setup '{app}\resources\backend\*' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'WorkSwarm runtime extraction failed.' }

    $backend = Join-Path $extractDir '{app}\resources\backend'
    if (-not (Test-Path -LiteralPath (Join-Path $backend 'workswarm.exe') -PathType Leaf) -or
        -not (Test-Path -LiteralPath (Join-Path $backend '_internal/OPEN_SOURCE_SOFTWARE_NOTICE.md') -PathType Leaf)) {
        throw 'The official release is missing the Windows runtime or its open source notices.'
    }
    Remove-OfficeAuthorMetadata -BackendDirectory $backend
    Copy-Item -LiteralPath $license -Destination $backend
    Move-Item -LiteralPath $backend -Destination $runtimeDir

    $targets = if ($Target -eq 'all') { 'nsis', 'portable' } else { $Target }
    $outputDir = Join-Path $buildDir 'output'
    if ($targets -contains 'nsis') {
        & node.exe .\scripts\build-setup.cjs $outputDir $Target
    } else {
        $builderArgs = @('--win', 'dir', '--x64', '--publish', 'never')
        if ($Target -ne 'dir') {
            $builderArgs += "--config.directories.output=$outputDir"
        }
        & .\node_modules\.bin\electron-builder.cmd @builderArgs
    }
    if ($LASTEXITCODE -ne 0) { throw "Electron Builder exited with code $LASTEXITCODE." }
    if ($Target -eq 'dir') { return }
    if ($Target -eq 'portable') {
        & node.exe .\scripts\build-portable.cjs $outputDir
        if ($LASTEXITCODE -ne 0) { throw "Portable packaging failed with code $LASTEXITCODE." }
    }
    New-Item -ItemType Directory -Path $releaseDir -Force | Out-Null
    if ((Get-Item -LiteralPath $releaseDir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'The release directory must be a local directory.'
    }
    foreach ($item in $targets) {
        $label = if ($item -eq 'nsis') { 'Setup' } else { 'Portable' }
        $name = "WorkSwarm-Enterprise-Desktop-$label-$($package.version).exe"
        $exe = Get-Item -LiteralPath (Join-Path $outputDir $name)
        if ($exe.Length -eq 0) { throw "Empty build output: $name" }
        Move-Item -LiteralPath $exe.FullName -Destination (Join-Path $releaseDir $name) -Force
    }
    $artifacts = foreach ($label in @('Setup', 'Portable')) {
        $name = "WorkSwarm-Enterprise-Desktop-$label-$($package.version).exe"
        $exe = Get-Item -LiteralPath (Join-Path $releaseDir $name) -ErrorAction SilentlyContinue
        if (-not $exe) { continue }
        $hash = (Get-FileHash -LiteralPath $exe.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        "$hash  $name"
    }
    if ($artifacts) {
        Set-Content -LiteralPath (Join-Path $releaseDir 'SHA256SUMS') -Value $artifacts -Encoding Ascii
    }
} finally {
    Pop-Location
    if ($ownsStage) {
        $resolved = (Resolve-Path -LiteralPath $buildDir).Path
        $distPrefix = (Resolve-Path -LiteralPath $distDir).Path + [IO.Path]::DirectorySeparatorChar
        if ($resolved -eq [IO.Path]::GetFullPath($buildDir) -and $resolved.StartsWith($distPrefix, [StringComparison]::OrdinalIgnoreCase)) {
            Remove-Item -LiteralPath $resolved -Recurse -Force
        }
    }
}
