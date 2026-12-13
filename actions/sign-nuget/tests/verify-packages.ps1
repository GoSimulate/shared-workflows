$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$fixture = Join-Path $env:RUNNER_TEMP 'sign-nuget-fixture'
$before = Get-Content "$fixture/before.json" -Raw | ConvertFrom-Json -AsHashtable
if ($before.payloads.Count -ne 2) { throw 'Expected two package fixtures.' }

foreach ($path in $before.payloads.Keys) {
    dotnet nuget verify $path --all
    if ($LASTEXITCODE -ne 0) { throw "The signed package did not verify: $path" }

    $archive = [System.IO.Compression.ZipFile]::OpenRead($path)
    try {
        if ($null -eq $archive.GetEntry('.signature.p7s')) { throw 'The package has no signature entry.' }
        if ($archive.Entries.Count -ne $before.payloads[$path].Count + 1) {
            throw 'Signing changed the package entry set beyond adding a signature.'
        }
        $signedDlls = 0
        foreach ($name in $before.payloads[$path].Keys) {
            $entry = $archive.GetEntry($name)
            if ($null -eq $entry) { throw "Signing removed a package entry: $name" }
            $stream = $entry.Open()
            try {
                $hash = [Convert]::ToHexString([System.Security.Cryptography.SHA256]::HashData($stream))
            } finally {
                $stream.Dispose()
            }
            if ($name.EndsWith('.dll', [StringComparison]::OrdinalIgnoreCase)) {
                if ($hash -eq $before.payloads[$path][$name]) { throw "Signing did not change the unsigned DLL: $name" }
                $dll = Join-Path $fixture "$([guid]::NewGuid()).dll"
                [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $dll)
                try {
                    $signature = Get-AuthenticodeSignature -LiteralPath $dll
                    if ($signature.Status -ne 'Valid' -or $null -eq $signature.TimeStamperCertificate) {
                        throw "The DLL must have a valid timestamped Authenticode signature: $name ($($signature.Status))"
                    }
                    if ($signature.SignerCertificate.GetNameInfo([System.Security.Cryptography.X509Certificates.X509NameType]::SimpleName, $false) -ne 'GoSim Limited') {
                        throw "The DLL was not signed by GoSim Limited: $name"
                    }
                    $signedDlls++
                } finally {
                    Remove-Item -LiteralPath $dll
                }
            } elseif ($hash -ne $before.payloads[$path][$name]) {
                throw "Signing changed a non-DLL package entry: $name"
            }
        }
        if ($signedDlls -eq 0) { throw 'The package fixture contains no signed DLLs.' }
    } finally {
        $archive.Dispose()
    }
}

foreach ($path in $before.symbols.Keys) {
    if ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $before.symbols[$path]) {
        throw "The action changed a symbol package: $path"
    }
}

$tampered = Join-Path $fixture 'tampered.nupkg'
Copy-Item -LiteralPath (@($before.payloads.Keys)[0]) -Destination $tampered
$archive = [System.IO.Compression.ZipFile]::Open($tampered, [System.IO.Compression.ZipArchiveMode]::Update)
try {
    $writer = [System.IO.StreamWriter]::new($archive.CreateEntry('tampered.txt').Open())
    try { $writer.Write('This file was added after signing.') } finally { $writer.Dispose() }
} finally {
    $archive.Dispose()
}
$verification = dotnet nuget verify $tampered --all 2>&1 | Out-String
Write-Host $verification
if ($LASTEXITCODE -eq 0 -or $verification -notmatch 'NU3008') {
    throw 'Expected the tampered package to fail signature integrity verification with NU3008.'
}
Write-Host 'PASS: package and DLL signatures verify, non-DLL payloads and symbols are unchanged, and tampering is rejected.'

$global:LASTEXITCODE = 0
