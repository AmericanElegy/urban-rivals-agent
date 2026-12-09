param([switch]$Execute, [switch]$ReusePairingToken, [switch]$NewPairingToken)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$agentPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $agentPython)) {
    throw 'Run Install-TrainingAgent.ps1 first to create the isolated OCR environment.'
}
$agentArguments = @('-m', 'urban_rivals', 'serve')
if ($Execute) { $agentArguments += '--execute' }
# The pairing token is kept between restarts so the extension never needs it
# pasted again; -NewPairingToken makes a fresh one.
$tokenFile = Join-Path $PSScriptRoot 'local\pairing-token.txt'
if ($ReusePairingToken -or (-not $NewPairingToken -and (Test-Path -LiteralPath $tokenFile))) { $agentArguments += '--reuse-pairing-token' }
& $agentPython @agentArguments
exit $LASTEXITCODE
