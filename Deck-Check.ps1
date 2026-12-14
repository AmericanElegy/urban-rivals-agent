# How your deck does against the hands real opponents brought, and which card
# to change. Without -Deck it checks the deck you last played live.
#   .\Deck-Check.ps1
#   .\Deck-Check.ps1 -Deck "X-0DUS 4, Dr Sheleto 2, ..."   (name and stars, 8 cards)
# Writes local\deck-check.md. Takes about 35 minutes and pauses while you play a match.
param([string]$Deck = '', [int]$Deals = 400)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$wrapper = Join-Path $PSScriptRoot 'local\vod-tools\yield_to_play.py'
$command = @('-m', 'urban_rivals', 'deck-check', '--deals', $Deals)
if ($Deck) { $command += $Deck }
if (Test-Path -LiteralPath $wrapper) { & $python $wrapper $python @command } else { & $python @command }
exit $LASTEXITCODE
