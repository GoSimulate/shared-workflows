$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$action = Join-Path $PSScriptRoot '../sign.ps1'
$fixture = Join-Path ([System.IO.Path]::GetTempPath()) "sign-nuget-tests-$([guid]::NewGuid())"
New-Item -ItemType Directory -Path "$fixture/packages/nested directory" -Force | Out-Null
$env:SIGN_NUGET_DIRECTORY = "$fixture/packages"
$env:SIGN_NUGET_ENDPOINT = 'https://signing.example.invalid/'
$env:SIGN_NUGET_ACCOUNT = 'fixture-account'
$env:SIGN_NUGET_PROFILE = 'fixture-profile'
$env:SIGN_NUGET_TEST_LOG = "$fixture/calls.jsonl"
$env:SIGN_NUGET_TEST_SIGN_EXIT = '0'
$env:SIGN_NUGET_TEST_VERIFY_EXIT = '0'
$fakeSigner = "$fixture/sign.ps1"
@'
ConvertTo-Json -Compress -InputObject (@('sign') + $args) >> $env:SIGN_NUGET_TEST_LOG
$global:LASTEXITCODE = [int] $env:SIGN_NUGET_TEST_SIGN_EXIT
'@ | Set-Content -LiteralPath $fakeSigner

function global:dotnet {
    ConvertTo-Json -Compress -InputObject (@('dotnet') + $args) >> $env:SIGN_NUGET_TEST_LOG
    $global:LASTEXITCODE = [int] $env:SIGN_NUGET_TEST_VERIFY_EXIT
}

function Assert-Equal($Expected, $Actual) {
    if (($Expected | ConvertTo-Json -Compress -Depth 10) -cne ($Actual | ConvertTo-Json -Compress -Depth 10)) {
        throw "Expected: $($Expected | ConvertTo-Json -Compress); actual: $($Actual | ConvertTo-Json -Compress)"
    }
}

function Assert-Failure([string] $Message) {
    try {
        & $action -SignTool $fakeSigner
    } catch {
        if ($_.Exception.Message -notlike "*$Message*") { throw }
        return
    }
    throw "Expected failure containing: $Message"
}

function Read-Calls {
    @(Get-Content -LiteralPath $env:SIGN_NUGET_TEST_LOG | ForEach-Object { ,(ConvertFrom-Json $_) })
}

try {
    Set-Content "$fixture/packages/first.nupkg" 'fixture'
    Set-Content "$fixture/packages/nested directory/second.nupkg" 'fixture'
    Set-Content "$fixture/packages/first.snupkg" 'symbols'
    Set-Content "$fixture/packages/ignored.zip" 'archive'
    & $action -SignTool $fakeSigner
    $calls = @(Read-Calls)
    Assert-Equal 4 $calls.Count
    $expectedOptions = @(
        'sign', 'code', 'artifact-signing',
        '--artifact-signing-endpoint', $env:SIGN_NUGET_ENDPOINT,
        '--artifact-signing-account', $env:SIGN_NUGET_ACCOUNT,
        '--artifact-signing-certificate-profile', $env:SIGN_NUGET_PROFILE,
        '--azure-credential-type', 'azure-cli',
        '--recurse-containers', 'true',
        '--file-digest', 'SHA256',
        '--timestamp-url', 'http://timestamp.acs.microsoft.com',
        '--timestamp-digest', 'SHA256'
    )
    $packages = @(Get-ChildItem -LiteralPath "$fixture/packages" -Recurse -Filter '*.nupkg' | Sort-Object FullName)
    for ($index = 0; $index -lt $packages.Count; $index++) {
        Assert-Equal ($expectedOptions + $packages[$index].FullName) $calls[2 * $index]
        Assert-Equal @('dotnet', 'nuget', 'verify', $packages[$index].FullName, '--all') $calls[2 * $index + 1]
    }
    Write-Host 'PASS: every package is signed and verified; symbols and other archives are excluded.'

    Clear-Content -LiteralPath $env:SIGN_NUGET_TEST_LOG
    $env:SIGN_NUGET_TEST_SIGN_EXIT = '1'
    Assert-Failure 'Signing failed:'
    Assert-Equal 1 (@(Read-Calls)).Count
    Write-Host 'PASS: signing failure stops before verification or further signing.'

    Clear-Content -LiteralPath $env:SIGN_NUGET_TEST_LOG
    $env:SIGN_NUGET_TEST_SIGN_EXIT = '0'
    $env:SIGN_NUGET_TEST_VERIFY_EXIT = '1'
    Assert-Failure 'Signature verification failed:'
    Assert-Equal 2 (@(Read-Calls)).Count
    Write-Host 'PASS: verification failure stops further signing.'

    Clear-Content -LiteralPath $env:SIGN_NUGET_TEST_LOG
    Remove-Item "$fixture/packages/*.nupkg"
    Remove-Item "$fixture/packages/nested directory/*.nupkg"
    Assert-Failure 'No .nupkg files found'
    Assert-Equal 0 (@(Read-Calls)).Count
    Write-Host 'PASS: no matching packages fails before invoking tools.'

    $env:SIGN_NUGET_ACCOUNT = ' '
    Assert-Failure 'SIGN_NUGET_ACCOUNT must not be empty'
    Write-Host 'PASS: missing signing configuration fails.'
} finally {
    Remove-Item function:dotnet
    Remove-Item -LiteralPath $fixture -Recurse -Force
}

$global:LASTEXITCODE = 0
