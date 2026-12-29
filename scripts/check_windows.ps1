# Local Windows x64 acceptance. Run from a Developer PowerShell with Rust and Python.
$ErrorActionPreference = 'Stop'
if ([System.Environment]::OSVersion.Platform -ne [System.PlatformID]::Win32NT) {
    throw 'Native Windows is required for this acceptance run.'
}
function Invoke-RsiAcceptance {
    param([string]$Executable, [string[]]$Arguments)
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Executable exited with $LASTEXITCODE" }
}
Push-Location (Split-Path $PSScriptRoot -Parent)
try {
    $hostLine = rustc -vV | Select-String 'host: x86_64-pc-windows-'
    if (-not $hostLine) { throw 'Use an x64 Windows Rust host toolchain.' }
    Invoke-RsiAcceptance 'python' @('scripts/check_target.py')
    $metadata = cargo metadata --format-version 1 --locked --no-deps | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0) { throw 'Failed to resolve Cargo target directory.' }
    $binary = Join-Path $metadata.target_directory 'release\rsi.exe'
    if (-not (Test-Path -LiteralPath $binary -PathType Leaf)) { throw "Expected $binary" }
    Invoke-RsiAcceptance 'python' @('examples/autonomous_runtime.py', $binary)
    Invoke-RsiAcceptance 'python' @('scripts/runtime_demo.py', $binary)
    Get-FileHash -LiteralPath $binary -Algorithm SHA256 | ConvertTo-Json
} finally {
    Pop-Location
}
