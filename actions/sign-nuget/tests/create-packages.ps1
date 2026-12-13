$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$fixture = Join-Path $env:RUNNER_TEMP 'sign-nuget-fixture'
$project = Join-Path $fixture 'project'
dotnet new classlib --name SigningFixture --framework net10.0 --output $project --no-restore
if ($LASTEXITCODE -ne 0) { throw 'Could not create the package fixture.' }

foreach ($version in @('1.0.0', '1.0.1')) {
    $output = Join-Path $fixture "packages/version $version"
    dotnet pack "$project/SigningFixture.csproj" -c Release -o $output `
        -p:Version=$version --include-symbols -p:SymbolPackageFormat=snupkg
    if ($LASTEXITCODE -ne 0) { throw 'Could not pack the package fixture.' }
}

$payloads = @{}
$symbols = @{}
foreach ($package in Get-ChildItem "$fixture/packages" -Recurse -Filter '*.nupkg') {
    $verification = dotnet nuget verify $package.FullName --all 2>&1 | Out-String
    if ($LASTEXITCODE -eq 0 -or $verification -notmatch 'NU3004') {
        throw "Expected the unsigned package to fail verification with NU3004: $verification"
    }
    $entries = @{}
    $archive = [System.IO.Compression.ZipFile]::OpenRead($package.FullName)
    try {
        foreach ($entry in $archive.Entries) {
            $stream = $entry.Open()
            try {
                $entries[$entry.FullName] = [Convert]::ToHexString([System.Security.Cryptography.SHA256]::HashData($stream))
            } finally {
                $stream.Dispose()
            }
        }
    } finally {
        $archive.Dispose()
    }
    $payloads[$package.FullName] = $entries
}
foreach ($package in Get-ChildItem "$fixture/packages" -Recurse -Filter '*.snupkg') {
    $symbols[$package.FullName] = (Get-FileHash -LiteralPath $package.FullName -Algorithm SHA256).Hash
}
@{ payloads = $payloads; symbols = $symbols } | ConvertTo-Json -Depth 10 | Set-Content "$fixture/before.json"

$global:LASTEXITCODE = 0
