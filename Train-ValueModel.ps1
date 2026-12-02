param(
    [int]$Games = 200000,    # self-play matches (CPU, all cores but one; ~2 GB of data)
    [int]$Epochs = 10,       # training passes (GPU)
    [int]$ArenaDeals = 40    # test deals, played from both seats
)
# One command: self-play -> train on the NVIDIA GPU -> test against rollouts ->
# install the model for the bridge only if it holds up in play.
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py)) {
    throw 'Run Install-TrainingAgent.ps1 first to create the environment.'
}

# PyTorch with CUDA (training only; the bridge never needs it).
& $py -c "import torch" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host 'Installing PyTorch with CUDA support (one time, about 2-3 GB)...'
    $installed = $false
    foreach ($cuda in @('cu132', 'cu128', 'cu126')) {
        & $py -m pip install torch --index-url "https://download.pytorch.org/whl/$cuda"
        if ($LASTEXITCODE -eq 0) { $installed = $true; break }
    }
    if (-not $installed) { throw 'PyTorch install failed; see the messages above.' }
}
& $py -c "import torch,sys; ok=torch.cuda.is_available(); print('GPU:', torch.cuda.get_device_name(0) if ok else 'not found - training will use the CPU (slower)')"

Write-Host "1/3 Self-play: $Games matches..."
& $py -m urban_rivals selfplay --games $Games
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "2/3 Training for $Epochs epochs..."
& $py -m urban_rivals train-value --epochs $Epochs
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "3/3 Testing the new model against rollouts ($ArenaDeals deals, both seats)..."
& $py -m urban_rivals arena --games $ArenaDeals
exit $LASTEXITCODE
