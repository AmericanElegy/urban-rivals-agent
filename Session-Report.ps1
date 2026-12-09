# After playing with the Advisor: what it recorded, and only the rounds and
# flags that need a look. Writes local\session-report.md. Reads only.
param([double]$Hours = 12)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
& (Join-Path $PSScriptRoot '.venv\Scripts\python.exe') -m urban_rivals session-report --hours $Hours
exit $LASTEXITCODE
