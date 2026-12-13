param([Parameter(Mandatory)][string] $SignTool)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

foreach ($name in @('SIGN_NUGET_DIRECTORY', 'SIGN_NUGET_ENDPOINT', 'SIGN_NUGET_ACCOUNT', 'SIGN_NUGET_PROFILE')) {
    if ([string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($name))) {
        throw "$name must not be empty."
    }
}

$directory = Get-Item -LiteralPath $env:SIGN_NUGET_DIRECTORY
if (-not $directory.PSIsContainer) { throw 'packages-directory must be a directory.' }
$packages = @(Get-ChildItem -LiteralPath $directory.FullName -Recurse -File -Filter '*.nupkg' | Sort-Object FullName)
if ($packages.Count -eq 0) { throw 'No .nupkg files found to sign.' }

foreach ($package in $packages) {
    & $SignTool code artifact-signing `
        --artifact-signing-endpoint $env:SIGN_NUGET_ENDPOINT `
        --artifact-signing-account $env:SIGN_NUGET_ACCOUNT `
        --artifact-signing-certificate-profile $env:SIGN_NUGET_PROFILE `
        --azure-credential-type azure-cli `
        --recurse-containers true `
        --file-digest SHA256 `
        --timestamp-url http://timestamp.acs.microsoft.com `
        --timestamp-digest SHA256 `
        $package.FullName
    if ($LASTEXITCODE -ne 0) { throw "Signing failed: $($package.FullName)" }

    dotnet nuget verify $package.FullName --all
    if ($LASTEXITCODE -ne 0) { throw "Signature verification failed: $($package.FullName)" }
}
