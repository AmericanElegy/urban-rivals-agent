# Urban Rivals Agent v1

Local Chrome extension + Python 3.12 bridge for **Urban Rivals** WebGL matches (`Training vs Bots`, `EFC`, and `Tourney`). Plays once you are inside a match, with full per-star-level character & ability awareness across all 2,507+ official cards.

## Features

- **Per-Star-Level Card & Ability Resolution (`urban_rivals/star_catalog.py`)**: Uses all 2,507 official evolution pages (`1★` through `max★`), tracking exact stats, `ability_unlock_level`, and per-level ability text—with safe fallback for unmodeled bespoke abilities.
- **Three Match Formats (`urban_rivals/mode_policy.py`)**: Dedicated strategy tuning for **Training vs Bots**, **EFC**, and **Tourney**.
- **Advisor (Dry-Run HUD) & Auto-Play (`browser-extension/`)**:
  - **Advisor**: Displays a live floating HUD on the Urban Rivals tab with the recommended card, Pillz, Fury, and estimated win probability—no clicks.
  - **Auto-Play**: Dispatches calibrated clicks via `chrome.debugger` once inside a match. Press `Escape` or click `Stop` at any time.
- **Whole-match planner (`urban_rivals/planner.py`)**: This round is solved as a hidden-bid game, and each outcome is scored by playing the remaining rounds many times with a simple paced-bidding policy. The HUD's win estimate comes from those playouts, so it is a model estimate rather than an observed win rate. It uses spare CPU cores (`UR_AGENT_WORKERS` overrides the count).
- **Extended mechanics (engine `persistent-suite-v2`)**: Poison/Toxin/Corrosion/Combust/Mindwipe, Heal/Regen, Dope/Consume (carried between rounds and projected in evaluation), Stop/Killshot/Perfect/Reanimate/Backlash/Xantiax conditions, chained conditions, Versus/After clan conditions, Impose, Cards/Players targets, conditional Copy, Oculus infiltration, Leader team abilities and GhosTown Day/Night bonuses. Clan lists come from the official card descriptions (`urban_rivals/card_text.py`); a card whose list is missing stays unsupported rather than guessed. Coverage: 2,469 of 2,507 maximum-level cards and 98.7% of all star-level rows (`python -m urban_rivals coverage`).
- **Built-in Click-to-Calibrate Overlay**: Calibrate normalized `(0.0–1.0)` canvas click targets directly on the game tab in ~30 seconds.

## Quick Start (Windows + Python 3.12)

1. **Install Python dependencies** (use Python 3.12 in `.venv`, as `rapidocr-onnxruntime==1.4.4` requires `<3.13`):
   ```powershell
   .\Install-TrainingAgent.ps1
   ```
2. **Start the local bridge** (`127.0.0.1:8876`):
   ```powershell
   .\Start-TrainingAgent.ps1
   ```
   The first time, copy the token from `local\pairing-token.txt` into the extension; it is kept between restarts (`-NewPairingToken` makes a fresh one, `-Execute` allows Auto-Play).
3. **Load the Chrome extension**:
   - Open `chrome://extensions`, enable **Developer mode**, and click **Load unpacked** → select `browser-extension/`.
   - Open `https://www.urban-rivals.com/game/play/webgl/`, enter a match, open the extension popup, paste your pairing token, run **Calibrate Canvas** once, and start **Advisor** or **Auto-Play**.

## Playing with the Advisor

- Click **Start** once: the Advisor carries on from match to match (up to 4 hours) and rides out frames it cannot read.
- When it misreads something, press **F8** or the **Flag misread** button. The last ~15 frames and what it read go to `local\flags\`; nothing is sent to the game.
- Afterwards, `.\Session-Report.ps1` lists the matches it recorded and only the rounds and flags that need a look (`local\session-report.md`).

## Running Tests

```bash
python3 -m unittest discover -s tests
node --test browser-extension/*.test.js
```


## Trained win-chance model (optional, NVIDIA GPU)

The planner values each outcome of a round by the chance of winning the match
from there. By default it estimates that with random playouts (seconds per
board). A small neural network trained on self-play answers in milliseconds:

```powershell
.\Train-ValueModel.ps1          # self-play -> GPU training -> arena test
```

1. `selfplay` plays 200,000 matches on the CPU and records every position.
2. `train-value` trains the network with PyTorch (CUDA if available) and saves
   `local\value_model-candidate.npz`.
3. `arena` plays the candidate against the rollout planner from both seats and
   installs it as `local\value_model.npz` only if it is not significantly worse.

The bridge uses `local\value_model.npz` automatically (numpy only, no PyTorch).
Set `UR_AGENT_VALUE=rollouts` to switch back to playouts.
